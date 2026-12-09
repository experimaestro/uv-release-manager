"""Command line: ``uv-release-manager check | list | bump | update |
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
    if packages := getattr(args, "packages", None):
        select_sources(project, packages)  # unknown packages: fail first
    if allow_git:
        errors = report_pinned(check_pinned(project))
    else:
        errors = report_sources(check_sources(project))
    if packages:
        report_details(project, packages)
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


#: --to values that are not revisions
TO_CHOICES = ("next", "latest", "tip")


def ask_revision(clone: Path) -> str | None:
    while True:
        answer = input("  Revision (commit, tag or branch, empty to skip): ").strip()
        if not answer:
            return None
        try:
            return revisions.resolve(clone, answer)
        except GitError as e:
            say("✗", str(e))


def choose(c: "update.Candidates", clone: Path, tip: str, to: str | None, branch):
    """Where to move the source: ``("release", (version, tag))``,
    ``("commit", sha)``, or None (asks the user if ``to`` is None)"""
    options = {}
    if c.next is not None:
        options["n"] = ("next release containing it", ("release", c.next))
    if c.latest is not None and c.latest != c.next:
        options["l"] = ("latest release containing it", ("release", c.latest))
    if (head := revisions.resolve(clone, tip)) != c.commit:
        options["t"] = (f"tip of {branch}", ("commit", head))

    if to in ("next", "latest"):
        release = c.next if to == "next" else c.latest
        if release is None:
            say("✗", f"{c.name}: no release on PyPI contains {c.commit[:12]} yet")
            return None
        return "release", release
    if to == "tip":
        return "commit", head
    if to is not None:
        return "commit", revisions.resolve(clone, to)
    if not sys.stdin.isatty():
        return None

    for key, (label, (kind, value)) in options.items():
        target = value[1] if kind == "release" else value[:12]
        say(f"  [{color.style(key, 'bold')}] {label}: {color.style(target, 'cyan')}")
    say(f"  [{color.style('r', 'bold')}] another revision")
    say(f"  [{color.style('s', 'bold')}] skip")
    default = next(iter(options), "s")
    while True:
        answer = input(f"  Choice [{default}]: ").strip().lower() or default
        if answer == "s":
            return None
        if answer == "r":
            commit = ask_revision(clone)
            return ("commit", commit) if commit else None
        if answer in options:
            return options[answer][1]


def move(project, name, deps, target, c, clone, drop: bool) -> list[str]:
    """Points the source to the target; returns the changes"""
    kind, value = target
    if kind == "commit" and (release := update.release_at(clone, value, c.published)):
        kind, value = "release", release  # a release: tag and lower bounds
    if kind == "release":
        return update.set_release(project, name, deps, value, drop)
    if revisions.set_rev(project, name, value):
        return [f"{name}: source -> rev {value[:12]}"]
    return []


def cmd_update(root: Path, args) -> int:
    project = Project(root / "pyproject.toml")
    locked = update.locked(project)
    named = {canonicalize_name(p) for p in args.packages}
    sources = select_sources(project, args.packages)
    if args.to not in (None, *TO_CHOICES) and len(sources) != 1:
        raise ValueError(f"--to {args.to}: give the (single) source to move")
    deps = project.dependencies()

    changes, errors, pending = [], 0, False
    for name, source in sources:
        try:
            clone = update.mirror(source["git"])
            pinned, tip, _ = source_header(name, source, locked, clone)
            c = update.candidates(name, clone, pinned)
            if c.current is not None:
                say("✓", f"{name}: {pinned[:12]} is release {c.current[1]}")
                if not (args.all or canonicalize_name(name) in named):
                    continue
            if args.range:
                commits = revisions.log(clone, args.range, tip)
            else:
                commits = revisions.context(clone, pinned, tip)
            branch = source.get("branch") or "the default branch"
            show_commits(commits, pinned, branch=branch)
            target = choose(c, clone, tip, args.to, branch)
        except (GitError, PackageIndexError) as e:
            say("✗", f"{name}: {e}")
            errors += 1
            continue
        if target is None:
            pending = pending or (args.to is None and not sys.stdin.isatty())
            continue
        found = move(
            project,
            name,
            deps[canonicalize_name(name)],
            target,
            c,
            clone,
            args.drop_source,
        )
        for change in found or [f"{name}: unchanged"]:
            say("↑" if found else "✓", change)
        changes += found

    if pending:
        say("→", "not interactive: choose with --to next|latest|tip|REVISION")
    if changes and not args.dry_run:
        project.save()
        if (root / "uv.lock").exists():
            subprocess.run(["uv", "lock"], cwd=root, check=True)
    return 1 if errors else 0


def show_commits(commits, pinned: str, branch=""):
    """Commits (and gaps) of a source, marking the pinned one"""
    for c in commits:
        if isinstance(c, revisions.Gap):
            text = (
                f"{c.count} more commit(s)"
                if c.count is not None
                else f"the pinned commit is not on {branch}"
            )
            say(f"  {color.style('⋮', 'dim')} {color.style(text, 'dim')}")
            continue
        mark = color.style("●", "green") if c.sha == pinned else " "
        refs = color.style(f" ({', '.join(c.refs)})", "cyan") if c.refs else ""
        say(
            f"  {mark} {color.style(c.sha[:12], 'yellow')}"
            f" {color.style(c.date, 'dim')} {c.subject}{refs}"
        )
    if pinned not in (getattr(c, "sha", None) for c in commits):
        say(
            f"  {color.style('●', 'green')} {color.style(pinned[:12], 'yellow')}"
            " (pinned, not in the range)"
        )


def select_sources(project: Project, packages: list[str]) -> list[tuple[str, dict]]:
    """The git sources of the given packages (all if none is given)"""
    wanted = {canonicalize_name(p) for p in packages}
    sources = [
        (name, dict(source))
        for name, source, _ in update.git_sources(project)
        if not wanted or canonicalize_name(name) in wanted
    ]
    found = {canonicalize_name(name) for name, _ in sources}
    if unknown := [p for p in packages if canonicalize_name(p) not in found]:
        raise ValueError(f"no git source for {', '.join(unknown)}")
    return sources


def source_header(name: str, source: dict, locked: dict, clone: Path):
    """Prints where the pinned commit of a source stands; returns the
    pinned commit, the followed branch (tip) and the number of commits behind"""
    pinned = revisions.pinned(clone, name, source, locked)
    tip = revisions.tip(source)
    count = revisions.behind(clone, pinned, tip)
    branch = source.get("branch") or "the default branch"
    lag = f"{count} commit(s) behind {branch}" if count else f"on {branch}"
    say(
        "✓" if not count else "?",
        f"{color.style(name, 'bold')}: {pinned[:12]}"
        f" ({'uv.lock' if canonicalize_name(name) in locked else 'remote'}),"
        f" {lag}",
    )
    return pinned, tip, count


def report_details(project: Project, packages: list[str]):
    """Where the pinned commits of the sources stand on their branch"""
    locked = update.locked(project)
    for name, source in select_sources(project, packages):
        try:
            clone = update.mirror(source["git"])
            pinned, tip, _ = source_header(name, source, locked, clone)
            commits = revisions.context(clone, pinned, tip)
        except GitError as e:
            say(WARNING, f"{name}: no details: {e}")
            continue
        branch = source.get("branch") or "the default branch"
        show_commits(commits, pinned, branch=branch)


def describe_ref(source: dict) -> str:
    """What a git source points to"""
    for key in ("rev", "tag", "branch"):
        if key in source:
            value = source[key]
            return f"{key} {value[:12] if key == 'rev' else value}"
    return "default branch"


def cmd_list(root: Path, args) -> int:
    project = Project(root / "pyproject.toml")
    locked = update.locked(project)
    published = project.dependencies()
    found = False
    for name, source in project.sources.items():
        if isinstance(source, list) or "git" not in source:
            continue
        found = True
        source = dict(source)
        cname = canonicalize_name(name)
        parts = [describe_ref(source)]
        if commit := locked.get(cname):
            parts.append(f"uv.lock {commit[:12]}")
        if cname not in published:
            parts.append(color.style("development only", "dim"))
        if not args.no_fetch:
            try:
                clone = update.mirror(source["git"])
                pinned = revisions.pinned(clone, name, source, locked)
                count = revisions.behind(clone, pinned, revisions.tip(source))
                tags = git("tag", "--points-at", pinned, cwd=clone).split()
            except GitError as e:
                parts.append(color.style(f"cannot be checked ({e})", "red"))
            else:
                releases = [
                    t
                    for t in tags
                    if tag_version(t) is not None and t != source.get("tag")
                ]
                if releases:
                    parts.append(color.style(f"release {', '.join(releases)}", "cyan"))
                branch = source.get("branch") or "the default branch"
                parts.append(
                    color.style(f"{count} commit(s) behind {branch}", "yellow")
                    if count
                    else f"on {branch}"
                )
        say(f"{color.style(name, 'bold')}: {', '.join(parts)}")
        say(f"  {color.style(source['git'], 'dim')}")
    if not found:
        say("✓", "no git source")
    return 0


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
    if args.version:
        normalize_tag(args.version, root)  # not a version: fail first
    if not args.no_fetch:
        # The tags of the former releases were created on GitHub (gh release)
        repo.fetch_tags(root)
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
    check.add_argument(
        "packages",
        nargs="*",
        help="git sources to detail: where their pinned commit stands on their"
        " branch (the last commits)",
    )
    add_check_options(check)
    check.set_defaults(func=cmd_check)

    list_parser = sub.add_parser(
        "list",
        help="list the git sources: what they point to, and where it stands on"
        " their branch",
    )
    list_parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="do not fetch the sources (no release tags or commits behind)",
    )
    list_parser.set_defaults(func=cmd_list)

    bump_parser = sub.add_parser(
        "bump",
        help="raise the dependency lower bounds to the released versions of"
        " their git sources",
    )
    bump_parser.add_argument("--dry-run", action="store_true")
    bump_parser.set_defaults(func=cmd_bump)

    update_parser = sub.add_parser(
        "update",
        help="show where the git sources stand, and move them to a release (the"
        " next or the latest containing the pinned commit) or another commit",
    )
    update_parser.add_argument(
        "packages",
        nargs="*",
        help="sources to update (default: all those that are not a release)",
    )
    update_parser.add_argument(
        "--to",
        metavar="TARGET",
        help="do not ask: next or latest (release containing the commit), tip"
        " (of the branch the source follows), or a revision (commit, tag or"
        " branch; one source only)",
    )
    update_parser.add_argument(
        "--range",
        metavar="START..END",
        help="commits to show (default: the last ones, and the pinned one):"
        " START is -N (the last N commits), a date (YYYY-MM-DD, since then) or a"
        " revision; END is a date or a revision",
    )
    update_parser.add_argument(
        "--all",
        action="store_true",
        help="also the sources already at a release",
    )
    update_parser.add_argument(
        "--drop-source",
        action="store_true",
        help="for a release: remove the git source (the release is on PyPI)"
        " instead of pointing it to the release tag",
    )
    update_parser.add_argument("--dry-run", action="store_true")
    update_parser.set_defaults(func=cmd_update)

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
