"""Commands on a project repository with a (local, bare) remote"""

import subprocess

import pytest
from conftest import commit, git

from uv_release_manager.cli import main, normalize_tag

PYPROJECT = """\
[project]
name = "app"
version = "0.1"
dependencies = ["lib>=0.1"]

[tool.uv.sources]
lib = {{ git = "{lib}", tag = "v0.2.0" }}
"""


@pytest.fixture
def app(make_repo, tmp_path):
    lib = make_repo("lib")
    commit(lib, "feat: lib")
    git(lib, "tag", "v0.2.0")

    app = make_repo("app")
    (app / "pyproject.toml").write_text(PYPROJECT.format(lib=lib))
    git(app, "add", "pyproject.toml")
    git(app, "commit", "-q", "-m", "feat: first")
    git(app, "tag", "v0.1.0")
    commit(app, "feat: new feature")

    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(app, "remote", "add", "origin", str(remote))
    git(app, "push", "-q", "-u", "origin", "main", "--tags")
    return app


def run(app, *args):
    return main(["-C", str(app), *args])


def test_check_outdated_then_bump(app, capsys):
    assert run(app, "check") == 1
    assert "allow older versions" in capsys.readouterr().out

    assert run(app, "bump") == 0
    assert '"lib>=0.2.0"' in (app / "pyproject.toml").read_text()

    # The bump is not committed
    assert run(app, "check") == 1
    assert "uncommitted changes (pyproject.toml)" in capsys.readouterr().out
    git(app, "commit", "-q", "-am", "build(deps): lib 0.2.0")
    assert run(app, "check") == 1
    assert "not pushed" in capsys.readouterr().out
    git(app, "push", "-q")
    assert run(app, "check") == 0
    assert "Ready to release" in capsys.readouterr().out


def test_gh_release_dry_run(app, capsys):
    (app / "pyproject.toml").write_text(
        (app / "pyproject.toml").read_text().replace("lib>=0.1", "lib>=0.2")
    )
    git(app, "commit", "-q", "-am", "fix: lib bound")
    git(app, "push", "-q")

    # feat commit since v0.1.0: next minor version (git-cliff)
    assert run(app, "gh-release", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Release v0.2.0" in out
    assert "gh release create v0.2.0 --target" in out

    assert run(app, "gh-release", "0.1.0", "--dry-run") == 1
    assert "already exists" in capsys.readouterr().out


def test_gh_release_fails_fast(app, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    # Not a version
    assert run(app, "gh-release", "next") == 1
    assert not calls


def test_first_release(make_repo, tmp_path, capsys):
    """No version tag yet: v0.1.0"""
    app = make_repo("first")
    (app / "pyproject.toml").write_text('[project]\nname = "first"\nversion = "0"\n')
    (app / "cliff.toml").write_text('[git]\ntag_pattern = "v[0-9].*"\n')
    git(app, "add", ".")
    git(app, "commit", "-q", "-m", "feat: first")
    remote = tmp_path / "first.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(app, "remote", "add", "origin", str(remote))
    git(app, "push", "-q", "-u", "origin", "main")

    assert run(app, "gh-release", "--dry-run") == 0
    assert "gh release create v0.1.0" in capsys.readouterr().out


def test_normalize_tag(make_repo):
    repo = make_repo("repo")
    commit(repo, "feat: x")
    assert normalize_tag("1.2.0", repo) == "v1.2.0"  # no tag yet: v prefix
    git(repo, "tag", "0.1.0")
    assert normalize_tag("v1.2.0", repo) == "1.2.0"  # as the existing tags


def test_color(app, capsys, monkeypatch):
    run(app, "--color", "never", "check")
    assert "\033[" not in capsys.readouterr().out
    run(app, "--color", "always", "check")
    out = capsys.readouterr().out
    assert "\033[1;31m✗\033[0m lib:" in out
    assert "\033[1;31m1 problem(s): cannot release\033[0m" in out

    monkeypatch.setenv("FORCE_COLOR", "1")
    run(app, "check")
    assert "\033[1;31m✗" in capsys.readouterr().out
    monkeypatch.setenv("NO_COLOR", "1")
    run(app, "check")
    assert "\033[" not in capsys.readouterr().out


def test_gh_release_fetches_tags(app, tmp_path, capsys):
    """A release tag created on the remote (gh release) is fetched first"""
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "remote.git"), str(other))
    git(other, "tag", "v0.2.0", "origin/main")
    git(other, "push", "-q", "origin", "v0.2.0")
    commit(app, "feat: more")
    git(app, "push", "-q")
    run(app, "gh-release", "--dry-run")
    assert "Release v0.3.0" in capsys.readouterr().out
