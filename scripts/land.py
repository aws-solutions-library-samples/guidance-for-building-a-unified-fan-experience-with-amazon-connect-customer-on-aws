#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Land a sport's source data in the raw zone through every ingest path, the way each system would.

  python3 scripts/land.py --sport cricket --wait
  python3 scripts/land.py --sport all --wait      # every sport, one after another

The sample's four source systems each use a different path (config/sources.json):

  ticketing, retail  upload   CSV exports in the system's own columns to raw/<source>/<batch>/<feed>/, then _READY
  membership         appflow  the "SaaS" side is a CSV in connectors/<source>/<feed>/; the script starts each
                              Amazon AppFlow flow, which writes the raw zone
  app                stream   PutRecordBatch to the sport's Amazon Data Firehose stream; once Firehose has
                              written every record, the script closes today's folder (the nightly schedule
                              closes yesterday's)

Every landed feed starts Transform in AWS, which standardises it into the contract and delivers the
system's batch; once all four have delivered, the pipeline gate starts the fan pipeline. The script
fabricates source-shaped data from the generated fans by reversing each mapping, so a correct
Transform reproduces exactly the records the generator wrote.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drop  # noqa: E402
import rawmap  # noqa: E402
from common import SPORTS, STACK_PREFIX, choose_sports, deployed_sports, poll, stack_outputs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def contract_rows(local: str) -> dict[str, dict[str, list[dict]]]:
    """system -> kind -> contract rows, from the generated data (identity carries attributes and club)."""
    out = {}
    for system, files in drop.exports(local).items():
        read = lambda name: list(csv.DictReader(io.StringIO(files[name].decode("utf-8")))) if name in files else []  # noqa: E731
        attrs = {r["record_id"]: r for r in read("attributes.csv")}
        clubs = {r["record_id"]: r["club"] for r in read("clubs.csv")}
        identity = [{**r, **{k: v for k, v in attrs.get(r["record_id"], {}).items() if k != "record_id"},
                     "club": clubs.get(r["record_id"], "")} for r in read("identity.csv")]
        out[system] = {"identity": identity, "preferences": read("preferences.csv"),
                       "interactions": read("interactions.csv"), "devices": read("devices.csv")}
    return out


def csv_body(rows: list[dict]) -> bytes:
    out = io.StringIO()
    if rows:
        # nosemgrep: python.lang.security.use-defusedcsv.use-defusedcsv -- synthetic test exports
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def delivered_lines(s3, bucket: str, folder: str, since: float) -> int:
    """Records Firehose has written to the folder since this run started."""
    lines = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=folder):
        for o in page.get("Contents", []):
            if o["LastModified"].timestamp() >= since - 5:
                body = s3.get_object(Bucket=bucket, Key=o["Key"])["Body"].read()
                # Firehose's delimiter goes between records; the last one in a file has none.
                lines += body.count(b"\n") + (1 if body and not body.endswith(b"\n") else 0)
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=[*SPORTS, "all"], required=True)
    ap.add_argument("--data", default=os.path.join(ROOT, "generated-data"))
    ap.add_argument("--wait", action="store_true", help="follow the pipeline run the deliveries start")
    a = ap.parse_args()
    import boto3
    failed = 0
    sports = choose_sports(a.sport, deployed_sports(boto3.client("cloudformation")))
    for sport in sports:
        a.sport = sport
        try:
            failed += land_one(a)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 -- one sport failing must not stop the others
            if len(sports) == 1:
                raise
            print(f"{sport}: failed ({type(exc).__name__}: {str(exc)[:300]}); moving on to the next sport", flush=True)
            failed += 1
    if failed and len(sports) > 1:
        print(f"{failed} sport(s) did not finish. Rerun npm run land -- <sport> --wait for each one.")
    return 1 if failed else 0


def land_one(a) -> int:
    import boto3
    session = boto3.Session()
    cfn, s3, sfn = session.client("cloudformation"), session.client("s3"), session.client("stepfunctions")
    appflow, firehose = session.client("appflow"), session.client("firehose")
    foundation = stack_outputs(cfn, f"{STACK_PREFIX}Foundation")
    identity = stack_outputs(cfn, f"{STACK_PREFIX}Identity")
    bucket, key_arn = foundation["DataBucketName"], foundation["KeyArn"]
    flows, streams = json.loads(identity["IngestFlows"]), json.loads(identity["IngestStreams"])
    put = lambda k, body: s3.put_object(Bucket=bucket, Key=k, Body=body, ServerSideEncryption="aws:kms", SSEKMSKeyId=key_arn)  # noqa: E731
    config = rawmap.load()
    raw = config["rawPrefix"]
    local = os.path.join(a.data, a.sport)
    data = contract_rows(local)
    batch = datetime.now(timezone.utc).strftime("%Y%m%d")
    since = time.time()
    heroes = os.path.join(local, "heroes.json")
    if os.path.exists(heroes):
        with open(heroes, "rb") as handle:
            put(f"pipeline/config/{a.sport}/heroes.json", handle.read())

    started_flows, stream_jobs = [], []
    for system, spec in config["systems"].items():
        source, prefix = f"{a.sport}-{system}", spec["recordIdPrefix"]
        landing = spec["landing"]
        if landing == "upload":
            for feed, fspec in spec["feeds"].items():
                rows = rawmap.to_source(data[system][fspec["kind"]], fspec, prefix)
                folder = f"{raw}/{source}/{batch}/{feed}"
                put(f"{folder}/{feed}.csv", csv_body(rows))
                put(f"{folder}/_READY", b"")
                print(f"{source}: uploaded {feed} ({len(rows)} rows), then _READY")
        elif landing == "appflow":
            for feed, fspec in spec["feeds"].items():
                rows = rawmap.to_source(data[system][fspec["kind"]], fspec, prefix)
                put(f"connectors/{source}/{feed}/{feed}.csv", csv_body(rows))
                flow = flows[f"{source}-{feed}"]
                execution = appflow.start_flow(flowName=flow)["executionId"]
                started_flows.append((flow, execution))
                print(f"{source}: AppFlow {flow} started for {feed} ({len(rows)} rows at the connector)")
        elif landing == "stream":
            for feed, fspec in spec["feeds"].items():
                records = []
                for type_name, tspec in fspec["types"].items():
                    for row in rawmap.to_source(data[system][tspec["kind"]], tspec, prefix):
                        records.append({fspec["typeField"]: type_name, **row})
                stream = streams[f"{source}-{feed}"]
                for i in range(0, len(records), 500):
                    chunk = records[i:i + 500]
                    result = firehose.put_record_batch(DeliveryStreamName=stream, Records=[
                        {"Data": json.dumps(r, separators=(",", ":")).encode("utf-8")} for r in chunk])
                    if result["FailedPutCount"]:
                        raise SystemExit(f"{stream}: {result['FailedPutCount']} records were not accepted")
                stream_jobs.append((source, feed, len(records)))
                print(f"{source}: streamed {len(records)} {feed} records to Firehose {stream}")

    for flow, execution in started_flows:
        for _ in range(120):
            runs = poll(appflow.describe_flow_execution_records, flowName=flow, maxResults=10)["flowExecutions"]
            run = next((r for r in runs if r["executionId"] == execution), None)
            if run and run["executionStatus"] in ("Successful", "Error"):
                break
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
            time.sleep(5)
        status = run["executionStatus"] if run else "unknown"
        records = (run or {}).get("executionResult", {}).get("recordsProcessed")
        print(f"  AppFlow {flow}: {status}, {records} records processed")
        if status != "Successful":
            raise SystemExit(f"{flow} did not succeed: {(run or {}).get('executionResult', {}).get('errorInfo')}")

    for source, feed, expected in stream_jobs:
        folder = f"{raw}/{source}/stream/{feed}/{batch}/"
        for _ in range(60):
            lines = poll(delivered_lines, s3, bucket, folder, since)
            if lines >= expected:
                break
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- waits for Firehose's buffer to flush
            time.sleep(10)
        print(f"  Firehose wrote {lines} of {expected} {source} records to {folder}")
        if lines < expected:
            raise SystemExit("Firehose had not delivered every record after ten minutes")
        # Stands in for the nightly close, which takes yesterday's folder.
        sfn.start_execution(stateMachineArn=identity["IngestTransformArn"],
                            input=json.dumps({"source": source, "feed": feed, "batch": batch}))
        print(f"  closed {source} {feed} for {batch}")

    if not a.wait:
        return 0
    arn = drop.find_execution(sfn, identity["PipelineStateMachineArn"], a.sport, batch, since)
    print(f"{a.sport}: pipeline run {arn.rsplit(':', 1)[-1]}")
    result = drop.follow(sfn, arn)
    if result["status"] != "SUCCEEDED":
        print(f"{a.sport}: {result['status']} {result.get('error', '')}: {result.get('cause', '')[:400]}")
        return 1
    summary = json.loads(result["output"])["summary"]
    print(f"{a.sport}: {json.dumps({k: v for k, v in summary.items() if k not in ('step', 'systems')})}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
