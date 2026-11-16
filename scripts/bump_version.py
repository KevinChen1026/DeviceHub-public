"""Set the DeviceHub version everywhere it is written down.

    uv run python scripts/bump_version.py 0.4.0

VERSION (repo root) is the source of truth; this copies it into the places
that need it as a literal (package metadata, the server and agent code),
then refreshes uv.lock. server/tests/test_version.py fails if any of them
drift apart. Release steps: README.md, "發版".

Every file is checked first; nothing is written unless all of them are fine.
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


class BumpError(Exception):
    """The message says what was (not) changed."""


def plan(repo: Path, version: str) -> list[tuple[Path, str, str]]:
    """(path, old version, new text) for every file. Reads only.

    A missing file or a pattern that no longer matches raises before
    anything is written, so the tree is never left half updated.
    """
    changes = []
    problems = []
    version_file = repo / "VERSION"
    if version_file.is_file():
        old = version_file.read_text(encoding="utf-8").strip()
        changes.append((version_file, old, version + "\n"))
    else:
        problems.append("VERSION: file not found")
    for name, pattern in TARGETS:
        path = repo / name
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            problems.append(f"{name}: cannot read ({error.strerror or error})")
            continue
        match = re.search(pattern, text)
        if match is None:
            problems.append(f"{name}: no version found")
            continue
        start, end = match.span(1)
        changes.append((path, match.group(1), text[:start] + version + text[end:]))
    if problems:
        raise BumpError("nothing was changed; fix these first:\n  " + "\n  ".join(problems))
    return changes


def apply(repo: Path, version: str, changes: list[tuple[Path, str, str]]) -> None:
    written = []
    for path, old, text in changes:
        name = path.relative_to(repo).as_posix()
        try:
            path.write_text(text, encoding="utf-8", newline="\n")
        except OSError as error:
            done = "\n  ".join(written) or "(none)"
            raise BumpError(
                f"writing {name} failed ({error}).\n"
                f"Already changed to {version}:\n  {done}\n"
                "Fix the cause and run this again, or `git checkout` those files."
            ) from error
        written.append(name)
        print(f"{name}: {old} -> {version}")


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1]):
        print("usage: bump_version.py X.Y.Z", file=sys.stderr)
        return 2
    version = sys.argv[1]
    try:
        apply(REPO, version, plan(REPO, version))
    except BumpError as error:
        print(error, file=sys.stderr)
        return 1
    subprocess.run(["uv", "lock"], cwd=REPO, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
