"""Pinned git commits (``check --allow-git``)

A project that is not published on PyPI (e.g. the code of a paper) can depend
on unreleased commits, as long as others can install what was locked: each
commit of ``uv.lock`` must be on a branch or a tag of its remote (a commit that
is on none can be garbage collected), and nothing can come from a local folder.
"""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from packaging.utils import canonicalize_name

from . import pypi
from .git import GitError, git, tag_version
from .sources import Project
from .update import mirror, release_tags

OK, WARNING, ERROR = "✓", "!", "✗"

#: Depth of the folders searched for local clones
CLONE_DEPTH = 3


@dataclass
class Finding:
    level: str
    message: str


def local_location(source: dict) -> str | None:
    """Where a source (``pyproject.toml`` or ``uv.lock``) is, if it is local"""
    for key in ("path", "editable", "directory", "virtual"):
        # In pyproject.toml, editable is a boolean (with a path)
        if isinstance(location := source.get(key), str):
            return str(location)
    for key in ("git", "url", "registry"):
        location = source.get(key)
        if location and ("://" not in location or location.startswith("file:")):
            return str(location)
    return None


def split_locked(url: str) -> tuple[str, dict[str, str], str]:
    """``URL?rev=R&subdirectory=D#COMMIT`` -> URL, parameters, commit"""
    url, _, commit = url.partition("#")
    url, _, query = url.partition("?")
    return url, {k: v[0] for k, v in parse_qs(query).items()}, commit


def repository_name(url: str) -> str:
    """Last component of a git URL: the same for ssh and https, forks, and
    repositories moved to another organization"""
    return re.split("[/:]", url.rstrip("/").removesuffix(".git"))[-1].lower()


class PinnedCheck:
    def __init__(self, project: Project):
        self.root = project.path.parent
        self.sources = project.sources
        lock = tomllib.loads((self.root / "uv.lock").read_text())
        self.packages = lock.get("package", [])
        self.members = set(lock.get("manifest", {}).get("members", []))
        self.findings: list[Finding] = []
        #: URL -> clone, or the error when it cannot be cloned
        self.mirrors: dict[str, Path | GitError] = {}

    def add(self, level: str, message: str):
        self.findings.append(Finding(level, message))

    def run(self) -> list[Finding]:
        self.check_local()
        for package in self.packages:
            source = package.get("source", {})
            if "git" in source and local_location(source) is None:
                self.check_commit(package["name"], *split_locked(source["git"]))
        self.check_unlocked()
        self.check_clones()
        return self.findings

    # --- Local sources

    def is_own(self, package: dict) -> bool:
        """Whether a local package of uv.lock is the project itself, or a
        workspace member that is in its git repository (not e.g. an ignored
        clone)"""
        path = local_location(package.get("source", {}))
        if path == ".":
            return True
        if path is None or package["name"] not in self.members:
            return False
        try:
            git("ls-files", "--error-unmatch", f"{path}/pyproject.toml", cwd=self.root)
        except GitError:
            return False
        return True

    def check_local(self):
        local: dict[str, str] = {}
        own = {p["name"] for p in self.packages if self.is_own(p)}
        for name, sources in self.sources.items():
            for source in sources if isinstance(sources, list) else [sources]:
                if (location := local_location(source)) is not None:
                    local[canonicalize_name(name)] = location
                elif source.get("workspace") and canonicalize_name(name) not in own:
                    local[canonicalize_name(name)] = "workspace member not in git"
        for package in self.packages:
            location = local_location(package.get("source", {}))
            if location is not None and package["name"] not in own:
                local.setdefault(package["name"], location)
        for name, location in local.items():
            self.add(ERROR, f"{name}: local source ({location}), use a git source")

    # --- Git sources

    def mirror(self, url: str) -> Path:
        if url not in self.mirrors:
            try:
                self.mirrors[url] = mirror(url)
            except GitError as e:
                self.mirrors[url] = e
        if isinstance(found := self.mirrors[url], GitError):
            raise found
        return found

    def check_commit(self, name: str, url: str, params: dict, commit: str):
        short = commit[:12]
        try:
            clone = self.mirror(url)
        except GitError as e:
            self.add(
                ERROR,
                f"{name}: could not check {short} (network or authentication"
                f" problem?): {e}",
            )
            return

        patterns = ("refs/heads", "refs/tags")
        try:
            refs = git("for-each-ref", "--contains", commit, *patterns, cwd=clone)
        except GitError:  # no such commit
            refs = ""
        if not refs:
            self.add(
                ERROR,
                f"{name}: {short} is not on any branch or tag of {url}"
                " (not pushed, or removed by a force push?)",
            )
            return

        self.add(*self.release(name, url, commit, clone))

        branch = params.get("branch")
        if rev := params.get("rev"):
            if git("for-each-ref", f"refs/heads/{rev}", cwd=clone):
                branch = rev
        elif "tag" in params:
            return
        if branch or not rev:
            where = f"branch {branch}" if branch else "the default branch"
            self.add(
                WARNING,
                f"{name}: follows {where}, which moves when uv.lock is updated:"
                f' use rev = "{commit}"',
            )

    def release(self, name: str, url: str, commit: str, clone: Path):
        """Whether a (reachable) commit is released"""
        at = f"{name}: {commit[:12]} ({url})"
        try:
            published = pypi.published_versions(name)
        except pypi.PackageIndexError as e:
            return WARNING, f"{at} is pushed, could not look for a release: {e}"
        for tag in git("tag", "--points-at", commit, cwd=clone).split():
            if (version := tag_version(tag)) is not None and version in published:
                return OK, f"{at} is release {tag}"
        containing = git("tag", "--contains", commit, cwd=clone).split()
        if releases := release_tags(containing, published):
            return WARNING, f"{at} is not a release, but {releases[0][1]} contains it"
        return WARNING, f"{at} is not released yet"

    def check_unlocked(self):
        """Git sources that are not in uv.lock (e.g. build requirements)"""
        locked = {p["name"] for p in self.packages}
        for name, sources in self.sources.items():
            entries = sources if isinstance(sources, list) else [sources]
            if canonicalize_name(name) not in locked and any(
                "git" in s and local_location(s) is None for s in entries
            ):
                self.add(WARNING, f"{name}: the git source is not in uv.lock (unused?)")

    # --- Local clones

    def clones(self):
        """Git clones inside the project folder"""
        for folder, names, _ in os.walk(self.root):
            path = Path(folder)
            names[:] = sorted(
                n for n in names if not n.startswith(".") and n != "node_modules"
            )
            yield from (path / n for n in names if (path / n / ".git").exists())
            if len(path.relative_to(self.root).parts) >= CLONE_DEPTH - 1:
                names.clear()

    def check_clones(self):
        """Warns about work on the pinned libraries that is not pushed"""
        pinned = {}
        for package in self.packages:
            if url := package.get("source", {}).get("git"):
                pinned[repository_name(split_locked(url)[0])] = package["name"]
        for clone in self.clones():
            path = clone.relative_to(self.root)
            try:
                # Configured URLs (not changed by url.*.insteadOf)
                urls = git("config", "--get-regexp", r"^remote\..*\.url$", cwd=clone)
            except GitError:  # no remote
                continue
            repos = {repository_name(line.split()[-1]) for line in urls.splitlines()}
            if not (names := sorted({pinned[r] for r in repos if r in pinned})):
                continue
            try:
                changes = git("--no-optional-locks", "status", "--porcelain", cwd=clone)
                commits = git(
                    "rev-list", "HEAD", "--branches", "--not", "--remotes", cwd=clone
                )
            except GitError as e:
                self.add(WARNING, f"{names[0]}: could not check the clone {path}: {e}")
                continue
            problems = []
            if changes:
                problems.append(f"{len(changes.splitlines())} uncommitted file(s)")
            if commits:
                problems.append(f"{len(commits.split())} unpushed commit(s)")
            if problems:
                self.add(
                    WARNING,
                    f"{', '.join(names)}: {' and '.join(problems)} in the local"
                    f" clone {path}",
                )


def check_pinned(project: Project) -> list[Finding]:
    """Checks the locked sources of a project that is not published"""
    if not (project.path.parent / "uv.lock").exists():
        return [Finding(ERROR, "no uv.lock: the dependencies are not locked")]
    findings = PinnedCheck(project).run()
    return findings or [Finding(OK, "no git or local source")]
