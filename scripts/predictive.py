#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Load generated recommendation data and train Predictive Insights.

Plan locally, without AWS writes:
  python3 scripts/predictive.py plan

Load generated devices, the item catalog and interactions for every sport, then train:
  python3 scripts/predictive.py all
  python3 scripts/predictive.py train --retrain     # after reloading a different data set
  python3 scripts/predictive.py load --sport rugby

All input is deterministic synthetic data under generated-data/<sport>. Re-running uses the
same unique IDs, so device and Web Analytics objects are updated instead of duplicated. The
catalog for every sport is imported in one AppFlow run, because the domain has one catalog.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import subprocess  # nosec B404 # runs the AWS CLI with argument lists
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DOMAIN, ROOT, SPORTS, STACK_PREFIX, choose_sports, parse_sports, sports_in_outputs, stack_outputs, tool  # noqa: E402

INTERACTION_TYPE = "FanInteraction"
DEVICE_TYPE = "FanDevice"
RECOMMENDER = "fan-next-best"
CATALOG_PREFIX = "predictive-insights/catalog"


DATA_ROOT = os.path.join(ROOT, "generated-data")


def data_dir(sport: str) -> str:
    return os.path.join(DATA_ROOT, sport)
EVENT_VALUES = {"view": 1, "attend": 3, "purchase": 5}


def rows(path: str) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def aws_cli(service: str, operation: str, payload: dict) -> dict:
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), service, operation, "--cli-input-json", json.dumps(payload), "--output", "json"],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout or "{}")


def profile_ids(client, crosswalk: dict[str, str]) -> dict[str, str]:
    unique = sorted(set(crosswalk.values()))
    found: dict[str, str] = {}
    lock = threading.Lock()

    def resolve(fan_id: str):
        matches = client.search_profiles(
            DomainName=DOMAIN, KeyName="fan_id", Values=[fan_id], MaxResults=2
        ).get("Items", [])
        if len(matches) != 1:
            raise RuntimeError(f"Expected one profile for {fan_id}, found {len(matches)}")
        with lock:
            found[fan_id] = matches[0]["ProfileId"]

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(resolve, fan_id) for fan_id in unique]
        for n, future in enumerate(as_completed(futures), 1):
            future.result()
            if n % 500 == 0:
                print(f"  resolved {n}/{len(unique)} profile IDs", flush=True)
    return found


def transform(interactions: list[dict[str, str]], crosswalk: dict[str, str], profiles: dict[str, str], sport: str):
    transformed = []
    for index, row in enumerate(interactions, 1):
        fan_id = crosswalk[row["record_id"]]
        timestamp = datetime.strptime(row["timestamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        event_id = f"{sport}-interaction-{index:06d}"
        transformed.append({
            "Id": event_id,
            "Object": json.dumps({
                "EventId": event_id,
                "EventType": row["event_type"],
                "EventTimestamp": int(timestamp.timestamp() * 1000),
                "EventValue": EVENT_VALUES[row["event_type"]],
                "Item": {"Id": row["item_id"]},
                "User": {"ProfileId": profiles[fan_id]},
                "Application": {"Name": "Unified Fan Experience sample", "Environment": "synthetic"},
            }, separators=(",", ":")),
        })
    return transformed


def transform_devices(devices: list[dict[str, str]], crosswalk: dict[str, str]):
    transformed = []
    for device in devices:
        fan_id = crosswalk[device["record_id"]]
        body = {**device, "fan_id": fan_id}
        body.pop("record_id")
        transformed.append({"Id": device["device_id"], "Object": json.dumps(body, separators=(",", ":"))})
    return transformed


def batches(items: list[dict], size: int = 10):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def batch_put(object_type: str, items: list[dict], workers: int, client=None):
    """BatchPutProfileObject in chunks of 10. Uses boto3 when it has the operation (recent SDKs);
    older SDKs fall back to the AWS CLI, which is much slower because it starts a process per call."""
    chunks = list(batches(items))
    failures = []
    lock = threading.Lock()
    native = client is not None and hasattr(client, "batch_put_profile_object")

    def put(chunk):
        request = {"DomainName": DOMAIN, "ObjectTypeName": object_type, "Items": chunk}
        response = client.batch_put_profile_object(**request) if native else aws_cli(
            "customer-profiles", "batch-put-profile-object", request)
        if response.get("Failed"):
            with lock:
                failures.extend(response["Failed"])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(put, chunk) for chunk in chunks]
        for n, future in enumerate(as_completed(futures), 1):
            future.result()
            if n % 500 == 0 or n == len(chunks):
                print(f"  {object_type}: {min(n * 10, len(items))}/{len(items)}", flush=True)
    if failures:
        raise RuntimeError(f"{len(failures)} {object_type} objects failed; first: {failures[0]}")


def import_catalog(s3_client, appflow_client, bucket: str, key_arn: str, flow_name: str, sports: list[str]):
    # One CSV per sport under the one prefix the flow reads. Upload every sport the
    # generator has written, so a single-sport load never drops another sport's items.
    for sport in sports:
        s3_client.upload_file(
            os.path.join(data_dir(sport), "items.csv"), bucket, f"{CATALOG_PREFIX}/{sport}-items.csv",
            ExtraArgs={"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": key_arn},
        )
    before = {
        record.get("executionId")
        for record in appflow_client.describe_flow_execution_records(flowName=flow_name, maxResults=20).get("flowExecutions", [])
    }
    appflow_client.start_flow(flowName=flow_name)
    for _ in range(120):
        records = appflow_client.describe_flow_execution_records(flowName=flow_name, maxResults=20).get("flowExecutions", [])
        current = next((record for record in records if record.get("executionId") not in before), None)
        if current and current.get("executionStatus") == "Successful":
            print(f"  catalog flow {current.get('executionId')}: Successful")
            return
        if current and current.get("executionStatus") in {"Error", "CancelStarted", "Canceled"}:
            raise RuntimeError(f"Catalog flow failed: {current}")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(5)
    raise TimeoutError("A new catalog flow execution did not finish in 10 minutes")


def recommender_status(attempts: int = 4) -> dict:
    # Training is polled for up to hours, so one failed call (expired credentials being refreshed,
    # a sleeping laptop, a throttle) retries instead of ending a wait that is otherwise fine.
    for attempt in range(1, attempts + 1):
        try:
            return aws_cli("customer-profiles", "get-recommender", {
                "DomainName": DOMAIN, "RecommenderName": RECOMMENDER,
            })
        except subprocess.CalledProcessError as exc:
            if attempt == attempts or "ResourceNotFoundException" in (exc.stderr or ""):
                raise
            print(f"  status check failed ({(exc.stderr or '').strip()[:80]}); retrying", flush=True)
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded retry of a status poll
            time.sleep(15 * attempt)
    raise AssertionError("unreachable")


def ensure_recommender() -> dict:
    """Return the recommender, creating it if it is missing.

    The stack creates it without waiting for training. A deployment upgraded from a version that
    used AWS::CustomerProfiles::Recommender loses the old one when CloudFormation replaces it, so
    training recreates it with the same settings as lib/push-channel.ts.
    """
    try:
        return recommender_status()
    except subprocess.CalledProcessError as exc:
        if "ResourceNotFoundException" not in (exc.stderr or ""):
            raise
    print(f"  recommender {RECOMMENDER} not found; creating it", flush=True)
    aws_cli("customer-profiles", "create-recommender", {
        "DomainName": DOMAIN, "RecommenderName": RECOMMENDER, "RecommenderRecipeName": "recommended-for-you",
        "Description": "Ranks fictional fixtures, merchandise and experiences for each fan from generated interactions",
        "RecommenderConfig": {"EventsConfig": {"EventParametersList": [
            {"EventType": e} for e in ("view", "purchase", "attend")]}},
    })
    return recommender_status()


def train(wait_minutes: int, retrain: bool = False):
    """Start the recommender, or with retrain=True retrain an active one on the current data.

    A running recommender keeps serving its current model while an update trains, so a retrain
    waits on LatestRecommenderUpdate rather than on Status.
    """
    current = ensure_recommender()
    status = current.get("Status")
    if retrain and status == "ACTIVE":
        aws_cli("customer-profiles", "update-recommender", {
            "DomainName": DOMAIN, "RecommenderName": RECOMMENDER, "RecommenderConfig": current["RecommenderConfig"],
        })
        deadline = time.time() + wait_minutes * 60
        while time.time() < deadline:
            current = recommender_status()
            update = current.get("LatestRecommenderUpdate", {}).get("Status")
            print(f"  retrain: {update}", flush=True)
            if update == "ACTIVE":
                return current
            if update == "FAILED":
                raise RuntimeError(f"Retraining failed: {current['LatestRecommenderUpdate'].get('FailureReason', 'no reason')}")
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
            time.sleep(30)
        raise TimeoutError(f"Retraining did not finish in {wait_minutes} minutes")
    if status not in {"ACTIVE", "IN_PROGRESS", "STARTING"}:
        aws_cli("customer-profiles", "start-recommender", {
            "DomainName": DOMAIN, "RecommenderName": RECOMMENDER,
        })
        status = "STARTING"
    deadline = time.time() + wait_minutes * 60
    while time.time() < deadline:
        current = recommender_status()
        status = current.get("Status")
        print(f"  recommender: {status}", flush=True)
        if status == "ACTIVE":
            return current
        if status == "FAILED":
            raise RuntimeError(f"Recommender training failed: {current.get('FailureReason', 'no reason returned')}")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(30)
    raise TimeoutError(f"Recommender did not become ACTIVE in {wait_minutes} minutes")


def recommender_knows(profiles_client, s3_client, bucket: str, sport: str) -> bool:
    """Whether the trained recommender has the sport's catalog items, so recommendations carry names.

    A retrain that starts before Customer Profiles has added newly imported items to its catalog table
    trains without them: GetProfileRecommendations then returns the sport's candidates unranked, with
    no Name. Checked with the first fan in the sport's crosswalk, which the fan pipeline keeps in S3.
    """
    items = rows(os.path.join(data_dir(sport), "items.csv"))
    body = s3_client.get_object(Bucket=bucket, Key=f"pipeline/state/{sport}/crosswalk.csv")["Body"].read().decode("utf-8")
    first = next(csv.DictReader(io.StringIO(body)), None)
    if not items or not first:
        return True  # nothing to check against
    fan = profiles_client.search_profiles(DomainName=DOMAIN, KeyName="fan_id", Values=[first["fan_id"]],
                                          MaxResults=1).get("Items", [])
    if not fan:
        return True
    response = profiles_client.get_profile_recommendations(
        DomainName=DOMAIN, ProfileId=fan[0]["ProfileId"], RecommenderName=RECOMMENDER,
        CandidateIds=[item["item_id"] for item in items][:50], MaxResults=5, MetadataConfig={"MetadataColumns": ["Name"]})
    return any(r.get("CatalogItem", {}).get("Name") for r in response.get("Recommendations", []))


# After new catalog items arrive, the next retrain can miss them (see recommender_knows). Wait this long,
# then retrain again, at most RETRAIN_ATTEMPTS times in all.
RETRAIN_ATTEMPTS, CATALOG_SETTLE_SECONDS = 3, 600


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["plan", "load", "train", "all"])
    parser.add_argument("--sport", choices=[*SPORTS, "all"], default="all")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--wait-minutes", type=int, default=180)
    parser.add_argument("--retrain", action="store_true", help="retrain an active recommender after reloading data")
    parser.add_argument("--verify", metavar="SPORTS",
                        help="with train --retrain: retrain until the recommender knows these sports' catalog items")
    parser.add_argument("--catalog-only", action="store_true",
                        help="load only the item catalog (the fan pipeline already loaded devices and interactions)")
    parser.add_argument("--data", default=os.path.join(ROOT, "generated-data"),
                        help="data folder: generated-data (synthetic) or the --out of scripts/import.py")
    args = parser.parse_args()
    global DATA_ROOT
    DATA_ROOT = os.path.abspath(args.data)
    # Before AWS is read (plan runs offline), "all" means FAN360_SPORTS or every pack.
    sports = [args.sport] if args.sport != "all" else (parse_sports(os.environ.get("FAN360_SPORTS")) or list(SPORTS))

    def read(chosen: list[str]) -> dict:
        out = {}
        for sport in chosen:
            out[sport] = {name: rows(os.path.join(data_dir(sport), f"{name}.csv")) for name in ("interactions", "devices", "items")}
            print(f"{sport}: {len(out[sport]['interactions'])} interactions, {len(out[sport]['items'])} items, "
                  f"{len(out[sport]['devices'])} devices")
        return out

    if args.action == "plan":
        read(sports)
        print("PLAN ONLY: no AWS data was changed and training was not started.")
        return 0

    import boto3

    session = boto3.Session()
    cloudformation = session.client("cloudformation")
    profiles_client = session.client("customer-profiles")
    foundation = stack_outputs(cloudformation, f"{STACK_PREFIX}Foundation")
    engagement = stack_outputs(cloudformation, f"{STACK_PREFIX}Engagement")
    deployed = sports_in_outputs(engagement)
    sports = choose_sports(args.sport, deployed)
    # The catalog is domain-wide: every deployed sport the generator has written, so loading one
    # sport never drops another's items, and an undeployed sport's items never reach the recommender.
    generated = [sport for sport in deployed if os.path.exists(os.path.join(data_dir(sport), "items.csv"))]
    data = read(sports) if args.action in {"load", "all"} and not args.catalog_only else {}

    if args.action in {"load", "all"}:
        import_catalog(session.client("s3"), session.client("appflow"), foundation["DataBucketName"],
                       foundation["KeyArn"], engagement["ItemCatalogFlowName"], generated)
        for sport in sports:
            if args.catalog_only:
                continue  # the fan pipeline loads devices and interactions with each drop
            crosswalk = {row["record_id"]: row["fan_id"] for row in rows(os.path.join(data_dir(sport), "crosswalk.csv"))}
            resolved = profile_ids(profiles_client, crosswalk)
            batch_put(DEVICE_TYPE, transform_devices(data[sport]["devices"], crosswalk), args.workers, profiles_client)
            batch_put(INTERACTION_TYPE, transform(data[sport]["interactions"], crosswalk, resolved, sport), args.workers,
                      profiles_client)
            print(f"{sport}: recommendation data loaded.")

    if args.action in {"train", "all"}:
        current = train(args.wait_minutes, args.retrain)
        check = parse_sports(args.verify) or []
        s3 = session.client("s3")
        for attempt in range(2, RETRAIN_ATTEMPTS + 1):
            missing = [s for s in check if not recommender_knows(profiles_client, s3, foundation["DataBucketName"], s)]
            if not missing:
                break
            print(f"  the recommender does not have {', '.join(missing)} catalog items yet; retraining in "
                  f"{CATALOG_SETTLE_SECONDS // 60} minutes (attempt {attempt} of {RETRAIN_ATTEMPTS})", flush=True)
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded wait for an asynchronous AWS step
            time.sleep(CATALOG_SETTLE_SECONDS)
            current = train(args.wait_minutes, retrain=True)
        else:
            missing = [s for s in check if not recommender_knows(profiles_client, s3, foundation["DataBucketName"], s)]
            if missing:
                raise RuntimeError(f"after {RETRAIN_ATTEMPTS} retrains the recommender still lacks {', '.join(missing)} "
                                   "catalog items; run npm run predictive -- train --retrain later")
        print(json.dumps({"Status": current.get("Status"), "TrainingMetrics": current.get("TrainingMetrics", [])}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
