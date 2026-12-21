#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deliver a sport's source exports to the fan pipeline, one source system at a time.

  python3 scripts/drop.py --sport cricket                      # every system, generated data
  python3 scripts/drop.py --sport cricket --stagger 20         # systems arrive 20 s apart
  python3 scripts/drop.py --sport cricket --systems ticketing  # one system only: the batch waits
  python3 scripts/drop.py --sport all --wait                   # and follow each pipeline run

Each source system writes its own folder, s3://<data bucket>/pipeline/input/<sport>/<batch>/<system>/:
identity.csv plus any of attributes.csv, preferences.csv, devices.csv, interactions.csv and clubs.csv,
SSE-KMS, then manifest.json last with the system's record count. Each manifest runs the pipeline's
gate; once every expected system has delivered the batch, the gate starts the pipeline in AWS. The
deployment's demo fans (heroes.json) go to pipeline/config/<sport>/, not into any export.

A deployment that was loaded with scripts/load_profiles.py keeps its fan_ids: the first drop for a
sport uploads the local crosswalk to pipeline/state/ if the pipeline has none (--no-seed to skip).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import SPORTS, STACK_PREFIX, choose_sports, deployed_sports, poll, stack_outputs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPLIT = {"attributes.csv": "attributes.csv", "preferences.csv": "preferences.csv",
         "devices.csv": "devices.csv", "interactions.csv": "interactions.csv"}


def read_rows(path: str) -> tuple[list[str], list[dict]]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def csv_bytes(columns: list[str], rows: list[dict]) -> bytes:
    out = io.StringIO()
    # nosemgrep: python.lang.security.use-defusedcsv.use-defusedcsv -- an export for the pipeline, not a spreadsheet
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


PREFIX_SYSTEM = {"TIC-": "ticketing", "MEM-": "membership", "RET-": "retail", "APP-": "app"}


def system_for(record_id: str, system_of: dict[str, str]) -> str | None:
    return system_of.get(record_id) or next((s for p, s in PREFIX_SYSTEM.items() if record_id.startswith(p)), None)


def exports(local: str, delta: bool = False) -> dict[str, dict[str, bytes]]:
    """Split the local data into what each source system would export: its own records only.

    In a delta folder, rows may change records sent before (found by their system's ID prefix),
    and deletions.csv lists record IDs a system no longer holds."""
    identity = os.path.join(local, "entity-resolution", "identity.csv")
    if not os.path.exists(identity):
        raise SystemExit(f"{identity} not found; run npm run data or scripts/import.py first")
    columns, records = read_rows(identity)
    system_of = {r["record_id"]: r["source_system"] for r in records}
    out: dict[str, dict[str, bytes]] = {}
    for system in sorted(set(system_of.values())):
        out[system] = {"identity.csv": csv_bytes(columns, [r for r in records if r["source_system"] == system])}
    if delta:
        for system in PREFIX_SYSTEM.values():
            out.setdefault(system, {"identity.csv": csv_bytes(columns, [])})
    extra = {**SPLIT, **({"deletions.csv": "deletions.csv"} if delta else {})}
    for name, src in extra.items():
        path = os.path.join(local, src)
        if not os.path.exists(path):
            continue
        cols, rows = read_rows(path)
        for system in out:
            mine = [r for r in rows if (system_for(r["record_id"], system_of) if delta else system_of.get(r["record_id"])) == system]
            if mine:
                out[system][name] = csv_bytes(cols, mine)
    clubs: dict[str, list[dict]] = {}
    folder = os.path.join(local, "sources")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        for row in read_rows(os.path.join(folder, name))[1]:
            if row.get("club") and row["record_id"] in system_of:
                clubs.setdefault(system_of[row["record_id"]], []).append({"record_id": row["record_id"], "club": row["club"]})
    for system, rows in clubs.items():
        out[system]["clubs.csv"] = csv_bytes(["record_id", "club"], rows)
    return out


def exists(s3, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except s3.exceptions.ClientError:
        return False


def drop(s3, bucket: str, key_arn: str, sport: str, local: str, batch: str, seed: bool,
         systems: list[str] | None, stagger: float, mode: str = "snapshot") -> None:
    put = lambda key, body: s3.put_object(Bucket=bucket, Key=key, Body=body, ServerSideEncryption="aws:kms", SSEKMSKeyId=key_arn)  # noqa: E731
    files = exports(local, delta=mode == "delta")
    chosen = systems or sorted(files)
    unknown = set(chosen) - set(files)
    if unknown:
        raise SystemExit(f"{sport}: no records from {', '.join(sorted(unknown))} in {local}")
    heroes = os.path.join(local, "heroes.json")
    if os.path.exists(heroes) and mode == "snapshot":
        with open(heroes, "rb") as handle:
            put(f"pipeline/config/{sport}/heroes.json", handle.read())
    crosswalk = os.path.join(local, "crosswalk.csv")
    state = f"pipeline/state/{sport}/crosswalk.csv"
    if seed and os.path.exists(crosswalk) and not exists(s3, bucket, state):
        with open(crosswalk, "rb") as handle:
            put(state, handle.read())
        print(f"{sport}: seeded the pipeline crosswalk from {os.path.relpath(crosswalk, ROOT)}")
    for n, system in enumerate(chosen):
        if n and stagger:
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- simulates systems exporting at different times
            time.sleep(stagger)
        prefix = f"pipeline/input/{sport}/{batch}/{system}"
        for name, body in files[system].items():
            put(f"{prefix}/{name}", body)
        records = files[system]["identity.csv"].decode("utf-8").count("\n") - 1
        manifest = {"sport": sport, "batch": batch, "system": system, "mode": mode, "records": records, "files": sorted(files[system]),
                    "landedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        put(f"{prefix}/manifest.json", json.dumps(manifest).encode("utf-8"))  # last: this runs the gate
        print(f"{sport}: {system} delivered a {mode} of {records} records ({', '.join(sorted(files[system]))})")


def find_execution(sfn, machine: str, sport: str, batch: str, since: float) -> str:
    """The gate names the run <sport>-<batch>-<newest manifest time>; find the one this delivery started."""
    for _ in range(60):
        for e in poll(sfn.list_executions, stateMachineArn=machine, maxResults=50)["executions"]:
            if e["name"].startswith(f"{sport}-{batch}-") and e["startDate"].timestamp() >= since - 5:
                return e["executionArn"]
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded wait for the gate to start the run
        time.sleep(5)
    raise SystemExit(f"No pipeline run for {sport} batch {batch} within five minutes; check that every system delivered")


def follow(sfn, arn: str) -> dict:
    last = ""
    for _ in range(2160):  # three hours
        result = poll(sfn.describe_execution, executionArn=arn)
        history = poll(sfn.get_execution_history, executionArn=arn, reverseOrder=True, maxResults=10)["events"]
        step = next((e["stateEnteredEventDetails"]["name"] for e in history if "stateEnteredEventDetails" in e), "")
        if step != last:
            print(f"  {datetime.now():%H:%M:%S} {step}", flush=True)
            last = step
        if result["status"] != "RUNNING":
            return result
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(5)
    raise SystemExit(f"{arn} still running after three hours")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=[*SPORTS, "all"], required=True)
    ap.add_argument("--data", default=os.path.join(ROOT, "generated-data"))
    ap.add_argument("--batch", default=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    ap.add_argument("--systems", help="comma-separated systems to deliver (default: every system in the data)")
    ap.add_argument("--stagger", type=float, default=0, help="seconds between systems, to simulate separate exports")
    ap.add_argument("--mode", choices=["snapshot", "delta"], default="snapshot",
                    help="snapshot: each system's full data; delta: only changes, plus deletions.csv")
    ap.add_argument("--wait", action="store_true", help="follow each run until it finishes")
    ap.add_argument("--no-seed", action="store_true", help="do not upload the local crosswalk")
    a = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", a.batch):
        ap.error("--batch takes 1 to 64 letters, digits, hyphens and underscores")
    import boto3
    session = boto3.Session()
    cfn, s3, sfn = session.client("cloudformation"), session.client("s3"), session.client("stepfunctions")
    foundation = stack_outputs(cfn, f"{STACK_PREFIX}Foundation")
    identity = stack_outputs(cfn, f"{STACK_PREFIX}Identity")
    systems = [x.strip() for x in a.systems.split(",")] if a.systems else None
    failed = 0
    for sport in choose_sports(a.sport, deployed_sports(cfn)):
        since = time.time()
        drop(s3, foundation["DataBucketName"], foundation["KeyArn"], sport, os.path.join(a.data, sport), a.batch,
             not a.no_seed, systems, a.stagger, a.mode)
        if not a.wait:
            continue
        arn = find_execution(sfn, identity["PipelineStateMachineArn"], sport, a.batch, since)
        print(f"{sport}: pipeline run {arn.rsplit(':', 1)[-1]}")
        result = follow(sfn, arn)
        if result["status"] != "SUCCEEDED":
            print(f"{sport}: {result['status']} {result.get('error', '')}: {result.get('cause', '')[:400]}")
            failed += 1
            continue
        summary = json.loads(result["output"])["summary"]
        print(f"{sport}: {json.dumps({k: v for k, v in summary.items() if k != 'step'})}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
