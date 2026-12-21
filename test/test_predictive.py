# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import importlib.util
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, relative))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


predictive = load("predictive", "scripts/predictive.py")
push = load("push", "scripts/push.py")


class PredictiveDataTest(unittest.TestCase):
    def test_interactions_map_to_standard_web_analytics_shape(self):
        source = [{
            "record_id": "APP-000001",
            "item_id": "FIX-home-v-away",
            "event_type": "attend",
            "timestamp": "2026-01-02T03:04:05Z",
        }]
        transformed = predictive.transform(
            source,
            {"APP-000001": "cricket-fan-1"},
            {"cricket-fan-1": "0123456789abcdef0123456789abcdef"},
            "cricket",
        )
        self.assertEqual(len(transformed), 1)
        event = json.loads(transformed[0]["Object"])
        self.assertEqual(event["EventId"], "cricket-interaction-000001")
        self.assertEqual(event["EventType"], "attend")
        self.assertEqual(event["EventValue"], 3)
        self.assertEqual(event["Item"]["Id"], "FIX-home-v-away")
        self.assertEqual(event["User"]["ProfileId"], "0123456789abcdef0123456789abcdef")
        self.assertIsInstance(event["EventTimestamp"], int)

    def test_interaction_ids_are_unique_per_sport(self):
        source = [{"record_id": "APP-000001", "item_id": "X", "event_type": "view", "timestamp": "2026-01-02T03:04:05Z"}]
        args = ({"APP-000001": "f"}, {"f": "0123456789abcdef0123456789abcdef"})
        self.assertEqual(predictive.transform(source, *args, "rugby")[0]["Id"], "rugby-interaction-000001")
        self.assertEqual(predictive.transform(source, *args, "football")[0]["Id"], "football-interaction-000001")

    def test_deploy_orchestrator_looks_for_the_schema_the_stack_creates(self):
        deploy = load("deploy", "scripts/deploy.py")
        with open(os.path.join(ROOT, "lib", "push-channel.ts"), encoding="utf-8") as handle:
            self.assertIn(f"RecommenderSchemaName: '{deploy.SCHEMA}'", handle.read())
        self.assertEqual(predictive.RECOMMENDER, "fan-next-best")

    def test_batch_put_uses_the_sdk_when_it_supports_the_operation(self):
        class Client:
            calls = []

            def batch_put_profile_object(self, **kwargs):
                self.calls.append(kwargs)
                return {"Failed": []}

        client = Client()
        predictive.batch_put("FanDevice", [{"Id": str(i), "Object": "{}"} for i in range(25)], 2, client)
        self.assertEqual(sorted(len(c["Items"]) for c in client.calls), [5, 10, 10])
        self.assertTrue(all(c["ObjectTypeName"] == "FanDevice" for c in client.calls))

    def test_devices_link_to_fan_id_without_changing_invalid_token(self):
        source = [{
            "device_id": "cricket-app-1",
            "record_id": "APP-000001",
            "platform": "GCM",
            "token": "invalid.cricket.app-000001.token",
            "is_demo_device": "true",
        }]
        transformed = predictive.transform_devices(source, {"APP-000001": "cricket-fan-1"})
        device = json.loads(transformed[0]["Object"])
        self.assertEqual(device["fan_id"], "cricket-fan-1")
        self.assertNotIn("record_id", device)
        self.assertTrue(device["token"].startswith("invalid."))

    def test_snapshot_parser_finds_only_profile_id_fields(self):
        value = {
            "ProfileId": "0123456789abcdef0123456789abcdef",
            "nested": [{"profileId": "fedcba9876543210fedcba9876543210"}],
            "fan_id": "cricket-not-a-profile-id",
        }
        self.assertEqual(push.collect_profile_ids(value), {
            "0123456789abcdef0123456789abcdef",
            "fedcba9876543210fedcba9876543210",
        })


if __name__ == "__main__":
    unittest.main()
