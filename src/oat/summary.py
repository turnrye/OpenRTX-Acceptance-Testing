# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A run at a glance, as Markdown: a pass/fail table of its tests, and the
metrics it recorded (Record Value), for a message or a pull request.

    uv run python -m oat.summary runs/id5100-full

The argument is a run's output directory, or a published results folder.
"""

import argparse
import re
from pathlib import Path

from robot.api import ExecutionResult

from oat.results import run_measurements


def summary(run: Path) -> str:
    run = Path(run)
    result = ExecutionResult(str(run / "output.xml"))
    suite = result.suite
    meta = suite.metadata
    lines = [f"## {suite.name}", ""]
    for k in ("Firmware", "DSP", "Hardware", "Station", "Suite commit"):
        if k in meta:
            lines.append(f"- {k}: {meta[k]}")
    stats = suite.statistics
    lines += ["", f"**{stats.passed} passed, {stats.failed} failed, "
              f"{stats.skipped} skipped** in {suite.elapsed_time}", "",
              "| Test | Status | Tags | Message |", "|---|---|---|---|"]
    for t in suite.all_tests:
        tags = " ".join(sorted(x for x in t.tags
                               if x.startswith(("mode:", "needs:"))))
        msg = t.message or ""
        if msg.startswith("*HTML*"):
            # A rerun merged in: say so, without Robot's markup
            msg = "rerun: " + re.sub(r"<[^>]+>", " ", msg.split(
                "Old status", 1)[0]).replace("*HTML*", "").split(
                "New status:", 1)[-1].strip()
        msg = " ".join(msg.split())[:120]
        lines.append(f"| {t.longname.split('.', 1)[-1]} | {t.status} | "
                     f"{tags} | {msg.replace('|', '/')} |")
    try:
        m = run_measurements(run) if not (run / "measurements.json").exists() \
            else __import__("json").loads((run / "measurements.json")
                                          .read_text())
    except ValueError:
        m = {"records": []}
    values = [r for r in m.get("records", []) if r.get("kind") == "value"]
    if values:
        lines += ["", "| Metric | Value | Test |", "|---|---|---|"]
        for r in values:
            v = r["value"]
            shown = f"{v:.0f}" if abs(v) >= 100 else f"{v:.3g}"
            lines.append(f"| {r['field']} | {shown} {r.get('unit', '')} | "
                         f"{r.get('test', '')} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("run")
    print(summary(Path(ap.parse_args().run)), end="")


if __name__ == "__main__":
    main()
