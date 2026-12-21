#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""How well did matching work? A report you can read without a truth file.

  python3 scripts/match_report.py --sport cricket --data imported-data
  python3 scripts/match_report.py --sport cricket --data imported-data --review 20 --reveal

Reads the Entity Resolution output that scripts/identity.py downloaded and the identity file it
was built from, then reports:

  * how many source records became how many fans, and the duplicates resolved
  * match-group sizes, and which rule joined each group
  * fans per system: how many people each system knows that no other system does
  * groups worth a look: very large groups, or groups whose records hold clearly different surnames
    or dates of birth (a sign that a rule is too loose and merged two people). A typo is not flagged.
  * likely splits: separate groups that share every key of a rule, usually one person whose records
    an earlier rule matched before a later rule could join the rest
  * a review sample of groups, with names, emails and dates masked unless you pass --reveal

Run it after every rule change in config/identity.json, before loading profiles. The synthetic
data also has a truth file; scripts/identity.py scores against it and prints both.
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import random
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract  # noqa: E402
from common import ROOT, SPORTS  # noqa: E402

LARGE_GROUP = 6


def mask(value: str, field: str) -> str:
    """Enough to compare records by eye, not enough to identify a person."""
    if not value:
        return ""
    if field == "email" and "@" in value:
        local, domain = value.split("@", 1)
        return f"{local[:1]}***@{domain}"
    if field == "phone":
        return f"***{value[-3:]}"
    if field == "date_of_birth":
        return f"{value[:4]}-**-**" if len(value) >= 4 else "****"
    if field in ("first_name", "last_name"):
        return f"{value[:1]}{'*' * max(len(value) - 1, 1)}"
    return value


def distance(a: str, b: str) -> int:
    """Edit distance counting a swap of two neighbouring letters as one edit (a common typo),
    capped at 3: all the report needs is "close" or "far"."""
    if abs(len(a) - len(b)) > 2:
        return 3
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return min(d[-1][-1], 3)


def load_output(output_dir: str) -> dict[str, tuple[str, str]]:
    match: dict[str, tuple[str, str]] = {}
    for path in sorted(glob.glob(os.path.join(output_dir, "*.csv"))):
        with open(path, newline="", encoding="utf-8") as handle:
            for r in csv.DictReader(handle):
                match[r.get("record_id") or r.get("RecordId")] = (r["MatchID"], r.get("MatchRule", ""))
    return match


def report(local_dir: str, review: int = 10, reveal: bool = False, seed: str = "review") -> dict:
    rules = contract.load()
    output_dir = os.path.join(local_dir, "entity-resolution", "output")
    match = load_output(output_dir)
    if not match:
        raise SystemExit(f"No Entity Resolution output in {output_dir}; run scripts/identity.py first")
    with open(os.path.join(local_dir, "entity-resolution", "identity.csv"), newline="", encoding="utf-8") as handle:
        records = {r["record_id"]: contract.standardise(r, rules) for r in csv.DictReader(handle)}
    missing = sorted(set(records) - set(match))
    groups: dict[str, list[str]] = defaultdict(list)
    for rid, (mid, _) in match.items():
        if rid in records:
            groups[mid].append(rid)

    sizes = Counter(len(g) for g in groups.values())
    rule_of_group = {mid: Counter(match[r][1] for r in rids).most_common(1)[0][0] for mid, rids in groups.items()}
    joined_by = Counter(rule_of_group[mid] for mid, rids in groups.items() if len(rids) > 1)
    records_by_rule = Counter(rule for _, rule in match.values())

    systems_of = {mid: {records[r]["source_system"] for r in rids} for mid, rids in groups.items()}
    only_in = Counter(next(iter(s)) for s in systems_of.values() if len(s) == 1)
    in_many = sum(1 for s in systems_of.values() if len(s) > 1)

    def disagrees(rids: list[str], field: str) -> bool:
        """True when the records hold values too far apart to be one person's: a typo or a
        different case is not a disagreement, a different surname or birth date is."""
        values = sorted({records[r][field].lower() for r in rids if records[r].get(field)})
        return any(distance(a, b) > 2 for i, a in enumerate(values) for b in values[i + 1:])

    flags = []
    for mid, rids in groups.items():
        reasons = []
        if len(rids) >= LARGE_GROUP:
            reasons.append(f"{len(rids)} records")
        if disagrees(rids, "last_name"):
            reasons.append("surnames differ")
        if "date_of_birth" in records[rids[0]] and disagrees(rids, "date_of_birth"):
            reasons.append("dates of birth differ")
        if reasons:
            flags.append({"match_id": mid[:8], "records": len(rids), "rule": rule_of_group[mid], "why": reasons})
    flags.sort(key=lambda f: -f["records"])

    # Likely splits: two groups that share every key of some rule. The Simple rule type does not
    # offer a record that an earlier rule matched to later rules, so a fan matched on email in two
    # systems can stay apart from their third record that only phone or date of birth would join.
    splits = []
    for rule in rules["rules"]:
        by_key: dict[tuple, set[str]] = defaultdict(set)
        for mid, rids in groups.items():
            for r in rids:
                key = tuple(records[r].get(k, "") for k in rule["matchingKeys"])
                if all(key):
                    by_key[key].add(mid)
        for mids in by_key.values():
            if len(mids) > 1:
                splits.append({"rule": rule["name"], "groups": sorted(m[:8] for m in mids),
                               "records": sum(len(groups[m]) for m in mids)})
    seen_split: set[tuple] = set()
    splits = [x for x in splits if not (tuple(x["groups"]) in seen_split or seen_split.add(tuple(x["groups"])))]

    multi = [mid for mid, rids in groups.items() if len(rids) > 1]
    rng = random.Random(seed)  # nosec B311 # picks a reproducible review sample; not used for security
    sample = rng.sample(multi, min(review, len(multi)))
    shown = ["source_system", "first_name", "last_name", "email", "phone", "date_of_birth"]
    review_rows = [{
        "match_id": mid[:8], "rule": rule_of_group[mid],
        "records": [{f: (records[r].get(f, "") if reveal or f == "source_system" else mask(records[r].get(f, ""), f)) for f in shown}
                    for r in sorted(groups[mid], key=lambda r: records[r]["source_system"])],
    } for mid in sample]

    return {
        "source_records": len(records), "records_missing_from_output": len(missing),
        "fans": len(groups), "duplicates_resolved": len(records) - len(groups) - len(missing),
        "fans_in_more_than_one_system": in_many, "fans_only_in": dict(only_in),
        "group_sizes": {str(k): v for k, v in sorted(sizes.items())},
        "groups_joined_by_rule": dict(joined_by), "records_by_rule": dict(records_by_rule),
        "rules_in_order": [r["name"] for r in rules["rules"]],
        "groups_to_check": flags[:25], "groups_to_check_total": len(flags),
        "likely_splits": splits[:25], "likely_splits_total": len(splits),
        "review_sample": review_rows, "masked": not reveal,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=SPORTS, required=True)
    ap.add_argument("--data", default=os.path.join(ROOT, "generated-data"))
    ap.add_argument("--review", type=int, default=10, help="how many matched groups to sample for review")
    ap.add_argument("--reveal", action="store_true", help="show names, emails and dates in the sample unmasked")
    args = ap.parse_args()
    result = report(os.path.join(args.data, args.sport), args.review, args.reveal)
    print(json.dumps({"sport": args.sport, **result}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
