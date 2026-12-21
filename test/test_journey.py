# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import json
import os
import sys
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import journey  # noqa: E402


class JourneySafetyTest(unittest.TestCase):
    def test_demo_address_is_sport_and_hero_specific(self):
        self.assertEqual(journey.hero_address("mike@example.com", "rugby", 2), "mike+rugby-hero2@example.com")

    def test_confirmation_is_exact_and_journey_specific(self):
        self.assertTrue(journey.confirmation_is_valid("SEND cricket-winback", "cricket", "scheduled"))
        self.assertFalse(journey.confirmation_is_valid("send cricket-winback", "cricket", "scheduled"))
        self.assertFalse(journey.confirmation_is_valid("SEND cricket-winback", "cricket", "event"))
        self.assertFalse(journey.confirmation_is_valid("SEND cricket-winback", "rugby", "scheduled"))
        self.assertTrue(journey.confirmation_is_valid("SEND football-basket", "football", "event"))
        self.assertFalse(journey.confirmation_is_valid(None, "cricket", "scheduled"))

    def test_every_send_gate_requires_preference_demo_flag_and_hero(self):
        for sport in journey.SPORTS:
            for kind in journey.KINDS:
                required = journey.journey_for(sport, kind)["required"]
                self.assertEqual(required["sport"], sport)
                self.assertEqual(required["can_email_marketing"], "true")
                self.assertEqual(required["is_demo_recipient"], "true")
                self.assertIn(required["hero"], {"1", "2"})

    def test_segment_estimate_accepts_succeeded_status(self):
        class Client:
            def get_segment_definition(self, **_kwargs):
                return {"SegmentGroups": {"Groups": [], "Include": "ALL"}}

            def create_segment_estimate(self, **_kwargs):
                return {"EstimateId": "estimate-1"}

            def get_segment_estimate(self, **_kwargs):
                return {"Status": "SUCCEEDED", "Estimate": "1"}

        self.assertEqual(journey.estimate_segment(Client(), "domain", "cricket-winback-send"), 1)

    def test_event_is_profile_linked_synthetic_and_matches_the_trigger(self):
        class Client:
            call = None

            def put_profile_object(self, **kwargs):
                self.call = kwargs

        at = datetime(2026, 11, 2, 3, 0, tzinfo=timezone.utc)
        profile = {"ProfileId": "1234567890abcdef", "Attributes": {"fan_id": "rugby-fan-1"}}
        for sport, event_type in (("cricket", "match_abandoned"), ("rugby", "home_win"), ("football", "basket_abandoned")):
            client = Client()
            event_id = journey.put_fan_event(client, "domain", journey.journey_for(sport, "event"), profile, at)
            event = json.loads(client.call["Object"])
            self.assertEqual(client.call["ObjectTypeName"], "FanEvent")
            self.assertEqual(event["fan_id"], "rugby-fan-1")
            self.assertEqual(event["sport"], sport)
            self.assertEqual(event["event_type"], event_type)
            self.assertTrue(event_id.endswith("-20261102T030000Z-12345678"))


class CampaignNameTest(unittest.TestCase):
    def test_versioned_names_match_only_their_own_journey(self):
        self.assertTrue(journey.campaign_name_matches("cricket-rainout-v3bf91657", "cricket-rainout"))
        self.assertTrue(journey.campaign_name_matches("cricket-rainout", "cricket-rainout"))
        self.assertFalse(journey.campaign_name_matches("cricket-rainout-send", "cricket-rainout"))
        self.assertFalse(journey.campaign_name_matches("cricket-rainout-v3bf9", "cricket-rainout"))
        self.assertFalse(journey.campaign_name_matches("cricket-winback-v3bf91657", "cricket-rainout"))


class WindowTest(unittest.TestCase):
    def test_running_is_not_enough_the_schedule_must_have_started(self):
        now = datetime(2026, 11, 10, 0, 5, tzinfo=timezone.utc)
        later = {"schedule": {"startTime": datetime(2026, 11, 10, 0, 11, tzinfo=timezone.utc)}}
        earlier = {"schedule": {"startTime": datetime(2026, 11, 10, 0, 1, tzinfo=timezone.utc)}}
        self.assertFalse(journey.window_open(later, now), "an event before the start time is rejected by the service")
        self.assertTrue(journey.window_open(earlier, now))
        self.assertFalse(journey.window_open({}, now))


if __name__ == "__main__":
    unittest.main()
