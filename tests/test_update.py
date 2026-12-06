"""Moving git sources to releases"""

import pytest
from conftest import URL, commit, git, head

from uv_release_manager.cli import main
from uv_release_manager.update import mirror

PYPROJECT = """\
[project]
name = "app"
version = "0.1"
dependencies = ["lib>=0.1"]

[tool.uv.sources]
lib = {{ git = "{lib}", rev = "{rev}" }}
"""


@pytest.fixture
def app(make_repo, tmp_path):
    """lib: v0.1.0 < pinned commit < v0.2.0 < v0.3.0"""
    lib = make_repo("lib")
    commit(lib, "feat: one")
    git(lib, "tag", "v0.1.0")
    rev = commit(lib, "feat: pinned")
    commit(lib, "fix: two")
    git(lib, "tag", "v0.2.0")
    commit(lib, "feat: three")
    git(lib, "tag", "v0.3.0")

    app = tmp_path / "app"
    app.mkdir()
    (app / "pyproject.toml").write_text(PYPROJECT.format(lib=lib, rev=rev))
    return app


def run(app, *args):
    return main(["-C", str(app), "update", *args])


def text(app):
    return (app / "pyproject.toml").read_text()


def test_next(app):
    assert run(app, "--to", "next") == 0
    assert 'tag = "v0.2.0"' in text(app) and "rev =" not in text(app)
    assert '"lib>=0.2.0"' in text(app)


def test_latest(app):
    assert run(app, "--to", "latest") == 0
    assert 'tag = "v0.3.0"' in text(app) and '"lib>=0.3.0"' in text(app)


def test_ask(app, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "l")
    assert run(app) == 0
    out = capsys.readouterr().out
    assert "[n] next release containing it: v0.2.0" in out
    assert "[l] latest release containing it: v0.3.0" in out
    assert 'tag = "v0.3.0"' in text(app)


def test_skip_unpublished(app, index):
    """Releases that are not on PyPI are not proposed"""
    index.missing.add(("lib", "0.2.0"))
    assert run(app, "--to", "next") == 0
    assert 'tag = "v0.3.0"' in text(app)


def test_drop_source_and_dry_run(app):
    before = text(app)
    assert run(app, "--to", "next", "--dry-run") == 0
    assert text(app) == before
    assert run(app, "--to", "next", "--drop-source") == 0
    assert "[tool.uv.sources]" in text(app) and "lib = {" not in text(app)
    assert '"lib>=0.2.0"' in text(app)


def test_no_release_contains_the_commit(make_repo, tmp_path, capsys):
    """A commit after the last release: older releases are not proposed"""
    lib = make_repo("lib2")
    commit(lib, "feat: one")
    git(lib, "tag", "v0.1.0")
    rev = commit(lib, "feat: unreleased")
    app = tmp_path / "app2"
    app.mkdir()
    (app / "pyproject.toml").write_text(PYPROJECT.format(lib=lib, rev=rev))
    before = text(app)
    for to in ("next", "latest"):
        assert run(app, "--to", to) == 0
        assert "no release on PyPI contains" in capsys.readouterr().out
    assert text(app) == before


def test_released_source_unchanged(app, capsys):
    assert run(app, "--to", "latest") == 0
    capsys.readouterr()
    # Already at the latest release
    assert run(app, "--all", "--to", "latest") == 0
    assert "is release v0.3.0" in capsys.readouterr().out


def test_mirror_deleted_tag(lib):
    path = mirror(URL)
    git(lib, "push", "-q", "origin", ":v0.1.0")
    assert mirror(URL) == path
    assert git(path, "tag") == ""


def test_mirror_after_new_commits(lib):
    """Fetching in a tree-less clone: the new commits refer to files that the
    clone does not have, and that the remote does not send again"""
    (lib / "sub").mkdir()
    commit(lib, "feat: unchanged file", "sub/unchanged.txt")
    git(lib, "push", "-q")
    path = mirror(URL)
    commit(lib, "feat: more")
    git(lib, "push", "-q")
    inode = path.stat().st_ino
    assert mirror(URL) == path
    assert path.stat().st_ino == inode  # fetched, not cloned again
    assert git(path, "rev-parse", "main") == head(lib)


def test_mirror_damaged(lib):
    path = mirror(URL)
    (path / "HEAD").unlink()
    assert git(mirror(URL), "rev-parse", "main") == head(lib)
    assert [p.name for p in path.parent.iterdir()] == [path.name]
