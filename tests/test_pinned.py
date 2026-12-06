"""``check --allow-git``: pinned commits that are not released"""

import pytest
from conftest import URL, commit, git, head

from uv_release_manager import repo
from uv_release_manager.cli import main
from uv_release_manager.pinned import repository_name, split_locked


def package(name, source):
    return f'[[package]]\nname = "{name}"\nversion = "0"\nsource = {{ {source} }}\n'


class App:
    def __init__(self, root, capsys):
        self.root = root
        self.capsys = capsys

    def write(self, sources="", lock="", project="", manifest=""):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib"]\n'
            f"{project}\n[tool.uv.sources]\n{sources}\n"
        )
        (self.root / "uv.lock").write_text(
            f"version = 1\n{manifest}\n" + package("app", 'editable = "."') + lock
        )

    def lock_git(self, commit, query="", url=URL, source=""):
        query = query or f"rev={commit}"
        self.write(source, package("lib", f'git = "{url}?{query}#{commit}"'))

    def check(self, *args):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "chore: state")
        code = main(["-C", str(self.root), "check", "--no-push-check", *args])
        return code, self.capsys.readouterr().out

    def allow_git(self):
        return self.check("--allow-git")


@pytest.fixture
def app(make_repo, capsys, monkeypatch):
    ok = repo.Check("lock", True, "uv.lock is up to date")
    monkeypatch.setattr(repo, "lock_up_to_date", lambda root: ok)
    return App(make_repo("app"), capsys)


# --- Commits


@pytest.mark.parametrize(
    "url", [URL, URL + ".git", URL.replace("https://", "ssh://git@")]
)
def test_unreleased(app, lib, tmp_path, url):
    (tmp_path / "remotes/org/lib.git").symlink_to("lib")
    app.lock_git(head(lib), url=url)
    code, out = app.allow_git()
    assert code == 0
    assert f"! lib: {head(lib)[:12]} ({url}) is not released yet" in out
    assert "follows" not in out


def test_strict_by_default(app, lib):
    """Without --allow-git, unreleased commits are still refused"""
    source = f'lib = {{ git = "{URL}", rev = "{head(lib)}" }}'
    app.lock_git(head(lib), source=source)
    code, out = app.check()
    assert code == 1
    assert "is not a released (tagged) version" in out
    assert app.allow_git()[0] == 0


def test_release(app, lib):
    app.lock_git(git(lib, "rev-parse", "v0.1.0"), "tag=v0.1.0")
    code, out = app.allow_git()
    assert code == 0 and "is release v0.1.0" in out and "warning" not in out


def test_release_contains(app, lib, index):
    pinned = head(lib)
    commit(lib, "fix: after")
    for tag in ("v0.2.0", "v0.3.0"):
        git(lib, "tag", tag)
    git(lib, "push", "-q", "--tags", "origin", "main")
    index.missing.add(("lib", "0.2.0"))  # not on PyPI
    app.lock_git(pinned)
    code, out = app.allow_git()
    assert code == 0 and "is not a release, but v0.3.0 contains it" in out


@pytest.mark.parametrize("query", ["branch=main", "rev=main", "subdirectory=x"])
def test_branch(app, lib, query):
    app.lock_git(head(lib), query)
    code, out = app.allow_git()
    assert code == 0 and "! lib: follows" in out
    assert f'use rev = "{head(lib)}"' in out


def test_short_rev_subdirectory(app, lib):
    app.lock_git(head(lib), f"subdirectory=sub&rev={head(lib)[:8]}")
    code, out = app.allow_git()
    assert code == 0 and "not released yet" in out and "follows" not in out


def test_dependency_group(app, lib):
    """Not a published dependency, but the commit is needed all the same"""
    unpushed = commit(lib, "feat: unpushed")
    app.write(
        f'tool = {{ git = "{URL}", rev = "{unpushed}" }}',
        package("tool", f'git = "{URL}?rev={unpushed}#{unpushed}"'),
        project='[dependency-groups]\ndev = ["tool"]',
    )
    code, out = app.allow_git()
    assert code == 1 and "✗ tool:" in out


def test_never_pushed(app, lib):
    app.lock_git(commit(lib, "feat: unpushed"))
    code, out = app.allow_git()
    assert code == 1 and "is not on any branch or tag" in out


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("ref", ["main", "only-tag"])
def test_dropped(app, lib, cached, ref):
    """The commit still exists on the remote, but on no branch nor tag"""
    if ref == "only-tag":
        git(lib, "checkout", "-q", "--detach")
        pinned = commit(lib, "feat: tagged")
        git(lib, "tag", ref)
        git(lib, "push", "-q", "origin", ref)
    pinned = head(lib)
    app.lock_git(pinned)
    if cached:
        assert app.allow_git()[0] == 0

    if ref == "only-tag":
        git(lib, "push", "-q", "origin", f":{ref}")
    else:
        git(lib, "reset", "-q", "--hard", "v0.1.0")
        git(lib, "push", "-q", "--force", "origin", "main")
    code, out = app.allow_git()
    assert code == 1 and "is not on any branch or tag" in out
    assert "could not check" not in out


@pytest.mark.parametrize("cached", [False, True])
def test_remote_unavailable(app, lib, tmp_path, cached):
    app.lock_git(head(lib))
    if cached:
        assert app.allow_git()[0] == 0
    (tmp_path / "remotes").rename(tmp_path / "elsewhere")
    code, out = app.allow_git()
    assert code == 1 and "could not check" in out
    assert "not on any branch" not in out
    if cached:  # the clone is kept
        (tmp_path / "elsewhere").rename(tmp_path / "remotes")
        assert app.allow_git()[0] == 0


# --- Local sources


@pytest.mark.parametrize(
    "source",
    [
        '{ path = "../lib", editable = true }',
        '[{ path = "../lib", marker = "sys_platform == \'linux\'" }]',
        "{ workspace = true }",
        '{ git = "file:///somewhere/lib" }',
    ],
)
def test_local_source(app, source):
    app.write(f"lib = {source}")
    code, out = app.allow_git()
    assert code == 1 and "✗ lib: local source" in out


@pytest.mark.parametrize("key", ["path", "editable", "directory", "virtual"])
@pytest.mark.parametrize("path", ["../lib", "lib"])
def test_local_lock(app, key, path):
    """e.g. a path source of another package"""
    app.write(lock=package("lib", f'{key} = "{path}"'))
    code, out = app.allow_git()
    assert code == 1 and f"✗ lib: local source ({path})" in out


@pytest.mark.parametrize("ignored", [False, True])
def test_workspace_member(app, ignored):
    """Workspace members are fine if they are in the repository"""
    member = app.root / "packages" / "lib"
    member.mkdir(parents=True)
    (member / "pyproject.toml").write_text('[project]\nname = "lib"\nversion = "0"\n')
    if ignored:
        (app.root / ".gitignore").write_text("packages\n")
    app.write(
        "lib = { workspace = true }",
        package("lib", 'editable = "packages/lib"'),
        manifest='[manifest]\nmembers = ["app", "lib"]',
    )
    code, out = app.allow_git()
    assert code == int(ignored)
    assert ("lib: local source" in out) == ignored


def test_project_alone(app):
    app.write()
    code, out = app.allow_git()
    assert code == 0 and "no git or local source" in out


# --- Lock file


def test_outdated_lock(app, lib, monkeypatch):
    app.lock_git(head(lib))
    outdated = repo.Check("lock", False, "uv.lock is outdated")
    monkeypatch.setattr(repo, "lock_up_to_date", lambda root: outdated)
    code, out = app.allow_git()
    assert code == 1 and "uv.lock is outdated" in out


def test_no_lock(app):
    app.write()
    (app.root / "uv.lock").unlink()
    code, out = app.allow_git()
    assert code == 1 and "no uv.lock" in out


def test_source_not_locked(app):
    app.write(f'build-tool = {{ git = "{URL}" }}')
    code, out = app.allow_git()
    assert code == 0 and "! build-tool: the git source is not in uv.lock" in out


def test_not_with_test(app):
    app.write()
    code, out = app.check("--allow-git", "--test", "pytest")
    assert code == 1 and "not with --allow-git" in out


# --- Local clones


def test_local_clone(app, lib):
    (app.root / ".gitignore").write_text("libs\n")
    app.lock_git(head(lib))
    clone = app.root / "libs" / "lib"
    clone.parent.mkdir()
    git(app.root, "clone", "-q", URL, str(clone))
    # Other protocol than in uv.lock
    git(clone, "remote", "set-url", "origin", "git@git.example.com:org/lib.git")
    other = app.root / "libs" / "other"
    git(app.root, "init", "-q", str(other))
    commit(other, "feat: not a pinned library")

    assert "local clone" not in app.allow_git()[1]
    commit(clone, "feat: unpushed")
    code, out = app.allow_git()
    assert (
        code == 0 and "! lib: 1 unpushed commit(s) in the local clone libs/lib" in out
    )
    (clone / "file.txt").write_text("changed")
    (clone / "new.txt").write_text("new")
    code, out = app.allow_git()
    assert code == 0 and "2 uncommitted file(s) and 1 unpushed commit(s)" in out
    assert "other" not in out


def test_urls():
    assert split_locked("https://h/o/r?subdirectory=a%2Fb&rev=v1#abc") == (
        "https://h/o/r",
        {"subdirectory": "a/b", "rev": "v1"},
        "abc",
    )
    urls = [
        "https://host.org/Org/lib",
        "https://user@host.org/org/lib.git",
        "ssh://git@host.org:2222/org/lib/",
        "git@host.org:org/lib.git",
        "https://host.org/fork/lib",
    ]
    assert {repository_name(u) for u in urls} == {"lib"}
