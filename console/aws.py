# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AWS access for the console: always through the scoped console operator role.

The deployer's own credentials (from the environment or AWS_PROFILE) are used for exactly
one call, sts:AssumeRole into <Prefix>ConsoleOperator. Every scene then runs with that role's
temporary credentials, which can read the deployment and run dry runs but cannot start a
campaign, send email or push, or write fan data. The trace shows the role on every call.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from common import STACK_PREFIX  # noqa: E402

from .trace import TracedSession, Tracer  # noqa: E402

ROLE_NAME = f"{STACK_PREFIX}ConsoleOperator"
SESSION_NAME = "unified-fan-experience-console"


class OperatorSession:
    """Assumes the operator role on first use and again a few minutes before it expires."""

    def __init__(self, tracer: Tracer, region: str) -> None:
        self.tracer = tracer
        self.region = region
        self._session: TracedSession | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def get(self) -> TracedSession:
        with self._lock:
            if self._session is None or time.time() > self._expires - 300:
                self._session = self._assume()
            return self._session

    def _assume(self) -> TracedSession:
        import boto3

        base = boto3.Session(region_name=self.region)
        sts = self.tracer.instrument(base.client("sts"), "deployer")
        account = sts.get_caller_identity()["Account"]
        creds = sts.assume_role(RoleArn=f"arn:aws:iam::{account}:role/{ROLE_NAME}", RoleSessionName=SESSION_NAME,
                                DurationSeconds=3600)["Credentials"]
        self._expires = creds["Expiration"].timestamp()
        operator = boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                                 aws_session_token=creds["SessionToken"], region_name=self.region)
        return TracedSession(operator, self.tracer, ROLE_NAME)


def outputs(session: Any) -> dict[str, dict[str, str]]:
    """Stack outputs for the deployment's three stacks, read as the operator."""
    cfn = session.client("cloudformation")
    found = {}
    for name in ("Foundation", "Engagement", "Identity"):
        stack = cfn.describe_stacks(StackName=f"{STACK_PREFIX}{name}")["Stacks"][0]
        found[name] = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    return found
