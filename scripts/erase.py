#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Erase one fan everywhere the Guidance holds them (the right to erasure).

  python3 scripts/erase.py --sport cricket --email someone@example.com
  python3 scripts/erase.py --sport cricket --fan-id cricket-16f7...

Writes the request to s3://<data bucket>/pipeline/erasure/requests/<id>.json (SSE-KMS), so the
identifier never enters Step Functions execution history, and starts the erasure workflow:

1. Suppress: every record ID of the fan, and the email hashes, join pipeline/erasure/suppressed.csv.
   No later pipeline run loads them, whatever a source system sends.
2. Wait until no pipeline run of the sport is in flight.
3. Delete: the Customer Profiles profile and all data pertaining to it, the records in the pipeline
   state and fan_id crosswalk, and the fan's push decisions. The request is deleted and a receipt with
   counts and hashes only is written to pipeline/erasure/receipts/<id>.json.

Erase the person in your source systems too. Transient copies (raw, staging, work, matching files)
expire under the bucket lifecycle rules within 30 days.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import SPORTS, STACK_PREFIX, stack_outputs  # noqa: E402

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=SPORTS, required=True)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--email", help="an email address any source system holds for the fan")
    who.add_argument("--fan-id", help="the fan's fan_id")
    ap.add_argument("--request-id", default="", help="your reference for the request (default: generated)")
    a = ap.parse_args()
    if a.email and not EMAIL.fullmatch(a.email):
        ap.error("--email is not an email address")
    request_id = a.request_id or f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
        ap.error("--request-id takes 1 to 80 letters, digits, hyphens and underscores")

    import boto3
    session = boto3.Session()
    cfn, s3, sfn = session.client("cloudformation"), session.client("s3"), session.client("stepfunctions")
    foundation = stack_outputs(cfn, f"{STACK_PREFIX}Foundation")
    identity = stack_outputs(cfn, f"{STACK_PREFIX}Identity")
    bucket = foundation["DataBucketName"]
    body = {"sport": a.sport, **({"email": a.email.strip().lower()} if a.email else {"fanId": a.fan_id})}
    s3.put_object(Bucket=bucket, Key=f"pipeline/erasure/requests/{request_id}.json", Body=json.dumps(body).encode("utf-8"),
                  ServerSideEncryption="aws:kms", SSEKMSKeyId=foundation["KeyArn"])
    execution = sfn.start_execution(stateMachineArn=identity["ErasureStateMachineArn"], name=request_id,
                                    input=json.dumps({"requestId": request_id}))
    print(f"erasure {request_id} started")
    for _ in range(2600):
        result = sfn.describe_execution(executionArn=execution["executionArn"])
        if result["status"] != "RUNNING":
            break
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(10)
    if result["status"] != "SUCCEEDED":
        print(f"erasure {request_id}: {result['status']} {result.get('error', '')}: {result.get('cause', '')[:400]}")
        return 1
    receipt = json.loads(s3.get_object(Bucket=bucket, Key=f"pipeline/erasure/receipts/{request_id}.json")["Body"].read())
    print(json.dumps({k: v for k, v in receipt.items() if k != "fanIdHashes"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
