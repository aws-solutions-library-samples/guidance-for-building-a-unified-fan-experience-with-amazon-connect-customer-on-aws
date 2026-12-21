# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every sport pack's journeys reach exactly one demo fan, and real audiences are not empty.

Runs offline: the generator's truth file stands in for Entity Resolution output, then the
real loader merges profiles and the test evaluates each segment's rules on them.
"""

import csv
import json
import os
import subprocess  # nosec B404 # runs this repository's scripts with sys.executable
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import common  # noqa: E402
import journey  # noqa: E402
import load_profiles  # noqa: E402
import push  # noqa: E402


def matches(profile, rules):
    return all(profile.get(key) in values for key, values in rules.items())


class SportPackJourneysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        subprocess.run([sys.executable, os.path.join(ROOT, "data-generator", "generate.py"), "--sport", "all",  # nosec B603 # fixed argument list, no shell
                        "--out", cls.tmp], check=True, capture_output=True)
        cls.profiles = {}
        for sport in common.SPORTS:
            base = os.path.join(cls.tmp, sport)
            with open(os.path.join(base, "_truth", "truth.csv"), newline="", encoding="utf-8") as handle:
                truth = list(csv.DictReader(handle))
            os.makedirs(os.path.join(base, "entity-resolution", "output"), exist_ok=True)
            with open(os.path.join(base, "entity-resolution", "output", "truth.csv"), "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["record_id", "MatchID"])
                writer.writerows((row["record_id"], row["person_id"]) for row in truth)
            cls.profiles[sport], *_ = load_profiles.build(sport, base, "you@example.com")

    def segments(self, sport):
        """(kind, business rules, send rules, hero) for each journey, as lib/journeys.ts builds them."""
        pack = common.load_pack(sport)
        for kind in ("scheduled", "event", "push"):
            j = pack["journeys"][kind]
            channel = "push" if kind == "push" else "email"
            business = {"sport": [sport], f"can_{channel}_marketing": ["true"], **j.get("audience", {})}
            send = {**business, "is_demo_recipient": ["true"], "hero": [str(j["hero"])]}
            yield kind, business, send, j["hero"]

    def test_each_send_segment_holds_exactly_its_hero(self):
        for sport in common.SPORTS:
            for kind, business, send, hero in self.segments(sport):
                with self.subTest(sport=sport, journey=kind):
                    reached = [p for p in self.profiles[sport] if matches(p, send)]
                    self.assertEqual([p["email"] for p in reached], [common.hero_address("you@example.com", sport, hero)])
                    real = [p for p in self.profiles[sport] if matches(p, business) and p["is_demo_recipient"] == "false"]
                    self.assertGreaterEqual(len(real), 10, "the business audience should show a real count")

    def test_default_data_clears_the_predictive_insights_minimum(self):
        # Minimum to train: 1,000 item interactions from 25 users with two or more each.
        for sport in common.SPORTS:
            with open(os.path.join(self.tmp, sport, "interactions.csv"), newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            with open(os.path.join(self.tmp, sport, "_truth", "truth.csv"), newline="", encoding="utf-8") as handle:
                person = {r["record_id"]: r["person_id"] for r in csv.DictReader(handle)}
            per_fan = {}
            for r in rows:
                per_fan[person[r["record_id"]]] = per_fan.get(person[r["record_id"]], 0) + 1
            self.assertGreaterEqual(len(rows), 1000, sport)
            self.assertGreaterEqual(sum(1 for n in per_fan.values() if n >= 2), 25, sport)

    def test_synthetic_fans_can_never_be_sent_to(self):
        for sport in common.SPORTS:
            others = [p for p in self.profiles[sport] if p["is_demo_recipient"] != "true"]
            self.assertTrue(all(p["email"].rsplit("@", 1)[1].startswith("example.") for p in others if p.get("email")))

    def test_push_demo_fan_has_the_only_demo_device(self):
        for sport in common.SPORTS:
            with open(os.path.join(self.tmp, sport, "devices.csv"), newline="", encoding="utf-8") as handle:
                demo = [d for d in csv.DictReader(handle) if d["is_demo_device"] == "true"]
            with open(os.path.join(self.tmp, sport, "heroes.json"), encoding="utf-8") as handle:
                hero3 = next(h for h in json.load(handle) if h["hero"] == 3)
            self.assertTrue(demo)
            self.assertTrue(all(d["record_id"] in hero3["record_ids"] for d in demo), sport)

    def test_controllers_derive_the_names_the_stack_creates(self):
        for sport in common.SPORTS:
            pack = common.load_pack(sport)
            scheduled = journey.journey_for(sport, "scheduled")
            self.assertEqual(scheduled["campaign"], f"{sport}-{pack['journeys']['scheduled']['slug']}")
            self.assertEqual(scheduled["segment"], f"{scheduled['campaign']}-send")
            self.assertEqual(push.push_journey(sport)["prefix"], f"segment-snapshots/{sport}-{pack['journeys']['push']['slug']}")


if __name__ == "__main__":
    unittest.main()
