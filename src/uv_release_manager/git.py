"""Git helpers (local repository and remotes)"""

import re
import subprocess
from pathlib import Path

from packaging.version import InvalidVersion, Version

#: Release tags: ``v1.2.3`` or ``1.2.3`` (PEP 440 pre / post / dev suffixes)
TAG = re.compile(r"^v?(\d+(?:\.\d+)*(?:[.-]?(?:a|b|rc|post|dev)\d+)*)$")


class GitError(RuntimeError):
    pass


def git(*args: str, cwd: Path | None = None) -> str:
    """Runs git and returns its (stripped) standard output"""
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def tag_version(tag: str) -> Version | None:
    """Version of a release tag (None if the tag is not a version)"""
    if m := TAG.match(tag):
        try:
            return Version(m.group(1))
        except InvalidVersion:
            return None
    return None


class RemoteRefs:
    """The branches and tags of a remote repository (``git ls-remote``)"""

    def __init__(self, url: str):
        self.url = url
        self.refs: dict[str, str] = {}
        for line in git("ls-remote", "--tags", "--heads", url).splitlines():
            sha, ref = line.split("\t")
            if ref.endswith("^{}"):  # peeled annotated tag: the commit
                self.refs[ref[:-3]] = sha
            else:
                self.refs.setdefault(ref, sha)
        self.head = git("ls-remote", "--symref", url, "HEAD").splitlines()

    def default_branch(self) -> str | None:
        for line in self.head:
            if line.startswith("ref: "):
                return line.split()[1].removeprefix("refs/heads/")
        return None

    def commit(self, *, rev=None, tag=None, branch=None) -> str:
        """Commit of a uv git source (``rev``, ``tag``, ``branch`` or the
        default branch)"""
        if rev:
            return rev
        if tag:
            ref = f"refs/tags/{tag}"
        else:
            branch = branch or self.default_branch()
            ref = f"refs/heads/{branch}"
        if ref not in self.refs:
            raise GitError(f"{self.url}: no {ref}")
        return self.refs[ref]

    def versions(self, commit: str) -> list[tuple[Version, str, str]]:
        """Release versions tagged on ``commit`` (full or abbreviated):
        (version, tag, full commit), highest first"""
        found = []
        for ref, sha in self.refs.items():
            if ref.startswith("refs/tags/") and sha.startswith(commit):
                tag = ref.removeprefix("refs/tags/")
                if (version := tag_version(tag)) is not None:
                    found.append((version, tag, sha))
        return sorted(found, reverse=True)
