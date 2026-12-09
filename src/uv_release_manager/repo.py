"""State of the local repository before a release"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .git import GitError, git


@dataclass
class Check:
    name: str
    ok: bool
    message: str


def clean_tree(root: Path) -> Check:
    """No uncommitted changes to tracked files"""
    # Staged and unstaged changes to tracked files
    changes = git("diff", "--name-only", "HEAD", cwd=root)
    if changes:
        files = ", ".join(changes.splitlines()[:5])
        return Check("clean", False, f"uncommitted changes ({files})")
    return Check("clean", True, "no uncommitted changes")


def pushed(root: Path, fetch: bool = True) -> Check:
    """HEAD is on the upstream branch (what is released is what is pushed)"""
    try:
        upstream = git("rev-parse", "--abbrev-ref", "@{upstream}", cwd=root)
    except GitError:
        return Check("pushed", False, "the current branch has no upstream")
    if fetch:
        remote = upstream.split("/", 1)[0]
        git("fetch", "--quiet", remote, cwd=root)
    try:
        git("merge-base", "--is-ancestor", "HEAD", upstream, cwd=root)
    except GitError:
        return Check("pushed", False, f"HEAD is not pushed to {upstream}")
    return Check("pushed", True, f"HEAD is on {upstream}")


def lock_up_to_date(root: Path) -> Check:
    """``uv.lock`` matches ``pyproject.toml``"""
    if not (root / "uv.lock").exists():
        return Check("lock", True, "no uv.lock")
    result = subprocess.run(
        ["uv", "lock", "--check"], cwd=root, capture_output=True, text=True
    )
    if result.returncode != 0:
        return Check("lock", False, "uv.lock is outdated (run uv lock)")
    return Check("lock", True, "uv.lock is up to date")


def released_dependencies_test(
    root: Path, command: list[str], uv_args: list[str] = ()
) -> Check:
    """Runs ``command`` in an isolated environment resolved without the uv
    sources, i.e. with the released versions of the dependencies

    :param uv_args: extra ``uv run`` options (e.g. ``--all-extras``)
    """
    args = ["uv", "run", "--isolated", "--no-sources", *uv_args, "--", *command]
    result = subprocess.run(args, cwd=root)
    if result.returncode != 0:
        return Check(
            "released dependencies",
            False,
            f"{' '.join(command)} failed without the uv sources",
        )
    return Check(
        "released dependencies", True, f"{' '.join(command)} passed without sources"
    )


def head(root: Path) -> str:
    return git("rev-parse", "HEAD", cwd=root)


def tag_exists(root: Path, tag: str) -> bool:
    if git("tag", "--list", tag, cwd=root):
        return True
    try:
        remote = git("ls-remote", "--tags", "origin", f"refs/tags/{tag}", cwd=root)
    except GitError:
        return False
    return bool(remote)


def fetch_tags(root: Path):
    """Fetches the tags of origin (if there is one)"""
    if "origin" in git("remote", cwd=root).split():
        git("fetch", "--quiet", "--tags", "origin", cwd=root)
