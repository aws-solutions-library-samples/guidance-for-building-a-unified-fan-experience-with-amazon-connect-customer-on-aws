# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Scripts use the README's Region and survive a brief network drop during a long wait."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import common  # noqa: E402


class EndpointConnectionError(Exception):
    """Stands in for botocore's error of the same name; poll matches on the name."""


class AlignRegionTest(unittest.TestCase):
    def test_aws_region_wins_over_the_profile_default(self):
        env = {"AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "ap-southeast-2"}
        common.align_region(env)
        self.assertEqual(env["AWS_DEFAULT_REGION"], "us-east-1")

    def test_unset_aws_region_leaves_the_default_alone(self):
        env = {"AWS_DEFAULT_REGION": "ap-southeast-2"}
        common.align_region(env)
        self.assertEqual(env, {"AWS_DEFAULT_REGION": "ap-southeast-2"})


class PollTest(unittest.TestCase):
    def test_retries_a_transient_network_error(self):
        calls = []

        def flaky(**kwargs):
            calls.append(kwargs)
            if len(calls) < 3:
                raise EndpointConnectionError("could not connect")
            return {"status": "RUNNING"}

        self.assertEqual(common.poll(flaky, sleep=lambda _: None, executionArn="x"), {"status": "RUNNING"})
        self.assertEqual(len(calls), 3)

    def test_other_errors_are_not_retried(self):
        calls = []

        def broken():
            calls.append(1)
            raise ValueError("access denied")

        with self.assertRaises(ValueError):
            common.poll(broken, sleep=lambda _: None)
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_the_last_attempt(self):
        def down():
            raise EndpointConnectionError("still down")

        with self.assertRaises(EndpointConnectionError):
            common.poll(down, attempts=3, sleep=lambda _: None)


if __name__ == "__main__":
    unittest.main()
