#!/usr/bin/env python3
"""Summarize a Trivy JSON report and decide how to remediate it.

Only vulnerabilities with a published fix are counted (scan with --ignore-unfixed).
Findings are split into:
  * python: packages pinned in requirements.lock -> upgrade them in the lock
  * rebuild: OS packages and anything else -> fixed by a fresh, no-cache rebuild
             (newer base image + apt-get upgrade in the Dockerfile)

Writes a Markdown summary to --summary (and $GITHUB_STEP_SUMMARY), and these
keys to $GITHUB_OUTPUT: fixable (true/false), count, python_packages (space-separated).
Exits 1 with --fail-on-fixable when any fixable vulnerability is present.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_packages(lock_path: Path) -> set[str]:
    names = set()
    for line in lock_path.read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==", line)
        if m:
            names.add(normalize(m.group(1)))
    return names


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("report", type=Path, help="Trivy JSON report")
    ap.add_argument("--lock", type=Path, default=Path("requirements.lock"))
    ap.add_argument("--summary", type=Path, help="Write Markdown summary here")
    ap.add_argument("--title", default="Vulnerability scan")
    ap.add_argument("--fail-on-fixable", action="store_true")
    args = ap.parse_args()

    report = json.loads(args.report.read_text())
    locked = locked_packages(args.lock) if args.lock.exists() else set()

    rows: list[tuple[str, ...]] = []
    python_pkgs: set[str] = set()
    seen: set[tuple[str, str]] = set()
    for result in report.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            if not v.get("FixedVersion"):
                continue
            key = (v["VulnerabilityID"], v["PkgName"])
            if key in seen:
                continue
            seen.add(key)
            is_locked_python = result.get("Type") == "python-pkg" and normalize(v["PkgName"]) in locked
            action = "upgrade in lock" if is_locked_python else "rebuild"
            if is_locked_python:
                python_pkgs.add(normalize(v["PkgName"]))
            rows.append((
                v.get("Severity", ""), v["VulnerabilityID"], v["PkgName"],
                v.get("InstalledVersion", ""), v["FixedVersion"], action,
            ))

    rows.sort(key=lambda r: ({"CRITICAL": 0, "HIGH": 1}.get(r[0], 2), r[2], r[1]))
    lines = [f"## {args.title}", ""]
    if rows:
        lines += [
            f"**{len(rows)} fixable vulnerabilities** in `{report.get('ArtifactName', '?')}`",
            "",
            "| Severity | ID | Package | Installed | Fixed in | Remediation |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        lines += [f"| {' | '.join(r)} |" for r in rows]
    else:
        lines.append(f"No fixable vulnerabilities in `{report.get('ArtifactName', '?')}`.")
    summary = "\n".join(lines) + "\n"

    print(summary)
    if args.summary:
        args.summary.write_text(summary)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a") as fh:
            fh.write(summary)
    if gh_output := os.environ.get("GITHUB_OUTPUT"):
        with open(gh_output, "a") as fh:
            fh.write(f"fixable={'true' if rows else 'false'}\n")
            fh.write(f"count={len(rows)}\n")
            fh.write(f"python_packages={' '.join(sorted(python_pkgs))}\n")

    return 1 if (args.fail_on_fixable and rows) else 0


if __name__ == "__main__":
    sys.exit(main())
