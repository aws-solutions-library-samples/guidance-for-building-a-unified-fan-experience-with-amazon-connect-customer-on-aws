# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The pipeline handlers against an in-memory S3 and Customer Profiles. No AWS calls."""
import csv
import io
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "lambda", "fan-pipeline"))


class FakeS3:
    class exceptions:
        class ClientError(Exception):
            def __init__(self, code):
                super().__init__(code)
                self.response = {"Error": {"Code": code}}

    def __init__(self):
        self.objects = {}
        self.times = {}
        self.clock = 1000

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.ClientError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key].encode())}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.ClientError("404")
        import datetime
        return {"LastModified": datetime.datetime.fromtimestamp(self.times.get(Key, 0), datetime.timezone.utc)}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body.decode()
        self.clock += 1
        self.times[Key] = self.clock

    def get_paginator(self, _):
        s3 = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(s3.objects) if k.startswith(Prefix)]}
        return P()


ENV = {"DATA_BUCKET": "b", "DEPLOYMENT_NAME": "fan360", "DOMAIN_NAME": "amazon-connect-fan360-fans",
       "SPORTS": "cricket,rugby", "SYSTEMS": "ticketing,membership,retail", "DEMO_RECIPIENT": "me@example.com", "MAX_STALE": "1", "MAX_STALE_FRACTION": "0"}
HEADER = "record_id,source_system,first_name,last_name,email,phone,date_of_birth,postcode\n"
SYSTEM_ROWS = {
    "ticketing": "TIC-1,ticketing,Ava,King,AVA@Example.com,(950) 555-0111,26/12/1962,9101\n",
    "membership": "MEM-1,,Ava,King,ava@example.com,,1962-12-26,9101\n",
    "retail": "RET-1,retail,Ben,Low,ben@example.com,,,\n",
}


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()
        import boto3
        self.s3 = FakeS3()
        with mock.patch.object(boto3, "client", side_effect=lambda name, **_: self.s3 if name == "s3" else mock.MagicMock()):
            import importlib
            import index
            self.p = importlib.reload(index)
        self.p.S3 = self.s3
        self.deliver("ticketing", preferences="record_id,channel,purpose,state,source,updated_at\n"
                     "TIC-1,email,marketing,opted_in,ticketing,2026-01-01T00:00:00Z\n")
        self.deliver("membership", attributes="record_id,membership_status\nMEM-1,lapsed\n")
        # Ticketing's attributes differ from membership's; the merge must keep both.
        self.s3.objects["pipeline/input/cricket/b1/ticketing/attributes.csv"] = "record_id,games_this_season\nTIC-1,4\n"
        self.deliver("retail")
        self.s3.objects["pipeline/config/cricket/heroes.json"] = json.dumps([{"hero": 1, "record_ids": ["TIC-1", "MEM-1"]}])

    def deliver(self, system, records=None, **files):
        base = f"pipeline/input/cricket/b1/{system}"
        rows = SYSTEM_ROWS[system] if records is None else records
        self.s3.objects[f"{base}/identity.csv"] = HEADER + rows
        for name, body in files.items():
            self.s3.objects[f"{base}/{name}.csv"] = body
        self.s3.objects[f"{base}/manifest.json"] = json.dumps(
            {"sport": "cricket", "system": system, "records": rows.count("\n")})

    def run_prepare(self):
        return self.p.prepare({"sport": "cricket", "batch": "b1"})

    def tearDown(self):
        self.env.stop()

    def test_prepare_merges_every_system_and_standardises_for_matching(self):
        out = self.run_prepare()
        self.assertEqual(out["workflowName"], "fan360-cricket-identity")
        self.assertEqual({k: v["records"] for k, v in out["systems"].items()}, {"ticketing": 1, "membership": 1, "retail": 1})
        written = self.s3.objects["entity-resolution/input/cricket/identity.csv"]
        self.assertIn("ava@example.com", written)
        self.assertIn("1962-12-26", written)
        self.assertNotIn("26/12/1962", written)
        merged = self.s3.objects["pipeline/work/cricket/b1/identity.csv"]
        self.assertIn("MEM-1,membership", merged, "an empty source_system is set from the folder")
        attrs = list(csv.DictReader(io.StringIO(self.s3.objects["pipeline/work/cricket/b1/attributes.csv"])))
        self.assertEqual({r["record_id"]: (r["games_this_season"], r["membership_status"]) for r in attrs},
                         {"TIC-1": ("4", ""), "MEM-1": ("", "lapsed")}, "every system's attribute columns survive the merge")

    def test_prepare_refuses_bad_sport_or_batch(self):
        for event in [{"sport": "darts", "batch": "b1"}, {"sport": "cricket", "batch": "../x"}, {}]:
            with self.assertRaises(ValueError):
                self.p.prepare(event)

    def test_prepare_refuses_a_missing_system(self):
        del self.s3.objects["pipeline/input/cricket/b1/retail/manifest.json"]
        with self.assertRaisesRegex(ValueError, "retail has not delivered"):
            self.run_prepare()

    def test_prepare_refuses_a_manifest_that_disagrees_with_its_file(self):
        self.s3.objects["pipeline/input/cricket/b1/retail/manifest.json"] = json.dumps(
            {"sport": "cricket", "system": "retail", "records": 5})
        with self.assertRaisesRegex(ValueError, "manifest says 5"):
            self.run_prepare()

    def test_prepare_refuses_records_from_another_system_and_duplicates(self):
        self.deliver("retail", "RET-1,ticketing,Ben,Low,,,,\n")
        with self.assertRaisesRegex(ValueError, "from another system"):
            self.run_prepare()
        self.deliver("retail", "TIC-1,retail,Ben,Low,,,,\n")
        with self.assertRaisesRegex(ValueError, "more than once"):
            self.run_prepare()

    def test_prepare_refuses_rows_for_records_a_system_did_not_send(self):
        self.deliver("retail", preferences="record_id,channel,purpose,state,source,updated_at\n"
                     "TIC-1,email,marketing,opted_in,retail,2026-01-01T00:00:00Z\n")
        with self.assertRaisesRegex(ValueError, "does not hold"):
            self.run_prepare()

    def test_build_writes_objects_and_the_demo_fan_gets_the_deployer_address(self):
        self.run_prepare()
        self.s3.objects["entity-resolution/output/cricket/fan360-cricket-identity/J1/success/run-1-part-r-00000"] = (
            "record_id,MatchID\nTIC-1,m1\nMEM-1,m1\nRET-1,m2\n")
        out = self.p.build({"run": {"sport": "cricket", "batch": "b1", "workflowName": "fan360-cricket-identity"}, "jobId": "J1"})
        self.assertEqual((out["fans"], out["demoRecipients"], out["stale"]), (2, 1, 0))
        profiles = [json.loads(l)["o"] for l in self.s3.objects[out["profilesKey"]].splitlines()]
        hero = next(p for p in profiles if p["is_demo_recipient"] == "true")
        self.assertEqual(hero["email"], "me+cricket-hero1@example.com")
        self.assertTrue(all(not k.startswith("pipeline/input/") or k in self.s3.objects for k in self.s3.objects))

    def test_build_refuses_to_remove_more_fans_than_the_cap(self):
        self.run_prepare()
        self.s3.objects["pipeline/state/cricket/crosswalk.csv"] = "record_id,fan_id\nX-1,cricket-old1\nX-2,cricket-old2\n"
        self.s3.objects["entity-resolution/output/cricket/fan360-cricket-identity/J1/success/run-1-part-r-00000"] = (
            "record_id,MatchID\nTIC-1,m1\nMEM-1,m1\nRET-1,m2\n")
        with self.assertRaisesRegex(ValueError, "would be removed"):
            self.p.build({"run": {"sport": "cricket", "batch": "b1", "workflowName": "fan360-cricket-identity"}, "jobId": "J1"})
        self.assertNotIn("pipeline/work/cricket/b1/profiles.jsonl", self.s3.objects)

    def test_the_pipeline_never_writes_its_trigger_prefix(self):
        with self.assertRaises(RuntimeError):
            self.p.put_text("pipeline/input/cricket/x/manifest.json", "{}")

    def test_put_rejects_unknown_object_types(self):
        with self.assertRaises(ValueError):
            self.p.put({"Items": [{"t": "FanEvent", "o": {}}]})


class DeltaAndErasureTest(PipelineTest):
    """A first snapshot, then deltas and an erasure, against the same in-memory bucket."""

    def promote(self):
        """What finalise does on success: the run's state becomes the state."""
        for k in [k for k in self.s3.objects if k.startswith("pipeline/work/cricket/b1/current/")]:
            self.s3.objects[k.replace("pipeline/work/cricket/b1/current/", "pipeline/state/cricket/current/")] = self.s3.objects[k]
        self.s3.objects["pipeline/state/cricket/crosswalk.csv"] = "record_id,fan_id\nTIC-1,cricket-a\nMEM-1,cricket-a\nRET-1,cricket-b\n"
        for k in [k for k in self.s3.objects if k.startswith("pipeline/input/cricket/b1/")]:
            del self.s3.objects[k]

    def deliver_delta(self, system, records="", **files):
        base = f"pipeline/input/cricket/b1/{system}"
        self.s3.objects[f"{base}/identity.csv"] = HEADER + records
        for name, body in files.items():
            self.s3.objects[f"{base}/{name}.csv"] = body
        self.s3.objects[f"{base}/manifest.json"] = json.dumps(
            {"sport": "cricket", "system": system, "mode": "delta", "records": records.count("\n")})

    def work(self, name):
        return list(csv.DictReader(io.StringIO(self.s3.objects[f"pipeline/work/cricket/b1/{name}"])))

    def test_a_delta_needs_a_previous_snapshot(self):
        for system in ("ticketing", "membership", "retail"):
            self.deliver_delta(system)
        with self.assertRaisesRegex(ValueError, "send a snapshot first"):
            self.run_prepare()

    def test_a_delta_updates_adds_and_deletes_against_the_last_state(self):
        self.run_prepare()
        self.promote()
        # Ticketing changes Ava's email and adds Cal; retail deletes Ben; membership has no changes.
        self.deliver_delta("ticketing", "TIC-1,ticketing,Ava,King,ava.new@example.com,,,9101\nTIC-2,ticketing,Cal,Ng,cal@example.com,,,\n",
                           preferences="record_id,channel,purpose,state,source,updated_at\n"
                                       "TIC-1,email,marketing,opted_out,ticketing,2026-11-01T00:00:00Z\n")
        self.deliver_delta("membership")
        self.deliver_delta("retail", deletions="record_id\nRET-1\n")
        out = self.run_prepare()
        ids = {r["record_id"]: r for r in self.work("identity.csv")}
        self.assertEqual(set(ids), {"TIC-1", "TIC-2", "MEM-1"})
        self.assertEqual(ids["TIC-1"]["email"], "ava.new@example.com")
        prefs = self.work("preferences.csv")
        self.assertEqual([(p["record_id"], p["state"]) for p in prefs if p["channel"] == "email"], [("TIC-1", "opted_out")],
                         "the newer opt-out replaced the older opt-in")
        attrs = {r["record_id"]: r for r in self.work("attributes.csv")}
        self.assertEqual(attrs["MEM-1"]["membership_status"], "lapsed", "unchanged systems keep their state")
        self.assertEqual(attrs["TIC-1"]["games_this_season"], "4", "a changed record keeps attributes it did not resend")
        self.assertEqual((out["systems"]["retail"]["mode"], out["systems"]["retail"]["deleted"], out["systems"]["retail"]["held"]),
                         ("delta", 1, 0))

    def test_a_delta_may_change_records_sent_before_but_not_unknown_ones(self):
        self.run_prepare()
        self.promote()
        self.deliver_delta("ticketing", preferences="record_id,channel,purpose,state,source,updated_at\n"
                                                    "TIC-9,email,marketing,opted_in,ticketing,2026-11-01T00:00:00Z\n")
        self.deliver_delta("membership")
        self.deliver_delta("retail")
        with self.assertRaisesRegex(ValueError, "does not hold"):
            self.run_prepare()

    def test_erasure_suppresses_then_deletes_everything_and_later_runs_never_reload(self):
        self.run_prepare()
        self.promote()
        self.p.PROFILES = mock.MagicMock()
        self.p.PROFILES.search_profiles.return_value = {"Items": [{"ProfileId": "p-ava"}]}
        self.p.DYNAMODB = mock.MagicMock()
        self.p.DYNAMODB.get_paginator.return_value.paginate.return_value = [
            {"Items": [{"profile_id": {"S": "p-ava"}, "execution_id": {"S": "x1"}}]}]
        os.environ["OUTBOX_TABLE"] = "fan360-push-outbox"
        self.s3.objects["pipeline/erasure/requests/r1.json"] = json.dumps({"sport": "cricket", "email": "AVA@example.com"})
        out = self.p.erase({"requestId": "r1", "step": "suppress"})
        self.assertEqual((out["fans"], out["records"]), (1, 2), "both of Ava's records, found from one address")
        self.assertNotIn("ava", self.s3.objects["pipeline/erasure/suppressed.csv"].lower(), "no plaintext email is kept")
        receipt = self.p.erase({"requestId": "r1", "step": "delete"})
        self.assertEqual((receipt["profilesDeleted"], receipt["pushDecisionsDeleted"]), (1, 1))
        self.p.PROFILES.delete_profile.assert_called_once_with(DomainName="amazon-connect-fan360-fans", ProfileId="p-ava")
        self.assertNotIn("pipeline/erasure/requests/r1.json", self.s3.objects, "the request, which holds the email, is deleted")
        self.assertNotIn("TIC-1", self.s3.objects["pipeline/state/cricket/current/ticketing/identity.csv"])
        self.assertNotIn("cricket-a", self.s3.objects["pipeline/state/cricket/crosswalk.csv"])
        self.assertNotIn("ava", json.dumps(json.loads(self.s3.objects["pipeline/erasure/receipts/r1.json"])).lower())
        # The source systems send Ava again in their next full snapshot: she is not loaded.
        self.deliver("ticketing")
        self.deliver("membership")
        self.deliver("retail")
        out = self.run_prepare()
        self.assertEqual({r["record_id"] for r in self.work("identity.csv")}, {"RET-1"})
        self.assertEqual(out["systems"]["ticketing"]["erased"], 1)

    def test_a_new_record_with_an_erased_email_is_suppressed_too(self):
        self.run_prepare()
        self.promote()
        self.p.PROFILES = mock.MagicMock()
        self.s3.objects["pipeline/erasure/requests/r2.json"] = json.dumps({"sport": "cricket", "fanId": "cricket-b"})
        self.p.erase({"requestId": "r2", "step": "suppress"})
        self.deliver("ticketing")
        self.deliver("membership")
        self.deliver("retail", "RET-7,retail,Ben,Low,BEN@example.com,,,\n")
        self.run_prepare()
        self.assertNotIn("RET-7", {r["record_id"] for r in self.work("identity.csv")})


class RealtimePreferenceTest(DeltaAndErasureTest):
    """The fast opt-out path, and the nightly batch keeping what it set."""

    def message(self, **detail):
        base = {"sport": "cricket", "fanId": "cricket-a", "channel": "email", "purpose": "marketing",
                "state": "opted_out", "updatedAt": "2026-11-12T00:30:00Z"}
        return {"messageId": "m1", "body": json.dumps({"detail-type": "Fan Preference Changed", "detail": {**base, **detail}})}

    def setUp(self):
        super().setUp()
        self.p.PROFILES = mock.MagicMock()
        self.p.PROFILES.search_profiles.return_value = {"Items": [{"ProfileId": "p-ava", "Attributes": {"fan_id": "cricket-a", "sport": "cricket"}}]}
        self.p.PROFILES.list_profile_objects.return_value = {"Items": []}

    def test_an_opt_out_updates_the_attribute_the_object_and_the_record(self):
        out = self.p.preference({"Records": [self.message()]})
        self.assertEqual(out, {"batchItemFailures": []})
        self.p.PROFILES.update_profile.assert_called_once_with(
            DomainName="amazon-connect-fan360-fans", ProfileId="p-ava", Attributes={"can_email_marketing": "false"})
        obj = json.loads(self.p.PROFILES.put_profile_object.call_args.kwargs["Object"])
        self.assertEqual((obj["preference_id"], obj["state"]), ("cricket-a:email:marketing", "opted_out"))
        self.assertIn("pipeline/state/cricket/realtime-preferences/cricket-a.json", self.s3.objects)

    def test_an_older_change_is_skipped_and_a_bad_one_is_retried(self):
        self.p.PROFILES.list_profile_objects.return_value = {"Items": [{"Object": json.dumps(
            {"updated_at": "2026-11-12T09:00:00Z", "state": "opted_in"})}]}
        bad = self.message(channel="fax")
        bad["messageId"] = "m2"
        out = self.p.preference({"Records": [self.message(), bad]})
        self.assertEqual(out, {"batchItemFailures": [{"itemIdentifier": "m2"}]})
        self.p.PROFILES.update_profile.assert_not_called()

    def test_the_nightly_batch_keeps_a_real_time_opt_out_its_export_predates(self):
        self.run_prepare()
        self.promote()
        self.p.preference({"Records": [self.message()]})
        # Tonight's export still has Ava opted in (2026-01-01), and she is a demo fan.
        self.deliver("ticketing", preferences="record_id,channel,purpose,state,source,updated_at\n"
                                              "TIC-1,email,marketing,opted_in,ticketing,2026-01-01T00:00:00Z\n")
        self.deliver("membership")
        self.deliver("retail")
        self.run_prepare()
        self.s3.objects["entity-resolution/output/cricket/fan360-cricket-identity/J1/success/run-1-part-r-00000"] = (
            "record_id,MatchID\nTIC-1,m1\nMEM-1,m1\nRET-1,m2\n")
        self.p.build({"run": {"sport": "cricket", "batch": "b1", "workflowName": "fan360-cricket-identity"}, "jobId": "J1"})
        ava = next(json.loads(l)["o"] for l in self.s3.objects["pipeline/work/cricket/b1/profiles.jsonl"].splitlines()
                   if json.loads(l)["o"]["fan_id"] == "cricket-a")
        self.assertEqual(ava["can_email_marketing"], "false", "the real-time opt-out wins over the older export and the demo override")
        self.assertEqual(ava["can_push_marketing"], "true", "other demo preferences are untouched")


class TransformTest(unittest.TestCase):
    """Raw source data -> the per-system delivery the pipeline reads."""

    def setUp(self):
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()
        import boto3
        import importlib
        self.s3 = FakeS3()
        with mock.patch.object(boto3, "client", side_effect=lambda name, **_: self.s3 if name == "s3" else mock.MagicMock()):
            import index
            self.p = importlib.reload(index)
        self.p.S3 = self.s3
        orig = self.s3.get_paginator

        def paginator(_):
            s3 = self.s3

            class P:
                def paginate(self, Bucket, Prefix):
                    yield {"Contents": [{"Key": k, "Size": len(v)} for k, v in sorted(s3.objects.items()) if k.startswith(Prefix)]}
            return P()
        self.s3.get_paginator = paginator
        self.orig = orig

    def tearDown(self):
        self.env.stop()

    def land(self, feed, body, batch="20261111"):
        key = f"raw/cricket-ticketing/{batch}/{feed}/{feed}.csv"
        self.s3.objects[key] = body
        self.s3.objects[f"raw/cricket-ticketing/{batch}/{feed}/_READY"] = ""
        return self.p.transform({"source": "cricket-ticketing", "feed": feed, "batch": batch,
                                 "prefix": f"raw/cricket-ticketing/{batch}/{feed}/"})

    def test_an_upload_maps_columns_values_and_times_then_delivers_when_every_feed_is_in(self):
        out = self.land("customers", "AccountId,FirstName,LastName,EmailAddress,Mobile,DOB,PostCode,HomeTeam,GamesThisSeason,LastScanDate\n"
                                     "000001,Ava,King,AVA@example.com,(950) 555-0111,26/12/1962,9101,strikers,3,2026-06-10\n")
        self.assertFalse(out["delivered"])
        self.assertEqual(out["waitingFor"], ["interactions", "preferences"])
        self.land("consents", "AccountId,Channel,Purpose,OptIn,UpdatedAt\n000001,email,marketing,TRUE,29/05/2025 08:30:00\n"
                              "999999,email,marketing,FALSE,29/05/2025 08:30:00\n")
        out = self.land("scans", "AccountId,EventCode,ScanType,ScannedAt\n000001,FIX-1,SCANNED,10/06/2026 19:00:00\n")
        self.assertTrue(out["delivered"])
        base = "pipeline/input/cricket/20261111/ticketing"
        self.assertIn("TIC-000001,Ava,King,AVA@example.com", self.s3.objects[f"{base}/identity.csv"])
        self.assertEqual(self.s3.objects[f"{base}/attributes.csv"], "record_id,games_this_season,last_attended\nTIC-000001,3,2026-06-10\n")
        self.assertEqual(self.s3.objects[f"{base}/clubs.csv"], "record_id,club\nTIC-000001,strikers\n")
        self.assertIn("TIC-000001,email,marketing,opted_in,ticketing,2025-05-29T08:30:00Z", self.s3.objects[f"{base}/preferences.csv"])
        self.assertIn("TIC-000001,FIX-1,attend,2026-06-10T19:00:00Z", self.s3.objects[f"{base}/interactions.csv"])
        manifest = json.loads(self.s3.objects[f"{base}/manifest.json"])
        self.assertEqual((manifest["system"], manifest["records"], manifest["landing"]), ("ticketing", 1, "upload"))
        self.assertEqual(manifest["dropped"], {"preferences": 1}, "rows for records the system did not send are dropped and counted")
        raw = {k for k in self.s3.objects if k.startswith("raw/")}
        self.assertEqual(len(raw), 6, "Transform never writes the raw zone")

    def test_a_second_landing_of_a_batch_waits_for_all_its_feeds_again(self):
        customers = ("AccountId,FirstName,LastName,EmailAddress,Mobile,DOB,PostCode,HomeTeam,GamesThisSeason,LastScanDate\n"
                     "000001,Ava,King,a@example.com,,,,,,\n")
        self.land("customers", customers)
        self.land("consents", "AccountId,Channel,Purpose,OptIn,UpdatedAt\n000001,email,marketing,TRUE,29/05/2025 08:30:00\n")
        self.assertTrue(self.land("scans", "AccountId,EventCode,ScanType,ScannedAt\n")["delivered"])
        again = self.land("customers", customers)
        self.assertFalse(again["delivered"], "old staged feeds must not complete a new round")
        self.assertEqual(again["waitingFor"], ["interactions", "preferences"])

    def test_a_stream_splits_events_by_type(self):
        lines = [{"type": "user", "user_id": "000001", "given_name": "Ava", "family_name": "King", "login": "a@example.com", "active": True},
                 {"type": "consent", "user_id": "000001", "channel": "push", "purpose": "marketing", "granted": True, "ts": "2026-11-11T01:00:00Z"},
                 {"type": "device", "user_id": "000001", "device_id": "d1", "os": "ios", "push_token": "t", "test_device": "false"},
                 {"type": "interaction", "user_id": "000001", "item_id": "MER-1", "action": "view", "ts": 1794355559635},
                 {"type": "unknown", "user_id": "000001"}]
        self.s3.objects["raw/cricket-app/stream/events/20261111/part-1"] = "\n".join(json.dumps(l) for l in lines) + "\n"
        # The same day's later object repeats the user with a new login, without a trailing newline,
        # as Firehose writes it. The later row wins; nothing is doubled.
        again = {**lines[0], "login": "new@example.com"}
        self.s3.objects["raw/cricket-app/stream/events/20261111/part-2"] = json.dumps(again) + "\n" + json.dumps(lines[3])
        out = self.p.transform({"source": "cricket-app", "feed": "events", "batch": "20261111",
                                "prefix": "raw/cricket-app/stream/events/20261111/"})
        self.assertTrue(out["delivered"])
        base = "pipeline/input/cricket/20261111/app"
        self.assertIn("APP-000001,push,marketing,opted_in,app,2026-11-11T01:00:00Z", self.s3.objects[f"{base}/preferences.csv"])
        self.assertIn("d1,APP-000001,APNS,t,false", self.s3.objects[f"{base}/devices.csv"])
        self.assertIn("APP-000001,MER-1,view,2026-11-11T", self.s3.objects[f"{base}/interactions.csv"])
        identity = self.s3.objects[f"{base}/identity.csv"].splitlines()
        self.assertEqual(len(identity), 2, "one identity row per user")
        self.assertIn("new@example.com", identity[1])
        self.assertEqual(len(self.s3.objects[f"{base}/interactions.csv"].splitlines()), 2)
        self.assertEqual(out["kinds"]["identity"]["replaced"], 1)

    def test_transform_refuses_feeds_outside_the_source_raw_zone(self):
        for event in [{"source": "darts-ticketing", "feed": "customers", "batch": "b", "prefix": "raw/darts-ticketing/b/customers/"},
                      {"source": "cricket-ticketing", "feed": "nope", "batch": "b", "prefix": "raw/cricket-ticketing/b/nope/"},
                      {"source": "cricket-ticketing", "feed": "customers", "batch": "b", "prefix": "pipeline/state/cricket/"},
                      {"source": "cricket-ticketing", "feed": "customers", "batch": "b", "prefix": "raw/cricket-ticketing/../x/"}]:
            with self.assertRaises(ValueError):
                self.p.transform(event)


if __name__ == "__main__":
    unittest.main()
