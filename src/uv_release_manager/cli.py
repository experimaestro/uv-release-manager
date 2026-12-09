"""Command line: ``uv-release-manager check | bump | update | update-ref |
gh-release``"""

import argparse
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import color, repo
from .git import GitError, git, tag_version
from . import revisions, update
from .pinned import ERROR, WARNING, check_pinned
from .pypi import PackageIndexError
from .sources import Project, bump, check_sources


def say(*parts: str):
    """Prints a line (the status symbol that starts it, if any, in color)"""
    if parts:
        parts = (color.symbol(parts[0]), *parts[1:])
    sys.stdout.write(" ".join(parts) + "\n")


def conclude(ok: bool, message: str):
    """The final line of a check"""
    say(color.style(message, "bold", "green" if ok else "red"))


def report_sources(statuses) -> int:
    """Prints the status of the sources; returns the number of errors"""
    errors = 0
    for status in statuses:
        if status.error:
            say("✗", f"{status.name}: {status.error}")
            errors += 1
            continue
        where = "uv.lock" if status.locked else "remote"
        for dep in status.ok:
            say(
                "✓",
                f"{status.name}: {status.tag} ({status.commit[:12]}, {where}),"
                f" {dep.where} require {dep.requirement.specifier}",
            )
        for dep in status.ahead:
            say(
                "✗",
                f"{status.name}: the source is {status.version}"
                f" ({status.commit[:12]}, {where}) but {dep.where} require a"
                f" newer, untested version ({dep.requirement}): run bump or update",
            )
            errors += 1
        for dep in status.outdated:
            say(
                "✗",
                f"{status.name}: the source is {status.version}"
                f" ({status.commit[:12]}, {where}) but {dep.where} allow older"
                " versions"
                f" ({dep.requirement}): run bump",
            )
            errors += 1
    if not statuses:
        say("✓", "no git or path source")
    return errors


def report_pinned(findings) -> int:
    """Prints the status of the pinned sources; returns the number of errors"""
    for finding in findings:
        say(finding.level, finding.message)
    if warnings := sum(f.level == WARNING for f in findings):
        say(WARNING, f"{warnings} warning(s)")
    return sum(f.level == ERROR for f in findings)


def run_checks(root: Path, args, allow_git: bool = False) -> int:
    """All the release checks; returns the number of failures

    :param allow_git: accept git sources that are not releases
    """
    project = Project(root / "pyproject.toml")
    if allow_git:
        errors = report_pinned(check_pinned(project))
    else:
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
    if args.allow_git:
        if args.test:
            raise ValueError(
                "--test uses the released dependencies: not with --allow-git"
            )
        errors = run_checks(root, args, allow_git=True)
        conclude(
            not errors, "Ready (not for PyPI)" if not errors else f"{errors} problem(s)"
        )
        return 1 if errors else 0
    errors = run_checks(root, args)
    conclude(
        not errors,
        "Ready to release" if not errors else f"{errors} problem(s): cannot release",
    )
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


def choose(c: "update.Candidates", to: str | None) -> tuple | None:
    """The release to move the source to (asks the user if ``to`` is None)"""
    options = {}
    if c.next is not None:
        options["n"] = ("next release containing it", c.next)
    if c.latest is not None and c.latest != c.next:
        options["l"] = ("latest release containing it", c.latest)
    if not options:
        say("✗", f"{c.name}: no release on PyPI contains {c.commit[:12]} yet")
        return None
    if to is not None:
        return c.next if to == "next" else c.latest
    if not sys.stdin.isatty():
        raise RuntimeError("not interactive: use --to next or --to latest")

    for key, (label, (_, tag)) in options.items():
        say(f"  [{color.style(key, 'bold')}] {label}: {color.style(tag, 'cyan')}")
    say(f"  [{color.style('s', 'bold')}] skip")
    default = next(iter(options))
    while True:
        answer = input(f"  Choice [{default}]: ").strip().lower() or default
        if answer == "s":
            return None
        if answer in options:
            return options[answer][1]


def cmd_update(root: Path, args) -> int:
    project = Project(root / "pyproject.toml")
    locked = update.locked(project)
    changes = []
    for name, source, deps in update.git_sources(project):
        if args.packages and name not in args.packages:
            continue
        try:
            c = update.candidates(name, dict(source), locked.get(name))
        except (GitError, PackageIndexError) as e:
            say("✗", str(e))
            continue
        at = f"{c.commit[:12]} ({'uv.lock' if name in locked else 'remote'})"
        if c.current is not None and (
            not args.all or c.latest is None or c.latest <= c.current
        ):
            say("✓", f"{name}: {at} is release {c.current[1]}")
            continue
        state = (
            f"is release {c.current[1]}" if c.current else "is not a released version"
        )
        say("?", f"{name}: {at} {state}")
        if (release := choose(c, args.to)) is None:
            continue
        for change in update.set_release(
            project, name, deps, release, args.drop_source
        ):
            say("↑", change)
            changes.append(change)

    if changes and not args.dry_run:
        project.save()
        if (root / "uv.lock").exists():
            subprocess.run(["uv", "lock"], cwd=root, check=True)
    return 0


def show_commits(commits, pinned: str, target: str | None):
    for c in commits:
        if c.sha == pinned:
            mark = color.style("●", "green")
        elif c.sha == target:
            mark = color.style("→", "bold", "blue")
        else:
            mark = " "
        refs = color.style(f" ({', '.join(c.refs)})", "cyan") if c.refs else ""
        say(
            f"  {mark} {color.style(c.sha[:12], 'yellow')}"
            f" {color.style(c.date, 'dim')} {c.subject}{refs}"
        )
    if pinned not in (c.sha for c in commits):
        say(
            f"  {color.style('●', 'green')} {color.style(pinned[:12], 'yellow')}"
            " (pinned, not in the range)"
        )


def cmd_update_ref(root: Path, args) -> int:
    project = Project(root / "pyproject.toml")
    locked = update.locked(project)
    sources = [
        (name, source)
        for name, source, _ in update.git_sources(project)
        if not args.packages or name in args.packages
    ]
    if unknown := set(args.packages) - {name for name, _ in sources}:
        raise ValueError(f"no git source for {', '.join(sorted(unknown))}")
    if args.ref and len(sources) != 1:
        raise ValueError("--ref: give the (single) source to move")

    errors, changed = 0, False
    for name, source in sources:
        source = dict(source)
        try:
            clone = update.mirror(source["git"])
            pinned = revisions.pinned(clone, name, source, locked)
            tip = revisions.tip(source)
            target = revisions.resolve(clone, args.ref or tip)
            commits = revisions.log(clone, args.range, tip)
            count = revisions.behind(clone, pinned, tip)
        except GitError as e:
            say("✗", f"{name}: {e}")
            errors += 1
            continue

        branch = source.get("branch") or "the default branch"
        lag = f"{count} commit(s) behind {branch}" if count else f"on {branch}"
        say(
            "✓" if not count else "?",
            f"{color.style(name, 'bold')}: {pinned[:12]}"
            f" ({'uv.lock' if canonicalize_name(name) in locked else 'remote'}),"
            f" {lag}",
        )
        if not args.apply:
            show_commits(commits, pinned, target)
        if target == pinned and not args.ref:
            continue
        if args.apply:
            if revisions.set_rev(project, name, target):
                say("↑", f"{name}: rev {pinned[:12]} -> {target[:12]}")
                changed = True
            else:
                say("✓", f"{name}: already at {target[:12]}")
        else:
            say("→", f"{name}: would move to {target[:12]} (--apply)")

    if changed:
        project.save()
        if (root / "uv.lock").exists():
            subprocess.run(["uv", "lock"], cwd=root, check=True)
    return 1 if errors else 0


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
    say(
        "Release",
        color.style(tag, "bold", "cyan"),
        "(from the commit log)" if not args.version else "",
    )

    if errors := run_checks(root, args):
        conclude(False, f"{errors} problem(s): not releasing")
        return 1

    commit = repo.head(root)
    notes = release_notes(root, tag)
    command = ["gh", "release", "create", tag, "--target", commit, "--title", tag]
    say("\n" + (notes.strip() or "(no release notes)") + "\n")
    if args.dry_run:
        say(
            color.style("Dry run:", "yellow"),
            shlex.join([*command, "--notes-file", "<notes>"]),
        )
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


def range_values(argv: list[str]) -> list[str]:
    """``--range -5..`` -> ``--range=-5..`` (argparse takes -5.. for an
    option)"""
    argv = list(argv)
    for i, arg in enumerate(argv[:-1]):
        if arg == "--range":
            argv[i : i + 2] = [f"--range={argv[i + 1]}"]
            break
    return argv


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="uv-release-manager",
        description="Release uv projects that pin git dependencies during development",
    )
    parser.add_argument(
        "-C", dest="root", type=Path, default=Path("."), help="project directory"
    )
    parser.add_argument(
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="colored output (auto: on a terminal, unless NO_COLOR is set)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="check that the project can be released")
    check.add_argument(
        "--allow-git",
        action="store_true",
        help="for projects that are not published on PyPI: accept unreleased git"
        " commits, if they are on a branch or a tag of their remote",
    )
    add_check_options(check)
    check.set_defaults(func=cmd_check)

    bump_parser = sub.add_parser(
        "bump",
        help="raise the dependency lower bounds to the released versions of"
        " their git sources",
    )
    bump_parser.add_argument("--dry-run", action="store_true")
    bump_parser.set_defaults(func=cmd_bump)

    update_parser = sub.add_parser(
        "update",
        help="move git sources to releases (the next or the latest release"
        " containing the pinned commit)",
    )
    update_parser.add_argument(
        "packages", nargs="*", help="sources to update (default: all)"
    )
    update_parser.add_argument(
        "--to",
        choices=["next", "latest"],
        help="do not ask: the next or the latest release containing the commit",
    )
    update_parser.add_argument(
        "--all",
        action="store_true",
        help="also propose the latest release for sources already at a release",
    )
    update_parser.add_argument(
        "--drop-source",
        action="store_true",
        help="remove the git source (the release is on PyPI) instead of pointing"
        " it to the release tag",
    )
    update_parser.add_argument("--dry-run", action="store_true")
    update_parser.set_defaults(func=cmd_update)

    update_ref = sub.add_parser(
        "update-ref",
        help="show the recent commits of git sources, and move them to another"
        " commit (--apply)",
    )
    update_ref.add_argument(
        "packages", nargs="*", help="sources to show or move (default: all)"
    )
    update_ref.add_argument(
        "--range",
        default=revisions.DEFAULT_RANGE,
        metavar="START..END",
        help="commits to show: START is -N (the last N commits), a date"
        " (YYYY-MM-DD, since then) or a revision; END is a date or a"
        f" revision (default {revisions.DEFAULT_RANGE}, the last 10 commits)",
    )
    update_ref.add_argument(
        "--ref",
        help="commit, tag or branch to move to (default: the tip of the branch"
        " the source follows)",
    )
    update_ref.add_argument(
        "--apply",
        action="store_true",
        help="point the source to the commit (rev = ...) and update uv.lock",
    )
    update_ref.set_defaults(func=cmd_update_ref)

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

    args = parser.parse_args(range_values(sys.argv[1:] if argv is None else argv))
    color.mode = args.color
    try:
        return args.func(args.root.resolve(), args)
    except (GitError, PackageIndexError, RuntimeError, ValueError) as e:
        say("✗", str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
