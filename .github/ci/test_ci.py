# SPDX-License-Identifier: GPL-2.0-only
"""Behavioural tests for the CI test-plan contract."""

from hashlib import sha256
from io import BytesIO
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from unittest.mock import patch

from check_release import ASSET, BASELINE, check_package, check_readmes, prepare_delivery, readmes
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
                ("pipewire", "continuity"),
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
        self.assertIn(f"for stage in {' '.join(self.stages)}; do", workflow)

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


class ReleaseChecks(unittest.TestCase):
    def test_tag_and_both_public_downloads(self):
        documents = readmes()
        version = Path("VERSION").read_text().strip()
        check_readmes(version, "v" + version, documents)
        with self.assertRaisesRegex(ValueError, "Tag"):
            check_readmes(version, "v0.0.0", documents)
        with patch.object(Path, "read_text", return_value=f"**{version}**"):
            with self.assertRaisesRegex(ValueError, "release links"):
                check_readmes(version, None, documents)

    def test_future_release_keeps_upgrade_reference_pinned(self):
        version = "0.2.0-alpha.3"
        documents = [Path("README.md"), Path("README.fr.md")]
        asset = "open-blaster_0.2.0.alpha.3_amd64.deb"
        url = "https://github.com/s3boun3t/Open-Blaster/releases/download/v0.2.0-alpha.3"
        download = f"""[{asset}]({url}/{asset}) · [SHA256SUMS]({url}/SHA256SUMS)
grep -F "  {asset}" SHA256SUMS | sha256sum --check &&
  sudo apt install ./{asset}
"""
        updated = {
            documents[0]: f"**{version}**\n[0.2.0-alpha.3 release notes](CHANGELOG.md#020-alpha3)\n{download}",
            documents[1]: f"**{version}**\n[notes de la version 0.2.0-alpha.3](CHANGELOG.md#020-alpha3-1)\n{download}",
        }
        with patch.object(Path, "read_text", lambda path: updated[path]):
            check_readmes(version, "v" + version, documents)
        self.assertEqual(BASELINE, "0.2.0-alpha.2")
        self.assertEqual(ASSET, "open-blaster_0.2.0.alpha.2_amd64.deb")
        for path, text in updated.items():
            for field, invalid in (
                ("title only", text.replace("0.2.0-alpha.3", BASELINE).replace("**0.2.0-alpha.2**", f"**{version}**")
                 .replace(asset, ASSET).replace("020-alpha3", "020-alpha2")),
                ("label", text.replace(f"[{asset}]", f"[{ASSET}]")),
                ("tag", text.replace("/v0.2.0-alpha.3/", "/v0.2.0-alpha.2/")),
                ("package URL", text.replace(f"/{asset})", f"/{ASSET})")),
                ("checksum URL", text.replace("/v0.2.0-alpha.3/SHA256SUMS", "/v0.2.0-alpha.2/SHA256SUMS")),
                ("checksum command", text.replace(f"  {asset}", f"  {ASSET}")),
                ("install command", text.replace(f"./{asset}", "./open-blaster_0.2.0~alpha.3_amd64.deb")),
                ("notes label", text.replace("0.2.0-alpha.3", BASELINE, 2).replace("**0.2.0-alpha.2**", f"**{version}**")),
                ("notes anchor", text.replace("020-alpha3", "020-alpha2")),
            ):
                variants = {**updated, path: invalid}
                with self.subTest(path=path, field=field), patch.object(Path, "read_text", lambda p: variants[p]):
                    with self.assertRaises(ValueError):
                        check_readmes(version, "v" + version, documents)

    def test_bad_reference_never_reaches_dpkg(self):
        with patch.object(Path, "read_bytes", return_value=b"damaged"), patch("subprocess.check_output") as dpkg:
            with self.assertRaisesRegex(ValueError, "SHA256"):
                check_package(Path(ASSET), BASELINE, reference=True)
            dpkg.assert_not_called()


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.version = Path("VERSION").read_text().strip()
        self.source = self.root / "openblaster-sources.tar.gz"
        self.package = self.root / f"open-blaster_{self.version.replace('-', '~')}_amd64.deb"
        self.package.write_bytes(b"test package")
        self.output = self.root / "delivery"
        self.write_source(Path("VERSION").read_bytes())
        self.manifest = self.root / "SHA256SUMS"
        self.manifest.write_text(self.checksum(self.package))

    @staticmethod
    def checksum(path):
        return f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n"

    def write_source(self, version):
        english, french = readmes()
        files = {"VERSION": version, "README.md": english.read_bytes(), "README.fr.md": french.read_bytes(),
                 "CHANGELOG.md": Path("CHANGELOG.md").read_bytes()}
        with tarfile.open(self.source, "w:gz") as archive:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, BytesIO(data))
        self.source.with_suffix(".gz.sha256").write_text(self.checksum(self.source))

    def test_delivery_is_reproducible_and_preserves_input_names(self):
        with patch("check_release.check_package") as check:
            for output in (self.output, self.root / "repeat"):
                prepare_delivery(self.version, self.source, self.package, output)
            check.assert_called_with(self.package, self.version)
            with self.assertRaises(FileExistsError):
                prepare_delivery(self.version, self.source, self.package, self.output)
        archive = self.output / f"open-blaster-{self.version}.tar.gz"
        deb = self.output / f"open-blaster_{self.version.replace('-', '.')}_amd64.deb"
        sums = self.output / "SHA256SUMS"
        self.assertEqual(set(self.output.iterdir()), {archive, deb, sums})
        self.assertEqual(archive.read_bytes(), self.source.read_bytes())
        self.assertEqual(deb.read_bytes(), self.package.read_bytes())
        self.assertEqual(sums.read_text(), self.checksum(archive) + self.checksum(deb))
        for path in (archive, deb, sums):
            self.assertEqual(path.read_bytes(), (self.root / "repeat" / path.name).read_bytes())

    def test_invalid_input_never_creates_delivery(self):
        for path in (self.source, self.package):
            data = path.read_bytes()
            path.write_bytes(data + b"damaged")
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "SHA256"):
                prepare_delivery(self.version, self.source, self.package, self.output)
            self.assertFalse(self.output.exists())
            path.write_bytes(data)
        self.write_source(b"wrong version\n")
        with patch("check_release.check_package"), self.assertRaisesRegex(ValueError, "VERSION"):
            prepare_delivery(self.version, self.source, self.package, self.output)
        self.assertFalse(self.output.exists())


class WorkflowPolicy(unittest.TestCase):
    def test_isolated_containers_have_private_runtime_directories(self):
        runner = Path(".github/ci/container.sh").read_text()
        workflow = Path(".github/workflows/test.yml").read_text()
        apt = workflow.split("  apt-install:", 1)[1].split("  source-distribution:", 1)[0]
        for name, script in (("stage", runner), ("apt", apt)):
            with self.subTest(name=name):
                self.assertIn("--tmpfs /run:rw,nosuid,nodev,mode=755", script)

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
