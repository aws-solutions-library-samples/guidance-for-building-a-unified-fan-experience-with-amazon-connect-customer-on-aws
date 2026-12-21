# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Guards for findings a code scan raised once, so they cannot come back unnoticed."""

import ast
import os
import subprocess  # nosec B404 # lists tracked files with git
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import common  # noqa: E402


def tracked_python():
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True)  # nosec B603 B607 # fixed git command
    return [os.path.join(ROOT, f) for f in out.stdout.split()]


class HygieneTest(unittest.TestCase):
    def test_every_text_file_is_opened_as_utf8(self):
        # Without an encoding, open() uses the machine's locale, which breaks non-ASCII names on Windows.
        missing = []
        for path in tracked_python():
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
                    mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "r"
                    if "b" not in str(mode) and "encoding" not in {k.arg for k in node.keywords}:
                        missing.append(f"{os.path.relpath(path, ROOT)}:{node.lineno}")
        self.assertEqual(missing, [])

    def test_no_function_has_a_mutable_default(self):
        found = []
        for path in tracked_python():
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in node.args.defaults + node.args.kw_defaults:
                        if isinstance(default, (ast.Dict, ast.List, ast.Set)):
                            found.append(f"{os.path.relpath(path, ROOT)}:{node.lineno} {node.name}")
        self.assertEqual(found, [])

    def test_deployment_name_is_checked_before_it_reaches_a_command(self):
        for good in ("fan360", "club-2", "ab"):
            self.assertEqual(common.deployment_name(good), good)
        for bad in ("Fan360", "x", "a; rm -rf /", "-c", "club_2", "a" * 21, "$(id)"):
            with self.assertRaises(SystemExit, msg=bad):
                common.deployment_name(bad)

    def test_tools_resolve_to_a_full_path_or_fail_clearly(self):
        self.assertTrue(os.path.isabs(common.tool("git")))
        with self.assertRaises(SystemExit):
            common.tool("no-such-tool-for-unified-fan-experience")


if __name__ == "__main__":
    unittest.main()
