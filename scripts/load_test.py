#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Measure push lane throughput against your Customer Profiles domain. Never sends.

Deploy the opt-in load test stack first (it has no push permission):

    npx cdk deploy Fan360LoadTest -c loadTest=true

Then run either design over N fans. The fans are your own push-eligible profiles, repeated
until there are N, written as a synthetic segment snapshot under s3://<bucket>/load-test/:

    python3 scripts/load_test.py --design baseline --fans 1000
    python3 scripts/load_test.py --design batched --fans 10000 --concurrency 20 --batch-size 25

Each run makes the same Customer Profiles calls a real push run makes (SearchProfiles,
GetProfileRecommendations, ListProfileObjects) and writes one dry-run decision per fan to the
load test's own table. Remove everything afterwards with `npx cdk destroy Fan360LoadTest`.
"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import boto3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

PREFIX = "load-test"


def push_eligible_profiles(session, domain, data_dir):
    """Profiles of the generated fans that accept push today (the audience a push run reaches)."""
    fans = set()
    for sport in common.SPORTS:
        path = os.path.join(data_dir, sport, "crosswalk.csv")
        if os.path.exists(path):
            with open(path, encoding="utf-8", newline="") as f:
                fans.update(row["fan_id"] for row in csv.DictReader(f))
    client = session.client("customer-profiles")

    def look(fan_id):
        items = client.search_profiles(DomainName=domain, KeyName="fan_id", Values=[fan_id], MaxResults=2).get("Items", [])
        if len(items) == 1 and items[0].get("Attributes", {}).get("can_push_marketing") == "true":
            return items[0]["ProfileId"]
        return None

    with ThreadPoolExecutor(8) as pool:
        found = sorted(p for p in pool.map(look, sorted(fans)) if p)
    if not found:
        raise SystemExit("No push-eligible profiles found. Load profiles first, or pass --profile-ids.")
    return found


def write_snapshot(s3, bucket, run, ids, fans, files):
    """Write `fans` items over `files` JSON Lines objects plus a summary, as a segment snapshot does."""
    base = f"{PREFIX}/input/{run}"
    per_file = -(-fans // files)
    summary = {"status": "Success", "files": []}
    for index in range(files):
        lines = [json.dumps({"ProfileId": ids[(index * per_file + i) % len(ids)]})
                 for i in range(min(per_file, fans - index * per_file))]
        if not lines:
            break
        key = f"{base}/ChunkIndex={index + 1}/filtered-results-1.jsonl"
        s3.put_object(Bucket=bucket, Key=key, Body=("\n".join(lines) + "\n").encode("utf-8"))
        summary["files"].append({"filePath": key, "engagementTargetCount": len(lines)})
    key = f"{base}/snapshot-summary.json"
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(summary).encode("utf-8"))
    return key


def wait(sfn, arn):
    for _ in range(1440):  # two hours, the state machine timeout
        result = sfn.describe_execution(executionArn=arn)
        if result["status"] != "RUNNING":
            return result
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(5)
    raise TimeoutError(f"Execution {arn} still running after two hours")


def batched_results(s3, bucket, run_arn):
    """Sum the batch worker's counts from the Map Run result files."""
    name = run_arn.split(":")[-1]
    totals = Counter()
    statuses = Counter()
    failed = 0
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{PREFIX}/results/{name}/")
    for page in pages:
        for obj in page.get("Contents", []):
            if not obj["Key"].endswith(".json") or obj["Key"].endswith("manifest.json"):
                continue
            for entry in json.loads(s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()):
                if entry.get("Status") != "SUCCEEDED":
                    failed += 1
                    continue
                output = json.loads(entry["Output"])
                statuses.update(output.get("statuses", {}))
                totals.update({k: output.get(k, 0) for k in ("fans", "calls", "attempts", "retryDelayMs")})
                for op, counts in output.get("byOperation", {}).items():
                    totals.update({f"{op}.{k}": v for k, v in counts.items()})
    return totals, statuses, failed


def lambda_metrics(cw, function, start, end):
    def stat(metric, statistic):
        points = cw.get_metric_statistics(
            Namespace="AWS/Lambda", MetricName=metric, Dimensions=[{"Name": "FunctionName", "Value": function}],
            StartTime=start - dt.timedelta(minutes=1), EndTime=end + dt.timedelta(minutes=2),
            Period=60, Statistics=[statistic],
        )["Datapoints"]
        values = [p[statistic] for p in points]
        if not values:
            return 0
        return sum(values) if statistic == "Sum" else max(values)
    return {
        "invocations": int(stat("Invocations", "Sum")),
        "throttles": int(stat("Throttles", "Sum")),
        "errors": int(stat("Errors", "Sum")),
        "max_concurrency": int(stat("ConcurrentExecutions", "Maximum")),
        "max_duration_ms": int(stat("Duration", "Maximum")),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--design", choices=["baseline", "batched"], required=True)
    parser.add_argument("--fans", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=10, help="batched: child workflows at once")
    parser.add_argument("--batch-size", type=int, default=25, help="batched: fans per Lambda invocation")
    parser.add_argument("--files", type=int, default=4, help="batched: snapshot files to spread fans over")
    parser.add_argument("--profile-ids", help="JSON list of push-eligible profile IDs (default: look them up)")
    parser.add_argument("--data", default="generated-data")
    args = parser.parse_args()
    if not 1 <= args.fans <= 100000:
        parser.error("--fans must be 1 to 100000")
    if not 1 <= args.concurrency <= 1000 or not 1 <= args.batch_size <= 1000:
        parser.error("--concurrency and --batch-size must be 1 to 1000")

    session = boto3.Session()
    cfn = session.client("cloudformation")
    prefix = common.STACK_PREFIX
    foundation = common.stack_outputs(cfn, f"{prefix}Foundation")
    load = common.stack_outputs(cfn, f"{prefix}LoadTest")
    bucket = foundation["DataBucketName"]
    domain = common.DOMAIN
    s3, sfn, cw = session.client("s3"), session.client("stepfunctions"), session.client("cloudwatch")

    if args.profile_ids:
        with open(args.profile_ids, encoding="utf-8") as f:
            ids = json.load(f)
    else:
        ids = push_eligible_profiles(session, domain, args.data)
    run = f"{args.design}-{args.fans}-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    print(f"[load test] {run}: {args.fans} fans over {len(ids)} push-eligible profiles")

    if args.design == "baseline":
        payload = json.dumps({"profiles": [ids[i % len(ids)] for i in range(args.fans)]})
        print(f"[load test] execution input {len(payload.encode('utf-8')) / 1024:.0f} KiB (Step Functions limit 256 KiB)")
        try:
            started = sfn.start_execution(stateMachineArn=load["BaselineStateMachineArn"], name=run, input=payload)
        except sfn.exceptions.ClientError as error:  # the inline design cannot carry a large audience
            print(f"[load test] REFUSED by Step Functions: {error.response['Error']['Code']}: {error.response['Error']['Message']}")
            return 2
        function = load["WorkerName"]
    else:
        summary = write_snapshot(s3, bucket, run, ids, args.fans, args.files)
        started = sfn.start_execution(
            stateMachineArn=load["BatchedStateMachineArn"], name=run,
            input=json.dumps({"summaryKey": summary, "maxConcurrency": args.concurrency, "batchSize": args.batch_size}),
        )
        function = load["BatchWorkerName"]

    result = wait(sfn, started["executionArn"])
    seconds = (result["stopDate"] - result["startDate"]).total_seconds()
    report = {
        "run": run, "design": args.design, "fans": args.fans, "status": result["status"], "seconds": round(seconds, 1),
        "fans_per_second": round(args.fans / seconds, 1) if result["status"] == "SUCCEEDED" else 0,
        "concurrency": args.concurrency if args.design == "batched" else 5,
        "batch_size": args.batch_size if args.design == "batched" else 1,
        "lambda": lambda_metrics(cw, function, result["startDate"], result["stopDate"]),
    }
    if result["status"] != "SUCCEEDED":
        report["error"] = f"{result.get('error', '')}: {result.get('cause', '')[:300]}"
    if args.design == "batched":
        totals, statuses, failed = Counter(), Counter(), 0
        # The per-file map runs inside child executions; read every result folder under this run.
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{PREFIX}/results/"):
            for obj in page.get("Contents", []):
                if obj["Key"].endswith("manifest.json") and obj["LastModified"] >= result["startDate"]:
                    manifest = json.loads(s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read())
                    t, s, f_ = batched_results(s3, bucket, manifest["MapRunArn"])
                    totals.update(t)
                    statuses.update(s)
                    failed += f_
        report.update({
            "fans_decided": totals["fans"], "statuses": dict(statuses), "failed_batches": failed,
            "profile_calls": totals["calls"], "profile_attempts": totals["attempts"],
            "retried_calls": totals["attempts"] - totals["calls"], "retry_delay_s": round(totals["retryDelayMs"] / 1000, 1),
            "profile_calls_per_second": round(totals["attempts"] / seconds, 1),
            "by_operation": {k: v for k, v in sorted(totals.items()) if "." in k},
        })
        if set(statuses) - {"DRY_RUN", "NO_DEVICE", "HELD_PREFERENCE"}:
            print("[load test] WARNING: unexpected decision statuses", dict(statuses))
    print(json.dumps(report, indent=2))
    os.makedirs(os.path.join("generated-data", "load-test"), exist_ok=True)
    with open(os.path.join("generated-data", "load-test", "results.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(report) + "\n")
    return 0 if result["status"] == "SUCCEEDED" else 1


if __name__ == "__main__":
    sys.exit(main())
