#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Send one preference change through the real-time path, the way a preference centre would.

  python3 scripts/preference.py --sport cricket --email fan@example.com --channel email --state opted_out
  python3 scripts/preference.py --sport cricket --fan-id cricket-16f7... --channel push --state opted_out --wait

Puts a "Fan Preference Changed" event on the deployment's preferences bus (source
fan360.preference-centre). A preference centre does the same with the IAM policy in the stack output
PreferenceCentrePolicyArn attached to its role. With --wait, the script polls the fan's profile until
the can_<channel>_<purpose> attribute changes and prints how long it took.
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
from common import DOMAIN, SPORTS, STACK_PREFIX, stack_outputs  # noqa: E402

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=SPORTS, required=True)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--email")
    who.add_argument("--fan-id")
    ap.add_argument("--channel", choices=["email", "sms", "push"], required=True)
    ap.add_argument("--purpose", choices=["marketing", "partner_offers"], default="marketing")
    ap.add_argument("--state", choices=["opted_in", "opted_out"], required=True)
    ap.add_argument("--wait", action="store_true", help="poll the profile until the attribute changes")
    a = ap.parse_args()
    if a.email and not EMAIL.fullmatch(a.email):
        ap.error("--email is not an email address")
    import boto3
    session = boto3.Session()
    identity = stack_outputs(session.client("cloudformation"), f"{STACK_PREFIX}Identity")
    events, profiles = session.client("events"), session.client("customer-profiles")
    now = datetime.now(timezone.utc)
    detail = {"sport": a.sport, "channel": a.channel, "purpose": a.purpose, "state": a.state,
              "updatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "preference-centre",
              **({"email": a.email} if a.email else {"fanId": a.fan_id})}
    started = time.monotonic()
    result = events.put_events(Entries=[{"EventBusName": identity["PreferenceBusName"], "Source": "fan360.preference-centre",
                                         "DetailType": "Fan Preference Changed", "Detail": json.dumps(detail)}])
    if result["FailedEntryCount"]:
        print(f"rejected: {result['Entries'][0].get('ErrorCode')}")
        return 1
    print(f"sent {a.channel} {a.purpose} {a.state} at {now:%H:%M:%S} UTC")
    if not a.wait:
        return 0
    attribute, want = f"can_{a.channel}_{a.purpose}", "true" if a.state == "opted_in" else "false"
    key, value = ("_email", a.email) if a.email else ("fan_id", a.fan_id)
    for _ in range(120):
        items = [i for i in profiles.search_profiles(DomainName=DOMAIN, KeyName=key, Values=[value]).get("Items", [])
                 if i.get("Attributes", {}).get("sport") == a.sport]
        if items and items[0]["Attributes"].get(attribute) == want:
            print(f"{attribute} = {want} on the profile after {time.monotonic() - started:.1f} s")
            return 0
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll for the change to land
        time.sleep(0.5)
    print(f"{attribute} did not change within a minute; check the dead-letter queue (PreferenceDeadLetterQueueUrl)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
