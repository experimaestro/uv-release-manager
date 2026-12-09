"""Fixtures: local git repositories standing for the remote dependencies"""

import os
import subprocess
from pathlib import Path

import pytest
from packaging.utils import canonicalize_name
from packaging.version import Version


@pytest.fixture(autouse=True)
def git_identity(monkeypatch, tmp_path):
    # Made-up identity, isolated from the user's git configuration
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test Author")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "author@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test Author")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "author@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # Plain output (unless a test asks for colors)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setattr("uv_release_manager.color.mode", "auto")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, message: str, name: str = "file.txt") -> str:
    (repo / name).write_text(message + os.urandom(4).hex())
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def make_repo(tmp_path):
    """Creates a git repository (main branch) under tmp_path"""

    def make(name: str) -> Path:
        repo = tmp_path / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        return repo

    return make


class FakeIndex:
    """Every version is published on the (fake) index, except the missing ones"""

    def __init__(self):
        self.missing: set[tuple[str, str]] = set()

    def published_versions(self, name):
        index = self

        class Versions:
            def __contains__(self, version):
                key = (canonicalize_name(name), str(Version(str(version))))
                return key not in index.missing

        return Versions()


@pytest.fixture(autouse=True)
def index(monkeypatch, tmp_path):
    fake = FakeIndex()
    monkeypatch.setattr(
        "uv_release_manager.pypi.published_versions", fake.published_versions
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return fake


URL = "https://git.example.com/org/lib"


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


@pytest.fixture
def lib(make_repo, tmp_path):
    """A working copy of ``URL`` (a local bare repository, through insteadOf)"""
    bare = tmp_path / "remotes" / "org" / "lib"
    bare.parent.mkdir(parents=True)
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git(bare, "config", "uploadpack.allowFilter", "true")
    git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    base = f"file://{tmp_path / 'remotes'}/"
    for prefix in ("https://git.example.com/", "ssh://git@git.example.com/"):
        key = f"url.{base}.insteadOf"
        git(tmp_path, "config", "--global", "--add", key, prefix)

    lib = make_repo("lib")
    commit(lib, "feat: one")
    git(lib, "tag", "v0.1.0")
    commit(lib, "feat: pinned")
    git(lib, "remote", "add", "origin", URL)
    git(lib, "push", "-q", "-u", "origin", "main", "--tags")
    return lib
