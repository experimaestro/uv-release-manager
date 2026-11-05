"""Git sources of a uv project and the dependencies they pin

During development, ``[tool.uv.sources]`` can pin dependencies to git commits.
Sources only matter for the local lock: the published metadata contains the
``[project]`` dependencies only. Before a release, each git source must point
to a released (tagged) version, and the dependency must require at least that
version -- otherwise the published package could be installed with an older,
incompatible release.
"""

from dataclasses import dataclass, field
from pathlib import Path

import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .git import GitError, RemoteRefs


@dataclass
class Dependency:
    """A requirement of the project (``[project]`` dependencies or extras)"""

    requirement: Requirement
    #: The tomlkit array holding it, and its index (to rewrite it in place)
    array: list
    index: int
    #: None for the main dependencies, the extra name otherwise
    extra: str | None = None

    @property
    def where(self) -> str:
        return "dependencies" if self.extra is None else f"extra {self.extra}"

    def lower_bound(self) -> Version | None:
        bounds = [
            Version(s.version)
            for s in self.requirement.specifier
            if s.operator in (">=", ">", "==", "~=", "===") and "*" not in s.version
        ]
        return max(bounds, default=None)

    def with_lower_bound(self, version: Version) -> str:
        """The requirement with ``>=version`` (other bounds kept)"""
        req = self.requirement
        others = [str(s) for s in req.specifier if s.operator not in (">=", ">")]
        extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
        # Single quotes in markers: no escaping in the TOML string
        marker = f"; {str(req.marker).replace(chr(34), chr(39))}" if req.marker else ""
        return f"{req.name}{extras}{','.join([f'>={version}', *others])}{marker}"


@dataclass
class SourceStatus:
    """Status of a git (or path) source"""

    name: str
    source: dict
    #: Released version of the source commit (None if not released)
    version: Version | None = None
    tag: str | None = None
    commit: str | None = None
    #: Problem with the source itself (not released, path source...)
    error: str | None = None
    #: Dependencies whose lower bound is below the released version
    outdated: list[Dependency] = field(default_factory=list)
    #: Dependencies that are fine
    ok: list[Dependency] = field(default_factory=list)


class Project:
    """A ``pyproject.toml`` (edited in place, formatting preserved)"""

    def __init__(self, path: Path):
        self.path = path
        self.document = tomlkit.parse(path.read_text())

    @property
    def project(self):
        return self.document.get("project", {})

    @property
    def sources(self) -> dict:
        return self.document.get("tool", {}).get("uv", {}).get("sources", {})

    def dependencies(self) -> dict[str, list[Dependency]]:
        """Canonical name -> requirements (main dependencies and extras)"""
        arrays = [(None, self.project.get("dependencies", []))]
        arrays += list(self.project.get("optional-dependencies", {}).items())
        deps: dict[str, list[Dependency]] = {}
        for extra, array in arrays:
            for i, spec in enumerate(array):
                req = Requirement(str(spec))
                deps.setdefault(canonicalize_name(req.name), []).append(
                    Dependency(req, array, i, extra)
                )
        return deps

    def save(self):
        self.path.write_text(tomlkit.dumps(self.document))


def source_status(
    name: str, source: dict, deps: list[Dependency], remotes: dict
) -> SourceStatus | None:
    """Checks one source (None for sources that are not git / path, e.g.
    package indexes or workspace members)"""
    status = SourceStatus(name, source)
    if "path" in source:
        status.error = f"path source {source['path']} (cannot be released)"
        return status
    if "git" not in source:
        return None

    url = source["git"]
    try:
        if url not in remotes:
            remotes[url] = RemoteRefs(url)
        refs = remotes[url]
        commit = refs.commit(
            rev=source.get("rev"), tag=source.get("tag"), branch=source.get("branch")
        )
    except GitError as e:
        status.error = str(e)
        return status

    versions = refs.versions(commit)
    if not versions:
        status.commit = commit
        status.error = f"{url} @ {commit[:12]} is not a released (tagged) version"
        return status
    status.version, status.tag, status.commit = versions[0]

    for dep in deps:
        bound = dep.lower_bound()
        if bound is not None and bound >= status.version:
            status.ok.append(dep)
        else:
            status.outdated.append(dep)
    return status


def check_sources(project: Project) -> list[SourceStatus]:
    """Status of the git and path sources of the project's dependencies
    (sources of development-only dependencies are ignored: they are not
    published)"""
    deps = project.dependencies()
    remotes: dict[str, RemoteRefs] = {}
    statuses = []
    for name, source in project.sources.items():
        if isinstance(source, list):  # e.g. per-platform indexes
            continue
        cname = canonicalize_name(name)
        if cname not in deps:
            continue
        if (
            status := source_status(name, dict(source), deps[cname], remotes)
        ) is not None:
            statuses.append(status)
    return statuses


def bump(project: Project, statuses: list[SourceStatus]) -> list[tuple[str, str]]:
    """Raises the lower bounds of the outdated dependencies to the released
    versions of their sources (in the document: call :meth:`Project.save`)

    :returns: the (old, new) requirements
    """
    changes = []
    for status in statuses:
        for dep in status.outdated:
            new = dep.with_lower_bound(status.version)
            changes.append((str(dep.array[dep.index]), new))
            dep.array[dep.index] = new
        status.ok.extend(status.outdated)
        status.outdated = []
    return changes
