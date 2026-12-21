#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Resolve fan identities for a sport pack and score the result.

  python3 scripts/identity.py --sport cricket            # upload, run, download, score
  python3 scripts/identity.py --sport cricket --score-only
  python3 scripts/identity.py --sport cricket --data imported-data   # your own data (scripts/import.py)

Steps: upload the generator's identity input to the data bucket (KMS-encrypted), start the
Entity Resolution matching job, poll it with a hard timeout, download the output, and
write a match report (scripts/match_report.py). For synthetic data it also compares each match
ID against the generator's local truth file, which never leaves this machine. Uses the AWS CLI with your current credentials and Region.

Exits non-zero if precision falls below --min-precision, so a bad rule change fails loudly.
"""

import argparse
import csv
import glob
import io
import json
import os
import subprocess  # nosec B404 # runs the AWS CLI with argument lists
import sys
import tempfile
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DEPLOYMENT, SPORTS, STACK_PREFIX, tool  # noqa: E402  (DEPLOYMENT is validated)
import contract  # noqa: E402
import match_report  # noqa: E402
from contract import e164  # noqa: E402,F401  (kept for callers that import it from here)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USD_PER_1000_RECORDS = 0.25  # rule-based matching, aws.amazon.com/entity-resolution/pricing (30 Oct 2026)


def aws(*args, parse=True):
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    result = subprocess.run([tool("aws"), *args, "--output", "json"], capture_output=True, text=True)  # nosec B603 # argument list, no shell
    if result.returncode:
        raise SystemExit(f"aws {' '.join(args[:2])} failed: {result.stderr.strip()}")
    out = result.stdout
    return json.loads(out) if parse and out.strip() else out


def stack_output(stack, key):
    outputs = aws("cloudformation", "describe-stacks", "--stack-name", stack)["Stacks"][0].get("Outputs", [])
    for o in outputs:
        if o["OutputKey"] == key:
            return o["OutputValue"]
    raise SystemExit(f"{stack} has no output {key}; deploy it first (npm run deploy)")


def standardise(local_dir):
    """Write the matching input from the raw identity file, standardised as config/identity.json
    says: E.164 phones, lowercase emails, trimmed names, ISO dates of birth."""
    src = os.path.join(local_dir, "entity-resolution", "identity.csv")
    if not os.path.exists(src):
        raise SystemExit(f"{src} not found; run: npm run data (synthetic) or scripts/import.py (your own data)")
    rules = contract.load()
    dest = os.path.join(local_dir, "entity-resolution", "identity.standardised.csv")
    with open(src, newline="", encoding="utf-8") as fin, open(dest, "w", newline="", encoding="utf-8") as fout:
        writer = csv.DictWriter(fout, fieldnames=contract.columns(rules), lineterminator="\n")
        writer.writeheader()
        for r in csv.DictReader(fin):
            writer.writerow(contract.standardise(r, rules))
    return dest


def run_job(sport, bucket, key_arn, workflow, local_dir, timeout_s):
    src = standardise(local_dir)
    rows = sum(1 for _ in open(src, encoding="utf-8")) - 1  # header
    print(f"{sport}: {rows} source records, estimated Entity Resolution cost USD {rows / 1000 * USD_PER_1000_RECORDS:.2f}")
    prefix = f"entity-resolution/input/{sport}"
    aws("s3", "rm", f"s3://{bucket}/{prefix}/", "--recursive", parse=False)
    aws("s3", "cp", src, f"s3://{bucket}/{prefix}/identity.csv", "--sse", "aws:kms", "--sse-kms-key-id", key_arn, parse=False)
    # The extract as the source systems wrote it, kept beside the standardised input so the demo
    # console can show what matching had to see through. Not read by the matching workflow.
    aws("s3", "cp", os.path.join(local_dir, "entity-resolution", "identity.csv"),
        f"s3://{bucket}/entity-resolution/source/{sport}/identity.csv", "--sse", "aws:kms", "--sse-kms-key-id", key_arn, parse=False)
    job = aws("entityresolution", "start-matching-job", "--workflow-name", workflow)["jobId"]
    print(f"{sport}: job {job} started")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        state = aws("entityresolution", "get-matching-job", "--workflow-name", workflow, "--job-id", job)
        if state["status"] in ("SUCCEEDED", "FAILED"):
            break
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(20)
    else:
        raise SystemExit(f"{sport}: job {job} still running after {timeout_s}s; check it with get-matching-job")
    if state["status"] != "SUCCEEDED":
        raise SystemExit(f"{sport}: job failed: {json.dumps(state.get('errorDetails'))}")
    print(f"{sport}: job succeeded, metrics {json.dumps(state.get('metrics'))}")
    return job, state.get("metrics", {})


def download_output(sport, bucket, job, dest):
    prefix = f"entity-resolution/output/{sport}/"
    listing = aws("s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix)
    keys = [o["Key"] for o in listing.get("Contents", []) if job in o["Key"] and "/success/" in o["Key"] and not o["Key"].endswith("/")]
    if not keys:
        raise SystemExit(f"{sport}: no success files under s3://{bucket}/{prefix} for job {job}")
    os.makedirs(dest, exist_ok=True)
    for f in glob.glob(os.path.join(dest, "*.csv")):
        os.remove(f)
    for i, k in enumerate(keys):
        aws("s3", "cp", f"s3://{bucket}/{k}", os.path.join(dest, f"part-{i:04d}.csv"), parse=False)
    return dest


def score(local_dir, output_dir):
    truth = {r["record_id"]: r for r in csv.DictReader(open(os.path.join(local_dir, "_truth", "truth.csv"), encoding="utf-8"))}
    match = {}
    for path in sorted(glob.glob(os.path.join(output_dir, "*.csv"))):
        for r in csv.DictReader(open(path, encoding="utf-8")):
            match[r.get("record_id") or r.get("RecordId")] = (r["MatchID"], r.get("MatchRule", ""))
    missing = set(truth) - set(match)
    by_match, by_person = defaultdict(set), defaultdict(set)
    for rid, (mid, _) in match.items():
        by_match[mid].add(truth[rid]["person_id"])
        by_person[truth[rid]["person_id"]].add(mid)

    def pairs(groups):
        return {(a, b) for g in groups for a in g for b in g if a < b}
    rec_by_match, rec_by_person = defaultdict(list), defaultdict(list)
    for rid, (mid, _) in match.items():
        rec_by_match[mid].append(rid)
        rec_by_person[truth[rid]["person_id"]].append(rid)
    predicted, actual = pairs(rec_by_match.values()), pairs(rec_by_person.values())
    tp = len(predicted & actual)
    precision = tp / len(predicted) if predicted else 1.0
    recall = tp / len(actual) if actual else 1.0
    missed = Counter()
    for a, b in actual - predicted:
        missed[truth[b]["drift"] or truth[a]["drift"] or "none"] += 1
    return {
        "records": len(match), "records_missing_from_output": len(missing),
        "people": len(by_person), "match_ids": len(by_match),
        "match_ids_mixing_people": sum(1 for p in by_match.values() if len(p) > 1),
        "people_split_across_match_ids": sum(1 for m in by_person.values() if len(m) > 1),
        "pairwise_precision": round(precision, 4), "pairwise_recall": round(recall, 4),
        "missed_pairs_by_drift": dict(missed), "rules": dict(Counter(r for _, r in match.values())),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=[*SPORTS, "all"], default="cricket")
    ap.add_argument("--data", default=os.path.join(ROOT, "generated-data"))
    ap.add_argument("--score-only", action="store_true")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--min-precision", type=float, default=0.99)
    a = ap.parse_args()
    sports = SPORTS if a.sport == "all" else [a.sport]
    failed = False
    for sport in sports:
        local = os.path.join(a.data, sport)
        out_dir = os.path.join(local, "entity-resolution", "output")
        if not a.score_only:
            bucket = stack_output(f"{STACK_PREFIX}Foundation", "DataBucketName")
            key_arn = stack_output(f"{STACK_PREFIX}Foundation", "KeyArn")
            workflow = stack_output(f"{STACK_PREFIX}Identity", f"Workflow{sport.capitalize()}")
            job, _ = run_job(sport, bucket, key_arn, workflow, local, a.timeout)
            download_output(sport, bucket, job, out_dir)
        quality = match_report.report(local, review=5)
        with open(os.path.join(local, "entity-resolution", "match-report.json"), "w", encoding="utf-8") as f:
            json.dump(quality, f, indent=2)
        print(json.dumps({"sport": sport, "match_report": {k: v for k, v in quality.items() if k != "review_sample"}}, indent=2))
        if not os.path.exists(os.path.join(local, "_truth", "truth.csv")):
            # Your own data has no truth file: the match report is the check. Review the groups it
            # flags (python3 scripts/match_report.py --sport ... --data ...) before loading profiles.
            failed = failed or quality["records_missing_from_output"] > 0
            continue
        result = score(local, out_dir)
        with open(os.path.join(local, "entity-resolution", "score.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print(json.dumps({"sport": sport, **result}, indent=2))
        failed = failed or result["pairwise_precision"] < a.min_precision or result["records_missing_from_output"] > 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
