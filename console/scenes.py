# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Scenes for the demo console, generated from the sport packs in sports/<sport>.json.

Every pack gets the same scenes, so adding a sport needs no console code:

  ingest     Many systems, one pipeline: the latest fan pipeline run, read back from AWS
  identity   One fan, one profile: the Entity Resolution workflow and the resolved profile
  scheduled  The scheduled email journey's dry run (scripts/journey.py)
  event      The event-triggered email journey's dry run (scripts/journey.py)
  push       The push journey's dry run with Predictive Insights (scripts/push.py)
  trust      The guardrails, read live: the READY preflight

Scene runners call the same functions as the command-line scripts, with the console's traced
operator session, so the map lights up from the real calls those checks make. Nothing here can
send: the operator role is denied every send action, journey.run is always called with
send=False, and the push worker is deployed with PUSH_ENABLED=false.
"""

from __future__ import annotations

import csv
import functools
import io
import json
import os
import sys
import time
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import journey as journey_cli  # noqa: E402
import push as push_cli  # noqa: E402
from common import DEPLOYMENT, SPORTS, hero_address, load_pack, sports_in_outputs  # noqa: E402

KINDS = ("ingest", "identity", "scheduled", "event", "push", "trust")


def _hero(pack: dict, number: int | str) -> dict:
    return pack["heroes"][int(number) - 1]


def identity_hero(pack: dict) -> dict:
    """The demo fan the identity scene follows: the pack's identityDemo fan, whose records share no
    email or phone, else the one known to the most source systems."""
    flagged = [h for h in pack["heroes"] if h.get("identityDemo")]
    return flagged[0] if flagged else max(pack["heroes"], key=lambda h: len(h["sources"]))


def identity_hero_number(pack: dict) -> int:
    return pack["heroes"].index(identity_hero(pack)) + 1


def _render(text: str, first: str) -> str:
    return text.replace("{{Attributes.Customer.FirstName}}", first)


def scenes_for(sport: str) -> list[dict]:
    """The scene list the browser shows for one sport: narrative only, built from the pack."""
    pack = load_pack(sport)
    j = pack["journeys"]
    h1, h2, h3 = (_hero(pack, j["scheduled"]["hero"]), _hero(pack, j["event"]["hero"]), _hero(pack, j["push"]["hero"]))
    first = identity_hero(pack)
    n_sources = len(first["sources"])
    out = [{
        "id": f"{sport}:ingest", "sport": sport, "kind": "ingest", "nav": "Every system, one pipeline",
        "eyebrow": f"{pack['displayName']}: the nightly exports",
        "title": "Each system delivers on its own schedule. The pipeline runs when the last one lands.",
        "lede": "Each system lands raw in Amazon S3 its own way: ticketing and retail upload CSV exports, membership comes "
                "through Amazon AppFlow, and the club app streams events through Amazon Data Firehose. Transform maps each "
                "onto the data contract and delivers it with a manifest. When all four have delivered, a gate starts the fan "
                "pipeline: check the exports, match them with AWS Entity Resolution, build one profile per fan and load "
                "Customer Profiles. Nothing runs on a laptop. This scene reads the latest run back from the account.",
        "action": "Replay the latest run", "hero": "",
    }, {
        "id": f"{sport}:identity", "sport": sport, "kind": "identity", "nav": "One fan, one profile",
        "eyebrow": f"{pack['displayName']}: before the season",
        "title": f"{first['first']} is {n_sources} record{'s' if n_sources != 1 else ''} in {n_sources} system{'s' if n_sources != 1 else ''}. "
                 "The Fan 360 knows one person.",
        "lede": f"{first['scenario']}. AWS Entity Resolution matches the records across source systems and issues one fan ID; "
                "Customer Profiles holds one profile with the latest preference per channel. Customer Profiles matching stays "
                "off, so there is a single identity authority.",
        "action": f"Find {first['first']} across the sources", "hero": first["first"],
    }, {
        "id": f"{sport}:scheduled", "sport": sport, "kind": "scheduled", "nav": "Scheduled email",
        "eyebrow": f"{pack['displayName']}: {j['scheduled']['name'].lower()}",
        "title": f"{j['scheduled']['description']}. One journey, checked before it runs.",
        "lede": f"The marketing team schedules {j['scheduled']['name'].lower()} as an outbound campaign on the segment "
                f"{sport}-{j['scheduled']['slug']}. Every segment carries a preference rule, so a fan who said no to email "
                f"is never in it. The campaign reads a send segment that holds only {h1['first']}, the demo fan, and nothing "
                "is sent until the exact confirmation phrase is typed.",
        "action": "Run the dry run", "hero": h1["first"], "slug": f"{sport}-{j['scheduled']['slug']}", "channel": "email",
        "confirmation": journey_cli.confirmation_for(sport, "scheduled"),
    }, {
        "id": f"{sport}:event", "sport": sport, "kind": "event", "nav": "Event-triggered email",
        "eyebrow": f"{pack['displayName']}: {j['event']['name'].lower()}",
        "title": f"{j['event']['description']}. A moment in the real world starts the journey.",
        "lede": f"A {j['event']['eventType'].replace('_', ' ')} lands as a FanEvent. The event trigger {sport}-{j['event']['slug']} "
                f"matches it for fans in the send segment and the campaign emails them within the hour, at most once a day. "
                f"Here that is {h2['first']}, and only {h2['first']}.",
        "action": "Run the dry run", "hero": h2["first"], "slug": f"{sport}-{j['event']['slug']}", "channel": "email",
        "confirmation": journey_cli.confirmation_for(sport, "event"),
    }, {
        "id": f"{sport}:push", "sport": sport, "kind": "push", "nav": "App push",
        "eyebrow": f"{pack['displayName']}: {j['push']['name'].lower()}",
        "title": f"{j['push']['description']}. Decided per fan, recorded, not sent.",
        "lede": f"The push segment is exported as an encrypted snapshot. A bounded Step Functions workflow rereads each fan's "
                f"push preference, asks Predictive Insights for the {j['push']['candidates']['category']} it ranks "
                f"highest, and writes the decision to an encrypted outbox. The deployed lane runs dry: {h3['first']}'s "
                "notification is decided and shown, and End User Messaging is never called.",
        "action": "Run the push journey, dry", "hero": h3["first"], "slug": f"{sport}-{j['push']['slug']}", "channel": "push",
    }, {
        "id": f"{sport}:trust", "sport": sport, "kind": "trust", "nav": "Guardrails",
        "eyebrow": "Checked live, not from a slide",
        "title": "Loopback only. One scoped role. Dry run. Nothing reaches a real fan.",
        "lede": "The console reads the account as the operator role and proves each guardrail before a demo: the domain "
                "and key, the recommender, the sending identity, every campaign dormant and each sport's three demo fans "
                "loaded. READY means all of it passed just now.",
        "action": "Run the checks again, live", "hero": "",
    }]
    return out


def catalog(sports: list[str] | None = None) -> dict:
    """Sports and scenes for the browser: the deployed sports, or every pack before AWS is reached."""
    return {"sports": [{"id": s, "name": load_pack(s)["displayName"], "competition": load_pack(s)["competition"],
                        "notice": load_pack(s)["notice"], "scenes": scenes_for(s)} for s in (sports or SPORTS)]}


def deployed(ctx: "Context") -> list[str]:
    return sports_in_outputs(ctx.outputs["Engagement"])


# ----------------------------------------------------------------------------- runners
class Context:
    """What a runner needs: the traced operator session, stack outputs and the recipient."""

    def __init__(self, session: Any, outputs: dict, recipient: str, tracer: Any) -> None:
        self.session = session
        self.outputs = outputs
        self.recipient = recipient
        self.tracer = tracer
        self.domain = outputs["Engagement"]["CustomerProfilesDomain"]

    def observe(self, service: str, operation: str, resource: str, outcome: str = "ok") -> None:
        """Record work a service did on its own, read back from AWS. Marked observed."""
        self.tracer.record(service=service, operation=operation, resource=resource, role="service", ms=0,
                           outcome=outcome, observed=True)


def step(name: str, note: str = "", state: str = "done") -> dict:
    return {"name": name, "note": note, "state": state}


SOURCE_LABEL = {"ticketing": "Ticketing", "membership": "Membership", "retail": "Retail and merch", "app": "Club app"}
RECORD_FIELDS = ("first_name", "last_name", "email", "phone", "date_of_birth", "postcode")
RULE_LABEL = {"SameEmail": "same email", "SamePhoneAndSurname": "same phone and surname",
              "SameNameAndBirthDate": "same name and date of birth"}


def match_group(rows: list[dict], record_ids: list[str]) -> list[dict]:
    """The Entity Resolution output rows that share a match ID with any of the fan's records."""
    wanted = set(record_ids)
    seeds = {r["MatchID"] for r in rows if r.get("record_id") in wanted}
    return sorted((r for r in rows if r.get("MatchID") in seeds), key=lambda r: (r["source_system"] != "membership", r["record_id"]))


def latest_preferences(objects: list[dict]) -> list[dict]:
    """FanPreference objects as a ledger, newest first, with the winner per channel and purpose marked."""
    ledger = sorted((json.loads(o["Object"]) for o in objects), key=lambda o: o.get("updated_at", ""), reverse=True)
    seen: set[tuple] = set()
    for item in ledger:
        key = (item.get("channel"), item.get("purpose"))
        item["wins"] = key not in seen
        seen.add(key)
    return ledger


LANDING_LABEL = {"upload": "CSV upload to S3", "appflow": "Amazon AppFlow", "stream": "Amazon Data Firehose stream"}
PIPELINE_STEPS = [  # (state entered, label, what happens)
    ("ValidateAndStandardise", "Check the exports", "Every system's manifest matches its file; records merged and standardised"),
    ("StartMatchingJob", "Start matching", "The sport's Entity Resolution workflow; waits if another sport is matching"),
    ("WaitForMatching", "Match records", "Rule-based matching across systems; Step Functions polls the job"),
    ("BuildProfiles", "Build profiles", "One profile per fan, fan_ids kept from the last run, removals capped"),
    ("WriteProfiles", "Load profiles", "Distributed Map writes FanProfile objects in batches"),
    ("WriteObjects", "Load preferences and activity", "Preferences, devices and interactions, after their profiles"),
    ("RemoveStaleAndPromote", "Finish", "Fans that no longer exist are removed; the fan_id crosswalk is saved last"),
]


def run_ingest(ctx: Context, sport: str) -> dict:
    """The latest fan pipeline run for a sport, read back from the account. Counts only."""
    started = time.perf_counter()
    sfn = ctx.session.client("stepfunctions")
    s3 = ctx.session.client("s3")
    machine = ctx.outputs["Identity"]["PipelineStateMachineArn"]
    gate = ctx.outputs["Identity"]["PipelineGateArn"]
    bucket = ctx.outputs["Foundation"]["DataBucketName"]
    runs = [e for e in sfn.list_executions(stateMachineArn=machine, statusFilter="SUCCEEDED", maxResults=50)["executions"]
            if e["name"].startswith(f"{sport}-")]
    if not runs:
        return {"ok": False, "headline": "No pipeline run yet",
                "steps": [step("Pipeline", f"deliver a batch: npm run drop -- {sport} --stagger 15 --wait", "fail")]}
    run = runs[0]
    detail = sfn.describe_execution(executionArn=run["executionArn"])
    out = json.loads(detail["output"])
    summary, built = out.get("summary", {}), out.get("built", {})
    batch = summary.get("batch") or out.get("batch", "")
    history = sfn.get_execution_history(executionArn=run["executionArn"], maxResults=500)["events"]
    entered: dict[str, float] = {}
    polls = 0
    for e in history:
        name = (e.get("stateEnteredEventDetails") or {}).get("name")
        if name:
            entered.setdefault(name, e["timestamp"].timestamp())
            polls += name == "GetMatchingJob"
    t_end = detail["stopDate"].timestamp()

    # Delivery manifests: system, records, files and landing time. Never the exports themselves.
    systems = []
    listing = s3.list_objects_v2(Bucket=bucket, Prefix=f"pipeline/input/{sport}/{batch}/").get("Contents", [])
    for key in sorted(o["Key"] for o in listing if o["Key"].endswith("/manifest.json")):
        m = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        landed = m.get("landedAt", "")
        systems.append({"id": m.get("system", ""), "label": SOURCE_LABEL.get(m.get("system", ""), m.get("system", "")),
                        "records": int(m.get("records", 0)), "files": m.get("files", []), "mode": m.get("mode", "snapshot"),
                        "landing": LANDING_LABEL.get(m.get("landing", ""), "Direct delivery"),
                        "landed": landed, "t": _iso_ts(landed)})
    systems.sort(key=lambda x: x["t"] or 0)
    t0 = min([x["t"] for x in systems if x["t"]] or [detail["startDate"].timestamp()])
    for x in systems:
        x["at"] = round((x["t"] or t0) - t0, 1)
        x.pop("t")

    # Gate runs for this batch: one per delivery; only the last saw every system.
    gates = []
    for e in sfn.list_executions(stateMachineArn=gate, maxResults=40)["executions"]:
        if not (t0 - 120 <= e["startDate"].timestamp() <= detail["startDate"].timestamp() + 120):
            continue
        key = json.loads(sfn.describe_execution(executionArn=e["executionArn"])["input"]).get("detail", {}).get("object", {}).get("key", "")
        if f"/{sport}/{batch}/" not in key:
            continue
        last = sfn.get_execution_history(executionArn=e["executionArn"], reverseOrder=True, maxResults=4)["events"]
        outcome = next(((x.get("stateEnteredEventDetails") or {}).get("name") for x in last
                        if x["type"] == "SucceedStateEntered"), e["status"])
        gates.append({"system": key.split("/")[4], "outcome": outcome, "at": round(e["startDate"].timestamp() - t0, 1)})
    gates.sort(key=lambda g: g["at"])

    timeline = []
    names = [p[0] for p in PIPELINE_STEPS]
    for i, (state, label, note) in enumerate(PIPELINE_STEPS):
        if state not in entered:
            continue
        nxt = next((entered[n] for n in names[i + 1:] if n in entered), t_end)
        if state == "WaitForMatching":
            nxt = entered.get("BuildProfiles", nxt)
        timeline.append({"state": state, "label": label, "note": note, "at": round(entered[state] - t0, 1),
                         "seconds": round(max(0.0, nxt - entered[state]), 1)})
    landings = {x["landing"] for x in systems}
    for label, svc, op in (("CSV upload to S3", "s3", "CSV upload"), ("Amazon AppFlow", "appflow", "StartFlow (landing)"),
                           ("Amazon Data Firehose stream", "firehose", "PutRecordBatch (landing)")):
        if label in landings:
            ctx.observe(svc, op, f"raw/{sport}")
    if landings - {"Direct delivery"}:
        ctx.observe("stepfunctions", "Transform", f"{DEPLOYMENT}-ingest-transform")
    for state, svc, op, res in (("ValidateAndStandardise", "lambda", "Invoke", f"{DEPLOYMENT}-pipeline-prepare"),
                                ("WaitForMatching", "entityresolution", "MatchingJob", summary.get("jobId", "")),
                                ("BuildProfiles", "lambda", "Invoke", f"{DEPLOYMENT}-pipeline-build"),
                                ("WriteProfiles", "customer-profiles", "PutProfileObject (pipeline)", ctx.domain)):
        if state in entered:
            ctx.observe(svc, op, res)
    ctx.observe("stepfunctions", "Execution", run["name"])
    ctx.observe("kms", "Decrypt (via S3, SSE-KMS)", "deployment key")

    delivered = sum(x["records"] for x in systems)
    records = summary.get("records", 0) or delivered  # records held after this batch, across every system
    deltas = sum(1 for x in systems if x["mode"] == "delta")
    held = {k: v for k, v in (summary.get("systems") or {}).items()}
    fans = summary.get("fans", 0)
    objects = fans + summary.get("preferences", 0) + summary.get("devices", 0) + summary.get("interactions", 0)
    landed_span = systems[-1]["at"] if systems else 0
    total = round(t_end - t0, 1)
    matching = next((t["seconds"] for t in timeline if t["state"] == "WaitForMatching"), 0)
    ok = bool(systems) and fans > 0
    finished = detail["stopDate"].astimezone().strftime("%d %b %H:%M")
    return {
        "ok": ok,
        "headline": f"{len(systems)} systems, {records} records, {fans} fans",
        "stopwatch": {"ms": total * 1000, "unit": "first export to loaded", "target": f"run {run['name']}, finished {finished}"},
        "ingest": {"systems": systems, "gates": gates, "timeline": timeline, "records": records, "fans": fans,
                   "duplicates": records - fans, "objects": objects, "removed": summary.get("profilesRemoved", 0),
                   "stale": summary.get("stale", 0), "run": run["name"], "batch": batch, "total": total,
                   "matching": matching, "polls": polls, "demo": summary.get("demoRecipients", 0)},
        "steps": [
            *(step(f"{x['label']} delivered", (f"{x['landing']}: changes to {x['records']} records"
                   + (f", {held[x['id']].get('deleted', 0)} deleted" if held.get(x['id'], {}).get('deleted') else "")
                   + (f", {held[x['id']].get('erased', 0)} suppressed by erasure" if held.get(x['id'], {}).get('erased') else "")
                   if x["mode"] == "delta" else f"{x['landing']}: {x['records']} records")
                   + f", +{x['at']:.0f} s") for x in systems),
            step("Gate", f"{len(gates)} deliveries checked; {sum(g['outcome'] == 'WaitingForOtherSystems' for g in gates)} waited, "
                 f"the last started the run" if gates else "no gate runs found", "done" if gates else "info"),
            step("Entity Resolution", f"{records} records held{f' ({delivered} changed in {deltas} deltas)' if deltas else ''} "
                 f"became {fans} fans in {matching / 60:.1f} min ({polls} status checks)"),
            step("Customer Profiles", f"{fans} profiles, one per fan, plus {summary.get('preferences', 0)} preferences, "
                 f"{summary.get('devices', 0)} devices and {summary.get('interactions', 0)} interactions ({objects} objects)"),
            step("Clean-up", f"{summary.get('profilesRemoved', 0)} profiles removed for fans who no longer exist"),
            step("Laptop", "none in the path: every step above ran in the account", "info"),
        ],
        "stages": [
            {"icon": "s3", "title": "Raw, then Transform", "sub": "Each system lands its own way", "big": str(len(systems)), "unit": "systems delivered",
             "lines": [f"{delivered} records in batch {batch}" + (f" ({deltas} deltas)" if deltas else ""), f"landed over {landed_span:.0f} s"]},
            {"icon": "sfn", "title": "Gate", "sub": "No Lambda, no polling", "big": str(len(gates)), "unit": "deliveries checked",
             "lines": ["started the run once, by name", f"{run['name']}"]},
            {"icon": "er", "title": "Entity Resolution", "sub": "Rule-based matching", "big": str(fans), "unit": "fans",
             "lines": [f"{records - fans} duplicate records resolved", f"{matching / 60:.1f} min to match"]},
            {"icon": "connect", "title": "Customer Profiles", "sub": "One profile per fan", "big": str(fans), "unit": "profiles",
             "lines": [f"plus {summary.get('preferences', 0)} preferences, {summary.get('devices', 0)} devices, "
                       f"{summary.get('interactions', 0)} interactions", f"{objects} objects written in batches"]},
        ],
        "elapsed_ms": (time.perf_counter() - started) * 1000,
    }


def _iso_ts(value: str) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(value).timestamp() if value else None
    except ValueError:
        return None


def run_identity(ctx: Context, sport: str) -> dict:
    pack = load_pack(sport)
    foundation, identity = ctx.outputs["Foundation"], ctx.outputs["Identity"]
    workflow = identity[f"Workflow{sport.capitalize()}"]
    hero = identity_hero(pack)
    number = identity_hero_number(pack)
    started = time.perf_counter()

    # 1. The identity workflow and its last job.
    er = ctx.session.client("entityresolution")
    er.get_matching_workflow(workflowName=workflow)
    jobs = er.list_matching_jobs(workflowName=workflow, maxResults=1).get("jobs", [])

    # 2. The match output in S3: the rows that became this fan, and the rule that joined them.
    s3 = ctx.session.client("s3")
    # Output lands under <prefix>/<workflow>/<job id>/success/part-*: read the last successful job's files only.
    prefix = f"entity-resolution/output/{sport}/{workflow}/{jobs[0]['jobId']}/success/" if jobs else f"entity-resolution/output/{sport}/"
    listed = s3.list_objects_v2(Bucket=foundation["DataBucketName"], Prefix=prefix, MaxKeys=50).get("Contents", [])
    rows: list[dict] = []
    for item in listed:
        body = s3.get_object(Bucket=foundation["DataBucketName"], Key=item["Key"])["Body"].read().decode("utf-8")
        rows.extend(csv.DictReader(io.StringIO(body)))
    # The fan's profile names the source records it was built from (IDs only), which works the same
    # for synthetic data and for data you imported.
    profiles = ctx.session.client("customer-profiles")
    found = profiles.search_profiles(DomainName=ctx.domain, KeyName="_email",
                                     Values=[hero_address(ctx.recipient, sport, number)], MaxResults=2).get("Items", [])
    attrs = found[0].get("Attributes", {}) if found else {}
    group = match_group(rows, [i for i in attrs.get("source_record_ids", "").split("|") if i])
    match_ids = {r["MatchID"] for r in rows}
    # The extract as the source systems wrote it: the values matching had to see through.
    raw: dict[str, dict] = {}
    try:
        body = s3.get_object(Bucket=foundation["DataBucketName"], Key=f"entity-resolution/source/{sport}/identity.csv")["Body"].read().decode("utf-8")
        raw = {r["record_id"]: r for r in csv.DictReader(io.StringIO(body))}
    except s3.exceptions.NoSuchKey:
        pass
    rules = sorted({r.get("MatchRule", "") for r in group} - {"", "NoRule"})

    # 3. The one profile, and the objects behind it.
    objects: dict[str, list] = {}
    if len(found) == 1:
        for object_type in ("FanPreference", "FanDevice", "FanInteraction"):
            objects[object_type] = profiles.list_profile_objects(
                DomainName=ctx.domain, ObjectTypeName=object_type, ProfileId=found[0]["ProfileId"], MaxResults=100).get("Items", [])
    ctx.session.client("kms").describe_key(KeyId=foundation["KeyArn"])
    ms = (time.perf_counter() - started) * 1000

    ledger = latest_preferences(objects.get("FanPreference", []))
    prefs = [k.replace("can_", "").replace("_", " ") for k in ("can_email_marketing", "can_push_marketing", "can_sms_marketing") if attrs.get(k) == "true"]
    systems = [SOURCE_LABEL.get(r["source_system"], r["source_system"]) for r in group]
    records = [{"id": r["record_id"], "system": SOURCE_LABEL.get(r["source_system"], r["source_system"]), "rule": r.get("MatchRule", ""),
                "rule_label": RULE_LABEL.get(r.get("MatchRule", ""), r.get("MatchRule", "")),
                "fields": {f: raw.get(r["record_id"], r).get(f, "") for f in RECORD_FIELDS},
                # Date of birth is hashed in the output, so the standardised value is not shown.
                "standardised": {f: r.get(f, "") for f in RECORD_FIELDS if f != "date_of_birth"}} for r in group]
    # Which fields differ across the records, so the UI can highlight what Entity Resolution saw through.
    differs = [f for f in RECORD_FIELDS if len({r["fields"][f] for r in records}) > 1]
    profile_view = {
        "fan_id": attrs.get("fan_id", ""), "name": f"{hero['first']} {hero['last']}",
        "club": next((c["name"] for c in pack["clubs"] if c["id"] == attrs.get("club", hero["club"])), ""),
        "attributes": {k: attrs.get(k, "") for k in ("membership_status", "membership_tier", "member_since", "juniors", "games_this_season", "app_user")},
        "flags": {k: attrs.get(k, "") for k in sorted(attrs) if k.startswith("can_")},
        "counts": {"preferences": len(objects.get("FanPreference", [])), "devices": len(objects.get("FanDevice", [])),
                   "interactions": len(objects.get("FanInteraction", []))},
    }
    ok = len(found) == 1 and len(group) == len(hero["sources"])
    return {
        "ok": ok,
        "headline": f"{len(group)} records in {len(set(systems))} systems became 1 fan, 1 profile" if ok else f"{len(found)} profiles, {len(group)} matched records",
        "stopwatch": {"ms": ms, "unit": "to trace one fan", "target": "sources to profile, live"},
        "steps": [
            step("Identity workflow", f"{workflow}: last job {jobs[0]['status'] if jobs else 'none yet'}", "done" if jobs and jobs[0]["status"] == "SUCCEEDED" else "fail"),
            step("Match output read", f"{len(rows)} source records became {len(match_ids)} fans ({len(rows) - len(match_ids)} duplicates resolved)"),
            step(f"{hero['first']}'s records", f"{len(group)} in {', '.join(systems)}", "done" if group else "fail"),
            step("Joined by rule", ", ".join(f"{r} ({RULE_LABEL.get(r, r)})" for r in rules) or "no rule", "done" if rules else "fail"),
            step("One profile", f"fan_id {attrs.get('fan_id', '?')}", "done" if len(found) == 1 else "fail"),
            step("Preference ledger", f"{len(ledger)} records, latest wins per channel and purpose"),
            step("Says yes to", ", ".join(prefs) or "nothing", "done" if prefs else "info"),
        ],
        "merge": {"records": records, "differs": differs, "rules": rules, "match_id": group[0]["MatchID"] if group else "",
                  "profile": profile_view, "ledger": ledger[:12], "rule_labels": RULE_LABEL,
                  "note": ("Standardised before matching: phone to E.164, email to lowercase, date of birth to YYYY-MM-DD. "
                           "Date of birth leaves Entity Resolution hashed and is not loaded into the profile.")
                  if raw else "Source extract not in S3; rerun npm run identity to show the raw records."},
        "stages": [
            {"icon": "sources", "title": "Source systems", "sub": "Separate records, separate truths", "big": str(len(group)), "unit": "records for one person",
             "lines": [f"{r['system']}: {r['id']}" for r in records]},
            {"icon": "er", "title": "AWS Entity Resolution", "sub": "Rule-based matching", "big": str(len(match_ids)), "unit": f"fans from {len(rows)} records",
             "lines": [f"rule {r}" for r in rules] + [f"match {group[0]['MatchID'][:8]}\u2026" if group else "no match"]},
            {"icon": "connect", "title": "Customer Profiles", "sub": "One profile per fan ID", "big": str(len(found)), "unit": "profile",
             "lines": [f"{profile_view['counts']['preferences']} preference records", f"{profile_view['counts']['devices']} device", f"{profile_view['counts']['interactions']} interactions"]},
            {"icon": "kms", "title": "AWS KMS", "sub": "One key for every store", "big": "1", "unit": "customer managed key",
             "lines": ["S3 output, domain, outbox", "snapshots and logs"]},
        ],
        "phone": {"type": "profile", "name": profile_view["name"], "sources": systems, "scenario": hero["scenario"],
                  "club": profile_view["club"], "prefs": prefs},
    }


def run_email(ctx: Context, sport: str, kind: str) -> dict:
    j = journey_cli.journey_for(sport, kind)
    pack = load_pack(sport)
    hero = _hero(pack, j["hero"])
    profiles = ctx.session.client("customer-profiles")
    started = time.perf_counter()
    trigger = None
    if kind == "event":
        names = [t["EventTriggerName"] for t in profiles.list_event_triggers(DomainName=ctx.domain).get("Items", [])
                 if journey_cli.campaign_name_matches(t["EventTriggerName"], j["campaign"])]
        trigger = profiles.get_event_trigger(DomainName=ctx.domain, EventTriggerName=names[0]) if names else None
    business = journey_cli.estimate_segment(profiles, ctx.domain, j["campaign"])
    facts = journey_cli.run(ctx.session, j, ctx.recipient, ctx.outputs["Engagement"], send=False)
    sender = ctx.outputs["Engagement"]["SenderEmailAddress"]
    identity = ctx.session.client("sesv2").get_email_identity(EmailIdentity=sender.split("@", 1)[1])
    ms = (time.perf_counter() - started) * 1000
    email = j["config"]["email"]
    steps = [
        step("Campaign", f"{facts['campaign']} is {facts['state']}", "done" if facts["state"] not in {"Running", "RUNNING"} else "fail"),
        step("Business audience", f"{business} fans who accept marketing email"),
        step("Send audience", f"{facts['send_estimate']} demo fan: {hero['first']}", "done" if facts["send_estimate"] == 1 else "fail"),
        step("Sending identity", "verified in Amazon SES" if identity.get("VerifiedForSendingStatus") else "not verified",
             "done" if identity.get("VerifiedForSendingStatus") else "fail"),
        step("Dry run", "schedule unchanged, StartCampaign not called", "info"),
    ]
    if trigger:
        limits = trigger.get("EventTriggerLimits", {}).get("Periods", [{}])
        steps.insert(1, step("Event trigger", f"{j['campaign']}: {j['config']['eventType']}, at most {limits[0].get('MaxInvocationsPerProfile', 1)} per fan per {limits[0].get('Unit', 'day').lower().rstrip('s')}"))
    return {
        "ok": facts["send_estimate"] == 1,
        "headline": f"{business} in the audience, {facts['send_estimate']} would receive it",
        "stopwatch": {"ms": ms, "unit": "to check the journey", "target": "every gate, live"},
        "audience": {"business": business, "send": facts["send_estimate"]},
        "steps": steps,
        "stages": ([{"icon": "connect", "title": "Event trigger", "sub": "A real-world moment", "big": "1", "unit": f"{j['config']['eventType'].replace('_', ' ')} event",
                     "lines": [f"matches sport={sport}", f"filtered to {j['segment']}"]}] if trigger else []) + [
            {"icon": "connect", "title": "Segments", "sub": "Audience with a preference rule", "big": str(business), "unit": "fans who accept marketing email",
             "lines": [f"business: {j['campaign']}", f"send: {j['segment']} ({facts['send_estimate']})"]},
            {"icon": "connect", "title": "Outbound campaign", "sub": "Dormant until confirmed", "big": facts["state"], "unit": "campaign state",
             "lines": [f"source: {j['segment']}", "StartCampaign: not called"]},
            {"icon": "ses", "title": "Amazon SES", "sub": "Connect's email domain", "big": "1", "unit": "verified identity" if identity.get("VerifiedForSendingStatus") else "unverified identity",
             "lines": [sender.split("@", 1)[1], "0 emails sent in this run"]},
        ],
        "phone": {"type": "email", "from": sender, "to": facts["recipient"], "subject": _render(email["subject"], hero["first"]),
                  "body": f"Hi {hero['first']},\n\n{email['body']}", "notice": pack["notice"],
                  "competition": pack["competition"], "eyebrow": email.get("eyebrow", ""),
                  "headline": _render(email.get("headline", email["subject"]), hero["first"]),
                  "details": email.get("details", []), "cta": email.get("cta", "")},
        "send": {"command": f"python3 scripts/journey.py {sport} {kind} --recipient <you> --send "
                            f"--confirm-send '{journey_cli.confirmation_for(sport, kind)}'"},
    }


def run_push(ctx: Context, sport: str) -> dict:
    j = push_cli.push_journey(sport)
    pack = load_pack(sport)
    hero = _hero(pack, j["hero"])
    engagement = ctx.outputs["Engagement"]
    profiles = ctx.session.client("customer-profiles")
    started = time.perf_counter()
    business = journey_cli.estimate_segment(profiles, ctx.domain, j["name"])
    send = journey_cli.estimate_segment(profiles, ctx.domain, j["segment"])
    recommender = profiles.get_recommender(DomainName=ctx.domain, RecommenderName=engagement["RecommenderName"])
    decision = push_cli.run(ctx.session, j, ctx.recipient, ctx.outputs["Foundation"], engagement, require_predictive=True)
    key_id = ctx.outputs["Foundation"]["KeyArn"].rsplit("/", 1)[-1]
    ctx.observe("kms", "Decrypt (via S3, SSE-KMS)", key_id)
    # What the workflow did on its own, read back from its execution history: event types only.
    history = ctx.session.client("stepfunctions").get_execution_history(
        executionArn=decision["execution_arn"], maxResults=200).get("events", [])
    map_ran = any(e.get("type") == "MapRunSucceeded" for e in history)
    limits = json.loads(engagement.get("PushLimits") or '{"maxFans": 100, "concurrency": 5, "batchSize": 25}')
    bound = f"cap {limits['maxFans']} fans, {limits['concurrency']} batches of {limits['batchSize']} at a time"
    if map_ran:
        ctx.observe("s3", "GetObject (snapshot files, read by the workflow)", "segment-snapshots")
        ctx.observe("stepfunctions", "MapRun", "FanBatchMap")
        ctx.observe("lambda", "Invoke", f"{DEPLOYMENT}-push-worker")
        ctx.observe("customer-profiles", "SearchProfiles (worker recheck)", ctx.domain)
    if decision.get("recommendation_source") == "predictive-insights":
        ctx.observe("customer-profiles", "GetProfileRecommendations", engagement["RecommenderName"])
    ctx.observe("dynamodb", "PutItem", engagement["PushOutboxTableName"])
    outbox = ctx.session.client("dynamodb").query(
        TableName=engagement["PushOutboxTableName"], KeyConditionExpression="profile_id = :p",
        ExpressionAttributeValues={":p": {"S": decision["profile_id"]}}, Select="COUNT")
    ctx.session.client("pinpoint").get_app(ApplicationId=engagement["PushApplicationId"])
    ctx.observe("pinpoint", "SendMessages (not called: PUSH_ENABLED=false)", engagement["PushApplicationId"], outcome="held")
    ms = (time.perf_counter() - started) * 1000
    pick = decision["body"].removeprefix(pack["journeys"]["push"]["bodyPrefix"])
    return {
        "ok": decision["status"] == "DRY_RUN" and send == 1,
        "headline": f"{business} in the audience, 1 decision, 0 sent",
        "stopwatch": {"ms": ms, "unit": "snapshot to decision", "target": f"bounded: {bound}"},
        "audience": {"business": business, "send": send},
        "steps": [
            step("Business audience", f"{business} fans who accept marketing push"),
            step("Send audience", f"{send} demo fan: {hero['first']}", "done" if send == 1 else "fail"),
            step("Snapshot", f"held only {hero['first']}'s profile ID, in encrypted S3"),
            step("Workflow", "read the snapshot from S3, one batch" if map_ran else "no map run found", "done" if map_ran else "fail"),
            step("Recommender", f"{engagement['RecommenderName']} is {recommender.get('Status')}", "done" if recommender.get("Status") == "ACTIVE" else "fail"),
            step("Pick", f"{pick} ({decision['recommendation_source']})"),
            step("Decision", f"{decision['status']}, recorded in the outbox ({outbox.get('Count', 0)} for this fan)", "done" if decision["status"] == "DRY_RUN" else "fail"),
            step("SendMessages", "not called: PUSH_ENABLED=false", "info"),
        ],
        "stages": [
            {"icon": "connect", "title": "Segment snapshot", "sub": "Exported, encrypted", "big": str(send), "unit": "profile in the snapshot",
             "lines": [f"business audience {business}", f"s3://\u2026/segment-snapshots/{j['name']}/"]},
            {"icon": "sfn", "title": "Step Functions", "sub": "Batched Distributed Map", "big": "1", "unit": "batch" if map_ran else "no map run",
             "lines": [bound, "reads the snapshot itself; no Lambda invokes Lambda"]},
            {"icon": "lambda", "title": "Push worker", "sub": "Recheck, recommend, decide", "big": decision["status"], "unit": "decision",
             "lines": ["can_push_marketing reread", f"pick: {pick}"]},
            {"icon": "connect", "title": "Predictive Insights", "sub": "Recommender", "big": recommender.get("Status", "?"), "unit": engagement["RecommenderName"],
             "lines": [f"source: {decision['recommendation_source']}", f"candidates: {pack['journeys']['push']['candidates']['category']}"]},
            {"icon": "dynamodb", "title": "Decision outbox", "sub": "Why this fan got this message", "big": str(outbox.get("Count", 0)), "unit": "decisions for this fan",
             "lines": [engagement["PushOutboxTableName"], "encrypted with the deployment key"]},
            {"icon": "eum", "title": "End User Messaging", "sub": "APNs and FCM", "big": "0", "unit": "sent",
             "lines": ["PUSH_ENABLED=false", "SendMessages not called"]},
        ],
        "phone": {"type": "push", "app": pack["competition"], "title": decision["title"], "body": decision["body"],
                  "status": decision["status"], "source": decision["recommendation_source"]},
    }


CAMPAIGN_STATE_LABEL = {
    "initialized": "dormant",
    "completed": "sent, finished",
    "paused": "paused",
    "stopped": "stopped",
    "failed": "failed",
}


def campaign_state_label(state: str) -> str:
    """What a campaign's state means for a demo, in plain words."""
    return CAMPAIGN_STATE_LABEL.get(state.lower(), state.lower())


def run_trust(ctx: Context, sport: str) -> dict:
    """The READY check: everything a demo needs, read as the operator. No writes."""
    checks: list[dict] = []
    started = time.perf_counter()

    def check(name: str, fn: Callable[[], Any]) -> None:
        try:
            detail = fn()
            checks.append(step(name, str(detail or ""), "done"))
        except Exception as exc:  # noqa: BLE001
            checks.append(step(name, str(exc)[:200], "fail"))

    eng = ctx.outputs["Engagement"]
    profiles = ctx.session.client("customer-profiles")
    campaigns = ctx.session.client("connectcampaignsv2")
    check("Operator role", lambda: f"{ctx.session.role}: reads and dry runs only")
    check("Customer Profiles domain", lambda: f"{profiles.get_domain(DomainName=ctx.domain)['Stats']['ProfileCount']} profiles, encrypted")
    check("Deployment key", lambda: ctx.session.client("kms").describe_key(KeyId=ctx.outputs["Foundation"]["KeyArn"])["KeyMetadata"]["KeyState"])

    def recommender() -> str:
        status = profiles.get_recommender(DomainName=ctx.domain, RecommenderName=eng["RecommenderName"])["Status"]
        if status != "ACTIVE":
            raise RuntimeError(f"recommender is {status}; run npm run predictive -- train")
        return f"{eng['RecommenderName']} {status}"
    check("Predictive Insights recommender", recommender)

    def sending() -> str:
        identity = ctx.session.client("sesv2").get_email_identity(EmailIdentity=eng["SenderEmailAddress"].split("@", 1)[1])
        if not identity.get("VerifiedForSendingStatus"):
            raise RuntimeError("email domain not verified")
        return f"{eng['SenderEmailAddress']} verified"
    check("Sending identity", sending)

    for s in deployed(ctx):
        def sport_ready(s: str = s) -> str:
            states = []
            for kind in journey_cli.KINDS:
                jn = journey_cli.journey_for(s, kind)
                found = journey_cli.find_campaign(campaigns, eng["ConnectInstanceId"], jn["campaign"])
                state = campaigns.get_campaign_state(id=found["id"])["state"]
                if state in {"Running", "RUNNING"}:
                    raise RuntimeError(f"{jn['campaign']} is running")
                states.append(f"{kind} {campaign_state_label(state)}")
            for number in (1, 2, 3):
                items = profiles.search_profiles(DomainName=ctx.domain, KeyName="_email",
                                                 Values=[hero_address(ctx.recipient, s, number)], MaxResults=2)["Items"]
                if len(items) != 1:
                    raise RuntimeError(f"demo fan {number} not loaded for --recipient")
            return f"{', '.join(states)}; 3 demo fans loaded"
        check(f"{load_pack(s)['displayName']} pack", sport_ready)
    ready = all(c["state"] == "done" for c in checks)
    return {
        "ok": ready, "ready": ready, "headline": "READY" if ready else "NOT READY",
        "stopwatch": {"ms": (time.perf_counter() - started) * 1000, "unit": "to check every guardrail", "target": f"{len(checks)} checks, live"},
        "steps": checks, "checks": checks,
    }


RUNNERS: dict[str, Callable[..., dict]] = {
    "ingest": run_ingest,
    "identity": run_identity,
    "scheduled": functools.partial(run_email, kind="scheduled"),
    "event": functools.partial(run_email, kind="event"),
    "push": run_push,
    "trust": run_trust,
}


def run_scene(ctx: Context, scene_id: str) -> dict:
    sport, _, kind = scene_id.partition(":")
    if sport not in SPORTS or kind not in RUNNERS:
        raise ValueError(f"unknown scene {scene_id!r}")
    if sport not in deployed(ctx):
        raise ValueError(f"{sport} is not deployed")
    return RUNNERS[kind](ctx, sport)


def preflight(ctx: Context) -> list[dict]:
    """The READY checks as a plain list, for callers that want them without the scene wrapper."""
    return run_trust(ctx, deployed(ctx)[0])["checks"]
