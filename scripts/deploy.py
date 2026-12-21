#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deploy Fan360, bootstrapping Predictive Insights in the required order.

Choose sport packs with FAN360_SPORTS (or --sports): a new deployment gets every pack unless you choose,
and a later run keeps the sports already deployed. Adding a sport is FAN360_SPORTS=<deployed>,<new>.
Removing one deletes its journeys and matching workflow, so it also needs --allow-removal.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess  # nosec B404 # runs the AWS CLI and npm with argument lists
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import STACK_PREFIX, DEPLOYMENT, DOMAIN, ROOT, SPORTS, parse_sports, sports_in_outputs, tool  # noqa: E402

# Must match RecommenderSchemaName in lib/push-channel.ts.
SCHEMA = "fan-recommendations"


def run(*command: str) -> None:
    print("+", " ".join(command), flush=True)
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    subprocess.run([tool(command[0]), *command[1:]], check=True)  # nosec B603 # argument list, no shell


def recommender_schema_exists() -> bool:
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), "customer-profiles", "list-recommender-schemas", "--domain-name", DOMAIN, "--output", "json"],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        if "ResourceNotFound" in result.stderr or "does not exist" in result.stderr:
            return False
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr)
    names = {schema.get("RecommenderSchemaName") for schema in json.loads(result.stdout).get("RecommenderSchemas", [])}
    return SCHEMA in names


# The sport packs this run deploys; set in main().
TARGET: list[str] = list(SPORTS)


def profiles_are_loaded() -> bool:
    return all(sport_is_loaded(sport) for sport in TARGET)


def deployed_now() -> list[str] | None:
    """The sports the Engagement stack has today, or None before the first deployment."""
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), "cloudformation", "describe-stacks", "--stack-name", f"{STACK_PREFIX}Engagement", "--output", "json"],
        capture_output=True, text=True)
    if result.returncode:
        if "does not exist" in result.stderr:
            return None
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr)
    outputs = {o["OutputKey"]: o["OutputValue"] for o in json.loads(result.stdout)["Stacks"][0].get("Outputs", [])}
    return sports_in_outputs(outputs)


def plan_sports(requested: list[str] | None, current: list[str] | None, allow_removal: bool) -> tuple[list[str], list[str], list[str]]:
    """Return (target, added, removed). Without a request, keep what is deployed (or every pack)."""
    target = requested or current or list(SPORTS)
    current = current or []
    added = [s for s in target if s not in current]
    removed = [s for s in current if s not in target]
    if removed and not allow_removal:
        raise SystemExit(
            f"FAN360_SPORTS={','.join(target)} would remove {', '.join(removed)} from this deployment, deleting "
            "its segments, campaigns, event triggers and matching workflow. Its fan profiles stay in Customer "
            "Profiles. To go ahead, run npm run deploy -- --allow-removal. To add sports instead, list the "
            f"deployed ones too: FAN360_SPORTS={','.join([*current, *[s for s in target if s not in current]])}")
    return target, added, removed


def pipeline_loaded(sport: str) -> bool:
    """The fan pipeline has finished a run for this sport (its crosswalk is promoted only on success)."""
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    outputs = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), "cloudformation", "describe-stacks", "--stack-name", f"{STACK_PREFIX}Foundation", "--output", "json"],
        capture_output=True, text=True)
    if outputs.returncode:
        return False
    bucket = next((o["OutputValue"] for o in json.loads(outputs.stdout)["Stacks"][0]["Outputs"] if o["OutputKey"] == "DataBucketName"), "")
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell
    head = subprocess.run([tool("aws"), "s3api", "head-object", "--bucket", bucket, "--key",  # nosec B603
                           f"pipeline/state/{sport}/crosswalk.csv"], capture_output=True, text=True)
    return head.returncode == 0


def sport_is_loaded(sport: str) -> bool:
    if pipeline_loaded(sport):
        return True
    crosswalk_path = os.path.join("generated-data", sport, "crosswalk.csv")
    if not os.path.exists(crosswalk_path):
        return False
    with open(crosswalk_path, newline="", encoding="utf-8") as handle:
        first = next(csv.DictReader(handle), None)
    if not first:
        return False
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), "customer-profiles", "search-profiles", "--domain-name", DOMAIN,
         "--key-name", "fan_id", "--values", first["fan_id"], "--max-results", "1", "--output", "json"],
        check=True,
        capture_output=True,
        text=True,
    )
    return len(json.loads(result.stdout).get("Items", [])) == 1


# Demo fans in each drop receive at plus-addressed variants of this address. Without it, nobody in
# a drop is a demo recipient and no send segment can reach anyone.
RECIPIENT = os.environ.get("FAN360_RECIPIENT", "")
if RECIPIENT and not re.fullmatch(r"[^@\s+]+@[^@\s]+\.[^@\s]+", RECIPIENT):
    raise SystemExit("FAN360_RECIPIENT must be a plain address you own, without a '+'")


def cdk_deploy(model: bool) -> None:
    # The repository rule is explicit: npm test immediately gates every deployment.
    run("npm", "test")
    run("npm", "run", "preflight")
    run(
        "npx", "cdk", "deploy", "--all", "--require-approval", "never",
        "-c", f"deploymentName={DEPLOYMENT}",
        "-c", f"predictiveModel={'true' if model else 'false'}",
        "-c", f"sports={','.join(TARGET)}",
        *(["-c", f"demoRecipient={RECIPIENT}"] if RECIPIENT else []),
    )


# Customer Profiles builds its standard tables (_catalogItem for the item catalog, _webAnalytics for
# interactions) a few minutes after the first ingest, and refuses the recommender schema until then
# ("Required data table for _catalogItem is missing"). On new accounts the attempt 90 seconds after the
# catalog import, and 2 minutes after the interactions loaded, both failed; the stack rolls back cleanly.
TABLE_NOT_READY = re.compile(r"Required data table for _\w+ is missing")
MODEL_ATTEMPTS, MODEL_RETRY_SECONDS = 6, 300


def last_failure(stack: str) -> str:
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run(  # nosec B603 # argument list, no shell
        [tool("aws"), "cloudformation", "describe-stack-events", "--stack-name", stack, "--max-items", "60",
         "--query", "StackEvents[?ends_with(ResourceStatus, 'FAILED')].ResourceStatusReason", "--output", "json"],
        capture_output=True, text=True)
    return " ".join(json.loads(result.stdout or "[]")) if result.returncode == 0 else ""


def deploy_model() -> None:
    for attempt in range(1, MODEL_ATTEMPTS + 1):
        try:
            cdk_deploy(model=True)
            return
        except subprocess.CalledProcessError:
            if attempt == MODEL_ATTEMPTS or not TABLE_NOT_READY.search(last_failure(f"{STACK_PREFIX}Engagement")):
                raise
            print(f"Customer Profiles has not built its recommendation tables yet; retrying in "
                  f"{MODEL_RETRY_SECONDS // 60} minutes (attempt {attempt + 1} of {MODEL_ATTEMPTS}).", flush=True)
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded wait for an asynchronous AWS step
            time.sleep(MODEL_RETRY_SECONDS)


def land_new_sports(added: list[str]) -> None:
    """Load a sport added to a running deployment, then retrain the shared recommender on it."""
    local = [s for s in added if os.path.isdir(os.path.join(ROOT, "generated-data", s))]
    missing = [s for s in added if s not in local]
    if local:
        # Import the new items first: Customer Profiles adds them to its catalog table minutes later,
        # and landing the fans takes about that long, so the retrain below can see them.
        run(sys.executable, "scripts/predictive.py", "load", "--catalog-only")
    for sport in local:
        run(sys.executable, "scripts/land.py", "--sport", sport, "--wait")
    if local:
        run(sys.executable, "scripts/predictive.py", "train", "--retrain", "--verify", ",".join(local))
    for sport in missing:
        print(f"{sport} is deployed but has no generated data. Load it, then retrain:")
        print(f"  npm run data -- --sport {sport}")
        print(f"  npm run land -- {sport} --wait")
        print("  npm run predictive -- load --catalog-only")
        print(f"  npm run predictive -- train --retrain --verify {sport}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--sports", help="comma-separated sport packs (default: FAN360_SPORTS, else what is deployed, "
                                         "else every pack)")
    parser.add_argument("--allow-removal", action="store_true", help="allow a sport to be removed from this deployment")
    args = parser.parse_args()
    global TARGET
    requested = parse_sports(args.sports if args.sports is not None else os.environ.get("FAN360_SPORTS"))
    current = deployed_now()
    TARGET, added, removed = plan_sports(requested, current, args.allow_removal)
    # Child scripts (predictive.py plan, data checks) read the same selection.
    os.environ["FAN360_SPORTS"] = ",".join(TARGET)
    print(f"Sports: {', '.join(TARGET)}" + (f" (adding {', '.join(added)})" if current and added else "")
          + (f" (removing {', '.join(removed)})" if removed else ""), flush=True)

    if not recommender_schema_exists():
        print("Predictive Insights tables are not bootstrapped; deploying ingestion scaffolding first.")
        cdk_deploy(model=False)
        if not profiles_are_loaded():
            print("Scaffolding is ready. Drop the sample fans into the pipeline, then rerun npm run deploy:")
            print("  npm run data")
            print("  npm run land -- all --wait")
            return 0
        catalog_only = all(pipeline_loaded(sport) for sport in TARGET)
        run(sys.executable, "scripts/predictive.py", "load", *(["--catalog-only"] if catalog_only else []))
        deploy_model()
        run(sys.executable, "scripts/predictive.py", "train")
        return 0
    deploy_model()
    if current and added:
        land_new_sports(added)
    else:
        run(sys.executable, "scripts/predictive.py", "train")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        print(f"deploy failed: {' '.join(exc.cmd)} exited {exc.returncode}", file=sys.stderr)
        sys.exit(exc.returncode)
