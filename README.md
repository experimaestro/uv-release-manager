# uv-release-manager

Release [uv](https://docs.astral.sh/uv/) projects that pin git dependencies
during development.

While several libraries evolve together, it is convenient to pin a dependency
to a git commit in `[tool.uv.sources]`:

```toml
[project]
dependencies = ["mylib>=0.3"]

[tool.uv.sources]
mylib = { git = "https://github.com/org/mylib", rev = "c4580cb" }
```

Sources are only used for the local lock: the published package requires
`mylib>=0.3`. If the code needs the pinned commit, the release is broken as
soon as `mylib` 0.3 (or any version without that commit) is installed.
`uv-release-manager` checks, before releasing, that every git source points to
a released (tagged) version and that the dependency requires at least that
version.

## Commands

```sh
# Can we release? (fails fast, exit code 1 otherwise)
uv-release-manager check
uv-release-manager check --test pytest   # also test with the released deps
uv-release-manager check --test pytest --uv-args "--all-extras --group test"
uv-release-manager check --allow-git     # not published on PyPI (e.g. paper code)
uv-release-manager check mylib           # also where mylib stands on its branch

# The git sources: what they point to, release, commits behind their branch
uv-release-manager list

# Move git sources: for each source, see where it stands (the last commits of
# its branch), then choose the next or the latest release containing the
# pinned commit, the tip of the branch, or another revision
uv-release-manager update
uv-release-manager update --to next      # without asking
uv-release-manager update --to tip       # the last commit (rev = ...)
uv-release-manager update mylib --to 4f2a9c1
uv-release-manager update mylib --range -20..        # show the last 20 commits
uv-release-manager update mylib --range 2021-10-05..  # or since 2021-10-05
uv-release-manager update --drop-source  # remove the source (use PyPI)

# Set the lower bounds to the released versions of the git sources
uv-release-manager bump

# Check, then create the GitHub release (the publish workflow does the rest);
# without a version, the next one is computed from the conventional commits
uv-release-manager gh-release            # e.g. v0.5.0 after a feat: commit
uv-release-manager gh-release 1.0.0 --dry-run
```

### check

`check` (also run by `gh-release`) verifies that:

- each git source points to a commit tagged with a version (`v1.2.3` or
  `1.2.3`) that is published on PyPI; the commit is the one locked in
  `uv.lock` (what was developed against), or the one the source points to on
  the remote when the package is not locked
- the lower bound of the dependency (main dependencies and extras) is this
  version: a lower bound below allows older, incompatible releases, and one
  above requires a version that was not tested
- there is no `path` source
- there are no uncommitted changes, `uv.lock` is up to date, and `HEAD` is
  pushed to the upstream branch
- optionally (`--test COMMAND`), `COMMAND` passes in an isolated environment
  resolved without the sources (`uv run --isolated --no-sources`)

Sources of development-only dependencies (`[dependency-groups]`) and index
sources are ignored, since they are not part of the published metadata.

With package names (`check mylib`), `check` also shows where their pinned
commit stands: the last commits of the branch the source follows, then (`⋮`)
the number of commits in between and the pinned commit (`●`).

### check --allow-git

For projects that are not published on PyPI (e.g. the code of a paper), which
can depend on unreleased commits: what matters is that others can install what
is in `uv.lock`. The git sources do not have to be releases, and the lower
bounds are not checked. With `--allow-git`, `check` instead fails if:

- a git commit of `uv.lock` (all the packages, including those of dependency
  groups and indirect dependencies) is not on a branch or a tag of its remote:
  it was never pushed, or was removed, e.g. by a force push. `uv lock --check`
  does not detect it, nor does `uv sync --locked` when the commit is in its
  cache
- a commit could not be checked (network or authentication problem)
- a source is local: `path` sources, workspace members that are not in the git
  repository, local packages of `uv.lock`, or no `uv.lock` at all
- there are uncommitted changes, `uv.lock` is outdated, or `HEAD` is not pushed

and warns (exit code 0) about:

- commits that are not releases (with the first PyPI release containing the
  commit, if any)
- sources that follow a branch, which moves whenever `uv.lock` is updated: use
  `rev`
- uncommitted or unpushed changes in a local clone of a pinned library (same
  repository name) inside the project folder (up to three levels, hidden
  folders excluded)

`gh-release` has no such option: what is published on PyPI must only depend on
releases.

### list

`list` shows all the git sources (development-only ones included): what they
point to (`rev`, `tag` or `branch`), the commit of `uv.lock`, the release tags
of the pinned commit and how many commits it is behind its branch
(`--no-fetch`: without the last two).

### update

For each git source that is not a release (or the ones given on the command
line, or all with `--all`), `update` shows where the pinned commit stands on
the branch the source follows (as `check mylib`, or the commits of `--range`),
then proposes:

- the *next* release (the first release whose tag contains the pinned commit)
  and the *latest* release containing it. Older releases are never proposed,
  since they would drop what the commit brings; only non pre-release versions
  published on PyPI are. The source is pointed to the release tag (or removed
  with `--drop-source`) and the lower bounds are set to the release version
- the tip of the branch, or another revision (commit, tag or branch): the
  source is pointed to the commit (`rev = "<sha>"`, replacing `branch` or
  `tag`), or to the release if the commit is one

and `uv.lock` is updated. `--to next|latest|tip|REVISION` chooses without
asking; when not interactive, `update` only shows where the sources stand.

`--range START..END` selects the commits to show: START is `-N` (the last N
commits), a date (`YYYY-MM-DD`, since then) or a revision (commits after it);
END is a date (until then, included) or a revision.

The branches and tags containing a commit are found in tree-less clones of the
dependencies, cached in `~/.cache/uv-release-manager`.

### gh-release

`gh-release` uses [git-cliff](https://git-cliff.org) to compute the next
version (`--bumped-version`; v0.1.0 for the first release) and the release
notes, then runs `gh release create <tag> --target <HEAD>`. The publish
workflow (triggered by the release) builds and uploads the package.

## Colors

The output is colored on a terminal; `--color always|never` (before the
command) overrides it, as do the `NO_COLOR` and `FORCE_COLOR` environment
variables.

## Release

This project is released with itself:

```sh
uv run uv-release-manager gh-release --dry-run   # version and release notes
uv run uv-release-manager gh-release
```

The GitHub release triggers `.github/workflows/python-publish.yml`, which runs
`uv-release-manager check` again and publishes to PyPI (trusted publishing).
