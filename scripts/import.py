#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Bring your own fan exports into the Guidance, for one sport pack.

  python3 scripts/import.py --mapping my-data/mapping.json --check          # validate, write nothing
  python3 scripts/import.py --mapping my-data/mapping.json --out imported-data

The mapping file names your CSV exports and maps your column names onto the identity contract
(config/identity.json) and the preference, interaction, device and item formats. See
docs/DATA-CONTRACT.md and the worked example in examples/own-data/.

The check reports counts only: rows, missing required columns, how complete each field is, values
that cannot be standardised, duplicate record IDs and orphan references. It never prints a value
from your data, so the report is safe to share with a partner or paste into a ticket.

With --out it writes the folder layout the rest of the Guidance reads, under <out>/<sport>/:
entity-resolution/identity.csv, attributes.csv, preferences.csv, interactions.csv, devices.csv,
items.csv and heroes.json. Then run, with the same --data:

  python3 scripts/identity.py --sport <sport> --data imported-data
  python3 scripts/load_profiles.py --sport <sport> --data imported-data --recipient you@example.com
  python3 scripts/predictive.py load --sport <sport> --data imported-data

Test people: list up to three consenting colleagues by every email they use in your exports. Each becomes
one of the sport's three demo fans, so they are the only people any send segment can reach, and
the console shows them. Everyone else loads with is_demo_recipient=false and cannot be messaged by
any campaign this sample deploys.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract  # noqa: E402
from common import ROOT, SPORTS, load_pack  # noqa: E402

ATTRIBUTES = ["membership_status", "membership_tier", "member_since", "juniors", "games_this_season",
              "last_attended", "lifetime_spend", "app_user"]
SHAPES = {
    "preferences": {"columns": ["record_id", "channel", "purpose", "state", "source", "updated_at"],
                    "required": ["record_id", "channel", "purpose", "state", "updated_at"]},
    "interactions": {"columns": ["record_id", "item_id", "event_type", "timestamp"], "required": ["record_id", "item_id", "event_type", "timestamp"]},
    "devices": {"columns": ["device_id", "record_id", "platform", "token", "is_demo_device"], "required": ["device_id", "record_id", "platform", "token"]},
    "items": {"columns": ["item_id", "category", "name", "sport", "club", "venue"], "required": ["item_id", "category", "name"]},
}
ALLOWED = {
    "channel": {"email", "sms", "push"}, "purpose": {"marketing", "partner_offers"},
    "state": {"opted_in", "opted_out"}, "event_type": {"view", "purchase", "attend"},
    "platform": {"APNS", "APNS_SANDBOX", "GCM", "BAIDU", "ADM"},
}
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Report:
    """Counts only. Every message names a file, a column and a number, never a value."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.stats: dict[str, dict] = {}

    def error(self, text: str) -> None:
        self.errors.append(text)

    def warn(self, text: str) -> None:
        self.warnings.append(text)

    def as_dict(self) -> dict:
        return {"ok": not self.errors, "errors": self.errors, "warnings": self.warnings, "stats": self.stats}


def read(path: str) -> tuple[list[str], list[dict]]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def resolve(base: str, path: str) -> str:
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))


def remap(rows: list[dict], columns: dict[str, str]) -> list[dict]:
    """Rename your columns to the contract's names. Unmapped contract columns stay empty."""
    return [{ours: (row.get(theirs) or "").strip() for ours, theirs in columns.items()} for row in rows]


def map_source(name: str, spec: dict, base: str, rules: dict, report: Report) -> list[dict]:
    """One source system's export as identity records plus attributes, in contract column names."""
    path = resolve(base, spec["file"])
    if not os.path.exists(path):
        report.error(f"{name}: file not found: {spec['file']}")
        return []
    header, rows = read(path)
    columns = spec.get("columns", {})
    for ours, theirs in columns.items():
        if theirs not in header:
            report.error(f"{name}: mapped column '{theirs}' (for {ours}) is not in the file header")
    known = set(contract.columns(rules)) | set(ATTRIBUTES) | {"club"}
    for ours in columns:
        if ours not in known:
            report.error(f"{name}: '{ours}' is not a contract, attribute or club column")
    if report.errors:
        return []
    prefix = spec.get("recordIdPrefix", f"{name[:3].upper()}-")
    out = []
    for row in remap(rows, columns):
        row["source_system"] = name
        if row.get("record_id") and not row["record_id"].startswith(prefix):
            row["record_id"] = f"{prefix}{row['record_id']}"
        out.append(row)
    return out


def check_identity(records: list[dict], rules: dict, report: Report, sources: list[str]) -> None:
    """Required fields, field completeness, values that cannot be standardised, duplicate IDs."""
    fields = {f["name"]: f for f in rules["fields"]}
    keys_in_rules = {k for r in rules["rules"] for k in r["matchingKeys"]}
    ids = Counter(r.get("record_id", "") for r in records)
    dupes = sum(n - 1 for i, n in ids.items() if i and n > 1)
    if dupes:
        report.error(f"identity: {dupes} duplicate record_id values across the exports")
    stats: dict[str, dict] = {}
    for name, field in fields.items():
        present = sum(1 for r in records if r.get(name))
        bad = 0
        if field["type"] == "DATE":
            bad = sum(1 for r in records if r.get(name) and not contract.iso_date(r[name], rules["standardise"]["dateFormats"]))
        elif field["type"] == "EMAIL_ADDRESS":
            bad = sum(1 for r in records if r.get(name) and not EMAIL.match(r[name]))
        elif field["type"] == "PHONE_NUMBER":
            bad = sum(1 for r in records if r.get(name) and len(contract.e164(r[name], rules["standardise"]["defaultCountryCode"])) < 9)
        share = present / len(records) if records else 0
        stats[name] = {"present": present, "complete": round(share, 3), "unreadable": bad}
        if field.get("required") and present < len(records):
            report.error(f"identity: {len(records) - present} records have no {name}, which is required")
        if bad:
            report.warn(f"identity: {bad} {name} values cannot be standardised and will not match")
        if name in keys_in_rules and records and share < 0.7:
            report.warn(f"identity: {name} is {share:.0%} complete; rules that use it will match few records")
    per_system = Counter(r["source_system"] for r in records)
    for system in per_system:
        if system not in sources:
            report.error(f"identity: source system '{system}' is not in config/identity.json sourceSystems")
    # Records that no rule can ever match: every key of every rule is empty.
    unmatchable = sum(1 for r in records if not any(all(r.get(k) for k in rule["matchingKeys"]) for rule in rules["rules"]))
    if unmatchable:
        report.warn(f"identity: {unmatchable} records have no complete key for any rule; each will become a fan of its own")
    report.stats["identity"] = {"records": len(records), "by_system": dict(per_system), "fields": stats}


def map_shape(kind: str, spec: dict | None, base: str, report: Report, record_ids: set[str],
              prefix_of: dict[str, str]) -> list[dict]:
    """Preferences, interactions, devices or items, renamed and checked."""
    shape = SHAPES[kind]
    if not spec:
        report.warn(f"{kind}: not mapped; the Guidance runs without it" if kind != "preferences"
                    else "preferences: not mapped; every fan loads as opted out of every channel")
        return []
    path = resolve(base, spec["file"])
    if not os.path.exists(path):
        report.error(f"{kind}: file not found: {spec['file']}")
        return []
    header, rows = read(path)
    columns = spec.get("columns", {c: c for c in shape["columns"] if c in header})
    for ours, theirs in columns.items():
        if theirs not in header:
            report.error(f"{kind}: mapped column '{theirs}' (for {ours}) is not in the file header")
    for col in shape["required"]:
        if col not in columns:
            report.error(f"{kind}: required column {col} is not mapped")
    if any(e.startswith(kind) for e in report.errors):
        return []
    out = remap(rows, columns)
    values = spec.get("values", {})
    for row in out:
        for col, table in values.items():
            if row.get(col) in table:
                row[col] = table[row[col]]
        # Record IDs carry the source system's prefix, the same as in the identity file.
        system = spec.get("sourceSystem")
        if "record_id" in row and system and row["record_id"] and not row["record_id"].startswith(prefix_of[system]):
            row["record_id"] = f"{prefix_of[system]}{row['record_id']}"
        if kind == "preferences" and not row.get("source") and system:
            row["source"] = system
    counts = {"rows": len(out)}
    for col, allowed in ALLOWED.items():
        if col in columns:
            bad = sum(1 for r in out if r.get(col) not in allowed)
            if bad:
                report.error(f"{kind}: {bad} rows have a {col} outside {sorted(allowed)}; map them with \"values\"")
    for col in ("updated_at", "timestamp"):
        if col in columns:
            bad = sum(1 for r in out if not TIMESTAMP.match(r.get(col, "")))
            if bad:
                report.error(f"{kind}: {bad} rows have a {col} that is not YYYY-MM-DDTHH:MM:SSZ")
    if "record_id" in columns:
        orphans = sum(1 for r in out if r.get("record_id") not in record_ids)
        counts["orphans"] = orphans
        if orphans:
            report.warn(f"{kind}: {orphans} rows name a record_id that is not in any identity export; they are dropped")
            out = [r for r in out if r.get("record_id") in record_ids]
    report.stats.setdefault(kind, []).append({"file": os.path.basename(path), **counts})
    return out


def demo_fans(mapping: dict, records: list[dict], pack: dict, report: Report) -> list[dict]:
    """Your test people become the sport's demo fans, in the pack's hero order."""
    wanted = mapping.get("testPeople", [])
    if len(wanted) > len(pack["heroes"]):
        report.error(f"testPeople: at most {len(pack['heroes'])} for this sport pack")
        return []
    heroes = []
    for number, person in enumerate(wanted, start=1):
        # List every address the person uses across your systems, so all their records are known.
        emails = {e.strip().lower() for e in person.get("emails", [person.get("email", "")]) if e.strip()}
        ids = sorted(r["record_id"] for r in records if (r.get("email") or "").lower() in emails)
        if not ids:
            report.error(f"testPeople[{number - 1}]: no record has any of those email addresses")
            continue
        heroes.append({"hero": number, "first": person.get("first", "Test"), "last": person.get("last", f"Person {number}"),
                       "scenario": person.get("scenario", "Consenting test person"), "record_ids": ids,
                       "placeholder_email": f"hero{number}.{pack['id']}@example.com"})
    if len(heroes) < len(pack["heroes"]):
        report.warn(f"testPeople: {len(heroes)} of {len(pack['heroes'])} demo fans mapped; journeys without one have no one to send to")
    report.stats["test_people"] = len(heroes)
    return heroes


def write(path: str, rows: list[dict], columns: list[str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(mapping_path: str, out: str | None) -> Report:
    report = Report()
    with open(mapping_path, encoding="utf-8") as handle:
        mapping = json.load(handle)
    base = os.path.dirname(os.path.abspath(mapping_path))
    sport = mapping.get("sport")
    if sport not in SPORTS:
        report.error(f"sport must be one of {SPORTS}; add your own pack under sports/ first")
        return report
    rules = contract.load()
    pack = load_pack(sport)
    records: list[dict] = []
    prefix_of = {}
    for name, spec in mapping.get("sources", {}).items():
        if name not in rules["sourceSystems"]:
            report.error(f"sources: '{name}' is not in config/identity.json sourceSystems")
            continue
        prefix_of[name] = spec.get("recordIdPrefix", f"{name[:3].upper()}-")
        records += map_source(name, spec, base, rules, report)
    if not records:
        report.error("sources: no identity records were read")
        return report
    check_identity(records, rules, report, rules["sourceSystems"])
    ids = {r["record_id"] for r in records}
    extra = {}
    for kind in SHAPES:
        # Each kind can come from one export or several (a list), for example preferences from
        # membership and from the app.
        specs = mapping.get(kind)
        specs = specs if isinstance(specs, list) else [specs]
        extra[kind] = [row for spec in specs for row in map_shape(kind, spec, base, report, ids, prefix_of)]
    heroes = demo_fans(mapping, records, pack, report)
    if out is None or report.errors:
        return report
    target = os.path.join(os.path.abspath(out), sport)
    if os.path.commonpath([target, ROOT]) == ROOT and not os.path.basename(os.path.abspath(out)) in ("imported-data", "my-data"):
        report.error("--out inside the repository must be imported-data or my-data, which git ignores")
        return report
    write(os.path.join(target, "entity-resolution", "identity.csv"), records, contract.columns(rules))
    write(os.path.join(target, "attributes.csv"), records, ["record_id", *ATTRIBUTES])
    for system in sorted({r["source_system"] for r in records}):
        write(os.path.join(target, "sources", f"{system}.csv"), [r for r in records if r["source_system"] == system],
              ["record_id", "first_name", "last_name", "email", "phone", "postcode", "club"])
    for kind, rows in extra.items():
        if kind == "items":
            rows = [{**r, "sport": r.get("sport") or sport} for r in rows]
        if kind == "devices":
            # Only the push journey's demo fan has a demo device, as with the synthetic data. The
            # push worker considers no other device, and still sends nothing unless enabled.
            push_hero = next((h for h in heroes if h["hero"] == pack["journeys"]["push"]["hero"]), None)
            hero_ids = set(push_hero["record_ids"]) if push_hero else set()
            rows = [{**r, "is_demo_device": "true" if r["record_id"] in hero_ids else "false"} for r in rows]
        write(os.path.join(target, f"{kind}.csv"), rows, SHAPES[kind]["columns"])
    with open(os.path.join(target, "heroes.json"), "w", encoding="utf-8") as handle:
        json.dump(heroes, handle, indent=2)
    report.stats["written_to"] = target
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mapping", required=True, help="your mapping file (see examples/own-data/mapping.json)")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="validate only; write nothing")
    group.add_argument("--out", help="folder to write the imported data to, for example imported-data")
    args = ap.parse_args()
    report = run(args.mapping, None if args.check else args.out)
    print(json.dumps(report.as_dict(), indent=2))
    return 0 if report.as_dict()["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
