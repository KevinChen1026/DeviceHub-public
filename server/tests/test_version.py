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


# --- scripts/bump_version.py: check everything, then write ------------------


def _bump_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("bump_version", REPO / "scripts/bump_version.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_repo(tmp_path, bump):
    (tmp_path / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    for name, pattern in bump.TARGETS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        line = "__version__" if "__version__" in pattern else "version"
        path.write_text(f'[x]\n{line} = "1.0.0"\n', encoding="utf-8")
    return tmp_path


def test_bump_updates_every_file(tmp_path):
    bump = _bump_module()
    repo = _fake_repo(tmp_path, bump)
    bump.apply(repo, "1.1.0", bump.plan(repo, "1.1.0"))
    assert (repo / "VERSION").read_text(encoding="utf-8") == "1.1.0\n"
    for name, _ in bump.TARGETS:
        assert '"1.1.0"' in (repo / name).read_text(encoding="utf-8")


def test_bump_changes_nothing_when_a_later_file_is_bad(tmp_path):
    bump = _bump_module()
    repo = _fake_repo(tmp_path, bump)
    (repo / "agents/windows/pyproject.toml").write_text("no version here\n", encoding="utf-8")
    (repo / "server/app/__init__.py").unlink()
    with pytest.raises(bump.BumpError) as caught:
        bump.plan(repo, "1.1.0")
    message = str(caught.value)
    assert "agents/windows/pyproject.toml" in message and "server/app/__init__.py" in message
    assert (repo / "VERSION").read_text(encoding="utf-8") == "1.0.0\n"
    assert '"1.0.0"' in (repo / "pyproject.toml").read_text(encoding="utf-8")


def test_bump_names_the_files_already_changed_when_a_write_fails(tmp_path, monkeypatch):
    bump = _bump_module()
    repo = _fake_repo(tmp_path, bump)
    changes = bump.plan(repo, "1.1.0")
    real = Path.write_text
    third = changes[2][0]

    def flaky(self, *args, **kwargs):
        if self == third:
            raise OSError("disk full")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", flaky)
    with pytest.raises(bump.BumpError) as caught:
        bump.apply(repo, "1.1.0", changes)
    message = str(caught.value)
    assert third.relative_to(repo).as_posix() in message and "disk full" in message
    assert "VERSION" in message and changes[1][0].relative_to(repo).as_posix() in message
