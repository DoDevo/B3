# Releasing B3

How B3 versions are numbered, recorded, tagged, and published.
This is a maintainer document; users only need the upgrade notes
in `CHANGELOG.md` and the backup advice in `docs/FAQ.md`.

## Versioning

B3 uses semantic versioning, `MAJOR.MINOR.PATCH`:

- **MAJOR** - a change that breaks existing users: a removed or
  renamed command, a config or data-format change without an
  automatic migration, or a raised minimum Python version.
- **MINOR** - new features that keep old setups working: a new
  command, provider, gateway, skill, or tool.
- **PATCH** - bug fixes and documentation corrections only.

Pre-releases append a suffix such as `1.4.0rc1` or `1.4.0-beta.1`.
A pre-release is never the default download and is announced as
such. While B3 is below `1.0.0`, MINOR releases may still contain
breaking changes, and the changelog must call each one out under a
**Breaking** heading.

The version lives in one place (`pyproject.toml`) and is mirrored
wherever the package exposes `__version__`. A release is not ready
until those agree.

## Changelog

`CHANGELOG.md` follows a simple keep-a-changelog shape:

- An `## Unreleased` section at the top collects entries as work
  lands. Every user-visible change adds a line there in the same
  change that introduces it.
- Entries are grouped under **Added**, **Changed**, **Fixed**,
  **Removed**, and **Breaking**, written for users, not as a copy
  of commit messages.
- At release time, `Unreleased` becomes
  `## [X.Y.Z] - YYYY-MM-DD` and a fresh empty `Unreleased` section
  takes its place.
- Security fixes are described without exploit detail until users
  have had a reasonable window to upgrade.

## Release checklist

Work through this list in order; do not tag until every box is
checked.

- [ ] `main` is green in CI on every supported platform job.
- [ ] The full test suite passes locally:
      `python -m unittest discover -s tests`
- [ ] No new third-party dependency has crept in. B3 is standard
      library only; check `pyproject.toml` and imports.
- [ ] Version bumped in `pyproject.toml` (and `__version__` if
      mirrored), following the rules above.
- [ ] `CHANGELOG.md` finalized: dated section, fresh `Unreleased`,
      breaking changes called out, upgrade steps written.
- [ ] README and docs match reality: commands, environment
      variables, install steps, and data-directory paths.
- [ ] Installers (`install.sh`, `install.ps1`, `install.bat`)
      tested from a clean clone on their target platforms,
      including Termux for `install.sh`.
- [ ] A backup taken with the previous release restores cleanly
      into this one (`python -m b3_agent.backup restore --dry-run`
      first), or the changelog explains the migration.
- [ ] No secrets, tokens, personal data, or local paths in the
      tree, the changelog, or the release notes.
- [ ] Release notes drafted from the changelog section, with
      upgrade and rollback instructions.

## Tagging

Tag the exact commit that passed the checklist, with an annotated
tag named `vX.Y.Z`:

```text
git tag -a vX.Y.Z -m "B3 X.Y.Z"
git push origin vX.Y.Z
```

Rules:

- Tags are immutable. If a tagged release is broken, fix forward
  with a new PATCH release; never move or reuse a tag.
- The tag, the `pyproject.toml` version, and the changelog heading
  must all say the same number.
- Pre-release tags carry their suffix (`v1.4.0rc1`) and are marked
  as pre-releases wherever they are published.

## Artifacts and checksums

B3 is distributed as source. For each release, publish:

1. The GitHub release for the tag, with notes from the changelog.
2. A source archive of the tagged tree (GitHub generates `.zip`
   and `.tar.gz` automatically; attach a named copy such as
   `b3-X.Y.Z.zip` if a stable filename is wanted).
3. A `SHA256SUMS.txt` file with one line per artifact:

```text
<sha256-hex>  b3-X.Y.Z.zip
<sha256-hex>  b3-X.Y.Z.tar.gz
```

Generate checksums from the final artifacts, never from a working
tree:

```text
# Linux / macOS / Termux
sha256sum b3-X.Y.Z.zip b3-X.Y.Z.tar.gz > SHA256SUMS.txt

# Windows PowerShell
Get-FileHash b3-X.Y.Z.zip -Algorithm SHA256
```

Users verify a download before installing:

```text
sha256sum -c SHA256SUMS.txt
```

If a checksum does not match, the download is corrupt or tampered
with; delete it and fetch it again from the release page. Never
publish replacement artifacts under an existing version number -
that is what PATCH releases are for.

## After publishing

- [ ] Download the published archive once, verify its checksum,
      install from it, and run `/doctor` plus a trivial prompt.
- [ ] Confirm the release page shows the right tag, notes, and
      pre-release flag.
- [ ] Announce the release where users actually read, linking the
      changelog section rather than repeating it.
- [ ] Open an issue or milestone for anything deferred from this
      release, so it is not lost.
- [ ] Watch the first days of issues for upgrade problems; a
      broken upgrade path is a PATCH release, not a silent fix.

## Hotfixes

For an urgent fix, branch from the release tag, apply the smallest
change that fixes the problem, bump PATCH, add a changelog entry,
run the same checklist (shortened only where a step is truly
inapplicable), tag, and publish. Then merge the fix back to `main`
so the next MINOR release contains it too.
