"""Commits of the git sources: where the pinned commit stands, and moving
it to other commits (``update``)

The commits are read from the cached, tree-less clones of the dependencies
(see :func:`update.mirror`).
"""

import re
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name

from .git import GitError, git
from .sources import Project

#: Last commits of the branch shown
CONTEXT = 5

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T][\d:]+)?$")


@dataclass
class Commit:
    sha: str
    date: str
    #: Branches and tags pointing to the commit
    refs: list[str]
    subject: str


@dataclass
class Gap:
    """Commits that are not shown"""

    #: Their number (None: the pinned commit is not on the branch)
    count: int | None


def log_args(spec: str, tip: str) -> list[str]:
    """``git log`` arguments for a range ``START..END``, where both are
    optional and START is ``-N`` (the last N commits), a date (commits since
    then, e.g. ``2021-10-05``) or a revision (commits after it); END is a
    date (commits until then, that day included) or a revision (instead of the tip)"""
    start, _, end = spec.partition("..")
    args, upper = [], tip
    if end:
        if DATE.match(end):
            # A day: up to its end
            args.append(
                f"--until={end} 23:59:59" if len(end) == 10 else f"--until={end}"
            )
        else:
            upper = end
    revisions = [upper]
    if start:
        if re.fullmatch(r"-\d+", start):
            args.append(f"--max-count={start[1:]}")
        elif DATE.match(start):
            args.append(f"--since={start}")
        else:
            revisions = [f"{start}..{upper}"]
    return [*args, "--end-of-options", *revisions]


def log(clone: Path, spec: str, tip: str) -> list[Commit]:
    """Commits of a range (most recent first)"""
    sep = "\x1f"
    out = git(
        "log",
        f"--format=%H{sep}%cs{sep}%D{sep}%s",
        *log_args(spec, tip),
        cwd=clone,
    )
    commits = []
    for line in out.splitlines():
        sha, date, refs, subject = line.split(sep, 3)
        names = [
            r.removeprefix("HEAD -> ") for r in refs.split(", ") if r and r != "HEAD"
        ]
        commits.append(Commit(sha, date, names, subject))
    return commits


def resolve(clone: Path, ref: str) -> str:
    """Full commit of a revision (commit, branch or tag) of the clone"""
    try:
        return git(
            "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}", cwd=clone
        )
    except GitError:
        raise GitError(f"no commit {ref}") from None


def tip(source: dict) -> str:
    """The branch the source follows (or the default branch: HEAD)"""
    return source.get("branch") or "HEAD"


def pinned(clone: Path, name: str, source: dict, locked: dict[str, str]) -> str:
    """The commit of the source: the one of uv.lock, or the one the source
    points to"""
    if commit := locked.get(canonicalize_name(name)):
        return commit
    return resolve(clone, source.get("rev") or source.get("tag") or tip(source))


def behind(clone: Path, commit: str, ref: str) -> int:
    """Number of commits of ``ref`` that are not in ``commit``"""
    return int(git("rev-list", "--count", f"{commit}..{ref}", cwd=clone))


def set_rev(project: Project, name: str, commit: str) -> bool:
    """Points the source to ``commit`` (``rev``, without ``branch`` or
    ``tag``); returns whether the source changed"""
    source = project.sources[name]
    if source.get("rev") == commit and not ({"branch", "tag"} & set(source)):
        return False
    for key in ("branch", "tag"):
        if key in source:
            del source[key]
    source["rev"] = commit
    return True


def is_ancestor(clone: Path, commit: str, ref: str) -> bool:
    try:
        git("merge-base", "--is-ancestor", commit, ref, cwd=clone)
    except GitError:
        return False
    return True


def context(clone: Path, pinned: str, tip: str, last: int = CONTEXT):
    """The last commits of the branch, then (if not among them) a gap and the
    pinned commit: a list of :class:`Commit` and :class:`Gap`"""
    items: list[Commit | Gap] = log(clone, f"-{last}..", tip)
    if any(c.sha == pinned for c in items):
        return items
    if is_ancestor(clone, pinned, tip):
        if (gap := behind(clone, pinned, tip) - len(items)) > 0:
            items.append(Gap(gap))
    else:
        items.append(Gap(None))
    return items + log(clone, "-1..", pinned)
