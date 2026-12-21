# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import csv, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import load_profiles as lp  # noqa: E402


class StableFanIdTest(unittest.TestCase):
    def crosswalk(self, rows):
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
        w = csv.writer(f); w.writerow(["record_id", "fan_id"]); w.writerows(rows); f.close()
        return f.name

    def test_first_load_uses_match_ids(self):
        fan_of, stale = lp.assign_fan_ids("rugby", {"A": "m1", "B": "m1", "C": "m2"}, "/nonexistent")
        self.assertEqual(fan_of, {"A": "rugby-m1", "B": "rugby-m1", "C": "rugby-m2"})
        self.assertEqual(stale, set())

    def test_new_match_ids_keep_old_fan_ids(self):
        path = self.crosswalk([("A", "rugby-m1"), ("B", "rugby-m1"), ("C", "rugby-m2")])
        fan_of, stale = lp.assign_fan_ids("rugby", {"A": "x9", "B": "x9", "C": "y7"}, path)
        self.assertEqual(fan_of, {"A": "rugby-m1", "B": "rugby-m1", "C": "rugby-m2"})
        self.assertEqual(stale, set())

    def test_merge_keeps_one_id_and_retires_the_other(self):
        path = self.crosswalk([("A", "rugby-m1"), ("B", "rugby-m1"), ("C", "rugby-m2")])
        fan_of, stale = lp.assign_fan_ids("rugby", {"A": "z", "B": "z", "C": "z"}, path)
        self.assertEqual(set(fan_of.values()), {"rugby-m1"})
        self.assertEqual(stale, {"rugby-m2"})

    def test_split_gives_the_new_group_a_new_id(self):
        path = self.crosswalk([("A", "rugby-m1"), ("B", "rugby-m1"), ("C", "rugby-m1")])
        fan_of, stale = lp.assign_fan_ids("rugby", {"A": "p", "B": "p", "C": "q"}, path)
        self.assertEqual(fan_of["A"], "rugby-m1")
        self.assertEqual(fan_of["C"], "rugby-q")
        self.assertEqual(stale, set())

    def test_a_new_id_never_collides_with_a_reused_one(self):
        # Group x keeps rugby-m2 by majority; group m2 (a split) must not mint rugby-m2 as well.
        path = self.crosswalk([("A", "rugby-m2"), ("B", "rugby-m2"), ("C", "rugby-m2"), ("D", "rugby-m2")])
        fan_of, _ = lp.assign_fan_ids("rugby", {"A": "x", "B": "x", "C": "x", "D": "m2"}, path)
        self.assertEqual(fan_of["A"], "rugby-m2")
        self.assertNotEqual(fan_of["D"], "rugby-m2")
        self.assertEqual(len(set(fan_of.values())), 2)

    def test_every_match_group_is_one_fan(self):
        import random
        rng = random.Random(7)
        previous = {f"R{i}": f"rugby-{rng.choice('abcdefgh')}" for i in range(200)}
        mids = {f"R{i}": rng.choice("abcdefghij") for i in range(200)}
        path = self.crosswalk(sorted(previous.items()))
        fan_of, _ = lp.assign_fan_ids("rugby", mids, path)
        self.assertEqual(len(set(fan_of.values())), len(set(mids.values())))


if __name__ == "__main__":
    unittest.main()
