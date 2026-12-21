# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import csv, os, re, shutil, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "data-generator"))
import generate  # noqa: E402

RESERVED_EMAIL = re.compile(r"@example\.(com|net|org)$", re.I)



def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()

class DataGeneratorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        cls.summary = generate.generate("rugby", 300, cls.out, "test", 10)
        rows = list(csv.reader(_read(os.path.join(cls.out, "rugby", "entity-resolution", "identity.csv")).splitlines()))
        cls.header, cls.rows = rows[0], rows[1:]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out)

    def test_only_reserved_email_domains(self):
        self.assertEqual([r[4] for r in self.rows if not RESERVED_EMAIL.search(r[4])], [])

    def test_only_fictional_phone_numbers(self):
        self.assertEqual([r[5] for r in self.rows if r[5] and "55501" not in re.sub(r"\D", "", r[5])], [])

    def test_entity_resolution_input_has_the_schema_header(self):
        # Entity Resolution matches schema field names against this header row, which follows
        # the identity contract in config/identity.json.
        import json
        with open(os.path.join(ROOT, "config", "identity.json"), encoding="utf-8") as handle:
            self.assertEqual(self.header, [f["name"] for f in json.load(handle)["fields"]])

    def test_entity_resolution_input_is_safe_csv(self):
        self.assertTrue(all(len(r) == len(self.header) for r in self.rows))
        self.assertTrue(all(len(r[0]) <= 38 for r in self.rows))  # Unique ID limit
        self.assertEqual(len({r[0] for r in self.rows}), len(self.rows))

    def test_duplicates_exist_for_entity_resolution_to_find(self):
        self.assertGreater(self.summary["source_records"], self.summary["fans"])

    def test_heroes_present_with_placeholder_addresses(self):
        import json
        heroes = json.loads(_read(os.path.join(self.out, "rugby", "heroes.json")))
        self.assertEqual(len(heroes), 3)
        self.assertTrue(all(RESERVED_EMAIL.search(h["placeholder_email"]) for h in heroes))

    def test_hero_records_share_an_email_so_they_always_merge(self):
        # Except the identity demo fan, whose emails all differ so that only the name and date of
        # birth rule can join them (test_own_data covers that fan).
        import json
        heroes = json.loads(_read(os.path.join(self.out, "rugby", "heroes.json")))
        with open(os.path.join(ROOT, "sports", "rugby.json"), encoding="utf-8") as handle:
            demo = {k + 1 for k, h in enumerate(json.load(handle)["heroes"]) if h.get("identityDemo")}
        by_id = {r[0]: r for r in self.rows}
        for h in heroes:
            if h["hero"] in demo:
                continue
            self.assertEqual(len({by_id[r][4].lower() for r in h["record_ids"]}), 1, h["first"])
            self.assertEqual({(by_id[r][2], by_id[r][3]) for r in h["record_ids"]}, {(h["first"], h["last"])})

    def test_hero_three_app_attributes_include_juniors(self):
        import json
        with open(os.path.join(self.out, "rugby", "heroes.json"), encoding="utf-8") as handle:
            hero_three = next(hero for hero in json.load(handle) if hero["hero"] == 3)
        with open(os.path.join(self.out, "rugby", "attributes.csv"), newline="", encoding="utf-8") as handle:
            attributes = {row["record_id"]: row for row in csv.DictReader(handle)}
        app_rows = [attributes[record_id] for record_id in hero_three["record_ids"] if record_id.startswith("APP-")]
        self.assertEqual(len(app_rows), 1)
        self.assertEqual(app_rows[0]["juniors"], "1")

    def test_device_tokens_are_invalid_and_only_hero_three_is_demo(self):
        with open(os.path.join(self.out, "rugby", "devices.csv"), newline="", encoding="utf-8") as handle:
            devices = list(csv.DictReader(handle))
        self.assertEqual(len(devices), self.summary["devices"])
        self.assertTrue(all(device["token"].startswith("invalid.rugby.") for device in devices))
        demo = [device for device in devices if device["is_demo_device"] == "true"]
        self.assertEqual(len(demo), 1)
        with open(os.path.join(self.out, "rugby", "heroes.json"), encoding="utf-8") as handle:
            import json
            hero_three = next(hero for hero in json.load(handle) if hero["hero"] == 3)
        self.assertIn(demo[0]["record_id"], hero_three["record_ids"])

    def test_deterministic(self):
        other = tempfile.mkdtemp()
        try:
            generate.generate("rugby", 300, other, "test", 10)
            a = _read(os.path.join(self.out, "rugby", "entity-resolution", "identity.csv"))
            b = _read(os.path.join(other, "rugby", "entity-resolution", "identity.csv"))
            self.assertEqual(a, b)
        finally:
            shutil.rmtree(other)


if __name__ == "__main__":
    unittest.main()
