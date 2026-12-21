#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Generate synthetic fan data for one or more sport packs.

Fictional people only. Standard library only, Python 3.9+. Seeded, so the same command
always produces the same files.

  python3 data-generator/generate.py --sport cricket
  python3 data-generator/generate.py --sport all --fans 500 --out generated-data

For each sport this writes, under <out>/<sport>/:

  sources/ticketing.csv, membership.csv, retail.csv, app.csv
      What each source system holds about a person, with that system's own quirks:
      nicknames, typos, an old email address, differently formatted phone numbers.
  entity-resolution/identity.csv
      One row per source record, the input AWS Entity Resolution reads (header row required).
      Columns follow config/identity.json. Dates of birth keep each system's own format.
      One demo fan per sport (identityDemo in the pack) has a different email in every system
      and a phone in one only, so only the name and date of birth rule can join them.
  attributes.csv
      What each source system knows beyond identity: membership status and tier,
      games attended, lifetime spend, app use. The profile loader merges these per fan.
  preferences.csv
      Channel and purpose preferences per source record (email, SMS, push).
  interactions.csv, items.csv
      Views, purchases and attendance, enough history for Predictive Insights.
  devices.csv
      Deterministic invalid push tokens. Only hero 3 is marked as the demo device.
  heroes.json
      The demonstration fans. Their placeholder addresses are swapped for the deployer's
      own address only when profiles are loaded, never in these files.
  _truth/truth.csv
      Which source records belong to the same person. Used locally to score Entity
      Resolution. Never uploaded.

Safety:
  * Emails use the reserved example.com, example.net and example.org domains (RFC 2606).
  * Phone numbers use the 555-0100 to 555-0199 range that NANP reserves for fiction.
  * Names come from short, self-authored lists.
"""

import argparse
import csv
import datetime as dt
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SPORTS = ["cricket", "rugby", "football"]
CONTRACT = os.path.join(ROOT, "config", "identity.json")
SOURCES = ["ticketing", "membership", "retail", "app"]

FIRST = [
    "Aaron", "Abigail", "Adam", "Aisha", "Alex", "Alice", "Amelia", "Andrew", "Anna", "Arjun", "Ava", "Ben",
    "Bella", "Caleb", "Charlotte", "Chloe", "Daniel", "David", "Diego", "Elena", "Eli", "Ella", "Emily",
    "Emma", "Ethan", "Fatima", "Finn", "Freya", "Gabriel", "Grace", "Hannah", "Harper", "Harry", "Hugo",
    "Isaac", "Isabella", "Isla", "Jack", "Jacob", "James", "Jasmine", "Jessica", "Jordan", "Joshua",
    "Kai", "Katherine", "Leo", "Liam", "Lily", "Lucas", "Lucy", "Maria", "Mason", "Matthew", "Maya",
    "Mia", "Michael", "Mila", "Nathan", "Nina", "Noah", "Oliver", "Olivia", "Omar", "Oscar", "Priya",
    "Rachel", "Robert", "Ruby", "Ryan", "Samuel", "Sarah", "Sofia", "Sophie", "Thomas", "Tom", "Victoria",
    "William", "Yusuf", "Zara", "Zoe",
]
NICKNAMES = {
    "Alexander": "Alex", "Andrew": "Andy", "Benjamin": "Ben", "Charlotte": "Charlie", "Daniel": "Dan",
    "David": "Dave", "Elizabeth": "Liz", "Jacob": "Jake", "James": "Jim", "Jessica": "Jess", "Joshua": "Josh",
    "Katherine": "Kate", "Matthew": "Matt", "Michael": "Mike", "Nathan": "Nate", "Robert": "Bob",
    "Samuel": "Sam", "Thomas": "Tom", "Victoria": "Vicky", "William": "Will", "Isabella": "Bella",
}
LAST = [
    "Adams", "Ahmed", "Allen", "Anderson", "Bailey", "Baker", "Bennett", "Brooks", "Brown", "Campbell",
    "Carter", "Chen", "Clarke", "Collins", "Cooper", "Davies", "Edwards", "Evans", "Fisher", "Fraser",
    "Garcia", "Gibson", "Graham", "Green", "Hall", "Harris", "Hughes", "Hunter", "Jackson", "Johnson",
    "Jones", "Kaur", "Kelly", "Khan", "Kim", "King", "Lee", "Lewis", "Lopez", "Martin", "Mitchell",
    "Moore", "Morgan", "Murphy", "Nguyen", "Novak", "Patel", "Perera", "Phillips", "Reid", "Roberts",
    "Robinson", "Rossi", "Russell", "Scott", "Sharma", "Silva", "Singh", "Smith", "Stewart", "Taylor",
    "Thompson", "Tran", "Turner", "Walker", "Wang", "Watson", "White", "Williams", "Wilson", "Wood",
    "Wright", "Young", "Zhang",
]
# NANP reserves 555-0100 to 555-0199 in every area code for fictional use.
AREA_CODES = [str(a) for a in range(201, 990) if a % 100 not in (0, 11) and a // 10 % 10 != 9]
DOMAINS = ["example.com", "example.net", "example.org"]
CHANNELS = ["email", "sms", "push"]
PURPOSES = ["marketing", "partner_offers"]


def load_pack(sport):
    with open(os.path.join(ROOT, "sports", f"{sport}.json"), encoding="utf-8") as f:
        return json.load(f)


class Phones:
    """Hands out unique fictional numbers, formatted per source system."""

    def __init__(self, rng):
        self.pool = [(a, f"{n:02d}") for a in AREA_CODES for n in range(100)]
        rng.shuffle(self.pool)

    def take(self):
        area, last = self.pool.pop()
        return f"+1{area}55501{last}"

    @staticmethod
    def styled(e164, style):
        area, rest = e164[2:5], e164[5:]
        return {
            "e164": e164,
            "dashed": f"{area}-{rest[:3]}-{rest[3:]}",
            "dotted": f"({area}) {rest[:3]}.{rest[3:]}",
            "spaced": f"+1 {area} {rest[:3]} {rest[3:]}",
        }[style]


def typo(word, rng):
    if len(word) < 4:
        return word
    i = rng.randrange(1, len(word) - 1)
    return word[:i] + word[i + 1] + word[i] + word[i + 2:]  # swap two neighbouring letters


def make_people(pack, fans, rng, phones):
    people = []
    used_emails = set()
    for i in range(fans):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        email = None
        n = 0
        while email is None or email in used_emails:
            n += 1
            email = f"{first}.{last}{rng.randrange(10, 9999) if n > 1 or rng.random() < 0.7 else ''}@{rng.choice(DOMAINS)}".lower()
        used_emails.add(email)
        club = rng.choice(pack["clubs"])
        people.append({
            "person_id": f"P{i + 1:05d}", "first": first, "last": last, "email": email,
            "phone": phones.take() if rng.random() < 0.85 else "", "club": club["id"],
            "postcode": club["postcode"], "juniors": rng.choice([0, 0, 0, 1, 2]),
            "membership": rng.choices(["active", "lapsed", "never"], [0.35, 0.2, 0.45])[0],
            "hero": None,
        })
    for k, hero in enumerate(pack["heroes"]):
        p = people[k]
        club = next(c for c in pack["clubs"] if c["id"] == hero["club"])
        p.update({
            "first": hero["first"], "last": hero["last"], "club": club["id"], "postcode": club["postcode"],
            "juniors": hero["juniors"], "membership": hero["membership"], "hero": k + 1,
            "email": f"hero{k + 1}.{pack['id']}@example.com",
        })
    return people


def source_records(pack, people, rng):
    """Each person appears in one to four systems; extra appearances carry realistic drift."""
    records, truth, counters = [], [], {s: 0 for s in SOURCES}
    for p in people:
        if p["hero"]:
            systems = list(pack["heroes"][p["hero"] - 1]["sources"])
        else:
            primary = rng.choices(SOURCES, [0.45, 0.2, 0.15, 0.2])[0]
            systems = [primary]
            if rng.random() < 0.12:
                systems += rng.sample([s for s in SOURCES if s != primary], rng.choice([1, 1, 2]))
            if p["membership"] != "never" and "membership" not in systems:
                systems.append("membership")
        for n, system in enumerate(systems):
            counters[system] += 1
            first, last, email, phone = p["first"], p["last"], p["email"], p["phone"]
            drift = []
            clean = (first, last)
            if n > 0:
                roll = rng.random()
                if roll < 0.25 and first in NICKNAMES.values() and rng.random() < 0.5:
                    full = [k for k, v in NICKNAMES.items() if v == first]
                    first = full[0] if full else first
                    drift.append("full_name")
                elif roll < 0.25 and first in NICKNAMES:
                    first = NICKNAMES[first]
                    drift.append("nickname")
                elif roll < 0.45:
                    last = typo(last, rng)
                    drift.append("typo")
                elif roll < 0.65 and phone:
                    old = f"{p['first']}{rng.randrange(100, 999)}@{rng.choice(DOMAINS)}".lower()
                    if p["hero"]:
                        # Hero fans demonstrate a clean merge, so their drift is always one the
                        # rules can resolve. Same random draws, so other fans are unaffected.
                        email = email.upper()
                        drift.append("email_case")
                    else:
                        email = old
                        drift.append("old_email")
                elif roll < 0.8:
                    email = email.upper()
                    drift.append("email_case")
            if p["hero"] and (first, last) != clean:
                # Hero fans are the demo's faces, so their name stays clean in every system.
                # The random draws above still happened, so no other fan changes.
                first, last = clean
                drift = [d for d in drift if d not in ("typo", "nickname", "full_name")]
            style = {"ticketing": "dashed", "membership": "e164", "retail": "dotted", "app": "spaced"}[system]
            record = {
                "record_id": f"{system[:3].upper()}-{counters[system]:06d}",
                "source_system": system, "first_name": first, "last_name": last, "email": email,
                "phone": Phones.styled(phone, style) if phone and (system != "retail" or rng.random() < 0.6) else "",
                "postcode": p["postcode"], "club": p["club"],
            }
            records.append(record)
            truth.append({"record_id": record["record_id"], "person_id": p["person_id"], "drift": "|".join(drift)})
    return records, truth


def items_for(pack):
    items = []
    for c in pack["clubs"]:
        for opp in pack["clubs"]:
            if opp["id"] != c["id"]:
                items.append({"item_id": f"FIX-{c['id']}-v-{opp['id']}"[:60], "category": "fixture",
                              "name": f"{c['name']} v {opp['name']}", "club": c["id"], "venue": c["venue"]})
    for c in pack["clubs"]:
        for m in pack["merch"]:
            items.append({"item_id": f"MER-{c['id']}-{m.lower().replace(' ', '-')}"[:60], "category": "merchandise",
                          "name": f"{c['name']} {m}", "club": c["id"], "venue": ""})
        for e in pack["experiences"]:
            items.append({"item_id": f"EXP-{c['id']}-{e.lower().replace(' ', '-')}"[:60], "category": "experience",
                          "name": f"{e}, {c['name']}", "club": c["id"], "venue": c["venue"]})
    return items


def interactions_for(people, records, items, rng, per_fan):
    by_person = {}
    for r, t in records:
        by_person.setdefault(t["person_id"], []).append(r["record_id"])
    club_items = {}
    for it in items:
        club_items.setdefault(it["club"], []).append(it)
    end = dt.datetime(2026, 10, 1)
    rows = []
    for p in people:
        n = max(2, int(rng.gauss(per_fan, per_fan / 3)))
        home = club_items[p["club"]]
        for _ in range(n):
            it = rng.choice(home) if rng.random() < 0.75 else rng.choice(items)
            event = rng.choices(["view", "purchase", "attend"], [0.7, 0.2, 0.1])[0]
            if event == "attend" and it["category"] != "fixture":
                event = "view"
            ts = end - dt.timedelta(minutes=rng.randrange(0, 365 * 24 * 60))
            rows.append({"record_id": rng.choice(by_person[p["person_id"]]), "item_id": it["item_id"],
                         "event_type": event, "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ")})
    rows.sort(key=lambda r: r["timestamp"])
    return rows


def devices_for(sport, people, records, truth):
    person = {p["person_id"]: p for p in people}
    owner = {t["record_id"]: person[t["person_id"]] for t in truth}
    devices = []
    for record in records:
        if record["source_system"] != "app":
            continue
        fan = owner[record["record_id"]]
        devices.append({
            "device_id": f"{sport}-{record['record_id'].lower()}",
            "record_id": record["record_id"],
            "platform": "GCM",
            "token": f"invalid.{sport}.{record['record_id'].lower()}.token",
            "is_demo_device": "true" if fan["hero"] == 3 else "false",
        })
    return devices

def preferences_for(records, rng):
    rows = []
    for r in records:
        for channel in CHANNELS:
            if channel == "push" and r["source_system"] != "app":
                continue
            if channel == "sms" and not r["phone"]:
                continue
            for purpose in PURPOSES:
                base = {"email": 0.62, "sms": 0.25, "push": 0.45}[channel] * (0.5 if purpose == "partner_offers" else 1)
                rows.append({"record_id": r["record_id"], "channel": channel, "purpose": purpose,
                             "state": "opted_in" if rng.random() < base else "opted_out", "source": r["source_system"],
                             "updated_at": (dt.datetime(2026, 9, 30) - dt.timedelta(days=rng.randrange(0, 700))).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return rows


def attributes_for(pack, people, records, truth, seed, sport):
    """Source-system attributes per record. Uses its own random stream, so adding or
    changing attributes never changes the identity data Entity Resolution was scored on."""
    rng = random.Random(f"{seed}:{sport}:attributes")  # nosec B311 # seeded so synthetic data is reproducible; not used for security
    person = {p["person_id"]: p for p in people}
    owner = {t["record_id"]: person[t["person_id"]] for t in truth}
    rows = []
    for r in records:
        p = owner[r["record_id"]]
        hero = pack["heroes"][p["hero"] - 1] if p["hero"] else None
        row = {"record_id": r["record_id"], "membership_status": "", "membership_tier": "", "member_since": "",
               "juniors": "", "games_this_season": "", "last_attended": "", "lifetime_spend": "", "app_user": ""}
        system = r["source_system"]
        if system == "membership":
            row["membership_status"] = p["membership"] if p["membership"] != "never" else "lapsed"
            row["membership_tier"] = rng.choice(pack["membershipTiers"])
            row["member_since"] = str(rng.randrange(2012, 2026))
            row["juniors"] = str(p["juniors"])
        elif system == "ticketing":
            row["games_this_season"] = str(0 if p["membership"] == "lapsed" else rng.choice([0, 1, 1, 2, 3, 5, 8]))
            if hero and hero["scenario"].startswith("First-time"):
                row["games_this_season"] = "1"
            row["last_attended"] = (dt.date(2026, 10, 1) - dt.timedelta(days=rng.randrange(1, 400))).isoformat()
        elif system == "retail":
            row["lifetime_spend"] = f"{rng.lognormvariate(4.5, 0.8):.2f}"
        elif system == "app":
            row["app_user"] = "true"
            row["juniors"] = str(p["juniors"])
        if hero:
            # A sport pack can pin a hero's attributes so its journey audience is deterministic.
            # The random draws above already happened, so no other fan changes.
            for key, value in hero.get("attributes", {}).items():
                if row.get(key):
                    row[key] = value
        rows.append(row)
    return rows


# How each source system writes a date of birth, and how often it holds one at all.
DOB_STYLE = {"membership": ("%Y-%m-%d", 1.0), "ticketing": ("%d/%m/%Y", 0.5), "app": ("%d %b %Y", 0.8), "retail": ("%Y-%m-%d", 0.2)}


def identity_columns():
    """The identity file's columns, in the contract's order."""
    with open(CONTRACT, encoding="utf-8") as handle:
        return [f["name"] for f in json.load(handle)["fields"]]


def add_dates_of_birth(people, records, truth, seed, sport):
    """A date of birth per fan, written in each system's own format where that system holds one.

    Uses its own random stream, so adding dates of birth changes no other generated value."""
    rng = random.Random(f"{seed}:{sport}:dob")  # nosec B311 # seeded so synthetic data is reproducible; not used for security
    person = {p["person_id"]: p for p in people}
    for p in people:
        p["dob"] = dt.date(2026, 10, 1) - dt.timedelta(days=rng.randrange(6 * 365, 80 * 365))
        if p["hero"] and p["dob"] > dt.date(2026, 10, 1) - dt.timedelta(days=21 * 365):
            # Demo fans buy tickets and merchandise themselves, so they are adults. No draw is
            # added or skipped, so no other fan changes.
            p["dob"] = p["dob"].replace(year=p["dob"].year - 30)
    for r, t in zip(records, truth):
        p = person[t["person_id"]]
        fmt, coverage = DOB_STYLE[r["source_system"]]
        r["date_of_birth"] = p["dob"].strftime(fmt) if p["hero"] or rng.random() < coverage else ""


def stage_identity_demo(pack, people, records, truth):
    """One demo fan per sport moved email and kept a phone in one system only.

    Membership keeps the current email and the phone. Every other system holds an older email
    and no phone, so neither email nor phone can join them: only name and date of birth can.
    Deterministic, no random draws, so no other fan changes."""
    number = next((k + 1 for k, h in enumerate(pack["heroes"]) if h.get("identityDemo")), None)
    if number is None:
        return
    p = next(x for x in people if x["hero"] == number)
    mine = [(r, t) for r, t in zip(records, truth) if t["person_id"] == p["person_id"]]
    keeper = next((r for r, _ in mine if r["source_system"] == "membership"), mine[0][0])
    for k, (r, t) in enumerate(mine):
        if r is keeper:
            continue
        r["email"] = f"{p['first']}.{p['last']}.{r['source_system']}{k}@example.org".lower()
        r["phone"] = ""
        t["drift"] = "old_email|no_phone"


def write_csv(path, rows, fields, header=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        if header:
            w.writeheader()
        w.writerows(rows)


def generate(sport, fans, out, seed, per_fan):
    pack = load_pack(sport)
    rng = random.Random(f"{seed}:{sport}")  # nosec B311 # seeded so synthetic data is reproducible; not used for security
    phones = Phones(rng)
    people = make_people(pack, fans, rng, phones)
    records, truth = source_records(pack, people, rng)
    add_dates_of_birth(people, records, truth, seed, sport)
    items = items_for(pack)
    interactions = interactions_for(people, list(zip(records, truth)), items, rng, per_fan)
    devices = devices_for(sport, people, records, truth)
    prefs = preferences_for(records, rng)
    # After every random draw, so staging the identity demo fan changes no other fan.
    stage_identity_demo(pack, people, records, truth)
    phones = {r["record_id"]: r["phone"] for r in records}
    prefs = [r for r in prefs if r["channel"] != "sms" or phones.get(r["record_id"])]
    base = os.path.join(out, sport)
    common = ["record_id", "first_name", "last_name", "email", "phone", "date_of_birth", "postcode", "club"]
    for system in SOURCES:
        write_csv(os.path.join(base, "sources", f"{system}.csv"), [r for r in records if r["source_system"] == system], common)
    # Entity Resolution input. It reads column names from the header row, not from the Glue table.
    write_csv(os.path.join(base, "entity-resolution", "identity.csv"), records, identity_columns())
    write_csv(os.path.join(base, "attributes.csv"), attributes_for(pack, people, records, truth, seed, sport),
              ["record_id", "membership_status", "membership_tier", "member_since", "juniors", "games_this_season",
               "last_attended", "lifetime_spend", "app_user"])
    write_csv(os.path.join(base, "preferences.csv"), prefs, ["record_id", "channel", "purpose", "state", "source", "updated_at"])
    write_csv(os.path.join(base, "devices.csv"), devices, ["device_id", "record_id", "platform", "token", "is_demo_device"])
    write_csv(os.path.join(base, "items.csv"), [{**item, "sport": sport} for item in items],
              ["item_id", "category", "name", "sport", "club", "venue"])
    write_csv(os.path.join(base, "interactions.csv"), interactions, ["record_id", "item_id", "event_type", "timestamp"])
    write_csv(os.path.join(base, "_truth", "truth.csv"), truth, ["record_id", "person_id", "drift"])
    heroes = []
    for p in people:
        if p["hero"]:
            h = pack["heroes"][p["hero"] - 1]
            heroes.append({"hero": p["hero"], "person_id": p["person_id"], "first": p["first"], "last": p["last"],
                           "placeholder_email": p["email"], "scenario": h["scenario"],
                           "record_ids": [t["record_id"] for t in truth if t["person_id"] == p["person_id"]]})
    with open(os.path.join(base, "heroes.json"), "w", encoding="utf-8") as f:
        json.dump(heroes, f, indent=2)
    multi = len({t["person_id"] for t in truth}) - sum(1 for _ in people)
    persons_multi = len([pid for pid in {t["person_id"] for t in truth} if sum(1 for t in truth if t["person_id"] == pid) > 1])
    summary = {"sport": sport, "fans": len(people), "source_records": len(records),
               "fans_in_more_than_one_source": persons_multi, "interactions": len(interactions),
               "items": len(items), "devices": len(devices), "preference_rows": len(prefs), "heroes": len(heroes)}
    if multi:
        raise RuntimeError("generator bug: a person has no source record")
    with open(os.path.join(base, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sport", choices=SPORTS + ["all"], default="all")
    # Defaults are the smallest data set that still trains Predictive Insights (at least 1,000
    # interactions from 25 fans) and gives every journey a real audience. Raise them for a fuller demo.
    ap.add_argument("--fans", type=int, default=500)
    ap.add_argument("--interactions-per-fan", type=int, default=5)
    ap.add_argument("--seed", default="fan360")
    ap.add_argument("--out", default=os.path.join(ROOT, "generated-data"))
    a = ap.parse_args(argv)
    if a.fans < 50 or a.fans > 50000:
        ap.error("--fans must be between 50 and 50000")
    for sport in SPORTS if a.sport == "all" else [a.sport]:
        print(json.dumps(generate(sport, a.fans, a.out, a.seed, a.interactions_per_fan)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
