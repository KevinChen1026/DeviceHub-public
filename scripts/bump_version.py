"""Set the DeviceHub version everywhere it is written down.

    uv run python scripts/bump_version.py 0.4.0

VERSION (repo root) is the source of truth; this copies it into the places
that need it as a literal (package metadata, the server and agent code),
then refreshes uv.lock. server/tests/test_version.py fails if any of them
drift apart. Release steps: README.md, "發版".
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# (file, pattern whose group 1 is the version)
TARGETS = [
    ("pyproject.toml", r'(?m)^version = "([^"]+)"'),
    ("shared/pyproject.toml", r'(?m)^version = "([^"]+)"'),
    ("server/pyproject.toml", r'(?m)^version = "([^"]+)"'),
    ("agents/windows/pyproject.toml", r'(?m)^version = "([^"]+)"'),
    ("server/app/__init__.py", r'(?m)^__version__ = "([^"]+)"'),
    ("agents/windows/devicehub_agent/__init__.py", r'(?m)^__version__ = "([^"]+)"'),
]


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1]):
        print("usage: bump_version.py X.Y.Z", file=sys.stderr)
        return 2
    version = sys.argv[1]
    (REPO / "VERSION").write_text(version + "\n", encoding="utf-8", newline="\n")
    for name, pattern in TARGETS:
        path = REPO / name
        text = path.read_text(encoding="utf-8")
        match = re.search(pattern, text)
        if match is None:
            print(f"no version found in {name}", file=sys.stderr)
            return 1
        start, end = match.span(1)
        path.write_text(text[:start] + version + text[end:], encoding="utf-8", newline="\n")
        print(f"{name}: {match.group(1)} -> {version}")
    subprocess.run(["uv", "lock"], cwd=REPO, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
