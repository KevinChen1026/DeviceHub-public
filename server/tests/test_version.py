"""VERSION is the one version of the whole project (README, 發版).

scripts/bump_version.py copies it into the files below; this fails when one
of them was edited by hand or missed.
"""

import re
from pathlib import Path

import pytest

from app import __version__
from app.main import create_app
from conftest import make_settings

REPO = Path(__file__).resolve().parents[2]
VERSION = (REPO / "VERSION").read_text(encoding="utf-8").strip()


def test_version_file_holds_a_release_number():
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)


@pytest.mark.parametrize(
    ("name", "pattern"),
    [
        ("pyproject.toml", r'(?m)^version = "([^"]+)"'),
        ("shared/pyproject.toml", r'(?m)^version = "([^"]+)"'),
        ("server/pyproject.toml", r'(?m)^version = "([^"]+)"'),
        ("agents/windows/pyproject.toml", r'(?m)^version = "([^"]+)"'),
        ("agents/windows/devicehub_agent/__init__.py", r'(?m)^__version__ = "([^"]+)"'),
    ],
)
def test_every_copy_matches_version(name, pattern):
    match = re.search(pattern, (REPO / name).read_text(encoding="utf-8"))
    assert match and match.group(1) == VERSION, f"{name}: run scripts/bump_version.py"


def test_server_reports_the_version(tmp_path):
    assert __version__ == VERSION
    assert create_app(make_settings(tmp_path)).version == VERSION
