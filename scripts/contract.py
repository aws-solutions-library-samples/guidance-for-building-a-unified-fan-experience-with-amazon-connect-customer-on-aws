# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The identity contract (config/identity.json) for the Python scripts. Standard library only.

One place that knows the identity columns and how each value is standardised before AWS Entity
Resolution compares it, used by identity.py (synthetic and imported data alike) and import.py.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACT_PATH = os.path.join(ROOT, "config", "identity.json")


def load(path: str = CONTRACT_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def columns(contract: dict | None = None) -> list[str]:
    return [f["name"] for f in (contract or load())["fields"]]


def required(contract: dict | None = None) -> list[str]:
    return [f["name"] for f in (contract or load())["fields"] if f.get("required")]


def e164(phone: str, default_country: str = "1") -> str:
    """Standardise a phone number to E.164. Source systems store local formats, and Entity
    Resolution's own normalisation does not add a missing country code."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if not digits:
        return ""
    if phone.strip().startswith("+"):
        return "+" + digits
    if len(digits) == 10:
        digits = default_country + digits
    return "+" + digits


def iso_date(value: str, formats: list[str]) -> str:
    """A date in any of the contract's formats as YYYY-MM-DD, or "" if it cannot be read."""
    text = " ".join(value.split())
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def standardise(row: dict, contract: dict | None = None) -> dict:
    """One identity record as Entity Resolution should see it: E.164 phone, lowercase email,
    trimmed names, ISO date of birth. Unknown columns are dropped."""
    contract = contract or load()
    rules = contract["standardise"]
    out = {}
    for field in contract["fields"]:
        name, kind = field["name"], field["type"]
        value = (row.get(name) or "").strip()
        if kind == "PHONE_NUMBER":
            value = e164(value, rules["defaultCountryCode"])
        elif kind == "EMAIL_ADDRESS":
            value = value.lower()
        elif kind == "DATE":
            value = iso_date(value, rules["dateFormats"]) if value else ""
        out[name] = value
    return out
