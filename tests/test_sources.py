"""Git sources: released versions and lower bounds"""

from conftest import commit, git

from uv_release_manager.sources import Project, bump, check_sources

PYPROJECT = """\
[project]
name = "app"
version = "0.1"
dependencies = [
    "lib-a>=0.1",  # pinned below
    "lib-b[extra]>=1.0,<3; python_version >= '3.11'",
    "lib-c",
]

[project.optional-dependencies]
more = ["lib-a>=0.2"]

[dependency-groups]
dev = ["devtool"]

[tool.uv.sources]
lib-a = {{ git = "{a}", rev = "{a_rev}" }}
lib-b = {{ git = "{b}", branch = "main" }}
lib-c = {{ path = "../lib-c" }}
devtool = {{ git = "{a}", branch = "main" }}
torch = [{{ index = "pytorch" }}]
"""


def setup(make_repo, tmp_path, *, tag_b=True):
    a = make_repo("lib-a")
    commit(a, "feat: first")
    git(a, "tag", "v0.1.0")
    a_rev = commit(a, "feat: second")
    git(a, "tag", "-a", "v0.3.0", "-m", "release")  # annotated
    commit(a, "fix: unreleased")

    b = make_repo("lib-b")
    commit(b, "feat: b")
    if tag_b:
        git(b, "tag", "2.1.0")

    path = tmp_path / "app" / "pyproject.toml"
    path.parent.mkdir()
    path.write_text(PYPROJECT.format(a=a, a_rev=a_rev[:10], b=b))
    return path


def by_name(statuses):
    return {s.name: s for s in statuses}


def test_check(make_repo, tmp_path):
    statuses = by_name(check_sources(Project(setup(make_repo, tmp_path))))
    # Development-only and index sources are ignored
    assert set(statuses) == {"lib-a", "lib-b", "lib-c"}

    a = statuses["lib-a"]
    assert str(a.version) == "0.3.0" and a.tag == "v0.3.0" and not a.error
    # Main dependencies (>=0.1) and extra "more" (>=0.2): both below 0.3.0
    assert [d.extra for d in a.outdated] == [None, "more"]

    b = statuses["lib-b"]
    assert str(b.version) == "2.1.0" and [d.extra for d in b.outdated] == [None]
    assert "path source" in statuses["lib-c"].error


def test_unreleased(make_repo, tmp_path):
    statuses = by_name(check_sources(Project(setup(make_repo, tmp_path, tag_b=False))))
    assert "not a released" in statuses["lib-b"].error


def test_bump(make_repo, tmp_path):
    path = setup(make_repo, tmp_path)
    project = Project(path)
    changes = bump(project, check_sources(project))
    project.save()
    assert ("lib-a>=0.1", "lib-a>=0.3.0") in changes

    text = path.read_text()
    assert '"lib-a>=0.3.0",  # pinned below' in text  # formatting kept
    assert "\"lib-b[extra]>=2.1.0,<3; python_version >= '3.11'\"" in text
    assert 'more = ["lib-a>=0.3.0"]' in text

    statuses = by_name(check_sources(Project(path)))
    assert not statuses["lib-a"].outdated and not statuses["lib-b"].outdated


def test_bound_already_above(make_repo, tmp_path):
    path = setup(make_repo, tmp_path)
    path.write_text(path.read_text().replace("lib-a>=0.1", "lib-a>=0.3"))
    a = by_name(check_sources(Project(path)))["lib-a"]
    assert [d.extra for d in a.ok] == [None]
