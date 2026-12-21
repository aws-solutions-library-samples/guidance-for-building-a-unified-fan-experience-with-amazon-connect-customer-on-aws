#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run a sport's push journey through the push lane in dry-run mode.

  python3 scripts/push.py cricket --recipient you@example.com --require-predictive
  python3 scripts/push.py all --recipient you@example.com --require-predictive

For each sport the script exports the one-recipient push send segment to encrypted S3,
verifies the snapshot holds only the deployer's plus-addressed demo fan 3, then starts the
bounded Step Functions workflow. The deployed worker has PUSH_ENABLED=false, so this command
can write only an encrypted outbox decision. It cannot call End User Messaging Push SendMessages.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DOMAIN, EMAIL, SPORTS, STACK_PREFIX, choose_sports, sports_in_outputs, hero_address, load_pack, stack_outputs  # noqa: E402

PROFILE_ID = re.compile(r"^[a-f0-9]{32}$")


def push_journey(sport: str) -> dict:
    j = load_pack(sport)["journeys"]["push"]
    name = f"{sport}-{j['slug']}"
    required = {"sport": sport, "can_push_marketing": "true", "is_demo_recipient": "true", "hero": str(j["hero"])}
    return {"sport": sport, "name": name, "segment": f"{name}-send", "prefix": f"segment-snapshots/{name}",
            "hero": j["hero"], "required": required, "allowed": j["audience"], "title": j["title"]}


def wait_snapshot(client, segment: str, snapshot_id: str) -> dict:
    for _ in range(120):
        result = client.get_segment_snapshot(DomainName=DOMAIN, SegmentDefinitionName=segment, SnapshotId=snapshot_id)
        if result.get("Status") == "COMPLETED":
            return result
        if result.get("Status") == "FAILED":
            raise RuntimeError(f"Segment snapshot failed: {result.get('StatusMessage', 'no reason returned')}")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(2)
    raise TimeoutError(f"Segment snapshot {snapshot_id} did not complete in four minutes")


def collect_profile_ids(value) -> set[str]:
    found = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() == "profileid" and isinstance(child, str) and PROFILE_ID.fullmatch(child):
                found.add(child)
            found.update(collect_profile_ids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(collect_profile_ids(child))
    return found


def read_snapshot(s3_client, bucket: str, prefix: str) -> list[str]:
    objects = s3_client.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])
    keys = [item["Key"] for item in objects if item["Key"].endswith((".jsonl", ".json", ".txt")) or "part" in item["Key"]]
    found = set()
    for key in keys:
        content = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")
        for line in content.splitlines():
            if line.strip():
                found.update(collect_profile_ids(json.loads(line)))
    if not found:
        raise RuntimeError(f"No profile IDs found in {len(keys)} snapshot objects under s3://{bucket}/{prefix}")
    return sorted(found)


def snapshot_summary_key(s3_client, bucket: str, prefix: str) -> str:
    """The summary file Customer Profiles writes beside a snapshot's JSON Lines files."""
    objects = s3_client.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])
    keys = [item["Key"] for item in objects if item["Key"].endswith("/snapshot-summary.json")]
    if len(keys) != 1:
        raise RuntimeError(f"Expected one snapshot-summary.json under s3://{bucket}/{prefix}, found {len(keys)}")
    return keys[0]


def read_decision(dynamodb, table: str, profile_id: str, execution_arn: str) -> dict:
    """The decision the worker recorded for this fan in this run."""
    item = dynamodb.get_item(TableName=table, Key={"profile_id": {"S": profile_id}, "execution_id": {"S": execution_arn}},
                             ConsistentRead=True).get("Item")
    if not item:
        raise RuntimeError(f"No decision recorded for {profile_id} in {execution_arn}")
    return {k: v["S"] for k, v in item.items()}


def wait_execution(client, execution_arn: str) -> dict:
    for _ in range(300):
        result = client.describe_execution(executionArn=execution_arn)
        if result["status"] == "SUCCEEDED":
            return json.loads(result["output"])
        if result["status"] in {"FAILED", "TIMED_OUT", "ABORTED"}:
            raise RuntimeError(f"Push workflow {result['status']}: {result.get('cause', 'inspect execution history')}")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(2)
    raise TimeoutError("Push workflow did not finish in ten minutes")


def run(session, journey: dict, recipient: str, foundation: dict, engagement: dict, require_predictive: bool) -> dict:
    profiles = session.client("customer-profiles")
    target = hero_address(recipient, journey["sport"], journey["hero"])
    expected = profiles.search_profiles(DomainName=DOMAIN, KeyName="_email", Values=[target], MaxResults=2).get("Items", [])
    if len(expected) != 1:
        raise RuntimeError(f"Expected one profile for {target}, found {len(expected)}")
    attributes = expected[0].get("Attributes", {})
    mismatches = {k: attributes.get(k) for k, v in journey["required"].items() if attributes.get(k) != v}
    mismatches.update({k: attributes.get(k) for k, v in journey["allowed"].items() if attributes.get(k) not in v})
    if mismatches:
        raise RuntimeError(f"{target} does not pass the push gate: {mismatches}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"{journey['prefix']}/{stamp}/"
    created = profiles.create_segment_snapshot(
        DomainName=DOMAIN, SegmentDefinitionName=journey["segment"], DataFormat="JSONL",
        DestinationUri=f"s3://{foundation['DataBucketName']}/{prefix}",
        EncryptionKey=foundation["KeyArn"], RoleArn=engagement["PushSnapshotRoleArn"],
    )
    wait_snapshot(profiles, journey["segment"], created["SnapshotId"])
    s3_client = session.client("s3")
    snapshot_profiles = read_snapshot(s3_client, foundation["DataBucketName"], prefix)
    if snapshot_profiles != [expected[0]["ProfileId"]]:
        raise RuntimeError(f"Snapshot gate failed: expected [{expected[0]['ProfileId']}], found {snapshot_profiles}")

    stepfunctions = session.client("stepfunctions")
    execution = stepfunctions.start_execution(
        stateMachineArn=engagement["PushStateMachineArn"], name=f"dry-run-{journey['sport']}-{stamp.lower()}",
        # The workflow reads the snapshot files itself, so only their location is passed.
        input=json.dumps({"summaryKey": snapshot_summary_key(s3_client, foundation["DataBucketName"], prefix)}),
    )
    wait_execution(stepfunctions, execution["executionArn"])
    decisions = [read_decision(session.client("dynamodb"), engagement["PushOutboxTableName"],
                               expected[0]["ProfileId"], execution["executionArn"])]
    if decisions[0].get("status") != "DRY_RUN":
        raise RuntimeError(f"Expected a DRY_RUN decision, received {decisions[0].get('status')}")
    if decisions[0].get("sport") != journey["sport"]:
        raise RuntimeError(f"Worker applied the wrong journey: {decisions[0].get('sport')}")
    if require_predictive and decisions[0].get("recommendation_source") != "predictive-insights":
        raise RuntimeError(f"Predictive Insights did not answer: {decisions[0].get('recommendation_source')}")
    print(f"[{journey['sport']} push] snapshot {created['SnapshotId']} held only {target}")
    print(f"  {decisions[0]['status']}: {decisions[0]['title']} / {decisions[0]['body']} ({decisions[0]['recommendation_source']})")
    return {**decisions[0], "execution_arn": execution["executionArn"], "snapshot_id": created["SnapshotId"],
            "profile_id": expected[0]["ProfileId"], "recipient": target}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("sport", choices=[*SPORTS, "all"])
    parser.add_argument("--recipient", required=True, help="base address you own, without plus addressing")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    parser.add_argument("--require-predictive", action="store_true", help="fail unless Predictive Insights chose the item")
    args = parser.parse_args()
    if not EMAIL.fullmatch(args.recipient):
        parser.error("--recipient must be a plain email address you own, without a '+'")

    import boto3

    session = boto3.Session(region_name=args.region)
    cloudformation = session.client("cloudformation")
    foundation = stack_outputs(cloudformation, f"{STACK_PREFIX}Foundation")
    engagement = stack_outputs(cloudformation, f"{STACK_PREFIX}Engagement")
    for sport in choose_sports(args.sport, sports_in_outputs(engagement)):
        run(session, push_journey(sport), args.recipient, foundation, engagement, args.require_predictive)
    print("DRY RUN VERIFIED: PUSH_ENABLED=false; no SendMessages call was possible.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
