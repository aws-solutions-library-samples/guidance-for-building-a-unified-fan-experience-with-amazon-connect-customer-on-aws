#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Inspect or explicitly activate a sport's scheduled or event-triggered email journey.

Dry-run is the default and cannot send or ingest an event:

  python3 scripts/journey.py cricket scheduled --recipient you@example.com
  python3 scripts/journey.py rugby event --recipient you@example.com
  python3 scripts/journey.py all all --recipient you@example.com

Activation is deliberately awkward. Run it only after you review the dry-run output:

  python3 scripts/journey.py cricket scheduled --recipient you@example.com --send \\
    --confirm-send 'SEND cricket-winback'

An event journey starts its campaign, waits until the schedule has started, then ingests the event.
To retry an event journey whose campaign is already running, add --trigger-only.

The gate verifies that the journey's send segment holds exactly one profile and that it is
the expected plus-addressed demo fan. It then moves the dormant schedule and starts the
campaign. For an event journey it waits for Running, then ingests one synthetic FanEvent
for that demo fan.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DOMAIN, EMAIL, SPORTS, STACK_PREFIX, choose_sports, sports_in_outputs, hero_address, load_pack, plus_address, stack_outputs  # noqa: E402,F401

KINDS = ["scheduled", "event"]


def journey_for(sport: str, kind: str) -> dict:
    """Campaign, send segment, demo fan and required attributes for one email journey."""
    if kind not in KINDS:
        raise ValueError(f"unknown journey kind {kind!r}")
    j = load_pack(sport)["journeys"][kind]
    name = f"{sport}-{j['slug']}"
    required = {"sport": sport, "can_email_marketing": "true", "is_demo_recipient": "true", "hero": str(j["hero"])}
    for key, values in j.get("audience", {}).items():
        if len(values) == 1:
            required[key] = values[0]
    return {"sport": sport, "kind": kind, "campaign": name, "segment": f"{name}-send", "hero": str(j["hero"]),
            "required": required, "allowed": j.get("audience", {}), "config": j}


def confirmation_for(sport: str, kind: str) -> str:
    return f"SEND {journey_for(sport, kind)['campaign']}"


def confirmation_is_valid(value: str | None, sport: str, kind: str) -> bool:
    return value == confirmation_for(sport, kind)


def campaign_name_matches(actual: str, journey_name: str) -> bool:
    """Deployed campaigns are named <sport>-<slug>-v<content hash>, so a new email version is a new campaign."""
    return actual == journey_name or re.fullmatch(re.escape(journey_name) + r"-v[0-9a-f]{8}", actual) is not None


def find_campaign(client, instance_id: str, campaign_name: str) -> dict:
    paginator = client.get_paginator("list_campaigns")
    filters = {"instanceIdFilter": {"value": instance_id, "operator": "Eq"}}
    matches = [item for page in paginator.paginate(filters=filters)
               for item in page.get("campaignSummaryList", []) if campaign_name_matches(item.get("name", ""), campaign_name)]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one {campaign_name} campaign, found {len(matches)}")
    return matches[0]


def estimate_segment(client, domain: str, segment_name: str) -> int:
    definition = client.get_segment_definition(DomainName=domain, SegmentDefinitionName=segment_name)
    estimate_id = client.create_segment_estimate(DomainName=domain, SegmentQuery=definition["SegmentGroups"])["EstimateId"]
    for _ in range(30):
        result = client.get_segment_estimate(DomainName=domain, EstimateId=estimate_id)
        status = result.get("Status")
        if status in {"SUCCEEDED", "COMPLETE"}:
            return int(result["Estimate"])
        if status == "FAILED":
            raise RuntimeError(f"Segment estimate failed: {result.get('Message', 'no reason returned')}")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(2)
    raise TimeoutError(f"Segment estimate {estimate_id} did not complete in 60 seconds")


def verify_recipient(client, domain: str, recipient: str, journey: dict) -> tuple[str, dict]:
    target = hero_address(recipient, journey["sport"], journey["hero"])
    profiles = client.search_profiles(DomainName=domain, KeyName="_email", Values=[target], MaxResults=20).get("Items", [])
    if len(profiles) != 1:
        raise RuntimeError(f"Expected one profile for {target}, found {len(profiles)}")
    profile = profiles[0]
    attributes = profile.get("Attributes", {})
    mismatches = {key: {"expected": expected, "actual": attributes.get(key)}
                  for key, expected in journey["required"].items() if attributes.get(key) != expected}
    mismatches.update({key: {"expected": values, "actual": attributes.get(key)}
                       for key, values in journey["allowed"].items() if attributes.get(key) not in values})
    if mismatches:
        raise RuntimeError(f"The expected profile is not eligible for this journey: {mismatches}")
    if profile.get("EmailAddress") != target:
        raise RuntimeError("Customer Profiles returned a different email address than the lookup target")
    return target, profile


def iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def wait_for_running(client, campaign_id: str) -> None:
    for _ in range(60):
        state = client.get_campaign_state(id=campaign_id)["state"]
        if state in {"Running", "RUNNING"}:
            return
        if state in {"Failed", "FAILED"}:
            raise RuntimeError("Campaign entered Failed while waiting to ingest the event")
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(2)
    raise TimeoutError("Campaign did not reach Running within 120 seconds")


def fan_event(journey: dict, profile: dict, at: datetime) -> dict:
    """The one synthetic FanEvent that starts an event journey for the verified demo fan."""
    config = journey["config"]
    return {
        "event_id": f"{journey['campaign']}-{at.strftime('%Y%m%dT%H%M%SZ')}-{profile['ProfileId'][:8]}",
        "fan_id": profile["Attributes"]["fan_id"],
        "sport": journey["sport"],
        "event_type": config["eventType"],
        "item_id": config["sample"]["item_id"],
        "value": config["sample"]["value"],
        "occurred_at": iso(at),
    }


def put_fan_event(client, domain: str, journey: dict, profile: dict, at: datetime) -> str:
    event = fan_event(journey, profile, at)
    client.put_profile_object(DomainName=domain, ObjectTypeName="FanEvent", Object=json.dumps(event))
    return event["event_id"]


def window_open(campaign: dict, now: datetime) -> bool:
    """Whether a campaign's schedule has started. Running is not enough: an event handed to a
    Running campaign before its start time is rejected ("has not yet started") and is not retried."""
    start = campaign.get("schedule", {}).get("startTime")
    return bool(start) and start <= now


def wait_for_window(client, campaign_id: str, timeout_s: int = 600) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        found = client.describe_campaign(id=campaign_id)["campaign"]
        if window_open(found, datetime.now(timezone.utc)):
            time.sleep(15)  # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- margin after the start time
            return
        # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded poll of an asynchronous AWS job
        time.sleep(10)
    raise TimeoutError("Campaign schedule did not start within ten minutes")


def run(session, journey: dict, recipient: str, outputs: dict, send: bool, trigger_only: bool = False) -> dict:
    """Check one journey (and start it only with send=True). Returns what the checks found."""
    profiles = session.client("customer-profiles")
    campaigns = session.client("connectcampaignsv2")
    domain = outputs["CustomerProfilesDomain"]
    campaign = find_campaign(campaigns, outputs["ConnectInstanceId"], journey["campaign"])
    state = campaigns.get_campaign_state(id=campaign["id"])["state"]
    estimated = estimate_segment(profiles, domain, journey["segment"])
    target, profile = verify_recipient(profiles, domain, recipient, journey)

    print(f"[{journey['sport']} {journey['kind']}] campaign {campaign['name']} ({campaign['id']}), state {state}")
    print(f"  send segment {journey['segment']}: {estimated} profile(s); verified {target} ({profile['ProfileId']})")
    if estimated != 1:
        raise RuntimeError(f"Refusing to continue: send segment estimate is {estimated}, expected exactly 1")
    if trigger_only:
        # Ingest one more FanEvent into an event journey whose campaign is already Running and
        # whose window is open, for example to retry a send. Nothing is started or rescheduled.
        if journey["kind"] != "event":
            raise RuntimeError("--trigger-only applies to event journeys only")
        found = campaigns.describe_campaign(id=campaign["id"])["campaign"]
        if state not in {"Running", "RUNNING"} or not window_open(found, datetime.now(timezone.utc)):
            raise RuntimeError(f"Refusing to trigger: campaign is {state} and its window has not started")
        event_id = put_fan_event(profiles, domain, journey, profile, datetime.now(timezone.utc))
        print(f"  TRIGGERED: {event_id}; only {target} passed the gate. The event trigger allows one per fan per day.")
        return {"campaign": campaign["name"], "campaign_id": campaign["id"], "state": state, "send_estimate": estimated,
                "recipient": target, "started": False}
    if state in {"Running", "RUNNING"}:
        raise RuntimeError("Refusing to continue: campaign is already running")
    facts = {"campaign": campaign["name"], "campaign_id": campaign["id"], "state": state,
             "send_estimate": estimated, "recipient": target}
    if not send:
        print("  DRY RUN: no schedule changed, StartCampaign not called, no event ingested.")
        return facts

    start = datetime.now(timezone.utc) + timedelta(minutes=6)
    end = start + timedelta(hours=2)
    schedule = {"startTime": start, "endTime": end}
    if journey["kind"] == "scheduled":
        schedule["refreshFrequency"] = "PT1H"
    campaigns.update_campaign_schedule(id=campaign["id"], schedule=schedule)
    campaigns.start_campaign(id=campaign["id"])
    if journey["kind"] == "event":
        wait_for_running(campaigns, campaign["id"])
        print(f"  Waiting for the schedule to start at {iso(start)} before ingesting the event...", flush=True)
        wait_for_window(campaigns, campaign["id"])
        event_id = put_fan_event(profiles, domain, journey, profile, datetime.now(timezone.utc))
        print(f"  TRIGGERED: {event_id}; schedule {iso(start)} to {iso(end)}; only {target} passed the gate.")
    else:
        print(f"  STARTED: schedule {iso(start)} to {iso(end)}; only {target} passed the gate.")
    return {**facts, "started": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("sport", choices=[*SPORTS, "all"])
    parser.add_argument("kind", choices=[*KINDS, "all"])
    parser.add_argument("--recipient", required=True, help="base address you own, without plus addressing")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    parser.add_argument("--stack", default=f"{STACK_PREFIX}Engagement")
    parser.add_argument("--send", action="store_true", help="arm and start one journey after every safety check")
    parser.add_argument("--confirm-send", help="required with --send: the exact phrase for that journey")
    parser.add_argument("--trigger-only", action="store_true",
                        help="with --send: ingest one more event into an event journey that is already running")
    args = parser.parse_args()

    if not EMAIL.fullmatch(args.recipient):
        parser.error("--recipient must be a plain email address you own, without a '+'")
    sports = [args.sport] if args.sport != "all" else list(SPORTS)  # narrowed to deployed sports below
    kinds = KINDS if args.kind == "all" else [args.kind]
    if args.send:
        if len(sports) != 1 or len(kinds) != 1:
            parser.error("--send starts exactly one journey; name one sport and one kind")
        if not confirmation_is_valid(args.confirm_send, sports[0], kinds[0]):
            parser.error(f"--send requires --confirm-send {confirmation_for(sports[0], kinds[0])!r}")
    elif args.confirm_send or args.trigger_only:
        parser.error("--confirm-send is only valid with --send")

    import boto3

    session = boto3.Session(region_name=args.region)
    outputs = stack_outputs(session.client("cloudformation"), args.stack)
    sports = choose_sports(args.sport, sports_in_outputs(outputs))
    for sport in sports:
        for kind in kinds:
            run(session, journey_for(sport, kind), args.recipient, outputs, args.send, args.trigger_only)
    if not args.send:
        for sport in sports:
            for kind in kinds:
                print(f"To send {sport} {kind} after review: --send --confirm-send {confirmation_for(sport, kind)!r}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
