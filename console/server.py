#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Unified Fan Experience demo console: a local, loopback-only web page.

  python3 -m console --recipient you@example.com          # http://127.0.0.1:8360
  npm run console -- --recipient you@example.com

The page shows the architecture and lights each service as the console's own AWS calls
reach it. Pick a sport, then run its scenes: one fan, one profile; the scheduled email
journey; the event-triggered email journey; and the push journey with Predictive Insights.
Every scene is a dry run, made with the scoped console operator role.

Standard library only, apart from boto3 for AWS. It listens on 127.0.0.1 and refuses any other
address, checks the Host and Origin headers on every request, and accepts state-changing
requests only from its own page.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from common import EMAIL  # noqa: E402

from . import flows, scenes  # noqa: E402
from .trace import Tracer  # noqa: E402

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8360
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml; charset=utf-8", ".png": "image/png",
}


def static_files() -> dict[str, tuple[str, str]]:
    """Map each URL path the console serves to its file and content type, fixed at startup.

    Requests are looked up in this table, so no part of a request path reaches open() or a header.
    """
    files = {}
    names = ["index.html", "app.js", "pitch.js", "device.js", "styles.css"]
    icons = os.path.join(WEB, "icons")
    names += [f"icons/{n}" for n in sorted(os.listdir(icons)) if re.fullmatch(r"[a-z0-9-]+\.(?:svg|png)", n)]
    for name in names:
        file = os.path.join(WEB, name)
        if os.path.isfile(file):
            files[f"/{name}"] = (file, CONTENT_TYPES[os.path.splitext(name)[1]])
    return files


STATIC = static_files()


def require_loopback(host: str) -> str:
    """The console serves this machine only. Any other bind address is refused."""
    if host != LOOPBACK:
        raise ValueError(f"the console binds {LOOPBACK} only, not {host!r}")
    return host


class Console:
    """Shared state: the tracer, the operator session, the last result per scene."""

    def __init__(self, recipient: str, region: str, session_factory: Any = None) -> None:
        if not EMAIL.fullmatch(recipient):
            raise ValueError("--recipient must be a plain email address you own, without a '+'")
        self.recipient = recipient
        self.region = region
        self.tracer = Tracer()
        self.token = secrets.token_urlsafe(24)
        self._factory = session_factory
        self._operator = None
        self._outputs: dict | None = None
        self._lock = threading.Lock()
        self.state: dict[str, Any] = {"running": None, "results": {}, "ready": None}

    def flows(self) -> dict:
        """Every deployed sport's flows, named from the deployment's real resources."""
        ctx = self.context()
        return {sport: flows.flows_for(sport, ctx.outputs, self.region) for sport in scenes.deployed(ctx)}

    def sports(self) -> list[str]:
        """The deployed sports; every pack if the deployment cannot be read yet (preflight reports why)."""
        try:
            return scenes.deployed(self.context())
        except Exception:  # noqa: BLE001 - the catalog must load even before credentials work
            return list(scenes.SPORTS)

    def context(self) -> scenes.Context:
        if self._operator is None:
            if self._factory:
                self._operator = self._factory(self.tracer)
            else:
                from .aws import OperatorSession
                self._operator = OperatorSession(self.tracer, self.region)
        session = self._operator.get()
        if self._outputs is None:
            from .aws import outputs
            self._outputs = outputs(session)
        return scenes.Context(session, self._outputs, self.recipient, self.tracer)

    def start(self, kind: str, scene_id: str | None = None) -> str:
        with self._lock:
            if self.state["running"]:
                raise RuntimeError("a scene is already running")
            run_id = f"{kind}-{uuid.uuid4().hex[:8]}"
            self.state["running"] = {"run": run_id, "scene": scene_id, "kind": kind, "started": time.time()}
        threading.Thread(target=self._run, args=(run_id, kind, scene_id), daemon=True).start()
        return run_id

    def _run(self, run_id: str, kind: str, scene_id: str | None) -> None:
        token = Tracer.begin(run_id)
        result: dict[str, Any]
        try:
            ctx = self.context()
            result = scenes.run_scene(ctx, scene_id or "")
            if "ready" in result:
                self.state["ready"] = {"ready": result["ready"], "checks": result["checks"]}
        except Exception as exc:  # noqa: BLE001
            result = {"error": str(exc)[:400], "ok": False, "headline": "Failed",
                      "steps": [{"name": "Console", "note": str(exc)[:200], "state": "fail"}]}
            if kind == "preflight":
                self.state["ready"] = {"ready": False, "checks": result["steps"]}
        finally:
            Tracer.end(token)
        with self._lock:
            result.update({"run": run_id, "scene": scene_id, "finished": time.time()})
            if scene_id:
                self.state["results"][scene_id] = result
            self.state["running"] = None
            self.state["last"] = result

    def reset(self) -> None:
        with self._lock:
            if self.state["running"]:
                raise RuntimeError("wait for the running scene to finish")
            self.tracer.clear()
            self.state = {"running": None, "results": {}, "ready": None}


def handler_for(console: Console, port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"{LOOPBACK}:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "UnifiedFanExperienceConsole"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet: paths only, never bodies
            sys.stderr.write(f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value).encode(), "application/json")

        def _host_ok(self) -> bool:
            # Defeats DNS rebinding: a page on another name cannot talk to the console.
            if self.headers.get("Host") not in allowed_hosts:
                self._json(HTTPStatus.MISDIRECTED_REQUEST, {"error": "wrong host"})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return
            path = self.path.split("?", 1)[0]
            if path == "/":
                path = "/index.html"
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/api/catalog":
                return self._json(200, {**scenes.catalog(console.sports()), "token": console.token})
            if path == "/api/flows":
                try:
                    return self._json(200, console.flows())
                except Exception as exc:  # noqa: BLE001
                    return self._json(503, {"error": str(exc)[:300]})
            match = re.fullmatch(r"/api/runs/([A-Za-z0-9-]{1,64})", path)
            if match:
                return self._json(200, [e for e in console.tracer.since(0) if e["run"] == match.group(1)])
            if path == "/api/state":
                seq = 0
                match = re.search(r"[?&]after=(\d{1,9})", self.path)
                if match:
                    seq = int(match.group(1))
                return self._json(200, {**console.state, "events": console.tracer.since(seq)})
            entry = STATIC.get(path)
            if entry:
                file, ctype = entry
                with open(file, "rb") as handle:
                    body = handle.read()
                return self._send(200, body, ctype)
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                return
            if self.headers.get("Origin") not in allowed_origins or self.headers.get("X-Console-Token") != console.token:
                return self._json(HTTPStatus.FORBIDDEN, {"error": "requests must come from the console page"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1024:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/run":
                    scene = str(body.get("scene", ""))
                    sport, _, kind = scene.partition(":")
                    if sport not in console.sports() or kind not in scenes.KINDS:
                        return self._json(400, {"error": "unknown scene"})
                    return self._json(202, {"run": console.start("scene", scene)})
                if self.path == "/api/preflight":
                    return self._json(202, {"run": console.start("preflight", f"{console.sports()[0]}:trust")})
                if self.path == "/api/reset":
                    console.reset()
                    return self._json(200, {"reset": True})
            except RuntimeError as exc:
                return self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError):
                return self._json(400, {"error": "bad request"})
            self._json(404, {"error": "not found"})

    return Handler


def make_server(console: Console, host: str = LOOPBACK, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    require_loopback(host)
    server = ThreadingHTTPServer((host, port), handler_for(console, port))
    bound = server.server_address[0]
    if bound != LOOPBACK:  # belt and braces: never serve on anything else
        server.server_close()
        raise RuntimeError(f"bound {bound}, expected {LOOPBACK}")
    actual = server.server_address[1]
    if actual != port:  # port 0 in tests: rebuild the handler with the real port for Host checks
        server.RequestHandlerClass = handler_for(console, actual)
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--recipient", default=os.environ.get("FAN360_RECIPIENT"), required="FAN360_RECIPIENT" not in os.environ,
                        help="the base address the demo fans were loaded with (load_profiles.py --recipient)")
    parser.add_argument("--host", default=LOOPBACK, help=f"must be {LOOPBACK}; any other value is refused")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    args = parser.parse_args(argv)
    try:
        server = make_server(Console(args.recipient, args.region), require_loopback(args.host), args.port)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Unified Fan Experience console: http://{LOOPBACK}:{server.server_address[1]}/  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
