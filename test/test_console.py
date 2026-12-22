# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Safety tests for the demo console. Standard library only; no AWS calls."""

import http.client
import json
import os
import sys
import threading
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from console import scenes, server, trace  # noqa: E402
from common import SPORTS, load_pack  # noqa: E402

FAN_SECRETS = ["0123456789abcdef0123456789abcdef", "ava.kingsley@example.com", "mike+cricket-hero1@example.com",
               "Kingsley", "fan-000123", "can_email_marketing", "+15550100"]


def stubbed_profiles_client():
    """A Customer Profiles client for botocore's Stubber. The placeholder keys never leave the process."""
    import botocore.session
    return botocore.session.get_session().create_client(
        "customer-profiles", region_name="us-east-1",
        aws_access_key_id="placeholder", aws_secret_access_key="placeholder")  # nosec B106 # Stubber only, no request is sent


class FakeModel:
    def __init__(self, service, name):
        self.name = name
        self.service_model = SimpleNamespace(service_name=service)


class BindTest(unittest.TestCase):
    def test_only_loopback_is_accepted(self):
        self.assertEqual(server.require_loopback("127.0.0.1"), "127.0.0.1")
        for host in ("0.0.0.0", "", "::", "localhost", "192.168.1.10", "::1", "127.0.0.2"):  # nosec B104 # asserts that all-interfaces binds are refused
            with self.assertRaises(ValueError, msg=host):
                server.require_loopback(host)

    def test_make_server_refuses_other_binds_and_binds_loopback(self):
        console = server.Console("mike@example.com", "us-east-1", session_factory=lambda t: None)
        with self.assertRaises(ValueError):
            server.make_server(console, "0.0.0.0", 0)  # nosec B104 # asserts the bind is refused
        srv = server.make_server(console, "127.0.0.1", 0)
        try:
            self.assertEqual(srv.server_address[0], "127.0.0.1")
        finally:
            srv.server_close()

    def test_cli_refuses_a_public_host(self):
        with self.assertRaises(SystemExit):
            server.main(["--recipient", "mike@example.com", "--host", "0.0.0.0", "--port", "0"])  # nosec B104 # asserts the bind is refused


class RequestTest(unittest.TestCase):
    """Host, Origin and token checks, against a real server on an ephemeral loopback port."""

    @classmethod
    def setUpClass(cls):
        cls.console = server.Console("mike@example.com", "us-east-1", session_factory=lambda t: None)
        cls.srv = server.make_server(cls.console, "127.0.0.1", 0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, data

    def test_page_and_catalog_serve_on_loopback(self):
        status, body = self.request("GET", "/", {"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)
        self.assertIn(b"Unified Fan Experience", body)

    def test_other_host_headers_are_refused(self):
        status, _ = self.request("GET", "/api/catalog", {"Host": f"evil.example:{self.port}"})
        self.assertEqual(status, 421)

    def test_state_changes_need_the_page_origin_and_token(self):
        host = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"}
        status, _ = self.request("POST", "/api/reset", {**host, "Origin": "http://evil.example"}, "{}")
        self.assertEqual(status, 403)
        status, _ = self.request("POST", "/api/reset", {**host, "Origin": f"http://127.0.0.1:{self.port}"}, "{}")
        self.assertEqual(status, 403)
        status, _ = self.request("POST", "/api/reset", {**host, "Origin": f"http://127.0.0.1:{self.port}",
                                                         "X-Console-Token": self.console.token}, "{}")
        self.assertEqual(status, 200)

    def test_paths_outside_the_web_folder_are_not_served(self):
        for path in ("/../server.py", "/icons/../../server.py", "/%2e%2e/scenes.py", "/server.py", "/flows.py"):
            status, _ = self.request("GET", path, {"Host": f"127.0.0.1:{self.port}"})
            self.assertEqual(status, 404, path)


class TraceTest(unittest.TestCase):
    def call(self, tracer, service, operation, params, parsed, status=200):
        context = {}
        tracer._name_resource(params=params, context=context)
        tracer._before(context=context)
        tracer._after("Fan360ConsoleOperator")(http_response=SimpleNamespace(status_code=status), parsed=parsed,
                                               model=FakeModel(service, operation), context=context)

    def test_events_never_carry_bodies_or_profile_data(self):
        tracer = trace.Tracer()
        self.call(tracer, "customer-profiles", "SearchProfiles",
                  {"DomainName": "amazon-connect-fan360-fans", "KeyName": "_email", "Values": [FAN_SECRETS[2]]},
                  {"Items": [{"ProfileId": FAN_SECRETS[0], "EmailAddress": FAN_SECRETS[1], "LastName": FAN_SECRETS[3],
                              "Attributes": {"fan_id": FAN_SECRETS[4], FAN_SECRETS[5]: "true"}}]})
        self.call(tracer, "customer-profiles", "PutProfileObject",
                  {"DomainName": "amazon-connect-fan360-fans", "ObjectTypeName": "FanEvent",
                   "Object": json.dumps({"fan_id": FAN_SECRETS[4], "phone": FAN_SECRETS[6]})}, {})
        self.call(tracer, "stepfunctions", "StartExecution",
                  {"stateMachineArn": "arn:aws:states:us-east-1:111122223333:stateMachine:fan360-push-lane",
                   "input": json.dumps({"summaryKey": f"segment-snapshots/x/{FAN_SECRETS[0]}/snapshot-summary.json"})}, {"executionArn": "x"})
        self.call(tracer, "dynamodb", "Query", {"TableName": "fan360-push-outbox", "KeyConditionExpression": "profile_id = :p",
                                                "ExpressionAttributeValues": {":p": {"S": FAN_SECRETS[0]}}}, {"Count": 1})
        # A resource parameter that holds an email address is dropped, not shown.
        self.call(tracer, "sesv2", "GetEmailIdentity", {"EmailIdentity": FAN_SECRETS[1]}, {})
        events = tracer.since(0)
        self.assertEqual(len(events), 5)
        self.assertEqual(trace.safe_fields(events), set(trace.Tracer.FIELDS))
        blob = json.dumps(events)
        for secret in FAN_SECRETS:
            self.assertNotIn(secret, blob)
        self.assertEqual(events[0]["resource"], "amazon-connect-fan360-fans")
        self.assertEqual(events[2]["resource"], "fan360-push-lane")
        self.assertEqual(events[4]["resource"], "")
        self.assertEqual({e["role"] for e in events}, {"Fan360ConsoleOperator"})

    def test_errors_are_recorded_by_code_only(self):
        tracer = trace.Tracer()
        self.call(tracer, "connectcampaignsv2", "StartCampaign", {"id": "abc"},
                  {"Error": {"Code": "AccessDeniedException", "Message": f"denied for {FAN_SECRETS[1]}"}}, status=403)
        event = tracer.since(0)[0]
        self.assertEqual(event["outcome"], "error:AccessDeniedException")
        self.assertNotIn(FAN_SECRETS[1], json.dumps(event))

    def test_real_botocore_clients_are_traced_without_bodies(self):
        try:
            import botocore.session
            from botocore.stub import Stubber
        except ImportError:  # pragma: no cover
            self.skipTest("botocore not installed")
        tracer = trace.Tracer()
        client = stubbed_profiles_client()
        tracer.instrument(client, "Fan360ConsoleOperator")
        with Stubber(client) as stub:
            stub.add_response("search_profiles", {"Items": [{"ProfileId": FAN_SECRETS[0], "EmailAddress": FAN_SECRETS[1]}]},
                              {"DomainName": "amazon-connect-fan360-fans", "KeyName": "_email", "Values": [FAN_SECRETS[2]]})
            client.search_profiles(DomainName="amazon-connect-fan360-fans", KeyName="_email", Values=[FAN_SECRETS[2]])
        events = tracer.since(0)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["service"], events[0]["operation"], events[0]["node"]),
                         ("customer-profiles", "SearchProfiles", "profiles"))
        for secret in FAN_SECRETS:
            self.assertNotIn(secret, json.dumps(events))

    def test_client_exceptions_are_traced_without_the_message(self):
        try:
            import botocore.session
            from botocore.stub import Stubber
        except ImportError:  # pragma: no cover
            self.skipTest("botocore not installed")
        tracer = trace.Tracer()
        client = stubbed_profiles_client()
        tracer.instrument(client, "Fan360ConsoleOperator")
        with Stubber(client) as stub:
            stub.add_client_error("get_domain", "ResourceNotFoundException", f"no domain for {FAN_SECRETS[1]}", 404)
            with self.assertRaises(Exception):
                client.get_domain(DomainName="amazon-connect-fan360-fans")
        [event] = tracer.since(0)
        self.assertEqual((event["service"], event["operation"], event["outcome"]),
                         ("customer-profiles", "GetDomain", "error:ResourceNotFoundException"))
        self.assertNotIn(FAN_SECRETS[1], json.dumps(event))

    def test_every_architecture_service_has_a_node(self):
        for service in ("customer-profiles", "connectcampaignsv2", "sesv2", "stepfunctions", "lambda", "dynamodb",
                        "pinpoint", "s3", "entityresolution", "kms"):
            self.assertNotEqual(trace.node_for(service, "Anything"), "console", service)


class SceneTest(unittest.TestCase):
    def test_every_sport_pack_produces_its_scenes(self):
        catalog = scenes.catalog()
        self.assertEqual([s["id"] for s in catalog["sports"]], SPORTS)
        for sport in catalog["sports"]:
            pack = load_pack(sport["id"])
            kinds = [s["kind"] for s in sport["scenes"]]
            self.assertEqual(kinds, list(scenes.KINDS))
            for scene in sport["scenes"]:
                self.assertTrue(scene["title"] and scene["lede"] and scene["eyebrow"] and scene["action"])
                if scene["kind"] in pack["journeys"]:
                    self.assertIn(pack["journeys"][scene["kind"]]["name"].lower(), scene["eyebrow"])
                    self.assertEqual(scene["slug"], f"{sport['id']}-{pack['journeys'][scene['kind']]['slug']}")
                if scene["kind"] in ("scheduled", "event"):
                    self.assertEqual(scene["confirmation"], f"SEND {scene['slug']}")

    def test_every_sport_pack_produces_a_lit_flow_per_scene(self):
        from console import flows
        outputs = {
            "Engagement": {"CustomerProfilesDomain": "amazon-connect-fan360-fans", "PushOutboxTableName": "fan360-push-outbox",
                           "PushStateMachineArn": "arn:aws:states:us-east-1:111122223333:stateMachine:fan360-push-lane",
                           "SenderEmailAddress": "fans@example.email.connect.aws", "PushApplicationId": "app", "RecommenderName": "fan-next-best"},
            "Foundation": {"DataBucketName": "bucket", "KeyArn": "arn:aws:kms:us-east-1:111122223333:key/k"},
            "Identity": {f"Workflow{s.capitalize()}": f"fan360-{s}-identity" for s in SPORTS},
        }
        icons = {f[:-4] for f in os.listdir(os.path.join(ROOT, "console", "web", "icons"))}
        for sport in SPORTS:
            built = flows.flows_for(sport, outputs, "us-east-1")
            self.assertEqual(set(built), set(scenes.KINDS))
            for kind, flow in built.items():
                self.assertEqual(flows.check(flow), [], f"{sport} {kind}")
                for n in flow["nodes"]:
                    self.assertIn(n["icon"], icons, f"{sport} {kind} {n['id']}")
                    for secret in ("@", "111122223333"):
                        self.assertNotIn(secret, n["label"])

    def test_scene_runners_never_send(self):
        with open(os.path.join(ROOT, "console", "scenes.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("send=False", source)
        self.assertNotIn("send=True", source)
        for call in ("start_campaign", "update_campaign_schedule", "send_messages", "put_profile_object", "send_email"):
            self.assertNotIn(call, source)

    def test_match_group_and_preference_ledger(self):
        rows = [
            {"record_id": "TIC-1", "email": "hero1.cricket@example.com", "MatchID": "m1", "MatchRule": "SameEmail", "source_system": "ticketing"},
            {"record_id": "APP-1", "email": "hero1.cricket@example.com", "MatchID": "m1", "MatchRule": "SameEmail", "source_system": "app"},
            {"record_id": "TIC-2", "email": "someone@example.com", "MatchID": "m2", "MatchRule": "NoRule", "source_system": "ticketing"},
        ]
        # The profile names one of the fan's records; the group is every record with that match ID.
        group = scenes.match_group(rows, ["TIC-1"])
        self.assertEqual([r["record_id"] for r in group], ["APP-1", "TIC-1"])
        self.assertEqual(scenes.match_group(rows, ["NONE-1"]), [])
        self.assertEqual(scenes.match_group(rows, []), [])
        ledger = scenes.latest_preferences([
            {"Object": json.dumps({"channel": "email", "purpose": "marketing", "state": "opted_out", "updated_at": "2025-01-01T00:00:00Z"})},
            {"Object": json.dumps({"channel": "email", "purpose": "marketing", "state": "opted_in", "updated_at": "2026-02-01T00:00:00Z"})},
            {"Object": json.dumps({"channel": "push", "purpose": "marketing", "state": "opted_in", "updated_at": "2025-06-01T00:00:00Z"})},
        ])
        self.assertEqual([(l["channel"], l["state"], l["wins"]) for l in ledger],
                         [("email", "opted_in", True), ("push", "opted_in", True), ("email", "opted_out", False)])

    def test_campaign_states_read_in_plain_words(self):
        self.assertEqual(scenes.campaign_state_label("Initialized"), "dormant")
        self.assertEqual(scenes.campaign_state_label("Completed"), "sent, finished")
        self.assertEqual(scenes.campaign_state_label("Paused"), "paused")
        self.assertEqual(scenes.campaign_state_label("SomethingNew"), "somethingnew")

    def test_unknown_scenes_are_refused(self):
        with self.assertRaises(ValueError):
            scenes.run_scene(None, "cricket:send")
        with self.assertRaises(ValueError):
            scenes.run_scene(None, "tennis:push")


if __name__ == "__main__":
    unittest.main()


class LaneParityTest(unittest.TestCase):
    def test_browser_lanes_match_the_server(self):
        import re
        from console import flows
        js = open(os.path.join(ROOT, "console", "web", "app.js"), encoding="utf-8").read()
        browser = re.findall(r"\{ id: '([a-z]+)', label:", re.search(r"^const LANES = \[(.*)\];$", js, re.M).group(1))
        self.assertEqual(browser, [lane for lane, _ in flows.LANES])


class StaticFilesTest(unittest.TestCase):
    """The console serves only the files it lists at startup."""

    def test_only_listed_files_are_served(self):
        from console import server
        self.assertIn("/index.html", server.STATIC)
        for path in ["/../server.py", "/icons/../../server.py", "/%2e%2e/server.py", "/web/index.html", "/server.py"]:
            self.assertNotIn(path, server.STATIC)
        for file, ctype in server.STATIC.values():
            self.assertTrue(os.path.realpath(file).startswith(os.path.realpath(server.WEB) + os.sep))
            self.assertIn(ctype, server.CONTENT_TYPES.values())
