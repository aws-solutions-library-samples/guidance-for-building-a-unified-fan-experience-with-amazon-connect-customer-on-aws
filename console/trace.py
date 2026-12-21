# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turns every AWS call the console makes into a trace event, without recording any data.

The console creates its boto3 clients through a TracedSession. Each client gets two botocore
event handlers: one notes the start time, the other records one event when the call returns.
An event holds the service, operation, the name of the resource touched, the role that made
the call, latency and outcome. It never holds a request or response body. The resource name
comes only from an allow list of identifier parameters (domain, segment, state machine,
table and so on), so profile IDs, email addresses, search values and object bodies cannot
reach the trace.

Scenes may also add "observed" events: facts the console read back from AWS about work a
service did on its own, such as the push worker Lambda function the Step Functions workflow
ran. Those carry the same fields and are marked observed, so the view never pretends the
console made a call it did not.
"""

from __future__ import annotations

import contextvars
import itertools
import re
import threading
import time
from collections import deque
from typing import Any, Iterable, Mapping

# Identifier parameters whose values name a resource. Never data, never a fan.
RESOURCE_PARAMS = (
    "SegmentDefinitionName", "EventTriggerName", "RecommenderName", "DomainName", "stateMachineArn", "executionArn",
    "TableName", "Bucket", "StackName", "workflowName", "ApplicationId", "EmailIdentity", "KeyId", "RoleArn", "id",
)
SAFE_NAME = re.compile(r"^[A-Za-z0-9:/._+=,@-]{1,256}$")
ARN = re.compile(r"^arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:\d{12}:(?:[A-Za-z-]+[/:])?(?P<name>.+)$")
EMAILISH = re.compile(r"@")

# Which architecture node a call lights. Keys are (service, operation); "*" matches any.
NODE_FOR = {
    ("customer-profiles", "SearchProfiles"): "profiles",
    ("customer-profiles", "GetDomain"): "profiles",
    ("customer-profiles", "GetSegmentDefinition"): "segments",
    ("customer-profiles", "CreateSegmentEstimate"): "segments",
    ("customer-profiles", "GetSegmentEstimate"): "segments",
    ("customer-profiles", "CreateSegmentSnapshot"): "segments",
    ("customer-profiles", "GetSegmentSnapshot"): "segments",
    ("customer-profiles", "GetEventTrigger"): "triggers",
    ("customer-profiles", "GetRecommender"): "predictive",
    ("customer-profiles", "GetProfileRecommendations"): "predictive",
    ("customer-profiles", "*"): "profiles",
    ("connectcampaignsv2", "*"): "campaigns",
    ("sesv2", "*"): "ses",
    ("stepfunctions", "*"): "sfn",
    ("lambda", "*"): "lambda",
    ("dynamodb", "*"): "dynamodb",
    ("pinpoint", "*"): "eum",
    ("s3", "*"): "s3",
    ("entityresolution", "*"): "er",
    ("kms", "*"): "kms",
    ("sts", "*"): "iam",
    ("iam", "*"): "iam",
    ("cloudformation", "*"): "console",
}

_run: contextvars.ContextVar[str] = contextvars.ContextVar("console_run", default="idle")


def node_for(service: str, operation: str) -> str:
    return NODE_FOR.get((service, operation)) or NODE_FOR.get((service, "*")) or "console"


def resource_name(params: Mapping[str, Any]) -> str:
    """The resource a call touches, named from identifier parameters only."""
    for key in RESOURCE_PARAMS:
        value = params.get(key)
        if not isinstance(value, str) or not SAFE_NAME.fullmatch(value) or EMAILISH.search(value):
            continue
        match = ARN.match(value)
        return match.group("name") if match else value
    return ""


class Tracer:
    """A bounded, thread-safe list of events, grouped by the run that caused them."""

    FIELDS = ("seq", "run", "at", "service", "operation", "resource", "role", "ms", "outcome", "node", "observed")

    def __init__(self, limit: int = 2000) -> None:
        self._events: deque[dict] = deque(maxlen=limit)
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    @staticmethod
    def begin(run_id: str) -> contextvars.Token:
        return _run.set(run_id)

    @staticmethod
    def end(token: contextvars.Token) -> None:
        _run.reset(token)

    def record(self, *, service: str, operation: str, resource: str, role: str, ms: float, outcome: str,
               node: str | None = None, observed: bool = False) -> dict:
        event = {
            "run": _run.get(), "at": round(time.time(), 3), "service": service, "operation": operation,
            "resource": resource if SAFE_NAME.fullmatch(resource or "x") and not EMAILISH.search(resource) else "",
            "role": role, "ms": round(ms, 1), "outcome": outcome, "node": node or node_for(service, operation),
            "observed": observed,
        }
        with self._lock:
            event["seq"] = next(self._seq)
            self._events.append(event)
        return {k: event[k] for k in self.FIELDS}

    def since(self, seq: int) -> list[dict]:
        with self._lock:
            return [{k: e[k] for k in self.FIELDS} for e in self._events if e["seq"] > seq]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    # botocore handlers -------------------------------------------------------------------
    def _before(self, context: dict, **_: Any) -> None:
        context["console_started"] = time.perf_counter()

    def _after(self, role: str):
        def handler(http_response: Any, parsed: Mapping[str, Any], model: Any, context: dict, **_: Any) -> None:
            started = context.get("console_started", time.perf_counter())
            status = getattr(http_response, "status_code", 0)
            error = (parsed or {}).get("Error", {}) if isinstance(parsed, Mapping) else {}
            code = error.get("Code") if isinstance(error, Mapping) else None
            outcome = "ok" if 200 <= status < 300 and not code else f"error:{code or status}"
            self.record(service=model.service_model.service_name, operation=model.name,
                        resource=context.get("console_resource", ""), role=role,
                        ms=(time.perf_counter() - started) * 1000, outcome=outcome)
        return handler

    def _failed(self, role: str):
        # botocore passes exception and context only; service and operation come from the event name.
        def handler(exception: Exception, context: dict, event_name: str = "", **_: Any) -> None:
            started = context.get("console_started", time.perf_counter())
            _, service, operation = (event_name.split(".", 2) + ["", ""])[:3]
            self.record(service=service, operation=operation, resource=context.get("console_resource", ""), role=role,
                        ms=(time.perf_counter() - started) * 1000, outcome=f"error:{type(exception).__name__}")
        return handler

    @staticmethod
    def _name_resource(params: Mapping[str, Any], context: dict, **_: Any) -> None:
        context["console_resource"] = resource_name(params)

    def instrument(self, client: Any, role: str) -> Any:
        events = client.meta.events
        events.register("provide-client-params.*.*", self._name_resource)
        events.register("before-call.*.*", self._before)
        events.register("after-call.*.*", self._after(role))
        events.register("after-call-error.*.*", self._failed(role))
        return client


class TracedSession:
    """A boto3.Session stand-in whose clients report every call to the tracer."""

    def __init__(self, session: Any, tracer: Tracer, role: str) -> None:
        self._session = session
        self._tracer = tracer
        self.role = role
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    @property
    def region_name(self) -> str:
        return self._session.region_name

    def client(self, service: str, **kwargs: Any) -> Any:
        with self._lock:
            if service not in self._clients or kwargs:
                client = self._tracer.instrument(self._session.client(service, **kwargs), self.role)
                if kwargs:
                    return client
                self._clients[service] = client
            return self._clients[service]


def safe_fields(events: Iterable[dict]) -> set[str]:
    """Every key in a list of events: used by tests to prove nothing else leaks."""
    return {key for event in events for key in event}
