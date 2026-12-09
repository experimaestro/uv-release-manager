"""Commits of the git sources: update (to commits), list, check PACKAGE"""

import os
import subprocess

import pytest
from conftest import commit, git, head

from uv_release_manager.cli import main
from uv_release_manager.revisions import log_args

PYPROJECT = """\
[project]
name = "app"
version = "0.1"
dependencies = ["lib>=0.1"]

[tool.uv.sources]
lib = {{ git = "{lib}", rev = "{rev}" }}
"""


@pytest.fixture
def lib(make_repo):
    lib = make_repo("lib")
    for i in range(5):
        (lib / "file.txt").write_text(str(i))
        git(lib, "add", "file.txt")
        subprocess.run(
            ["git", "commit", "-q", "-m", f"feat: change {i}"],
            cwd=lib,
            check=True,
            env={**os.environ, "GIT_COMMITTER_DATE": f"2021-10-0{i + 1}T12:00:00"},
        )
    git(lib, "tag", "v0.2.0")
    return lib


@pytest.fixture
def app(lib, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    rev = git(lib, "rev-parse", "HEAD~3")
    (app / "pyproject.toml").write_text(PYPROJECT.format(lib=lib, rev=rev))
    return app


def run(app, *args):
    return main(["-C", str(app), "update", *args])


def text(app):
    return (app / "pyproject.toml").read_text()


def test_log_args():
    assert log_args("-5..", "HEAD") == ["--max-count=5", "--end-of-options", "HEAD"]
    assert log_args("2021-10-05..", "main") == [
        "--since=2021-10-05",
        "--end-of-options",
        "main",
    ]
    assert log_args("v1..2022-01-01", "HEAD") == [
        "--until=2022-01-01 23:59:59",
        "--end-of-options",
        "v1..HEAD",
    ]
    assert log_args("..v2", "HEAD") == ["--end-of-options", "v2"]


def test_show(app, lib, capsys):
    """Not interactive: shows where the source stands"""
    before = text(app)
    assert run(app) == 0
    out = capsys.readouterr().out
    assert "3 commit(s) behind the default branch" in out
    for i in range(1, 5):
        assert f"feat: change {i}" in out
    assert "tag: v0.2.0" in out
    assert f"● {git(lib, 'rev-parse', 'HEAD~3')[:12]}" in out
    assert "not interactive: choose with --to" in out
    assert text(app) == before


def test_range(app, capsys):
    assert run(app, "--range", "-2..") == 0
    out = capsys.readouterr().out
    assert "change 4" in out and "change 3" in out and "change 2" not in out
    assert "(pinned, not in the range)" in out

    assert run(app, "--range", "2021-10-04..") == 0
    out = capsys.readouterr().out
    assert "change 3" in out and "change 2" not in out

    assert run(app, "--range=..2021-10-02") == 0
    out = capsys.readouterr().out
    assert "change 1" in out and "change 2" not in out


def test_tip(app, lib, capsys):
    commit(lib, "feat: unreleased")
    assert run(app, "--to", "tip") == 0
    assert f'rev = "{head(lib)}"' in text(app)
    capsys.readouterr()
    assert run(app, "--to", "tip") == 0
    out = capsys.readouterr().out
    assert "on the default branch" in out and "lib: unchanged" in out


def test_revision(app, lib):
    assert run(app, "lib", "--to", "HEAD~1") == 0
    assert f'rev = "{git(lib, "rev-parse", "HEAD~1")}"' in text(app)
    # A release: tag and lower bound
    assert run(app, "lib", "--to", "v0.2.0") == 0
    assert 'tag = "v0.2.0"' in text(app) and "rev =" not in text(app)
    assert '"lib>=0.2.0"' in text(app)


def test_ask_revision(app, lib, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["r", "nope", "HEAD~2"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert run(app) == 0
    out = capsys.readouterr().out
    assert "[t] tip of the default branch" in out and "[r] another revision" in out
    assert "no commit nope" in out
    assert f'rev = "{git(lib, "rev-parse", "HEAD~2")}"' in text(app)


def test_errors(app, capsys):
    assert run(app, "--to", "nope") == 1
    assert "no commit nope" in capsys.readouterr().out
    assert run(app, "other") == 1
    assert "no git source for other" in capsys.readouterr().out


def test_list(app, lib, capsys):
    (app / "pyproject.toml").write_text(
        text(app)
        + f'other = {{ git = "{lib}", tag = "v0.2.0" }}\n'
        + '[dependency-groups]\ndev = ["other"]\n'
    )
    assert main(["-C", str(app), "list"]) == 0
    out = capsys.readouterr().out
    rev = git(lib, "rev-parse", "HEAD~3")
    assert f"lib: rev {rev[:12]}, 3 commit(s) behind the default branch" in out
    assert "other: tag v0.2.0, development only, on the default branch" in out
    assert main(["-C", str(app), "list", "--no-fetch"]) == 0
    assert f"lib: rev {rev[:12]}\n" in capsys.readouterr().out


def check(app, *args):
    return main(["-C", str(app), "check", "--no-push-check", *args])


def test_check_details(app, lib, capsys):
    pinned = git(lib, "rev-parse", "HEAD~3")
    check(app, "lib")
    out = capsys.readouterr().out
    assert "lib: " + pinned[:12] + " (remote), 3 commit(s) behind" in out
    assert f"● {pinned[:12]} 2021-10-02 feat: change 1" in out
    assert "more commit(s)" not in out

    for i in range(10):
        commit(lib, f"fix: more {i}")
    check(app, "lib")
    out = capsys.readouterr().out
    assert "fix: more 9" in out and "fix: more 4" not in out
    assert "⋮ 8 more commit(s)" in out
    assert f"● {pinned[:12]}" in out

    # Not on the branch any more
    git(lib, "reset", "-q", "--hard", "HEAD~14")
    commit(lib, "fix: diverged")
    check(app, "lib")
    out = capsys.readouterr().out
    assert "the pinned commit is not on the default branch" in out

    assert check(app, "nope") == 1
    assert "no git source for nope" in capsys.readouterr().out
