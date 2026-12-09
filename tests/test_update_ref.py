"""Moving git sources to other commits (update-ref)"""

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
    return main(["-C", str(app), "update-ref", *args])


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
    before = text(app)
    assert run(app) == 0
    out = capsys.readouterr().out
    assert "3 commit(s) behind the default branch" in out
    for i in range(5):
        assert f"feat: change {i}" in out
    assert "tag: v0.2.0" in out
    assert f"● {git(lib, 'rev-parse', 'HEAD~3')[:12]}" in out
    assert f"would move to {head(lib)[:12]}" in out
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


def test_apply(app, lib, capsys):
    assert run(app, "--apply") == 0
    assert f'rev = "{head(lib)}"' in text(app)
    capsys.readouterr()
    assert run(app, "--apply") == 0
    assert "on the default branch" in capsys.readouterr().out


def test_apply_ref(app, lib):
    assert run(app, "lib", "--ref", "HEAD~1", "--apply") == 0
    assert f'rev = "{git(lib, "rev-parse", "HEAD~1")}"' in text(app)
    commit(lib, "feat: new")
    assert run(app, "--ref", "v0.2.0", "--apply") == 0
    assert f'rev = "{git(lib, "rev-parse", "v0.2.0")}"' in text(app)


def test_errors(app, capsys):
    assert run(app, "--ref", "nope", "--apply") == 1
    assert "no commit nope" in capsys.readouterr().out
    assert run(app, "other") == 1
    assert "no git source for other" in capsys.readouterr().out
