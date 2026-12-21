# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turn matched source records into Customer Profiles objects. Standard library only.

Shared by scripts/load_profiles.py (developer shortcut) and the event-driven pipeline Lambda
(lambda/fan-pipeline), so both build exactly the same profiles from the same inputs.

Entity Resolution issues new match IDs on every run, so each fan keeps a stable fan_id from a
crosswalk (record_id -> fan_id) of the previous load: a match group reuses the fan_id most of its
records already had, and only new fans get a new one. fan_ids that no longer exist are stale.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from contract import e164

SOURCE_PRIORITY = ["membership", "ticketing", "app", "retail"]  # whose name and contact details win
CHANNELS, PURPOSES = ["email", "sms", "push"], ["marketing", "partner_offers"]
EVENT_VALUES = {"view": "1", "purchase": "1", "attend": "1"}


def plus_address(recipient: str, tag: str) -> str:
    local, domain = recipient.split("@", 1)
    return f"{local}+{tag}@{domain}"


def assign_fan_ids(sport: str, mids: dict[str, str], previous: dict[str, str]):
    """Map this run's match groups (record_id -> MatchID) onto the previous load's fan_ids."""
    groups = defaultdict(list)
    for rid, mid in mids.items():
        groups[mid].append(rid)
    taken, fan_of_group = set(), {}
    # A new id must never equal any previous fan_id: another group may be about to reuse it, and
    # two people would share one profile. Entity Resolution can reissue an old match ID.
    reserved = set(previous.values())
    # Largest groups first, so a split or merge keeps the id with the most history.
    for mid, rids in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        votes = Counter(previous[r] for r in rids if r in previous)
        reuse = next((fid for fid, _ in sorted(votes.items(), key=lambda v: (-v[1], v[0])) if fid not in taken), None)
        if reuse is None:
            reuse, n = f"{sport}-{mid}", 1
            while reuse in taken or reuse in reserved:
                n += 1
                reuse = f"{sport}-{mid}-{n}"
        fan_of_group[mid] = reuse
        taken.add(reuse)
    stale = set(previous.values()) - taken
    return {rid: fan_of_group[mid] for rid, mid in mids.items()}, stale


def build(sport: str, records: dict[str, dict], attrs: dict[str, dict], clubs: dict[str, str],
          mids: dict[str, str], previous: dict[str, str], heroes: list[dict], preference_rows: list[dict],
          recipient: str | None, warn=lambda message: None, realtime: list[dict] | None = None):
    """Profiles and preferences for one sport.

    records: identity rows by record_id. attrs: attribute rows by record_id. clubs: club by record_id.
    mids: record_id -> MatchID from Entity Resolution. previous: the last crosswalk.
    heroes: the sport's demo fans (heroes.json). With no recipient, nobody is a demo recipient,
    so no send segment can reach anyone.
    realtime: preference changes made through the real-time path, keyed by fan_id rather than record.
    They join the latest-wins comparison, so a nightly export cut before the change cannot undo it,
    and a demo fan's real-time opt-out is honoured.
    """
    fan_of, stale = assign_fan_ids(sport, mids, previous)
    missing = set(records) - set(fan_of)
    if missing:
        raise ValueError(f"{len(missing)} source records have no match ID")

    fans = defaultdict(list)
    for rid, fan in fan_of.items():
        fans[fan].append(rid)
    hero_fan = {}
    for h in heroes if recipient else []:
        ids = {fan_of[r] for r in h["record_ids"] if r in fan_of}
        if len(ids) != 1:
            warn(f"hero {h['hero']} resolved to {len(ids)} fans; using the first")
        if ids:
            hero_fan[sorted(ids)[0]] = h

    latest = {}
    for p in preference_rows:
        if p["record_id"] not in fan_of:
            continue
        k = (fan_of[p["record_id"]], p["channel"], p["purpose"])
        current = latest.get(k)
        # Latest wins; on a tie, opting out wins.
        if current is None or (p["updated_at"], p["state"] == "opted_out") > (current["updated_at"], current["state"] == "opted_out"):
            latest[k] = p
    live = set()
    known = set(fan_of.values())
    for p in realtime or []:
        if p.get("fan_id") not in known:
            continue  # the fan was removed or merged since the change; nothing to apply it to
        k = (p["fan_id"], p["channel"], p["purpose"])
        current = latest.get(k)
        if current is None or (p["updated_at"], p["state"] == "opted_out") >= (current["updated_at"], current["state"] == "opted_out"):
            latest[k] = {**p, "record_id": ""}
            live.add(k)

    profiles, preferences = [], []
    for fan, rids in sorted(fans.items()):
        rids.sort(key=lambda r: (SOURCE_PRIORITY.index(records[r]["source_system"]), r))
        main = records[rids[0]]
        merged = {"fan_id": fan, "sport": sport, "first_name": main["first_name"], "last_name": main["last_name"],
                  "email": next((records[r]["email"].lower() for r in rids if records[r].get("email")), ""),
                  "phone": next((e164(records[r]["phone"]) for r in rids if records[r].get("phone")), ""),
                  "postcode": main.get("postcode", ""), "club": clubs.get(rids[0], ""),
                  "source_systems": "|".join(sorted({records[r]["source_system"] for r in rids})),
                  # Which source records became this fan, so the match can be traced back. IDs only.
                  "source_record_ids": "|".join(sorted(rids))}
        for r in rids:
            for k, v in attrs.get(r, {}).items():
                if k != "record_id" and v and not merged.get(k):
                    merged[k] = v
        merged.setdefault("membership_status", "never")
        merged.setdefault("app_user", "false")
        hero = hero_fan.get(fan)
        merged["is_demo_recipient"] = "true" if hero else "false"
        merged["hero"] = str(hero["hero"]) if hero else ""
        for channel in CHANNELS:
            for purpose in PURPOSES:
                p = latest.get((fan, channel, purpose))
                state = p["state"] if p else None
                if hero and purpose == "marketing" and channel in ("email", "push") and (fan, channel, purpose) not in live:
                    state = "opted_in"  # demo fans opt in so journeys can reach the deployer
                merged[f"can_{channel}_{purpose}"] = "true" if state == "opted_in" else "false"
                if state:
                    preferences.append({"preference_id": f"{fan}:{channel}:{purpose}", "fan_id": fan, "channel": channel,
                                        "purpose": purpose, "state": state, "source": p["source"] if p else "hero",
                                        "updated_at": p["updated_at"] if p else "", "record_id": p["record_id"] if p else ""})
        if hero:
            merged["email"] = plus_address(recipient, f"{sport}-hero{hero['hero']}")
        profiles.append({k: v for k, v in merged.items() if v != ""})
    return profiles, preferences, fan_of, stale


def devices(rows: list[dict], fan_of: dict[str, str]) -> list[dict]:
    """FanDevice objects, keyed by device_id and linked to the fan by fan_id."""
    out = []
    for device in rows:
        if device["record_id"] not in fan_of:
            continue
        body = {**device, "fan_id": fan_of[device["record_id"]]}
        body.pop("record_id")
        out.append(body)
    return out


def interactions(rows: list[dict], fan_of: dict[str, str], sport: str) -> list[tuple[str, dict]]:
    """(fan_id, FanInteraction object without User.ProfileId), in a stable order.

    The ProfileId is only known once the profile exists, so the loader adds it."""
    from datetime import datetime, timezone
    out = []
    for index, row in enumerate(rows, 1):
        if row["record_id"] not in fan_of:
            continue
        timestamp = datetime.strptime(row["timestamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        event_id = f"{sport}-interaction-{index:06d}"
        out.append((fan_of[row["record_id"]], {
            "EventId": event_id,
            "EventType": row["event_type"],
            "EventTimestamp": int(timestamp.timestamp() * 1000),
            "EventValue": EVENT_VALUES[row["event_type"]],
            "Item": {"Id": row["item_id"]},
            "Application": {"Name": "Unified Fan Experience sample", "Environment": "synthetic"},
        }))
    return out
