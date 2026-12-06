"""Moving git sources to releases

For a git source pinned to a commit, two releases are candidates:

- the *next* release: the first release whose tag contains the commit (the
  smallest change that keeps what was developed against)
- the *latest* release containing the commit

Older releases are never proposed (they would drop what the commit brings),
and only versions published on PyPI (and not pre-releases) are.
"""

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import Version

from .git import GitError, RemoteRefs, git, tag_version
from . import pypi
from .sources import Dependency, Project, locked_commits


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "uv-release-manager" / "repos"


def mirror(url: str) -> Path:
    """A bare, tree-less clone of ``url`` (cached, fetched on each call) to
    find the branches and tags containing a commit"""
    path = cache_dir() / hashlib.sha1(url.encode()).hexdigest()[:16]
    if path.exists():
        # From origin, not from the URL: git only accepts that the objects of a
        # partial clone are missing for the remote it was cloned from. Explicit
        # refs/tags: --prune does not remove the tags fetched with --tags
        refs = [f"+refs/{kind}/*:refs/{kind}/*" for kind in ("heads", "tags")]
        try:
            git("fetch", "--quiet", "--prune", "origin", *refs, cwd=path)
            return path
        except GitError:
            pass  # e.g. damaged by a former version: clone again

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / "new"
        git("clone", "--quiet", "--bare", "--filter=tree:0", url, str(new))
        if path.exists():
            path.rename(Path(tmp) / "old")
        new.rename(path)
    return path


@dataclass
class Candidates:
    name: str
    url: str
    commit: str
    #: Released version of the commit itself (None if not released)
    current: tuple[Version, str] | None
    #: First release containing the commit
    next: tuple[Version, str] | None
    #: Latest release containing the commit
    latest: tuple[Version, str] | None


def release_tags(tags, published) -> list[tuple[Version, str]]:
    """(version, tag) of the tags that are published, non pre-release
    versions (ascending)"""
    found = []
    for tag in tags:
        version = tag_version(tag)
        if version is not None and not version.is_prerelease and version in published:
            found.append((version, tag))
    return sorted(found)


def candidates(name: str, source: dict, locked: str | None) -> Candidates:
    url = source["git"]
    refs = RemoteRefs(url)
    commit = locked or refs.commit(
        rev=source.get("rev"), tag=source.get("tag"), branch=source.get("branch")
    )
    published = pypi.published_versions(name)
    current = refs.versions(commit)
    current = (current[0][0], current[0][1]) if current else None

    repo = mirror(url)
    try:
        containing = git("tag", "--contains", commit, cwd=repo).split()
    except GitError:
        raise GitError(f"{name}: commit {commit[:12]} is not in {url}") from None
    after = release_tags(containing, published)
    return Candidates(
        name,
        url,
        commit,
        current,
        after[0] if after else None,
        after[-1] if after else None,
    )


def git_sources(project: Project) -> list[tuple[str, dict, list[Dependency]]]:
    """Git sources of the published dependencies"""
    deps = project.dependencies()
    found = []
    for name, source in project.sources.items():
        if isinstance(source, list) or "git" not in source:
            continue
        if (cname := canonicalize_name(name)) in deps:
            found.append((name, source, deps[cname]))
    return found


def set_release(
    project: Project, name: str, deps: list[Dependency], release, drop: bool
) -> list[str]:
    """Points the source of ``name`` to the release tag (or removes it), and
    sets the lower bounds of its dependencies to the release version"""
    version, tag = release
    changes = []
    sources = project.sources
    if drop:
        del sources[name]
        changes.append(f"{name}: git source removed (released on PyPI)")
    else:
        source = sources[name]
        for key in ("rev", "branch"):
            if key in source:
                del source[key]
        source["tag"] = tag
        changes.append(f"{name}: source -> tag {tag}")
    for dep in deps:
        new = dep.with_lower_bound(version)
        if str(dep.array[dep.index]) != new:
            changes.append(f"{dep.array[dep.index]} -> {new}")
            dep.array[dep.index] = new
    return changes


def locked(project: Project) -> dict[str, str]:
    return locked_commits(project.path.parent / "uv.lock")
