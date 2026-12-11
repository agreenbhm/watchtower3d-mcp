#!/usr/bin/env python3
"""Bump the patch version in pyproject.toml and the package __init__; print the new version."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PYPROJECT = Path("pyproject.toml")
INIT = Path("src/watchtower3d_mcp/__init__.py")


def existing_tags() -> set[str]:
    out = subprocess.run(["git", "tag", "--list", "v*"], capture_output=True, text=True, check=True)
    return set(out.stdout.split())


def main() -> int:
    text = PYPROJECT.read_text()
    m = re.search(r'^version = "(\d+)\.(\d+)\.(\d+)"', text, re.M)
    if not m:
        sys.exit("version not found in pyproject.toml")
    major, minor, patch = map(int, m.groups())
    tags = existing_tags()
    patch += 1
    while f"v{major}.{minor}.{patch}" in tags:
        patch += 1
    new = f"{major}.{minor}.{patch}"

    PYPROJECT.write_text(text[: m.start()] + f'version = "{new}"' + text[m.end():])
    init = INIT.read_text()
    init, n = re.subn(r'^__version__ = "[^"]+"', f'__version__ = "{new}"', init, flags=re.M)
    if n != 1:
        sys.exit("__version__ not found")
    INIT.write_text(init)
    print(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
