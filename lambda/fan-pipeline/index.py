# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Event-driven fan pipeline: one Python package, four handlers, called only by Step Functions.

  transform map one source system's raw data onto the data contract and deliver it to the pipeline
  prepare   merge and validate each source system's export and write the Entity Resolution input
  build     turn the match output into profile objects, written to S3 as JSON Lines
  put       write one batch of objects to Customer Profiles (called by a Distributed Map)
  finalise  remove profiles for fan_ids that no longer exist and promote the crosswalk and state
  erase     the right to erasure: suppress a fan's records, then delete the profile, state rows and push decisions
  preference  the real-time path: apply one preference change (from the preference centre) within seconds

No handler invokes another Lambda function. Transform reads raw/ and writes pipeline/input/; nothing
downstream of pipeline/input/ writes raw/ or pipeline/input/, so no run can start itself. Logs carry counts and
identifiers of the run, never profile data.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone

import boto3
from botocore.config import Config

import contract
import fanbuild
import rawmap

S3 = boto3.client("s3")
PROFILES = boto3.client("customer-profiles", config=Config(retries={"mode": "adaptive", "max_attempts": 10}))
HERE = os.path.dirname(os.path.abspath(__file__))
NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
BATCH = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# What each source system may send. identity.csv is required; the rest are optional.
SYSTEM_FILES = ("identity.csv", "attributes.csv", "preferences.csv", "devices.csv", "interactions.csv", "clubs.csv", "deletions.csv")
MERGED = ("attributes.csv", "preferences.csv", "devices.csv", "interactions.csv", "clubs.csv")
OBJECT_TYPES = {"FanProfile", "FanPreference", "FanDevice", "FanInteraction"}
EMAIL = re.compile(r"^[^@\s+]+@[^@\s]+\.[^@\s]+$")
EMAIL_ANY = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def bucket() -> str:
    return env("DATA_BUCKET")


def read_text(key: str) -> str:
    return S3.get_object(Bucket=bucket(), Key=key)["Body"].read().decode("utf-8")


def read_csv(key: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(read_text(key))))


def exists(key: str) -> bool:
    try:
        S3.head_object(Bucket=bucket(), Key=key)
        return True
    except S3.exceptions.ClientError as error:
        if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def modified(key: str) -> float | None:
    """When an object was last written (epoch seconds), or None if it does not exist."""
    try:
        return S3.head_object(Bucket=bucket(), Key=key)["LastModified"].timestamp()
    except S3.exceptions.ClientError as error:
        if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def put_text(key: str, body: str) -> None:
    if key.startswith("pipeline/input/"):
        raise RuntimeError("the pipeline never writes to its own trigger prefix")
    S3.put_object(Bucket=bucket(), Key=key, Body=body.encode("utf-8"))


def csv_text(rows: list[dict], columns: list[str]) -> str:
    out = io.StringIO()
    # nosemgrep: python.lang.security.use-defusedcsv.use-defusedcsv -- written for Entity Resolution and this pipeline, never opened in a spreadsheet
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def run_paths(sport: str, batch: str) -> dict:
    return {
        "input": f"pipeline/input/{sport}/{batch}",
        "config": f"pipeline/config/{sport}",
        "work": f"pipeline/work/{sport}/{batch}",
        "state": f"pipeline/state/{sport}",
        "runs": f"pipeline/runs/{sport}",
        "er_input": f"entity-resolution/input/{sport}/identity.csv",
        "er_output": f"entity-resolution/output/{sport}/",
    }


# ---------------------------------------------------------------- transform
SOURCE = re.compile(r"^(?P<sport>[a-z][a-z0-9]{1,30})-(?P<system>[a-z][a-z0-9]{1,30})$")
MAX_RAW_OBJECTS = 2000


def sources_config() -> dict:
    packaged = os.path.join(HERE, "sources.json")
    return rawmap.load(packaged) if os.path.exists(packaged) else rawmap.load()


def raw_keys(prefix: str, execution_id: str = "") -> list[str]:
    keys = []
    for page in S3.get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix):
        for o in page.get("Contents", []):
            name = o["Key"].rsplit("/", 1)[-1]
            if o["Key"].endswith("/") or name.startswith("_") or not o.get("Size", 1):
                continue
            if execution_id and execution_id not in o["Key"]:
                continue
            keys.append(o["Key"])
    if len(keys) > MAX_RAW_OBJECTS:
        raise ValueError(f"{len(keys)} raw objects in one feed; the limit is {MAX_RAW_OBJECTS}")
    return sorted(keys)


def transform(event, _context=None):
    """Map one landed feed onto the data contract; deliver the system's batch once every feed is in.

    event: {"source": "<sport>-<system>", "feed", "batch", "prefix", "executionId"?}. Each landing
    path signals that a feed is complete: an upload's _READY file, an AppFlow run's end, or the
    daily close of a stream's folder. The mapped rows are staged under pipeline/staging/; when every
    kind the source sends is staged, the delivery and its manifest are written to pipeline/input/.
    """
    event = event or {}
    match = SOURCE.match(event.get("source", ""))
    batch, feed_name, prefix = event.get("batch", ""), event.get("feed", ""), event.get("prefix", "")
    if not match or not BATCH.match(batch) or match["sport"] not in env("SPORTS").split(","):
        raise ValueError("not a source and batch of this deployment")
    config = sources_config()
    system = rawmap.system_spec(config, match["system"])
    if feed_name not in system["feeds"]:
        raise ValueError(f"{event['source']} has no feed {feed_name}")
    raw_root = f"{config.get('rawPrefix', 'raw')}/{event['source']}/"
    if not prefix.startswith(raw_root) or ".." in prefix:
        raise ValueError("the feed prefix is outside this source's raw zone")
    sport, system_name = match["sport"], match["system"]
    feed = system["feeds"][feed_name]
    keys = raw_keys(prefix, event.get("executionId", ""))
    if not keys:
        raise ValueError(f"no raw objects for {event['source']} {feed_name} under {prefix}")
    rows = []
    for key in keys:
        rows += rawmap.parse(read_text(key))
    by_kind = rawmap.split_stream(rows, feed) if "types" in feed else {feed["kind"]: rows}
    staging = f"pipeline/staging/{event['source']}/{batch}"
    target = f"pipeline/input/{sport}/{batch}/{system_name}"
    # A batch can be landed again. Staged feeds count only if they are newer than this system's last
    # delivery of the batch, so a new round never mixes in feeds left over from the last one.
    delivered_at = modified(f"{target}/manifest.json")
    problems = {}
    for kind, kind_rows in by_kind.items():
        spec = rawmap.feed_kinds(feed)[kind]
        mapped, issue = rawmap.map_rows(kind_rows, spec, system["recordIdPrefix"])
        mapped, issue["replaced"] = rawmap.dedupe(kind, mapped)
        columns = sorted({c for r in mapped for c in r}) or ["record_id"]
        put_text(f"{staging}/{kind}.csv", csv_text(mapped, columns))
        problems[kind] = {"rows": len(mapped), **{k: v for k, v in issue.items() if v}}
    staged_kinds = {k for k in rawmap.expected_kinds(system) if (modified(f"{staging}/{k}.csv") or 0) > (delivered_at or 0)}
    missing = sorted(rawmap.expected_kinds(system) - staged_kinds)
    result = {"step": "transform", "source": event["source"], "feed": feed_name, "batch": batch,
              "objects": len(keys), "kinds": problems, "waitingFor": missing}
    if missing:
        print(json.dumps(result))
        return {**result, "delivered": False}
    staged = {k: read_csv(f"{staging}/{k}.csv") for k in staged_kinds}
    mode = system.get("mode", "snapshot")
    files, counts = rawmap.delivery(system_name, staged, mode)
    if not counts["records"] and mode == "snapshot":
        raise ValueError(f"{event['source']} sent a snapshot with no identity records for batch {batch}")
    for name, body in files.items():
        S3.put_object(Bucket=bucket(), Key=f"{target}/{name}", Body=body.encode("utf-8"))
    manifest = {"sport": sport, "batch": batch, "system": system_name, "records": counts["records"],
                "files": sorted(files), "source": event["source"], "landing": system.get("landing", ""), "mode": mode,
                "dropped": counts["dropped"],
                "landedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    # Written last: its Object Created event runs the pipeline gate.
    S3.put_object(Bucket=bucket(), Key=f"{target}/manifest.json", Body=json.dumps(manifest).encode("utf-8"))
    result.update({"delivered": True, "records": counts["records"], "dropped": counts["dropped"]})
    print(json.dumps(result))
    return result


# ---------------------------------------------------------------- prepare
# Per-system state: the last good copy of every system's records, so a delta can be applied to it.
# Upsert keys per file; a delta row replaces the state row with the same key.
STATE_FILES = ("identity.csv", *MERGED)
UPSERT_KEYS = {
    "identity.csv": ("record_id",), "attributes.csv": ("record_id",), "clubs.csv": ("record_id",),
    "devices.csv": ("device_id",), "preferences.csv": ("record_id", "channel", "purpose"),
    "interactions.csv": ("record_id", "item_id", "event_type", "timestamp"),
}
SUPPRESSED_KEY = "pipeline/erasure/suppressed.csv"


def sha256(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()


def suppression() -> tuple[set[str], set[str]]:
    """Erased record IDs and email hashes. Records matching either never load again."""
    if not exists(SUPPRESSED_KEY):
        return set(), set()
    rows = read_csv(SUPPRESSED_KEY)
    return {r["record_id"] for r in rows if r.get("record_id")}, {r["email_sha256"] for r in rows if r.get("email_sha256")}


def upsert(name: str, base: list[dict], changes: list[dict]) -> list[dict]:
    key = UPSERT_KEYS[name]
    out = {tuple(r.get(k, "") for k in key): r for r in base}
    for r in changes:
        k = tuple(r.get(c, "") for c in key)
        if name == "preferences.csv" and k in out:
            # Latest wins; on a tie, opting out wins.
            old = out[k]
            if (old.get("updated_at", ""), old.get("state") == "opted_out") > (r.get("updated_at", ""), r.get("state") == "opted_out"):
                continue
        out[k] = r
    return list(out.values())


def header_for(rows: list[dict], first: list[str]) -> list[str]:
    return [*first, *sorted({c for r in rows for c in r} - set(first))] if rows else first


def prepare(event, _context=None):
    """Bring each source system's state up to this batch, merge them, and write the matching input.

    Started by the gate once every expected system's manifest has landed, with {"sport", "batch"}.
    A system's manifest says whether it sent a full snapshot (mode "snapshot", the default: its
    records replace the system's previous state) or only changes (mode "delta": rows upsert into the
    previous state, and deletions.csv lists record IDs the system no longer holds). A system with no
    changes sends a delta manifest with zero records. Erased fans are removed on every run.
    The new state is written under the run's work folder and promoted only when the run finishes.
    """
    sport, batch = (event or {}).get("sport", ""), (event or {}).get("batch", "")
    if not NAME.match(sport) or not BATCH.match(batch) or sport not in env("SPORTS").split(","):
        raise ValueError("not a sport and batch of this deployment")
    paths = run_paths(sport, batch)
    rules = contract.load(os.path.join(HERE, "identity.json")) if os.path.exists(os.path.join(HERE, "identity.json")) else contract.load()
    systems = env("SYSTEMS").split(",")
    known = set(rules.get("sourceSystems", []))
    if known and set(systems) - known:
        raise RuntimeError("SYSTEMS lists a source system the data contract does not")
    erased_ids, erased_emails = suppression()

    merged = {name: [] for name in STATE_FILES}
    per_system = {}
    for system in systems:
        folder = f"{paths['input']}/{system}"
        state = f"{paths['state']}/current/{system}"
        if not exists(f"{folder}/manifest.json"):
            raise ValueError(f"{system} has not delivered this batch")
        manifest = json.loads(read_text(f"{folder}/manifest.json"))
        if manifest.get("sport") != sport or manifest.get("system") != system:
            raise ValueError(f"{system} manifest does not match its folder")
        mode = manifest.get("mode", "snapshot")
        if mode not in ("snapshot", "delta"):
            raise ValueError(f"{system} manifest mode must be snapshot or delta")
        rows = read_csv(f"{folder}/identity.csv") if exists(f"{folder}/identity.csv") else []
        if int(manifest.get("records", -1)) != len(rows):
            raise ValueError(f"{system} manifest says {manifest.get('records')} records, identity.csv has {len(rows)}")
        if mode == "snapshot" and not rows:
            raise ValueError(f"{system} sent a snapshot with no identity records")
        if rows:
            absent = [c for c in contract.required(rules) if c != "source_system" and c not in rows[0]]
            if absent:
                raise ValueError(f"{system} identity.csv lacks required columns {', '.join(absent)}")
        wrong = sum(1 for r in rows if r.get("source_system") not in ("", None, system))
        if wrong:
            raise ValueError(f"{system} identity.csv has {wrong} records from another system")
        for r in rows:
            r["source_system"] = system
        delivered = {"identity.csv": rows, **{n: read_csv(f"{folder}/{n}") if exists(f"{folder}/{n}") else [] for n in MERGED}}

        if mode == "snapshot":
            current = delivered
            deleted = set()
        else:
            if not exists(f"{state}/identity.csv"):
                raise ValueError(f"{system} sent a delta but has no previous state; send a snapshot first")
            previous = {n: read_csv(f"{state}/{n}") if exists(f"{state}/{n}") else [] for n in STATE_FILES}
            deleted = {r["record_id"] for r in (read_csv(f"{folder}/deletions.csv") if exists(f"{folder}/deletions.csv") else [])}
            current = {n: upsert(n, previous[n], delivered[n]) for n in STATE_FILES}
        ids = {r["record_id"] for r in current["identity.csv"]} - deleted
        for name in MERGED:
            orphans = sum(1 for r in delivered[name] if r.get("record_id") not in ids and r.get("record_id") not in deleted)
            if orphans:
                raise ValueError(f"{system} {name} has {orphans} rows for records it does not hold")
        # Deletions from the system, then erasure: neither may reach Customer Profiles again.
        erased = {r["record_id"] for r in current["identity.csv"]
                  if r["record_id"] in erased_ids or (r.get("email") and sha256(r["email"]) in erased_emails)}
        gone = deleted | erased
        current = {n: [r for r in rs if r.get("record_id") not in gone] for n, rs in current.items()}
        for name, rs in current.items():
            first = contract.columns(rules) if name == "identity.csv" else ["device_id", "record_id"] if name == "devices.csv" else ["record_id"]
            put_text(f"{paths['work']}/current/{system}/{name}", csv_text(rs, header_for(rs, first)))
            merged[name] += rs
        per_system[system] = {"mode": mode, "records": len(rows), "held": len(current["identity.csv"]),
                              "deleted": len(deleted), "erased": len(erased), "landedAt": manifest.get("landedAt", ""),
                              **{n.split(".")[0]: len(delivered[n]) for n in MERGED}}

    records = merged.pop("identity.csv")
    if not records:
        raise ValueError("no identity records are held for this sport")
    duplicated = sum(1 for n in Counter(r["record_id"] for r in records).values() if n > 1)
    if duplicated:
        raise ValueError(f"{duplicated} record_ids appear more than once across systems")
    columns = contract.columns(rules)
    put_text(f"{paths['work']}/identity.csv", csv_text(records, header_for(records, columns)))
    for name, rows in merged.items():
        # Systems send different columns (ticketing has games, membership has tiers): keep them all.
        first = ["device_id", "record_id"] if name == "devices.csv" else ["record_id"]
        put_text(f"{paths['work']}/{name}", csv_text(rows, header_for(rows, first)))
    put_text(paths["er_input"], csv_text([contract.standardise(r, rules) for r in records], columns))
    print(json.dumps({"step": "prepare", "sport": sport, "batch": batch, "records": len(records),
                      "systems": {k: {x: v[x] for x in ("mode", "records", "held", "deleted", "erased")} for k, v in per_system.items()}}))
    return {"sport": sport, "batch": batch, "records": len(records), "systems": per_system,
            "workflowName": f"{env('DEPLOYMENT_NAME')}-{sport}-identity"}


# ---------------------------------------------------------------- build
def match_ids(sport: str, workflow: str, job_id: str) -> dict[str, str]:
    prefix = f"entity-resolution/output/{sport}/{workflow}/{job_id}/"
    keys = []
    for page in S3.get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix):
        # Output parts are CSV with a header but no extension (run-<ts>-part-r-00000).
        keys += [o["Key"] for o in page.get("Contents", []) if "/success/" in o["Key"] and not o["Key"].endswith("/")]
    if not keys:
        raise ValueError(f"no match output for job {job_id}")
    out = {}
    for k in sorted(keys):
        for row in read_csv(k):
            out[row.get("record_id") or row.get("RecordId")] = row["MatchID"]
    return out


def build(event, _context=None):
    run = event["run"]
    sport, batch, job_id = run["sport"], run["batch"], event["jobId"]
    paths = run_paths(sport, batch)
    crosswalk_key = f"{paths['state']}/crosswalk.csv"
    previous = {r["record_id"]: r["fan_id"] for r in read_csv(crosswalk_key)} if exists(crosswalk_key) else {}
    records = {r["record_id"]: r for r in read_csv(f"{paths['work']}/identity.csv")}
    attrs = {r["record_id"]: r for r in read_csv(f"{paths['work']}/attributes.csv")}
    clubs = {r["record_id"]: r.get("club", "") for r in read_csv(f"{paths['work']}/clubs.csv")}
    # The deployment's demo fans: configuration, not part of any source system's export.
    heroes_key = f"{paths['config']}/heroes.json"
    heroes = json.loads(read_text(heroes_key)) if exists(heroes_key) else []
    recipient = os.environ.get("DEMO_RECIPIENT", "")
    if recipient and not EMAIL.match(recipient):
        raise RuntimeError("DEMO_RECIPIENT must be a plain address without '+'")
    warnings = []
    profiles, preferences, fan_of, stale = fanbuild.build(
        sport, records, attrs, clubs, match_ids(sport, run["workflowName"], job_id), previous, heroes,
        read_csv(f"{paths['work']}/preferences.csv"), recipient or None, warn=warnings.append,
        realtime=realtime_preferences(sport))

    # Safety gates before anything is written to Customer Profiles.
    if not profiles:
        raise ValueError("no fans were resolved")
    limit = max(int(env("MAX_STALE")), int(len(profiles) * float(env("MAX_STALE_FRACTION"))))
    if len(stale) > limit:
        raise ValueError(f"{len(stale)} existing fans would be removed (limit {limit}); review the match "
                         "output, then raise the limit or seed the crosswalk")

    device_objects = fanbuild.devices(read_csv(f"{paths['work']}/devices.csv"), fan_of)
    interaction_objects = fanbuild.interactions(read_csv(f"{paths['work']}/interactions.csv"), fan_of, sport)
    line = lambda t, o, f=None: json.dumps({"t": t, "o": o, **({"f": f} if f else {})}, separators=(",", ":"))  # noqa: E731
    put_text(f"{paths['work']}/profiles.jsonl", "\n".join(line("FanProfile", p) for p in profiles) + "\n")
    objects = [line("FanPreference", p) for p in preferences]
    objects += [line("FanDevice", d) for d in device_objects]
    objects += [line("FanInteraction", o, f) for f, o in interaction_objects]
    put_text(f"{paths['work']}/objects.jsonl", "\n".join(objects) + "\n")
    put_text(f"{paths['work']}/crosswalk.csv",
             csv_text([{"record_id": r, "fan_id": f} for r, f in sorted(fan_of.items())], ["record_id", "fan_id"]))
    put_text(f"{paths['work']}/stale.json", json.dumps(sorted(stale)))
    summary = {"step": "build", "sport": sport, "batch": batch, "jobId": job_id, "records": len(records),
               "fans": len(profiles), "preferences": len(preferences), "devices": len(device_objects),
               "interactions": len(interaction_objects), "stale": len(stale),
               "demoRecipients": sum(1 for p in profiles if p.get("is_demo_recipient") == "true"),
               "warnings": len(warnings)}
    print(json.dumps(summary))
    return {**summary, "profilesKey": f"{paths['work']}/profiles.jsonl", "objectsKey": f"{paths['work']}/objects.jsonl"}


# ---------------------------------------------------------------- put
def profile_id(fan_id: str) -> str:
    items = PROFILES.search_profiles(DomainName=env("DOMAIN_NAME"), KeyName="fan_id", Values=[fan_id], MaxResults=2).get("Items", [])
    if len(items) != 1:
        raise ValueError(f"expected one profile for a fan, found {len(items)}")
    return items[0]["ProfileId"]


def put(event, _context=None):
    items = (event or {}).get("Items") or []
    if not 1 <= len(items) <= 500:
        raise ValueError("a batch holds 1 to 500 objects")
    domain = env("DOMAIN_NAME")
    ids, counts = {}, Counter()
    for item in items:
        object_type, body = item.get("t"), item.get("o")
        if object_type not in OBJECT_TYPES or not isinstance(body, dict):
            raise ValueError("unknown object in batch")
        if object_type == "FanInteraction":
            fan = item.get("f", "")
            if fan not in ids:
                ids[fan] = profile_id(fan)
            body = {**body, "User": {"ProfileId": ids[fan]}}
        PROFILES.put_profile_object(DomainName=domain, ObjectTypeName=object_type, Object=json.dumps(body))
        counts[object_type] += 1
    return dict(counts)


# ---------------------------------------------------------------- finalise
def finalise(event, _context=None):
    run, built = event["run"], event["built"]
    sport, batch = run["sport"], run["batch"]
    paths = run_paths(sport, batch)
    domain = env("DOMAIN_NAME")
    removed = 0
    for fan in json.loads(read_text(f"{paths['work']}/stale.json")):
        for item in PROFILES.search_profiles(DomainName=domain, KeyName="fan_id", Values=[fan]).get("Items", []):
            PROFILES.delete_profile(DomainName=domain, ProfileId=item["ProfileId"])
            removed += 1
    # Promote the system state and the crosswalk only now, so a failed run leaves the previous ones in force.
    for system in env("SYSTEMS").split(","):
        for name in STATE_FILES:
            key = f"{paths['work']}/current/{system}/{name}"
            if exists(key):
                put_text(f"{paths['state']}/current/{system}/{name}", read_text(key))
    put_text(f"{paths['state']}/crosswalk.csv", read_text(f"{paths['work']}/crosswalk.csv"))
    summary = {k: built[k] for k in ("records", "fans", "preferences", "devices", "interactions", "stale", "demoRecipients")}
    summary.update({"step": "finalise", "sport": sport, "batch": batch, "jobId": built["jobId"], "profilesRemoved": removed,
                    "systems": run.get("systems", {})})
    put_text(f"{paths['runs']}/{batch}.json", json.dumps(summary, indent=2))
    print(json.dumps(summary))
    return summary


# ---------------------------------------------------------------- erase
REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
DYNAMODB = boto3.client("dynamodb")


def erase(event, _context=None):
    """Erase one fan, found by fan_id or by an email address any source system holds for them.

    The request is an S3 object, pipeline/erasure/requests/<requestId>.json, holding {"sport"} and
    one of {"fanId"} or {"email"}, so no identifier enters Step Functions execution history. The
    workflow passes {"requestId", "step"}:

    suppress  adds every record ID of the fan, and the email hashes, to pipeline/erasure/suppressed.csv,
              so no later run loads them, whatever a source system sends. Runs first.
    delete    (after the workflow has waited for any pipeline run of the sport to finish) deletes the
              fan's Customer Profiles profile (DeleteProfile removes the profile and all data
              pertaining to it), removes the records from the system state and the crosswalk, deletes
              the fan's push decisions, deletes the request, and writes a receipt of counts and hashes.

    Source systems keep their own copies; erase there too. Raw, staging, work and matching files that
    held the records expire under the bucket's lifecycle rules (30 days at most).
    """
    event = event or {}
    request_id, step = event.get("requestId", ""), event.get("step", "")
    if not REQUEST_ID.match(request_id) or step not in ("suppress", "delete"):
        raise ValueError("requestId and step suppress or delete are required")
    request_key = f"pipeline/erasure/requests/{request_id}.json"
    fans_key = f"pipeline/erasure/requests/{request_id}.fans.json"
    request = json.loads(read_text(request_key))
    sport = request.get("sport", "")
    if sport not in env("SPORTS").split(","):
        raise ValueError("the request names no sport of this deployment")
    fan_id, email = request.get("fanId", ""), (request.get("email") or "").strip().lower()
    if bool(fan_id) == bool(email):
        raise ValueError("the request needs exactly one of fanId and email")
    paths = run_paths(sport, "erasure")
    crosswalk_key = f"{paths['state']}/crosswalk.csv"
    crosswalk = read_csv(crosswalk_key) if exists(crosswalk_key) else []
    systems = env("SYSTEMS").split(",")
    state = {s_: {n: read_csv(f"{paths['state']}/current/{s_}/{n}") if exists(f"{paths['state']}/current/{s_}/{n}") else []
                  for n in STATE_FILES} for s_ in systems}

    if step == "suppress":
        fans = {fan_id} if fan_id else set()
        if email:
            held = {r["record_id"] for s_ in systems for r in state[s_]["identity.csv"]
                    if (r.get("email") or "").strip().lower() == email}
            fans |= {r["fan_id"] for r in crosswalk if r["record_id"] in held}
        record_ids = {r["record_id"] for r in crosswalk if r["fan_id"] in fans}
        emails = {sha256(r["email"]) for s_ in systems for r in state[s_]["identity.csv"]
                  if r["record_id"] in record_ids and r.get("email")}
        if email:
            emails.add(sha256(email))
        if not record_ids:
            raise ValueError("no fan found for that request")
        existing = read_csv(SUPPRESSED_KEY) if exists(SUPPRESSED_KEY) else []
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows = existing + [{"record_id": r, "email_sha256": "", "sport": sport, "request_id": request_id, "at": stamp} for r in sorted(record_ids)]
        rows += [{"record_id": "", "email_sha256": h, "sport": sport, "request_id": request_id, "at": stamp} for h in sorted(emails)]
        put_text(SUPPRESSED_KEY, csv_text(rows, ["record_id", "email_sha256", "sport", "request_id", "at"]))
        put_text(fans_key, json.dumps(sorted(fans)))
        out = {"step": "suppress", "requestId": request_id, "sport": sport, "fans": len(fans), "records": len(record_ids),
               "emailHashes": len(emails)}
        print(json.dumps(out))
        return out

    # delete: the fans found at suppress time, since the crosswalk may change after it.
    fans = set(json.loads(read_text(fans_key)))
    record_ids = {r["record_id"] for r in crosswalk if r["fan_id"] in fans} | {
        r["record_id"] for r in read_csv(SUPPRESSED_KEY) if r.get("request_id") == request_id and r.get("record_id")}
    domain, table = env("DOMAIN_NAME"), env("OUTBOX_TABLE")
    profiles, decisions = 0, 0
    for fan in sorted(fans):
        for item in PROFILES.search_profiles(DomainName=domain, KeyName="fan_id", Values=[fan]).get("Items", []):
            pages = DYNAMODB.get_paginator("query").paginate(
                TableName=table, KeyConditionExpression="profile_id = :p",
                ExpressionAttributeValues={":p": {"S": item["ProfileId"]}}, ProjectionExpression="profile_id, execution_id")
            for page in pages:
                for d in page.get("Items", []):
                    DYNAMODB.delete_item(TableName=table, Key={"profile_id": d["profile_id"], "execution_id": d["execution_id"]})
                    decisions += 1
            PROFILES.delete_profile(DomainName=domain, ProfileId=item["ProfileId"])
            profiles += 1
    state_rows = 0
    for s_ in systems:
        for name, rows in state[s_].items():
            kept = [r for r in rows if r.get("record_id") not in record_ids]
            if len(kept) != len(rows):
                state_rows += len(rows) - len(kept)
                put_text(f"{paths['state']}/current/{s_}/{name}", csv_text(kept, list(rows[0])))
    if crosswalk:
        put_text(crosswalk_key, csv_text([r for r in crosswalk if r["fan_id"] not in fans], ["record_id", "fan_id"]))
    for fan in fans:
        S3.delete_object(Bucket=bucket(), Key=f"pipeline/state/{sport}/realtime-preferences/{fan}.json")
    receipt = {"requestId": request_id, "sport": sport, "completedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "fans": len(fans), "records": len(record_ids), "profilesDeleted": profiles, "pushDecisionsDeleted": decisions,
               "stateRowsRemoved": state_rows, "fanIdHashes": sorted(sha256(f) for f in fans),
               "note": "Suppressed for every later run. Source systems hold their own copies. Transient copies in raw, "
                       "staging, work and matching files expire within 30 days under the bucket lifecycle rules."}
    put_text(f"pipeline/erasure/receipts/{request_id}.json", json.dumps(receipt, indent=2))
    for key in (request_key, fans_key):
        S3.delete_object(Bucket=bucket(), Key=key)
    out = {k: v for k, v in receipt.items() if k not in ("fanIdHashes", "note")}
    print(json.dumps(out))
    return out


# ---------------------------------------------------------------- real-time preferences
CHANNELS, PURPOSES, STATES = ("email", "sms", "push"), ("marketing", "partner_offers"), ("opted_in", "opted_out")
FAN_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}-[A-Za-z0-9-]{1,80}$")
SOURCE_TAG = re.compile(r"^[A-Za-z0-9 _.-]{1,40}$")
TIME = "%Y-%m-%dT%H:%M:%SZ"


def realtime_key(sport: str, fan_id: str) -> str:
    return f"pipeline/state/{sport}/realtime-preferences/{fan_id}.json"


def realtime_preferences(sport: str) -> list[dict]:
    """Every fan's real-time preference changes for a sport, as rows the build can merge."""
    rows = []
    for page in S3.get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=f"pipeline/state/{sport}/realtime-preferences/"):
        for o in page.get("Contents", []):
            if o["Key"].endswith(".json"):
                rows += list(json.loads(read_text(o["Key"])).get("preferences", {}).values())
    return rows


class Skip(Exception):
    """A change that needs no action: an older change than the one already applied."""


def apply_preference(detail: dict) -> dict:
    sport, channel, purpose, state = (detail.get(k, "") for k in ("sport", "channel", "purpose", "state"))
    if sport not in env("SPORTS").split(",") or channel not in CHANNELS or purpose not in PURPOSES or state not in STATES:
        raise ValueError("sport, channel, purpose and state must be values the data contract allows")
    try:
        when = datetime.strptime(detail.get("updatedAt", ""), TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("updatedAt must be YYYY-MM-DDTHH:MM:SSZ") from None
    if (when - datetime.now(timezone.utc)).total_seconds() > 300:
        raise ValueError("updatedAt is in the future")
    source = detail.get("source") or "preference-centre"
    if not SOURCE_TAG.match(source):
        raise ValueError("source is not a short label")
    fan_id, email = detail.get("fanId", ""), (detail.get("email") or "").strip().lower()
    if bool(fan_id) == bool(email) or (fan_id and not FAN_ID.match(fan_id)) or (email and not EMAIL_ANY.match(email)):
        raise ValueError("give exactly one of fanId and email")
    domain = env("DOMAIN_NAME")
    found = PROFILES.search_profiles(DomainName=domain, KeyName="fan_id" if fan_id else "_email",
                                     Values=[fan_id or email], MaxResults=2).get("Items", [])
    found = [p for p in found if p.get("Attributes", {}).get("sport") == sport]
    if len(found) != 1:
        raise ValueError(f"expected one {sport} profile for the change, found {len(found)}")
    profile = found[0]
    fan = profile["Attributes"]["fan_id"]
    updated_at = when.strftime(TIME)
    preference_id = f"{fan}:{channel}:{purpose}"
    # Ignore a change older than the one Customer Profiles already holds (events can arrive out of order).
    held = PROFILES.list_profile_objects(DomainName=domain, ObjectTypeName="FanPreference", ProfileId=profile["ProfileId"],
                                         ObjectFilter={"KeyName": "preference_id", "Values": [preference_id]}, MaxResults=1).get("Items", [])
    if held:
        current = json.loads(held[0]["Object"])
        if (current.get("updated_at", ""), current.get("state") == "opted_out") > (updated_at, state == "opted_out"):
            raise Skip(f"a newer preference ({current.get('updated_at')}) is already applied")
    row = {"preference_id": preference_id, "fan_id": fan, "channel": channel, "purpose": purpose, "state": state,
           "source": source, "updated_at": updated_at, "record_id": ""}
    # Record it first, so tonight's batch keeps it even if a write below fails and is retried.
    key = realtime_key(sport, fan)
    log = json.loads(read_text(key)) if exists(key) else {"fan_id": fan, "preferences": {}}
    log["preferences"][f"{channel}:{purpose}"] = row
    put_text(key, json.dumps(log, separators=(",", ":")))
    PROFILES.put_profile_object(DomainName=domain, ObjectTypeName="FanPreference", Object=json.dumps(row))
    PROFILES.update_profile(DomainName=domain, ProfileId=profile["ProfileId"],
                            Attributes={f"can_{channel}_{purpose}": "true" if state == "opted_in" else "false"})
    return {"sport": sport, "attribute": f"can_{channel}_{purpose}", "state": state, "updatedAt": updated_at}


def preference(event, _context=None):
    """SQS batch of EventBridge "Fan Preference Changed" events from the preference centre.

    Each event's detail: {"sport", "fanId" or "email", "channel", "purpose", "state", "updatedAt", "source"?}.
    A message that cannot be applied is reported as failed, so SQS retries it and then moves it to the
    dead-letter queue: an opt-out is never dropped silently. Logs carry counts and outcomes, never the
    email or fan ID.
    """
    failures, outcome = [], Counter()
    for record in (event or {}).get("Records", []):
        try:
            body = json.loads(record["body"])
            if body.get("detail-type") != "Fan Preference Changed":
                raise ValueError("not a preference change")
            result = apply_preference(body.get("detail") or {})
            outcome[f"applied:{result['attribute']}={result['state']}"] += 1
        except Skip:
            outcome["skipped:older"] += 1
        except Exception as error:  # noqa: BLE001  report the message as failed; SQS retries, then dead-letters it
            outcome[f"failed:{type(error).__name__}"] += 1
            failures.append({"itemIdentifier": record["messageId"]})
    print(json.dumps({"step": "preference", **outcome}))
    return {"batchItemFailures": failures}
