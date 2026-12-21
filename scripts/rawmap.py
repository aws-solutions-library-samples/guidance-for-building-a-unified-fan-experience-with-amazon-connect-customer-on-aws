# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Map a source system's raw data onto the data contract. Standard library only.

Used by the Transform step of the ingest path (lambda/fan-pipeline, handler transform) and, in
reverse, by scripts/land.py to fabricate source-shaped test data. config/sources.json says, per
source system, how its data lands and which of its columns hold each contract field.

Raw data is CSV with a header or JSON Lines; the format is read from the content. A feed is one
kind of data (identity, preferences, interactions or devices), or, for an event stream, several
kinds told apart by a type field.
"""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES_PATH = os.path.join(ROOT, "config", "sources.json")
KINDS = ("identity", "preferences", "interactions", "devices", "deletions")
IDENTITY = ("record_id", "first_name", "last_name", "email", "phone", "date_of_birth", "postcode")
ATTRIBUTES = ("membership_status", "membership_tier", "member_since", "juniors", "games_this_season",
              "last_attended", "lifetime_spend", "app_user")
SHAPES = {
    "preferences": ("record_id", "channel", "purpose", "state", "source", "updated_at"),
    "interactions": ("record_id", "item_id", "event_type", "timestamp"),
    "devices": ("device_id", "record_id", "platform", "token", "is_demo_device"),
}
CONTRACT_TIME = "%Y-%m-%dT%H:%M:%SZ"


def load(path: str = SOURCES_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def system_spec(config: dict, system: str) -> dict:
    if system not in config["systems"]:
        raise ValueError(f"unknown source system {system}")
    return config["systems"][system]


def feed_kinds(feed: dict) -> dict[str, dict]:
    """kind -> mapping for one feed (an event stream carries several kinds)."""
    if "types" in feed:
        return {spec["kind"]: spec for spec in feed["types"].values()}
    return {feed["kind"]: feed}


def expected_kinds(system: dict) -> set[str]:
    return {kind for feed in system["feeds"].values() for kind in feed_kinds(feed)}


def parse(text: str) -> list[dict]:
    """CSV with a header, or JSON Lines; values become strings."""
    body = text.lstrip("\ufeff")
    if body.lstrip().startswith("{"):
        rows = [json.loads(line) for line in body.splitlines() if line.strip()]
        return [{k: "" if v is None else (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in r.items()} for r in rows]
    return list(csv.DictReader(io.StringIO(body)))


def to_contract_time(value: str, fmt: str | None) -> str:
    text = value.strip()
    if not text:
        return ""
    if fmt:
        return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).strftime(CONTRACT_TIME)
    if text.isdigit():  # epoch milliseconds or seconds
        number = int(text)
        return datetime.fromtimestamp(number / 1000 if number > 10**11 else number, timezone.utc).strftime(CONTRACT_TIME)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(CONTRACT_TIME)


def map_rows(rows: list[dict], spec: dict, prefix: str) -> tuple[list[dict], dict]:
    """Rename a source's columns to contract names, translate values and times, prefix record IDs.

    Returns the rows and counts of what could not be mapped (counts only, never values)."""
    columns, values, formats = spec["columns"], spec.get("values", {}), spec.get("formats", {})
    out, problems = [], {"unmappedValues": 0, "badTimes": 0}
    for row in rows:
        mapped = {ours: (row.get(theirs) or "").strip() for ours, theirs in columns.items()}
        for col, table in values.items():
            if mapped.get(col, "") in table:
                mapped[col] = table[mapped[col]]
            elif mapped.get(col):
                problems["unmappedValues"] += 1
        for col in ("updated_at", "timestamp"):
            if col in mapped:
                try:
                    mapped[col] = to_contract_time(mapped[col], formats.get(col))
                except ValueError:
                    problems["badTimes"] += 1
                    mapped[col] = ""
        if mapped.get("record_id") and not mapped["record_id"].startswith(prefix):
            mapped["record_id"] = f"{prefix}{mapped['record_id']}"
        out.append(mapped)
    return out, problems


# What makes two rows the same thing. A stream can carry a fan's profile many times in a day, and
# Firehose delivers at least once, so later rows replace earlier ones with the same key.
KEYS = {"identity": ("record_id",), "devices": ("device_id",), "deletions": ("record_id",),
        "preferences": ("record_id", "channel", "purpose", "updated_at"),
        "interactions": ("record_id", "item_id", "event_type", "timestamp")}


def dedupe(kind: str, rows: list[dict]) -> tuple[list[dict], int]:
    """Last row wins per key, in arrival order. Returns the rows and how many were replaced."""
    key = KEYS[kind]
    latest: dict[tuple, dict] = {}
    for row in rows:
        latest[tuple(row.get(k, "") for k in key)] = row
    return list(latest.values()), len(rows) - len(latest)


def split_stream(rows: list[dict], feed: dict) -> dict[str, list[dict]]:
    by_type: dict[str, list[dict]] = {}
    field = feed["typeField"]
    for row in rows:
        kind_spec = feed["types"].get(row.get(field, ""))
        if kind_spec:
            by_type.setdefault(kind_spec["kind"], []).append(row)
    return by_type


def csv_text(rows: list[dict], columns: list[str]) -> str:
    out = io.StringIO()
    # nosemgrep: python.lang.security.use-defusedcsv.use-defusedcsv -- written for the pipeline, never opened in a spreadsheet
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def delivery(system: str, staged: dict[str, list[dict]], mode: str = "snapshot") -> tuple[dict[str, str], dict]:
    """The per-system delivery files the pipeline reads, from the staged contract rows.

    Identity rows carry attributes and club; they split into identity, attributes and clubs.
    In a snapshot, rows for record IDs the identity feed did not send are dropped and counted. In a
    delta they are kept, because they may change a record the system sent before; the pipeline checks
    them against its state. A delta may also carry deletions (record IDs the system no longer holds)."""
    identity = staged.get("identity", [])
    ids = {r["record_id"] for r in identity if r.get("record_id")}
    files = {
        "identity.csv": csv_text([{**{c: r.get(c, "") for c in IDENTITY}, "source_system": system} for r in identity],
                                 [*IDENTITY, "source_system"]),
    }
    present = [a for a in ATTRIBUTES if any(r.get(a) for r in identity)]
    if present:
        files["attributes.csv"] = csv_text(identity, ["record_id", *present])
    clubs = [{"record_id": r["record_id"], "club": r["club"]} for r in identity if r.get("club")]
    if clubs:
        files["clubs.csv"] = csv_text(clubs, ["record_id", "club"])
    dropped = {}
    for kind, columns in SHAPES.items():
        rows = staged.get(kind, [])
        kept = rows if mode == "delta" else [r for r in rows if r.get("record_id") in ids]
        if len(kept) != len(rows):
            dropped[kind] = len(rows) - len(kept)
        if kind == "preferences":
            kept = [{**r, "source": r.get("source") or system} for r in kept]
        if kind == "devices":
            kept = [{**r, "is_demo_device": r.get("is_demo_device") or "false"} for r in kept]
        if kept:
            files[f"{kind}.csv"] = csv_text(kept, list(columns))
    deletions = [{"record_id": r["record_id"]} for r in staged.get("deletions", []) if r.get("record_id")]
    if deletions:
        if mode != "delta":
            raise ValueError("deletions are only meaningful in a delta; a snapshot already omits deleted records")
        files["deletions.csv"] = csv_text(deletions, ["record_id"])
    counts = {"records": len(identity), **{k: len(staged.get(k, [])) for k in SHAPES}, "deletions": len(deletions), "dropped": dropped}
    return files, counts


# ---------------------------------------------------------------- reverse, for test data
def from_contract_time(value: str, fmt: str | None) -> str:
    if not value or not fmt:
        return value
    return datetime.strptime(value, CONTRACT_TIME).strftime(fmt)


def to_source(rows: list[dict], spec: dict, prefix: str) -> list[dict]:
    """Contract rows written the way the source system would: its column names, values and times."""
    columns, formats = spec["columns"], spec.get("formats", {})
    reverse = {col: {v: k for k, v in table.items()} for col, table in spec.get("values", {}).items()}
    out = []
    for row in rows:
        r = dict(row)
        if r.get("record_id", "").startswith(prefix):
            r["record_id"] = r["record_id"][len(prefix):]
        for col, table in reverse.items():
            if r.get(col) in table:
                r[col] = table[r[col]]
        for col in ("updated_at", "timestamp"):
            if col in r:
                r[col] = from_contract_time(r[col], formats.get(col))
        out.append({theirs: r.get(ours, "") for ours, theirs in columns.items()})
    return out
