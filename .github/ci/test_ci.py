# SPDX-License-Identifier: GPL-2.0-only
"""Behavioural tests for the CI test-plan contract."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from check_test_parity import check_parity, main, matrix_stages


class PublicTestParity(unittest.TestCase):
    def setUp(self):
        self.tests = [
            {"name": name, "suite": [f"open-blaster:{suite}"]}
            for suite, name in (
                ("smoke", "demo"),
                ("gtk", "fr-dejavu"), ("gtk", "en-dejavu"),
                ("gtk", "fr-noto"), ("gtk", "en-noto"),
                ("pipewire", "route"), ("pipewire", "mixer"),
                ("pipewire", "rate"), ("pipewire", "metadata"),
            )
        ] + [
            {"name": "build-products", "suite": ["open-blaster"]},
            {"name": "manifest", "suite": ["open-blaster:kit"]},
        ]
        for test in self.tests:
            suite = test["suite"][0].partition(":")[2]
            command = ["/usr/bin/python3", "-I", "-B", "/src/packaging/meson_stage.py", "/build"]
            test["cmd"] = command + (["run", suite, test["name"]] if suite else ["check-products"])
        self.stages = ["demo", "dejavu", "noto", "route", "mixer", "rate",
                       "metadata", "package"]

    def test_exact_public_plan_and_explicit_private_exception(self):
        check_parity(self.tests, self.stages)

    def test_public_plan_without_private_comparison(self):
        check_parity(self.tests[:-1], self.stages)

    def test_new_public_meson_test_is_rejected(self):
        self.tests.append({"name": "new", "suite": ["open-blaster:gtk"]})
        with self.assertRaisesRegex(ValueError, "new"):
            check_parity(self.tests, self.stages)

    def test_missing_or_duplicate_matrix_stage_is_rejected(self):
        for stages in (self.stages[:-1], self.stages + ["demo"]):
            with self.subTest(stages=stages), self.assertRaises(ValueError):
                check_parity(self.tests, stages)

    def test_missing_meson_case_is_rejected(self):
        self.tests.pop(1)
        with self.assertRaises(ValueError):
            check_parity(self.tests, self.stages)

    def test_unknown_kit_case_is_not_silently_excluded(self):
        self.tests.append({"name": "extra", "suite": ["open-blaster:kit"]})
        with self.assertRaisesRegex(ValueError, "extra"):
            check_parity(self.tests, self.stages)

    def test_changed_meson_command_is_rejected(self):
        self.tests[1]["cmd"][-1] = "another-test"
        with self.assertRaisesRegex(ValueError, "command"):
            check_parity(self.tests, self.stages)

    def test_workflow_matrix_uses_the_execution_plan(self):
        workflow = Path(".github/workflows/test.yml").read_text()
        check_parity(self.tests, matrix_stages(workflow))

    def test_dispatch_runs_both_languages_and_propagates_failures(self):
        with patch("sys.argv", ["check_test_parity.py", "--run", "noto"]), \
             patch("check_test_parity.subprocess.run") as run:
            main()
        self.assertEqual([call.args[0][-2:] for call in run.call_args_list],
                         [["gtk", "fr-noto"], ["gtk", "en-noto"]])
        self.assertTrue(all(call.kwargs == {"check": True} for call in run.call_args_list))
        with patch("sys.argv", ["check_test_parity.py", "--run", "noto"]), \
             patch("check_test_parity.subprocess.run",
                   side_effect=subprocess.CalledProcessError(1, "test")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                main()
            self.assertEqual(run.call_count, 1)


class WorkflowPolicy(unittest.TestCase):
    def test_source_artifact_restriction(self):
        workflow = Path(".github/workflows/test.yml").read_text()
        condition = ("success() && github.repository == 's3boun3t/Open-Blaster' && "
                     "(startsWith(github.ref, 'refs/tags/') || "
                     "(github.event_name == 'workflow_dispatch' && "
                     "github.ref == 'refs/heads/codex/public-alpha'))")
        self.assertIn(f"if: {condition}", workflow)
        cases = [
            (True, "s3boun3t/Open-Blaster", "push", "refs/tags/v1", True),
            (True, "s3boun3t/Open-Blaster", "workflow_dispatch", "refs/heads/codex/public-alpha", True),
            (True, "s3boun3t/Open-Blaster", "push", "refs/heads/codex/public-alpha", False),
            (True, "s3boun3t/Open-Blaster", "workflow_dispatch", "refs/heads/other", False),
            (True, "someone/fork", "push", "refs/tags/v1", False),
            (True, "someone/fork", "workflow_dispatch", "refs/heads/codex/public-alpha", False),
            (True, "s3boun3t/Open-Blaster", "pull_request", "refs/pull/1/merge", False),
            (False, "s3boun3t/Open-Blaster", "push", "refs/tags/v1", False),
        ]
        for success, repository, event, ref, expected in cases:
            with self.subTest(success=success, repository=repository, event=event, ref=ref):
                allowed = success and repository == "s3boun3t/Open-Blaster" and (
                    ref.startswith("refs/tags/") or
                    (event == "workflow_dispatch" and ref == "refs/heads/codex/public-alpha"))
                self.assertEqual(allowed, expected)

    def test_concurrency_is_scoped_to_same_pr(self):
        workflow = Path(".github/workflows/test.yml").read_text()
        group = ("group: ${{ github.workflow }}-${{ github.event_name == 'pull_request' && "
                 "format('pr-{0}', github.event.pull_request.number) || "
                 "format('run-{0}-{1}', github.run_id, github.run_attempt) }}")
        self.assertIn(group, workflow)
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", workflow)


if __name__ == "__main__":
    unittest.main()
