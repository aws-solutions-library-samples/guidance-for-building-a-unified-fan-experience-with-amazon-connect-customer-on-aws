# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Shared helpers for the Unified Fan Experience scripts. Standard library only, so tests run without boto3."""

from __future__ import annotations

import json
import os
import re
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def align_region(environ=os.environ) -> None:
    """Make AWS_REGION, the variable the README and the CDK use, the Region boto3 uses too.

    boto3 reads AWS_DEFAULT_REGION and the profile's config, not AWS_REGION, so without this a
    deployer whose default Region is elsewhere would deploy to us-east-1 and then script against
    another Region."""
    region = environ.get("AWS_REGION")
    if region:
        environ["AWS_DEFAULT_REGION"] = region


align_region()


# Network errors a long status poll retries instead of ending: a dropped connection, a laptop
# waking from sleep or a brief DNS failure. Matched by name so this module needs no boto3.
TRANSIENT_ERRORS = {"EndpointConnectionError", "ConnectionClosedError", "ConnectTimeoutError",
                    "ReadTimeoutError", "ConnectionError"}


def poll(call, *args, attempts: int = 6, sleep=None, **kwargs):
    """Run one AWS status call, retrying transient network errors with a growing backoff."""
    import time
    pause = sleep or time.sleep
    for attempt in range(1, attempts + 1):
        try:
            return call(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 -- re-raised unless it is a known transient error
            if attempt == attempts or type(exc).__name__ not in TRANSIENT_ERRORS:
                raise
            print(f"  network error ({type(exc).__name__}); retrying in {10 * attempt}s", flush=True)
            # nosemgrep: python.lang.best-practice.sleep.arbitrary-sleep -- bounded backoff between retries
            pause(10 * attempt)
    raise AssertionError("unreachable")


def _generator_sports() -> list[str]:
    """The data generator's list is the one Python source of truth for sport packs."""
    with open(os.path.join(ROOT, "data-generator", "generate.py"), encoding="utf-8") as handle:
        match = re.search(r"^SPORTS = (\[.*\])$", handle.read(), re.M)
    return json.loads(match.group(1))


SPORTS = _generator_sports()
# The same rule as lib/config.ts. The name reaches AWS CLI and CDK arguments, so it is checked
# before any script uses it: lowercase letters, digits and hyphens, starting with a letter.
DEPLOYMENT_NAME = re.compile(r"^[a-z][a-z0-9-]{1,19}$")


def deployment_name(value: str | None = None) -> str:
    name = value if value is not None else os.environ.get("DEPLOYMENT_NAME", "fan360")
    if not DEPLOYMENT_NAME.fullmatch(name):
        raise SystemExit(f"DEPLOYMENT_NAME {name!r} must be 2-20 characters: lowercase letters, digits and hyphens, "
                         "starting with a letter")
    return name


DEPLOYMENT = deployment_name()


def tool(name: str) -> str:
    """The full path of a command-line tool the scripts run (aws, npm, npx), or a clear error.

    Scripts call tools with argument lists, never a shell, so no value is interpreted as shell syntax."""
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"{name} is not on your PATH. Install it first (see the README prerequisites).")
    return path
STACK_PREFIX = "".join(part.capitalize() for part in DEPLOYMENT.split("-"))
DOMAIN = f"amazon-connect-{DEPLOYMENT}-fans"
EMAIL = re.compile(r"^[^@\s+]+@[^@\s]+\.[^@\s]+$")


def load_pack(sport: str) -> dict:
    if sport not in SPORTS:
        raise ValueError(f"unknown sport {sport!r}; choose one of {', '.join(SPORTS)}")
    with open(os.path.join(ROOT, "sports", f"{sport}.json"), encoding="utf-8") as handle:
        return json.load(handle)


def plus_address(recipient: str, tag: str) -> str:
    local, domain = recipient.split("@", 1)
    return f"{local}+{tag}@{domain}"


def hero_address(recipient: str, sport: str, hero: int | str) -> str:
    """The plus-addressed variant of the deployer's address that one demo fan receives at."""
    return plus_address(recipient, f"{sport}-hero{hero}")


def stack_outputs(client, stack_name: str) -> dict[str, str]:
    stack = client.describe_stacks(StackName=stack_name)["Stacks"][0]
    return {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])}


def parse_sports(value: str | None) -> list[str] | None:
    """A comma-separated sport list (FAN360_SPORTS, --sports) in pack order, or None when unset."""
    if value is None or not value.strip():
        return None
    if value.strip() == "all":
        return list(SPORTS)
    asked = [s.strip() for s in value.split(",") if s.strip()]
    unknown = [s for s in asked if s not in SPORTS]
    if unknown:
        raise SystemExit(f"unknown sport {', '.join(unknown)}; choose from {', '.join(SPORTS)}")
    return [s for s in SPORTS if s in asked]


def sports_in_outputs(engagement: dict[str, str]) -> list[str]:
    """The sports a deployment includes, from its Engagement stack. Older deployments had all of them."""
    return parse_sports(engagement.get("Sports")) or list(SPORTS)


def deployed_sports(client) -> list[str]:
    return sports_in_outputs(stack_outputs(client, f"{STACK_PREFIX}Engagement"))


def choose_sports(choice: str, deployed: list[str]) -> list[str]:
    """Expand a script's sport argument: "all" means every deployed sport; one sport must be deployed."""
    if choice == "all":
        return list(deployed)
    if choice not in deployed:
        raise SystemExit(f"{choice} is not deployed (this deployment has {', '.join(deployed)}). "
                         f"Add it with FAN360_SPORTS={','.join([*deployed, choice])} npm run deploy")
    return [choice]
