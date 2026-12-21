# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The own-data path: the identity contract, the importer, the match report and dates of birth.

Standard library only; no AWS calls.
"""

import csv
import json
import os
import shutil
import subprocess  # nosec B404 # runs this repository's scripts with sys.executable
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import contract  # noqa: E402
import match_report  # noqa: E402
from common import SPORTS, load_pack  # noqa: E402

EXAMPLE = os.path.join(ROOT, "examples", "own-data", "mapping.json")
IMPORT = os.path.join(ROOT, "scripts", "import.py")


def run_import(mapping, *args):
    out = subprocess.run([sys.executable, IMPORT, "--mapping", mapping, *args], capture_output=True, text=True)  # nosec B603 # fixed argument list, no shell
    return out.returncode, json.loads(out.stdout)


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def waterfall(records, rules):
    """The Simple rule type, offline: each rule groups the records no earlier rule matched."""
    match, n = {}, 0
    left = list(records)
    for rule in rules:
        groups = {}
        for r in left:
            key = tuple(r[k] for k in rule["matchingKeys"])
            if all(key):
                groups.setdefault(key, []).append(r)
        for members in groups.values():
            if len(members) > 1:
                n += 1
                for r in members:
                    match[r["record_id"]] = (f"m{n}", rule["name"])
        left = [r for r in left if r["record_id"] not in match]
    for r in left:
        n += 1
        match[r["record_id"]] = (f"m{n}", "NoRule")
    return match


class ContractTest(unittest.TestCase):
    def test_contract_has_a_date_of_birth_rule_that_needs_the_full_name(self):
        rules = contract.load()
        dob = next(r for r in rules["rules"] if "date_of_birth" in r["matchingKeys"])
        self.assertEqual(set(dob["matchingKeys"]), {"first_name", "last_name", "date_of_birth"})
        field = next(f for f in rules["fields"] if f["name"] == "date_of_birth")
        self.assertEqual(field["type"], "DATE")
        self.assertTrue(field["hashOutput"], "date of birth must leave Entity Resolution hashed")

    def test_every_source_date_format_becomes_iso(self):
        formats = contract.load()["standardise"]["dateFormats"]
        for value in ("1962-12-26", "26/12/1962", "26 Dec 1962", " 26  Dec 1962 "):
            self.assertEqual(contract.iso_date(value, formats), "1962-12-26", value)
        self.assertEqual(contract.iso_date("12/26/1962", formats), "", "an unknown format is not guessed")

    def test_standardise_follows_the_contract(self):
        out = contract.standardise({"record_id": "A", "source_system": "app", "first_name": " Ava ", "last_name": "King",
                                    "email": "A@EXAMPLE.COM", "phone": "+1 950 555 0142", "date_of_birth": "26 Dec 1962",
                                    "postcode": "9101", "club": "not in the contract"})
        self.assertEqual(out, {"record_id": "A", "source_system": "app", "first_name": "Ava", "last_name": "King",
                               "email": "a@example.com", "phone": "+19505550142", "date_of_birth": "1962-12-26", "postcode": "9101"})
        self.assertEqual(contract.e164("+61 2 5550 1234"), "+61255501234", "an international number keeps its code")


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_the_example_passes_the_check_and_writes_nothing(self):
        code, report = run_import(EXAMPLE, "--check")
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["stats"]["identity"]["records"], 13)
        self.assertEqual(report["stats"]["test_people"], 3)
        self.assertNotIn("written_to", report["stats"])

    def test_the_report_never_contains_a_value_from_the_exports(self):
        _, report = run_import(EXAMPLE, "--check")
        text = json.dumps(report)
        for path in os.listdir(os.path.join(ROOT, "examples", "own-data", "exports")):
            for row in rows(os.path.join(ROOT, "examples", "own-data", "exports", path)):
                for value in row.values():
                    if value and len(value) > 3 and not value.isdigit() and value not in ("email", "push", "marketing", "view",
                                                                                          "purchase", "fixture", "membership"):
                        self.assertNotIn(value, text, f"{path}: a value reached the report")

    def test_import_writes_the_layout_the_loaders_read(self):
        out = os.path.join(self.tmp, "imported-data")
        code, report = run_import(EXAMPLE, "--out", out)
        self.assertEqual(code, 0, report["errors"])
        base = os.path.join(out, "cricket")
        for name in ("entity-resolution/identity.csv", "attributes.csv", "preferences.csv", "interactions.csv",
                     "devices.csv", "items.csv", "heroes.json"):
            self.assertTrue(os.path.exists(os.path.join(base, name)), name)
        identity = rows(os.path.join(base, "entity-resolution", "identity.csv"))
        self.assertEqual(list(identity[0]), contract.columns())
        ids = {r["record_id"] for r in identity}
        self.assertEqual(len(ids), len(identity), "record IDs stay unique across systems")
        prefs = rows(os.path.join(base, "preferences.csv"))
        self.assertEqual({p["state"] for p in prefs}, {"opted_in", "opted_out"}, "consent codes were mapped")
        self.assertTrue(all(p["record_id"] in ids for p in prefs))
        heroes = load_json(os.path.join(base, "heroes.json"))
        self.assertEqual([h["hero"] for h in heroes], [1, 2, 3])
        self.assertEqual(len(heroes[1]["record_ids"]), 3, "every address a test person uses finds their records")
        devices = rows(os.path.join(base, "devices.csv"))
        push_hero = load_pack("cricket")["journeys"]["push"]["hero"]
        demo = [d for d in devices if d["is_demo_device"] == "true"]
        self.assertTrue(all(d["record_id"] in heroes[push_hero - 1]["record_ids"] for d in demo))
        self.assertEqual(len(demo), 1, "only the push journey's demo fan has a demo device")

    def test_only_the_name_and_birth_date_rule_joins_a_fan_who_changed_every_contact(self):
        out = os.path.join(self.tmp, "imported-data")
        run_import(EXAMPLE, "--out", out)
        rules = contract.load()
        records = [contract.standardise(r, rules) for r in rows(os.path.join(out, "cricket", "entity-resolution", "identity.csv"))]
        match = waterfall(records, rules["rules"])
        jordan = ["APP-A-9002", "MEM-M-503", "TIC-10003"]
        self.assertEqual(len({match[r][0] for r in jordan}), 1, "Jordan's three records are one fan")
        self.assertEqual({match[r][1] for r in jordan}, {"SameNameAndBirthDate"})
        without = waterfall(records, [r for r in rules["rules"] if "date_of_birth" not in r["matchingKeys"]])
        self.assertEqual(len({without[r][0] for r in jordan}), 3, "without the rule Jordan is three fans")
        # A different Sam Okoye born on a different date never joins on name alone.
        self.assertNotEqual(match["TIC-10002"][1], "SameNameAndBirthDate")

    def test_problems_are_reported_without_writing(self):
        bad = load_json(EXAMPLE)
        bad["sources"]["ticketing"]["columns"]["email"] = "NoSuchColumn"
        bad["preferences"][0]["values"] = {}
        path = os.path.join(self.tmp, "mapping.json")
        shutil.copytree(os.path.join(ROOT, "examples", "own-data", "exports"), os.path.join(self.tmp, "exports"))
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(bad, handle)
        code, report = run_import(path, "--out", os.path.join(self.tmp, "imported-data"))
        self.assertEqual(code, 1)
        self.assertTrue(any("NoSuchColumn" in e for e in report["errors"]))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "imported-data")))

    def test_output_inside_the_repository_must_be_an_ignored_folder(self):
        code, report = run_import(EXAMPLE, "--out", os.path.join(ROOT, "examples", "not-ignored"))
        self.assertEqual(code, 1)
        self.assertTrue(any("git ignores" in e for e in report["errors"]))
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as handle:
            ignored = handle.read().split()
        self.assertIn("imported-data/", ignored)


class ImportedProfilesTest(unittest.TestCase):
    """An imported data set loads end to end offline, and date of birth never reaches a profile."""

    def test_imported_fans_load_with_test_people_as_the_only_demo_recipients(self):
        import load_profiles
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "imported-data")
            run_import(EXAMPLE, "--out", out)
            base = os.path.join(out, "cricket")
            rules = contract.load()
            records = [contract.standardise(r, rules) for r in rows(os.path.join(base, "entity-resolution", "identity.csv"))]
            # Stand in for the Entity Resolution output with the offline waterfall.
            os.makedirs(os.path.join(base, "entity-resolution", "output"))
            with open(os.path.join(base, "entity-resolution", "output", "part-0000.csv"), "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["record_id", "MatchID", "MatchRule"])
                for rid, (mid, rule) in waterfall(records, rules["rules"]).items():
                    writer.writerow([rid, mid, rule])
            profiles, preferences, _, _ = load_profiles.build("cricket", base, "tester@example.com")
            # 13 records are 7 people. The Simple rule type leaves Riley as two fans: two of his
            # records match on email first, so his membership record, which shares only phone and
            # date of birth with them, is never compared again. The match report flags it.
            self.assertEqual(len(profiles), 8)
            report = match_report.report(base, review=0)
            self.assertEqual(report["likely_splits_total"], 1)
            self.assertIn(report["likely_splits"][0]["rule"], {"SamePhoneAndSurname", "SameNameAndBirthDate"})
            demo = [p for p in profiles if p["is_demo_recipient"] == "true"]
            self.assertEqual(sorted(p["hero"] for p in demo), ["1", "2", "3"])
            self.assertTrue(all(p["email"].startswith("tester+cricket-hero") for p in demo))
            self.assertTrue(all("example" in p.get("email", "") for p in profiles if p["is_demo_recipient"] == "false"))
            jordan = next(p for p in demo if p["hero"] == "2")
            self.assertEqual(jordan["source_record_ids"], "APP-A-9002|MEM-M-503|TIC-10003")
            for p in profiles:
                self.assertNotIn("date_of_birth", p)
                self.assertFalse(any("1975-11-14" in str(v) or "14/11/1975" in str(v) for v in p.values()))
            self.assertTrue(preferences)
        finally:
            shutil.rmtree(tmp)


class MatchReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = os.path.join(self.tmp, "cricket")
        os.makedirs(os.path.join(self.base, "entity-resolution", "output"))
        records = [
            ("TIC-1", "ticketing", "Ava", "Kingsley", "a@example.com", "", "1962-12-26", "m1", "SameEmail"),
            ("MEM-1", "membership", "Ava", "Kingsley", "a@example.com", "", "1962-12-26", "m1", "SameEmail"),
            ("APP-1", "app", "Ava", "Kingsley", "b@example.com", "", "26 Dec 1962", "m1", "SameNameAndBirthDate"),
            ("TIC-2", "ticketing", "Sam", "Okoye", "s@example.com", "", "1990-01-30", "m2", "SameEmail"),
            ("MEM-2", "membership", "Sam", "Patel", "s@example.com", "", "1971-05-02", "m2", "SameEmail"),
            ("TIC-3", "ticketing", "Lee", "Hall", "l@example.com", "", "", "m3", "NoRule"),
        ]
        cols = ["record_id", "source_system", "first_name", "last_name", "email", "phone", "date_of_birth", "postcode"]
        with open(os.path.join(self.base, "entity-resolution", "identity.csv"), "w", newline="", encoding="utf-8") as h:
            w = csv.writer(h)
            w.writerow(cols)
            for r in records:
                w.writerow([*r[:7], "9101"])
        with open(os.path.join(self.base, "entity-resolution", "output", "part-0000.csv"), "w", newline="", encoding="utf-8") as h:
            w = csv.writer(h)
            w.writerow(["record_id", "MatchID", "MatchRule"])
            for r in records:
                w.writerow([r[0], r[7], r[8]])

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_counts_rules_and_flags_a_likely_over_merge(self):
        out = match_report.report(self.base, review=5)
        self.assertEqual((out["source_records"], out["fans"], out["duplicates_resolved"]), (6, 3, 3))
        self.assertEqual(out["group_sizes"], {"1": 1, "2": 1, "3": 1})
        self.assertEqual(out["fans_only_in"], {"ticketing": 1})
        flagged = {f["match_id"]: f["why"] for f in out["groups_to_check"]}
        self.assertEqual(set(flagged), {"m2"}, "only the group with two different people is flagged")
        self.assertIn("surnames differ", flagged["m2"])
        self.assertIn("dates of birth differ", flagged["m2"])

    def test_the_review_sample_is_masked_unless_asked(self):
        out = match_report.report(self.base, review=5)
        text = json.dumps(out["review_sample"])
        for value in ("Kingsley", "a@example.com", "1962-12-26", "Okoye"):
            self.assertNotIn(value, text)
        self.assertIn("1962-**-**", text)
        revealed = json.dumps(match_report.report(self.base, review=5, reveal=True)["review_sample"])
        self.assertIn("Kingsley", revealed)


class GeneratedDateOfBirthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        subprocess.run([sys.executable, os.path.join(ROOT, "data-generator", "generate.py"), "--sport", "all", "--out", cls.tmp],  # nosec B603 # fixed argument list, no shell
                       check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_identity_file_follows_the_contract_and_dates_read_in_every_format(self):
        formats = contract.load()["standardise"]["dateFormats"]
        for sport in SPORTS:
            identity = rows(os.path.join(self.tmp, sport, "entity-resolution", "identity.csv"))
            self.assertEqual(list(identity[0]), contract.columns())
            dated = [r for r in identity if r["date_of_birth"]]
            self.assertGreater(len(dated), len(identity) / 2)
            self.assertTrue(all(contract.iso_date(r["date_of_birth"], formats) for r in dated))

    def test_each_sport_has_a_demo_fan_only_name_and_birth_date_can_join(self):
        rules = contract.load()
        for sport in SPORTS:
            pack = load_pack(sport)
            number = next(k + 1 for k, h in enumerate(pack["heroes"]) if h.get("identityDemo"))
            heroes = load_json(os.path.join(self.tmp, sport, "heroes.json"))
            ids = next(h["record_ids"] for h in heroes if h["hero"] == number)
            records = [contract.standardise(r, rules) for r in rows(os.path.join(self.tmp, sport, "entity-resolution", "identity.csv"))]
            mine = [r for r in records if r["record_id"] in ids]
            self.assertEqual(len({r["email"] for r in mine}), len(mine), f"{sport}: every email differs")
            self.assertLessEqual(sum(1 for r in mine if r["phone"]), 1, f"{sport}: no phone is shared")
            match = waterfall(records, rules["rules"])
            self.assertEqual(len({match[r][0] for r in ids}), 1, f"{sport}: the demo fan resolves to one fan")
            self.assertIn("SameNameAndBirthDate", {match[r][1] for r in ids})

    def test_name_and_birth_date_does_not_merge_different_people(self):
        rules = contract.load()
        for sport in SPORTS:
            truth = {r["record_id"]: r["person_id"] for r in rows(os.path.join(self.tmp, sport, "_truth", "truth.csv"))}
            records = [contract.standardise(r, rules) for r in rows(os.path.join(self.tmp, sport, "entity-resolution", "identity.csv"))]
            match = waterfall(records, rules["rules"])
            people = {}
            for rid, (mid, _) in match.items():
                people.setdefault(mid, set()).add(truth[rid])
            self.assertEqual(sum(1 for p in people.values() if len(p) > 1), 0, f"{sport}: a match group mixes people")


if __name__ == "__main__":
    unittest.main()
