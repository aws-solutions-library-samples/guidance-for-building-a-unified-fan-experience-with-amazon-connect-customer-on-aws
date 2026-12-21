#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Load resolved fans into Amazon Connect Customer Profiles.

  python3 scripts/load_profiles.py --sport cricket --recipient you@example.com
  python3 scripts/load_profiles.py --sport all --recipient you@example.com --dry-run

One FanProfile object per fan. Entity Resolution issues new match IDs on every run, so
each fan gets a stable fan_id from a crosswalk (record_id -> fan_id) kept from the last load:
a new match group reuses the fan_id most of its records already had, and only genuinely new
fans get a new one. Profiles whose fan_id no longer exists are deleted. Running it again
therefore updates profiles instead of duplicating them. One FanPreference object per fan, channel and
purpose, holding the latest state across that fan's source records.

Synthetic fans keep their reserved example.* addresses and is_demo_recipient=false. The
sport's hero fans get plus-addressed variants of --recipient (you+cricket-hero1@...) and
is_demo_recipient=true, so they are the only fans a send segment can reach. --recipient is
used in memory only and never written to disk.

Needs: generated data (npm run data) and Entity Resolution output (npm run identity).
"""

import argparse
import csv
import glob
import json
import os
import re
import subprocess  # nosec B404 # runs the AWS CLI with argument lists
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EMAIL = re.compile(r"^[^@\s+]+@[^@\s]+\.[^@\s]+$")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DEPLOYMENT, SPORTS, STACK_PREFIX, tool  # noqa: E402  (DEPLOYMENT is validated)
from fanbuild import SOURCE_PRIORITY  # noqa: E402
import fanbuild  # noqa: E402


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def match_ids(local):
    out = {}
    files = sorted(glob.glob(os.path.join(local, "entity-resolution", "output", "*.csv")))
    if not files:
        raise SystemExit(f"No Entity Resolution output in {local}; run: npm run identity -- <sport>")
    for path in files:
        for r in read_csv(path):
            out[r["record_id"]] = r["MatchID"]
    return out


def assign_fan_ids(sport, mids, crosswalk_path):
    """Map this run's match groups onto the fan_ids of the previous load."""
    previous = {}
    if os.path.exists(crosswalk_path):
        previous = {r["record_id"]: r["fan_id"] for r in read_csv(crosswalk_path)}
    return fanbuild.assign_fan_ids(sport, mids, previous)


def plus_address(recipient, tag):
    return fanbuild.plus_address(recipient, tag)


def build(sport, local, recipient):
    crosswalk_path = os.path.join(local, "crosswalk.csv")
    previous = {r["record_id"]: r["fan_id"] for r in read_csv(crosswalk_path)} if os.path.exists(crosswalk_path) else {}
    records = {r["record_id"]: r for r in read_csv(os.path.join(local, "entity-resolution", "identity.csv"))}
    attrs = {r["record_id"]: r for r in read_csv(os.path.join(local, "attributes.csv"))}
    clubs = {}
    for system in SOURCE_PRIORITY:
        path = os.path.join(local, "sources", f"{system}.csv")
        if not os.path.exists(path):
            continue  # your own data may not have every system
        for r in read_csv(path):
            clubs[r["record_id"]] = r.get("club", "")
    with open(os.path.join(local, "heroes.json"), encoding="utf-8") as handle:
        heroes = json.load(handle)
    try:
        return fanbuild.build(sport, records, attrs, clubs, match_ids(local), previous, heroes,
                              read_csv(os.path.join(local, "preferences.csv")), recipient,
                              warn=lambda m: print(f"warning: {m}", file=sys.stderr))
    except ValueError as error:
        raise SystemExit(f"{error}; rerun npm run identity -- {sport}") from error


class Putter:
    """PutProfileObject at a bounded rate (the API allows 100 TPS per account)."""

    def __init__(self, domain, rate):
        import boto3
        from botocore.config import Config
        self.client = boto3.client("customer-profiles", config=Config(retries={"max_attempts": 10, "mode": "adaptive"}))
        self.domain, self.interval, self.lock, self.next = domain, 1.0 / rate, threading.Lock(), time.monotonic()

    def put(self, object_type, obj):
        with self.lock:
            wait = self.next - time.monotonic()
            self.next = max(self.next, time.monotonic()) + self.interval
        if wait > 0:
            time.sleep(wait)
        self.client.put_profile_object(DomainName=self.domain, ObjectTypeName=object_type, Object=json.dumps(obj))

    def delete_fan(self, fan_id):
        items = self.client.search_profiles(DomainName=self.domain, KeyName="fan_id", Values=[fan_id]).get("Items", [])
        for item in items:
            self.client.delete_profile(DomainName=self.domain, ProfileId=item["ProfileId"])
        return len(items)


def load(putter, object_type, items, workers):
    done, failed = 0, []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(putter.put, object_type, o): o for o in items}
        for f in as_completed(futures):
            try:
                f.result()
                done += 1
            except Exception as exc:  # noqa: BLE001
                failed.append((futures[f].get("fan_id"), type(exc).__name__, str(exc)[:200]))
            if (done + len(failed)) % 2000 == 0:
                print(f"  {object_type}: {done + len(failed)}/{len(items)}", flush=True)
    return done, failed


def stack_output(stack, key):
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit -- argument list from fixed values, no shell; DEPLOYMENT_NAME is validated
    out = json.loads(subprocess.run([tool("aws"), "cloudformation", "describe-stacks", "--stack-name", stack, "--output", "json"],  # nosec B603
                                    check=True, capture_output=True, text=True).stdout)
    return next(o["OutputValue"] for o in out["Stacks"][0]["Outputs"] if o["OutputKey"] == key)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=[*SPORTS, "all"], default="cricket")
    ap.add_argument("--recipient", default=os.environ.get("FAN360_RECIPIENT"), help="the address you own; hero fans receive at plus-addressed variants")
    ap.add_argument("--data", default=os.path.join(ROOT, "generated-data"))
    ap.add_argument("--rate", type=float, default=80, help="PutProfileObject calls per second")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not a.recipient or not EMAIL.match(a.recipient):
        ap.error("--recipient must be a plain address you own, without a '+' (or set FAN360_RECIPIENT)")
    domain = None if a.dry_run else stack_output(f"{STACK_PREFIX}Engagement", "CustomerProfilesDomain")
    putter = None if a.dry_run else Putter(domain, a.rate)
    failed_any = False
    for sport in SPORTS if a.sport == "all" else [a.sport]:
        local = os.path.join(a.data, sport)
        profiles, preferences, fan_of, stale = build(sport, local, a.recipient)
        demo = sum(1 for p in profiles if p["is_demo_recipient"] == "true")
        lapsed = sum(1 for p in profiles if p.get("membership_status") == "lapsed" and p["can_email_marketing"] == "true")
        print(f"{sport}: {len(profiles)} fans, {len(preferences)} preferences, {demo} demo recipients, "
              f"{lapsed} lapsed members who accept marketing email, {len(stale)} stale fan_ids to remove")
        if a.dry_run:
            continue
        start = time.time()
        for object_type, items in (("FanProfile", profiles), ("FanPreference", preferences)):
            done, failed = load(putter, object_type, items, a.workers)
            print(f"{sport}: {object_type} {done} loaded, {len(failed)} failed")
            for f in failed[:5]:
                print("   ", f)
            failed_any = failed_any or bool(failed)
        removed = sum(putter.delete_fan(f) for f in sorted(stale))
        print(f"{sport}: removed {removed} profiles for stale fan_ids")
        if not failed_any:
            with open(os.path.join(local, "crosswalk.csv"), "w", newline="", encoding="utf-8") as f:
                # nosemgrep: python.lang.security.use-defusedcsv.use-defusedcsv -- writes record and fan IDs only, generated by this script
                w = csv.writer(f, lineterminator="\n")
                w.writerow(["record_id", "fan_id"])
                w.writerows(sorted(fan_of.items()))
        print(f"{sport}: done in {time.time() - start:.0f}s")
    return 1 if failed_any else 0


if __name__ == "__main__":
    sys.exit(main())
