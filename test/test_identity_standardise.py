# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import identity  # noqa: E402


class StandardiseTest(unittest.TestCase):
    def test_every_source_format_becomes_the_same_e164(self):
        formats = ["950-555-0142", "+19505550142", "(950) 555.0142", "+1 950 555 0142"]
        self.assertEqual({identity.e164(p) for p in formats}, {"+19505550142"})

    def test_empty_phone_stays_empty(self):
        self.assertEqual(identity.e164(""), "")


if __name__ == "__main__":
    unittest.main()
