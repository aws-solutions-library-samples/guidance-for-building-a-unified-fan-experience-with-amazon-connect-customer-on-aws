# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import load_test  # noqa: E402


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body.decode("utf-8")


class SnapshotLayoutTest(unittest.TestCase):
    def test_writes_snapshot_files_and_summary_like_customer_profiles(self):
        s3 = FakeS3()
        ids = ["a" * 32, "b" * 32, "c" * 32]
        key = load_test.write_snapshot(s3, "bucket", "run1", ids, fans=10, files=3)
        self.assertTrue(key.startswith("load-test/input/run1/"))
        summary = json.loads(s3.objects[key])
        self.assertEqual(summary["status"], "Success")
        self.assertEqual(sum(f["engagementTargetCount"] for f in summary["files"]), 10)
        written = [json.loads(line)["ProfileId"] for f in summary["files"]
                   for line in s3.objects[f["filePath"]].splitlines()]
        self.assertEqual(len(written), 10)
        self.assertTrue(set(written) <= set(ids))
        for f in summary["files"]:
            self.assertTrue(f["filePath"].startswith("load-test/") and f["filePath"].endswith(".jsonl"))

    def test_never_writes_outside_the_load_test_prefix(self):
        s3 = FakeS3()
        load_test.write_snapshot(s3, "bucket", "run2", ["d" * 32], fans=5, files=2)
        self.assertTrue(all(k.startswith("load-test/") for k in s3.objects))


if __name__ == "__main__":
    unittest.main()
