"""Command line: ``uv-release-manager check | bump | gh-release``"""

import argparse
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from packaging.version import InvalidVersion, Version

from . import repo
from .git import GitError, git, tag_version
from .sources import Project, bump, check_sources


def say(*parts: str):
    sys.stdout.write(" ".join(parts) + "\n")


def report_sources(statuses) -> int:
    """Prints the status of the sources; returns the number of errors"""
    errors = 0
    for status in statuses:
        if status.error:
            say("✗", f"{status.name}: {status.error}")
            errors += 1
            continue
        for dep in status.ok:
            say(
                "✓",
                f"{status.name}: {status.tag} ({status.commit[:12]}),"
                f" {dep.where} require {dep.requirement.specifier}",
            )
        for dep in status.outdated:
            say(
                "✗",
                f"{status.name}: the source is {status.version}"
                f" ({status.commit[:12]}) but {dep.where} allow older versions"
                f" ({dep.requirement}): run bump",
            )
            errors += 1
    if not statuses:
        say("✓", "no git or path source")
    return errors


def run_checks(root: Path, args) -> int:
    """All the release checks; returns the number of failures"""
    project = Project(root / "pyproject.toml")
    errors = report_sources(check_sources(project))
    checks = [repo.clean_tree(root), repo.lock_up_to_date(root)]
    if not args.no_push_check:
        checks.append(repo.pushed(root, fetch=not args.no_fetch))
    if args.test:
        checks.append(
            repo.released_dependencies_test(
                root, shlex.split(args.test), shlex.split(args.uv_args)
            )
        )
    for check in checks:
        say("✓" if check.ok else "✗", f"{check.name}: {check.message}")
        errors += not check.ok
    return errors


def cmd_check(root: Path, args) -> int:
    errors = run_checks(root, args)
    say("Ready to release" if not errors else f"{errors} problem(s): cannot release")
    return 1 if errors else 0


def cmd_bump(root: Path, args) -> int:
    project = Project(root / "pyproject.toml")
    statuses = check_sources(project)
    unreleased = [s for s in statuses if s.error]
    for status in unreleased:
        say("✗", f"{status.name}: {status.error}")
    changes = bump(project, statuses)
    for old, new in changes:
        say("↑", f"{old} -> {new}")
    if changes and not args.dry_run:
        project.save()
        if (root / "uv.lock").exists():
            subprocess.run(["uv", "lock"], cwd=root, check=True)
    if not changes:
        say("✓", "the lower bounds are up to date")
    return 1 if unreleased else 0


#: Version of the first release (no version tag yet)
INITIAL_VERSION = "0.1.0"


def cliff(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git-cliff", *args],
        cwd=root,
        capture_output=True,
        text=True,
        env={**os.environ, "NO_COLOR": "1"},
    )


def next_version(root: Path) -> str:
    """Next version tag from the conventional commits (git-cliff)"""
    tags = git("tag", "--list", cwd=root).split()
    if not any(tag_version(t) is not None for t in tags):
        # git-cliff proposes 0.1.0, which may not match its tag pattern
        return INITIAL_VERSION
    result = cliff(root, "--bumped-version")
    if result.returncode != 0:
        raise RuntimeError(f"git-cliff --bumped-version: {result.stderr.strip()}")
    return result.stdout.strip().splitlines()[-1]


def normalize_tag(version: str, root: Path) -> str:
    """``1.2.0`` / ``v1.2.0`` -> the tag (``v`` prefix, as the existing tags)"""
    if tag_version(version) is None:
        raise ValueError(f"{version} is not a version")
    try:
        Version(version.removeprefix("v"))
    except InvalidVersion as e:
        raise ValueError(str(e)) from None
    tags = git("tag", "--list", cwd=root).split()
    prefix = "v" if not tags or any(t.startswith("v") for t in tags) else ""
    return prefix + version.removeprefix("v")


def release_notes(root: Path, tag: str) -> str:
    result = cliff(root, "--unreleased", "--tag", tag, "--strip", "header")
    return result.stdout if result.returncode == 0 else ""


def cmd_gh_release(root: Path, args) -> int:
    tag = normalize_tag(args.version or next_version(root), root)
    if repo.tag_exists(root, tag):
        say("✗", f"tag {tag} already exists")
        return 1
    say("Release", tag, "(from the commit log)" if not args.version else "")

    if errors := run_checks(root, args):
        say(f"{errors} problem(s): not releasing")
        return 1

    commit = repo.head(root)
    notes = release_notes(root, tag)
    command = ["gh", "release", "create", tag, "--target", commit, "--title", tag]
    say("\n" + (notes.strip() or "(no release notes)") + "\n")
    if args.dry_run:
        say("Dry run:", shlex.join([*command, "--notes-file", "<notes>"]))
        return 0
    if not args.yes:
        answer = input(f"Create the GitHub release {tag} at {commit[:12]}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            say("Aborted")
            return 1
    with tempfile.NamedTemporaryFile("wt", suffix=".md") as fp:
        fp.write(notes)
        fp.flush()
        subprocess.run([*command, "--notes-file", fp.name], cwd=root, check=True)
    return 0


def add_check_options(parser):
    parser.add_argument(
        "--test",
        metavar="COMMAND",
        help="also run COMMAND (e.g. pytest) with the released dependencies"
        " (uv run --isolated --no-sources)",
    )
    parser.add_argument(
        "--uv-args",
        default="",
        metavar="OPTIONS",
        help="uv run options for --test (e.g. '--all-extras --group test')",
    )
    parser.add_argument(
        "--no-fetch", action="store_true", help="do not fetch the upstream branch"
    )
    parser.add_argument(
        "--no-push-check", action="store_true", help="do not check that HEAD is pushed"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="uv-release-manager",
        description="Release uv projects that pin git dependencies during development",
    )
    parser.add_argument(
        "-C", dest="root", type=Path, default=Path("."), help="project directory"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="check that the project can be released")
    add_check_options(check)
    check.set_defaults(func=cmd_check)

    bump_parser = sub.add_parser(
        "bump",
        help="raise the dependency lower bounds to the released versions of"
        " their git sources",
    )
    bump_parser.add_argument("--dry-run", action="store_true")
    bump_parser.set_defaults(func=cmd_bump)

    release = sub.add_parser(
        "gh-release",
        help="check, then create a GitHub release (which triggers the publish"
        " workflow)",
    )
    release.add_argument(
        "version",
        nargs="?",
        help="version to release (default: from the commit log, with git-cliff)",
    )
    release.add_argument("--dry-run", action="store_true")
    release.add_argument("-y", "--yes", action="store_true", help="do not confirm")
    add_check_options(release)
    release.set_defaults(func=cmd_gh_release)

    args = parser.parse_args(argv)
    try:
        return args.func(args.root.resolve(), args)
    except (GitError, RuntimeError, ValueError) as e:
        say("✗", str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
