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

# Raise the lower bounds to the released versions of the git sources
uv-release-manager bump

# Check, then create the GitHub release (the publish workflow does the rest);
# without a version, the next one is computed from the conventional commits
uv-release-manager gh-release            # e.g. v0.5.0 after a feat: commit
uv-release-manager gh-release 1.0.0 --dry-run
```

`check` (also run by `gh-release`) verifies that:

- each git source (`rev`, `tag` or `branch`) points to a commit tagged with a
  version (`v1.2.3` or `1.2.3`), and the dependency (main dependencies and
  extras) has a lower bound that is at least this version
- there is no `path` source
- there are no uncommitted changes, `uv.lock` is up to date, and `HEAD` is
  pushed to the upstream branch
- optionally (`--test COMMAND`), `COMMAND` passes in an isolated environment
  resolved without the sources (`uv run --isolated --no-sources`)

Sources of development-only dependencies (`[dependency-groups]`) and index
sources are ignored, since they are not part of the published metadata.

`gh-release` uses [git-cliff](https://git-cliff.org) to compute the next
version (`--bumped-version`) and the release notes, then runs
`gh release create <tag> --target <HEAD>`.
