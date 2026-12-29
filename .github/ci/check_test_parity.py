# SPDX-License-Identifier: GPL-2.0-only
"""Check and run the public Meson test plan used by CI."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess


PLAN = {
    "demo": [("smoke", "demo")],
    "dejavu": [("gtk", "fr-dejavu"), ("gtk", "en-dejavu")],
    "noto": [("gtk", "fr-noto"), ("gtk", "en-noto")],
    **{name: [("pipewire", name)] for name in ("route", "mixer", "rate", "metadata")},
    # Package validation is not a Meson test.
    "package": [],
}
BUILD_PRODUCTS = ("", "build-products")
# The real-time playback bench is local only. Keep its Meson entry mandatory.
LOCAL_CONTINUITY = ("pipewire", "continuity")
PRIVATE_KIT = ("kit", "manifest")


def check_parity(tests, stages):
    if Counter(stages) != Counter(PLAN.keys()):
        raise ValueError(f"CI matrix differs from execution plan: {stages}")
    expected = Counter(case for stage in stages for case in PLAN[stage])
    expected[BUILD_PRODUCTS] += 1
    expected[LOCAL_CONTINUITY] += 1
    actual = Counter()
    for test in tests:
        suites = test["suite"]
        if len(suites) != 1 or not suites[0].startswith("open-blaster"):
            raise ValueError(f"Unexpected Meson suites: {test}")
        prefix, separator, suite = suites[0].partition(":")
        if prefix != "open-blaster":
            raise ValueError(f"Unexpected Meson project: {test}")
        actual[(suite if separator else "", test["name"])] += 1
    # Only this upstream ZIP comparison may be absent from the public tree.
    if actual[PRIVATE_KIT]:
        if actual[PRIVATE_KIT] != 1:
            raise ValueError("Duplicate private Kit comparison")
        del actual[PRIVATE_KIT]
    if actual != expected:
        raise ValueError(f"Meson/CI mismatch: missing={expected - actual}, extra={actual - expected}")
    for test in tests:
        suite = test["suite"][0].partition(":")[2]
        command = test["cmd"]
        suffix = ["run", suite, test["name"]] if suite else ["check-products"]
        if (len(command) != 5 + len(suffix)
                or command[0] != "/usr/bin/python3"
                or command[1:3] != ["-I", "-B"]
                or not command[3].endswith("/packaging/meson_stage.py")
                or command[5:] != suffix):
            raise ValueError(f"Unexpected Meson command: {test['name']}")


def matrix_stages(workflow):
    matches = re.findall(r"(?m)^\s+stage:\s*\[([^\]\n]+)\]\s*$", workflow)
    if len(matches) != 1:
        raise ValueError("Expected exactly one inline CI stage matrix")
    stages = [name.strip() for name in matches[0].split(",")]
    if not all(re.fullmatch(r"[a-z][a-z0-9-]*", name) for name in stages):
        raise ValueError("Invalid CI stage matrix")
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", metavar="BUILD")
    group.add_argument("--run", choices=[name for name in PLAN if name != "package"])
    args = parser.parse_args()
    if args.check:
        tests = json.loads(subprocess.check_output(["meson", "introspect", "--tests", args.check]))
        stages = matrix_stages(Path(".github/workflows/test.yml").read_text())
        check_parity(tests, stages)
        print(f"Meson/CI parity verified: {len(tests)} Meson entries, {len(stages)} CI stages")
    else:
        for suite, name in PLAN[args.run]:
            subprocess.run(["bash", "python/tests/run-isolated.sh", "--inside",
                            "meson", suite, name], check=True)


if __name__ == "__main__":
    main()
