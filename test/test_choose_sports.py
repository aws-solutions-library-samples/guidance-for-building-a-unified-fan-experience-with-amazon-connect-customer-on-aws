# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Choosing sport packs: one sport, adding more later, and refusing a silent removal."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import common  # noqa: E402
import deploy  # noqa: E402


class ParseSportsTest(unittest.TestCase):
    def test_unset_means_no_choice(self):
        self.assertIsNone(common.parse_sports(None))
        self.assertIsNone(common.parse_sports(" "))

    def test_all_and_order(self):
        self.assertEqual(common.parse_sports("all"), common.SPORTS)
        self.assertEqual(common.parse_sports("football, cricket"), ["cricket", "football"])

    def test_unknown_sport_is_refused(self):
        with self.assertRaises(SystemExit):
            common.parse_sports("rugby,netball")

    def test_older_deployments_had_every_sport(self):
        self.assertEqual(common.sports_in_outputs({}), common.SPORTS)
        self.assertEqual(common.sports_in_outputs({"Sports": "rugby"}), ["rugby"])

    def test_all_means_deployed(self):
        self.assertEqual(common.choose_sports("all", ["rugby"]), ["rugby"])
        self.assertEqual(common.choose_sports("rugby", ["rugby", "cricket"]), ["rugby"])

    def test_an_undeployed_sport_is_refused_with_the_add_command(self):
        with self.assertRaises(SystemExit) as raised:
            common.choose_sports("cricket", ["rugby"])
        self.assertIn("FAN360_SPORTS=rugby,cricket", str(raised.exception))


class PlanSportsTest(unittest.TestCase):
    def test_new_deployment_gets_every_pack_or_the_choice(self):
        self.assertEqual(deploy.plan_sports(None, None, False), (common.SPORTS, common.SPORTS, []))
        self.assertEqual(deploy.plan_sports(["rugby"], None, False), (["rugby"], ["rugby"], []))

    def test_a_later_run_keeps_what_is_deployed(self):
        self.assertEqual(deploy.plan_sports(None, ["rugby"], False), (["rugby"], [], []))

    def test_adding_a_sport(self):
        self.assertEqual(deploy.plan_sports(["cricket", "rugby"], ["rugby"], False), (["cricket", "rugby"], ["cricket"], []))

    def test_removal_needs_the_flag(self):
        with self.assertRaises(SystemExit) as raised:
            deploy.plan_sports(["cricket"], ["rugby"], False)
        self.assertIn("--allow-removal", str(raised.exception))
        self.assertIn("FAN360_SPORTS=rugby,cricket", str(raised.exception))
        self.assertEqual(deploy.plan_sports(["cricket"], ["rugby"], True), (["cricket"], ["cricket"], ["rugby"]))


if __name__ == "__main__":
    unittest.main()
