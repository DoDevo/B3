# Packaging and release automation

B3 is standard-library-only Python 3.10+ with **zero runtime
dependencies**. Packaging therefore stays deliberately boring: there
is nothing to vendor, lock, or bundle, and every channel below ships
the same source tree. If a runtime dependency is ever added to
`pyproject.toml`, it must be added to `flake.nix` and the `Dockerfile`
in the same change (the security workflow warns when this happens).

| Channel | Files | Audience |
| --- | --- | --- |
| Native installers | `install.sh`, `install.ps1`, `install-termux.sh` | Most users (Windows / Linux / Termux) |
| Docker / Compose | `Dockerfile`, `docker-compose.yml`, `docker-compose.windows.yml` | Isolated agent shell, servers, trying B3 without installing Python |
| Nix flake | `flake.nix` | Nix / NixOS users, reproducible dev shell |
| GitHub release | `.github/workflows/release.yml` | Versioned downloads with checksums, GHCR image |
| Task runner | `justfile` | Contributors (one command per common job) |
| Security scanning | `.github/workflows/security.yml` | Maintainers |

See also [RELEASE.md](RELEASE.md) for the release policy and
[../SECURITY.md](../SECURITY.md) for reporting vulnerabilities.

## Docker

Build and run the image directly:

```bash
docker build -t b3:dev .
docker run --rm -it --env-file .env \
  -v b3-home:/home/b3 -v b3-workspace:/workspace \
  b3:dev --check
docker run --rm -it --env-file .env \
  -v b3-home:/home/b3 -v b3-workspace:/workspace \
  b3:dev            # interactive agent; `b3` and `B3` both work
```

Image facts worth knowing:

- Base is `python:3.12-slim-bookworm`; the only added system packages
  are `git` and `ca-certificates`. No PyPI packages are installed.
- Runs as non-root user `b3` (uid/gid 10001). `HOME=/home/b3` holds
  memory, sessions, and config; `/workspace` is the working directory.
  Mount both or they disappear with the container.
- Source is copied explicitly (`b3_agent/`, `skills/`, `locales/`,
  `catalog/`, `b3.py`, metadata), never `COPY . .`, so a local `.env`
  or `.git` can never be baked into an image layer. New runtime
  directories must be added to the `COPY` list in the `Dockerfile`
  (and to `flake.nix`).
- `B3_AUTO_UPGRADE=0` is set in the image: the image *is* the version.
  Upgrade by pulling/building a newer image, never by mutating `/app`.
- No ports are exposed. B3 is a terminal agent, not a daemon. If you
  run a long-lived mode (for example a gateway) as the container
  command, publish any port on `127.0.0.1` only, in your own override.
- The healthcheck is an import probe (`python -c "import b3_agent"`),
  not `--check`, because provider configuration is not container
  health.

### Docker Compose (Linux / macOS)

```bash
cp .env.example .env     # put a real provider key in .env
docker compose build
docker compose run --rm b3 --check
docker compose run --rm b3                 # interactive

docker compose run --rm b3 --ask "summarize this workspace"
```

The compose service is interactive (`stdin_open` + `tty`), reads keys
from `.env` (optional, so `--help` works before it exists), persists
`b3-home` and `b3-workspace` named volumes, and hardens the container:
read-only root filesystem, `cap_drop: ALL`,
`no-new-privileges:true`, writable `/tmp` via tmpfs. There is no
restart policy because an interactive agent should not restart itself;
add `restart: unless-stopped` in an override for daemon-style use.

To work on a host checkout instead of the workspace volume, replace
the workspace mount with a bind mount in an override file, e.g.
`- ./:/workspace`. Mind ownership: the container user is uid 10001, so
host files may need matching permissions on Linux.

### Docker on Windows

`docker-compose.windows.yml` is an **override**, not a standalone
file. Docker Desktop must be in Linux containers mode (there is no
Windows-container image; native Windows users should use
`install.ps1`).

```powershell
docker compose -f docker-compose.yml -f docker-compose.windows.yml build
docker compose -f docker-compose.yml -f docker-compose.windows.yml run --rm b3 --check
docker compose -f docker-compose.yml -f docker-compose.windows.yml run --rm b3
```

The override changes exactly one thing: `/workspace` becomes a bind
mount of `%USERPROFILE%\b3-workspace` so files are visible in
Explorer. Point it elsewhere with `B3_WORKSPACE` (forward slashes work
best), e.g. `$env:B3_WORKSPACE = "C:/Users/you/projects/demo"`.
Memory and sessions stay in the `b3-home` named volume and are **not**
shared with a native Windows B3 install.

### Published image (GHCR)

Tagged releases push `ghcr.io/dodevo/b3:<version>` (plus `latest` for
non-prereleases). After the first tagged release, a maintainer should
confirm the package is public in the repository's Packages settings;
until then, build locally as above.

```bash
docker pull ghcr.io/dodevo/b3:latest
```

### Backing up container state

```bash
docker run --rm -v b3-home:/home/b3 -v "$PWD:/backup" \
  --entrypoint tar b3:dev -czf /backup/b3-home.tar.gz -C /home/b3 .
```

## Nix

```bash
# Run without installing (unfree flag: B3 is proprietary, see LICENSE)
NIXPKGS_ALLOW_UNFREE=1 nix run --impure github:DoDevo/B3 -- --check

# Build from a checkout
NIXPKGS_ALLOW_UNFREE=1 nix build --impure .#default
./result/bin/b3 --platform        # ./result/bin/B3 also exists

# Dev shell: python312 + git + just
nix develop
just test

# Format flake.nix
nix fmt
```

The flake builds with `buildPythonApplication` (setuptools, no runtime
dependencies), installs `skills/`, `locales/`, and `catalog/` under
`share/b3/`, and provides `packages`, `apps`, `devShells`, `checks`,
and a `formatter` for Linux and macOS on x86_64 and aarch64. The unit
suite is not run in the Nix sandbox (`doCheck = false`); CI runs it
across Python versions and platforms.

There is **no `flake.lock` yet**. The first `nix build` in a checkout
generates one; commit it so builds pin the exact nixpkgs revision.

## justfile

[just](https://github.com/casey/just) recipes wrap the commands above
so contributors do not memorize them:

```bash
just              # list recipes
just run --ask "hello"
just doctor       # b3.py --check --no-upgrade
just test         # full unit suite (same as CI)
just test-one tests.test_memory
just compile      # byte-compile b3.py, b3_agent, tests
just version      # version from pyproject.toml
just wheel        # build wheel into dist/
just docker-build
just compose-run --check
just compose-check   # validate both compose files
just nix-build
just clean
```

No virtualenv is needed (standard library only). On Windows, set
`$env:PYTHON = "py"` if `python3` is not on PATH.

## Releases

Releases are tag-driven; see [RELEASE.md](RELEASE.md) for policy. The
mechanics, in order:

1. Bump the version in **both** `pyproject.toml` and `flake.nix`, and
   add a `## X.Y.Z` heading to `CHANGELOG.md`. Merge to `main` and
   wait for green CI (`.github/workflows/test.yml`).
2. Optionally dry-run: run the **Release** workflow manually from the
   Actions tab. It builds the same artifacts and uploads them to the
   workflow run, but publishes nothing.
3. Tag and push:

   ```bash
   git tag v0.3.0
   git push origin v0.3.0
   ```

4. `.github/workflows/release.yml` then:
   - fails fast if the tag, `pyproject.toml`, `flake.nix`, and
     `CHANGELOG.md` versions disagree;
   - runs the full unit suite and CLI smoke tests;
   - builds `b3-X.Y.Z.tar.gz`, `b3-X.Y.Z.zip` (source archives of the
     tagged tree), the `b3-X.Y.Z-py3-none-any.whl` wheel, and
     `SHA256SUMS.txt` covering all of them;
   - builds the Docker image and smoke-tests it (`--platform`,
     `--help` via the `B3` entrypoint) and validates both compose
     files;
   - creates the GitHub release with generated notes (or replaces
     assets if re-run), marking `vX.Y.Z-<suffix>` tags as prereleases;
   - pushes `ghcr.io/dodevo/b3:X.Y.Z` (and `latest` for stable tags).

Prerelease tags must match the package version exactly: tag
`v0.3.0-rc1` requires version `0.3.0-rc1` in `pyproject.toml` and
`flake.nix`.

### Verifying downloads

```bash
sha256sum --check SHA256SUMS.txt          # Linux / macOS (shasum -a 256 -c)
```

```powershell
Get-FileHash .\b3-0.3.0.zip -Algorithm SHA256   # compare with SHA256SUMS.txt
```

## Security scanning

`.github/workflows/security.yml` runs on pushes to `main`, pull
requests, weekly (Mondays 03:17 UTC), and manually. Because B3 ships
no third-party runtime code, the jobs target this repository's real
risks:

| Job | Tool | Blocking? |
| --- | --- | --- |
| Secret scanning | gitleaks over full git history | Yes |
| CodeQL | `github/codeql-action` (Python) | Results in Security tab |
| Dependency audit | zero-dependency assertion + `pip-audit` | Yes |
| Static analysis | bandit (medium+), report artifact | No, until a baseline is agreed |
| Packaging | hadolint + `docker compose config` | Yes (hadolint errors) |

Provider API keys are the crown jewels: never commit `.env`. If
gitleaks flags a test fixture, prefer obviously-fake values in tests;
add a `.gitleaks.toml` allowlist only for confirmed false positives,
with a comment explaining why.

## Known gaps and integration notes

These are intentionally **not** fixed by the packaging files alone;
they need the owning lane or a maintainer decision:

- **Wheel contents.** `pyproject.toml` packages only `b3_agent*` and a
  lowercase `b3` console script, with no package data. The wheel
  therefore does not carry `skills/`, `locales/`, or `catalog/`, and
  has no `B3` script. Core/packaging decision needed: add package
  data (or move those trees under `b3_agent/`) and a `B3` entry point,
  or document the wheel as code-only. Source archives, Docker, and
  Nix already include the trees.
- **No sdist.** Releases ship source archives plus a wheel. Adding an
  sdist (`python -m build`) would collide in name with the source
  `tar.gz`; rename one of them first.
- **No `.dockerignore`.** The explicit `COPY` list already keeps
  `.env`/`.git` out of the image, but a `.dockerignore` would shrink
  the build context. Add one when touching `.gitignore`.
- **No `flake.lock`.** Generate and commit it from a machine with Nix
  (see above).
- **GHCR visibility.** Confirm the package is public after the first
  tagged release.
- **Bandit baseline.** Triage the first `bandit-report` artifact, fix
  or annotate findings in core code, then make the job blocking.
- **Version sync is manual.** `pyproject.toml`, `flake.nix`,
  `CHANGELOG.md`, and the tag must agree; the release workflow
  enforces this, but a bump script would prevent failed tags.
- **Termux** has no Docker/Nix channel; the native installer remains
  the supported path there.


## Corrections since first draft

- **sdist exists.** Releases also ship `b3-X.Y.Z-sdist.tar.gz`
  (renamed to avoid colliding with the source archive), built with
  `python -m build --sdist`; `MANIFEST.in` makes it carry the
  launcher, `skills/`, `locales/`, `catalog/`, installers, packaging
  files, docs, and tests.
- **`.dockerignore` exists**, plus `.hadolint.yaml` (ignores only
  DL3008, with rationale), `.envrc` (`use flake` for direnv),
  `.python-version` (`3.12`, the packaging target), and
  `.github/dependabot.yml` (weekly GitHub Actions + Docker base,
  monthly pip build-system). Review Docker base bumps against the
  supported Python range before merging them.
- **SBOM + signed checksums.** Releases include
  `b3-X.Y.Z.spdx.json` and a cosign keyless signature/certificate
  (`SHA256SUMS.txt.sig` / `.pem`, GitHub OIDC identity of
  `release.yml`), verified inside the workflow. Verify locally with:

  ```bash
  cosign verify-blob --signature SHA256SUMS.txt.sig \
    --certificate SHA256SUMS.txt.pem \
    --certificate-identity-regexp 'https://github.com/DoDevo/B3/.github/workflows/release.yml@.*' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    SHA256SUMS.txt
  sha256sum --check SHA256SUMS.txt
  ```

- **Multi-arch image.** GHCR publishes `linux/amd64` and
  `linux/arm64` in one manifest.
- **Nix modules.** The flake also provides `overlays.default`
  (`pkgs.b3`), `nixosModules.default`, and
  `homeManagerModules.default` (`programs.b3.enable = true;` installs
  the package; no daemon, keys never enter the Nix store).
- **Security workflow** additionally runs dependency review (PRs),
  a real Docker build/smoke test asserting the image contains no
  `.env`/`.git`, a Nix flake build/smoke test, and actionlint.

## Hermes packaging audit (what was compared, and the verdict)

This lane was audited file by file against the packaging/release
surface of NousResearch/hermes-agent. Every item is either built
above or listed here with the reason it does not apply to B3.

| Hermes surface | B3 equivalent / reason |
| --- | --- |
| `Dockerfile` (supervised multi-service image) | `Dockerfile`: single-process CLI image; no supervisor, dashboard, or desktop sandbox because B3 ships none of those in a container |
| `docker/` (s6 services, entrypoints, sandbox desktop) | Not applicable: one process, wrapper entrypoint in the Dockerfile; no s6/desktop |
| `docker-compose.yml`, `docker-compose.windows.yml` | Both built; Windows is an override swapping the workspace mount |
| `.dockerignore`, `.hadolint.yaml` | Built |
| `flake.nix`, `flake.lock`, `nix/` (package, devShell, NixOS/home modules, overlays) | Single-file flake with package/app/devShell/checks/formatter/overlay/modules; `flake.lock` still to generate on a Nix machine |
| `.envrc`, `.python-version` | Built |
| `justfile` | Built (run/test/compile/wheel/docker/compose/nix recipes) |
| `pm/` (dependency manager, lockfiles, native bundles) | Not applicable: zero runtime dependencies; guarded by the security workflow's zero-dependency assertion and `pip-audit` |
| `scripts/release.py`, `scripts/releases/` | Tag-driven `release.yml` with version cross-checks; no claim/canary sequencer because B3 has one channel and no signed desktop bundles |
| Workflows: `docker.yml` | Image build/smoke in `security.yml`, multi-arch publish in `release.yml` |
| Workflows: `nix.yml` | Nix build/smoke job in `security.yml` |
| Workflows: `codeql.yml`, `osv-scanner.yml` | CodeQL + gitleaks + pip-audit + dependency review in `security.yml` (no lockfile for OSV to scan) |
| Workflows: `stable-release*.yml`, `canary-*.yml` | `release.yml` (stable + prerelease tags); no daily canary channel by design |
| Workflows: desktop/bootstrap/install-e2e/windows bundle family | Not applicable: no desktop app, MSIX/DMG, or signed installer; native installers are another lane |
| Workflows: `pm-bundle.yml`, `archive-inputs.yml` | Not applicable: no dependencies or pinned native inputs to bundle/archive |
| Workflows: `sandbox-image.yml`, `docker-preview.yml` | Not applicable / deliberately not built: no desktop sandbox; PR preview publishing would need registry credentials and is a security decision for the maintainer |
| Workflows: catalog/skills-index/deploy-site/docs monitors | Other lanes (catalog, skills, website) |
| Workflows: `live-providers.yml` | Needs provider secrets and core test ownership; not packaging |
| Workflows: `ci.yaml`, `tests*.yml`, `lint.yml`, `js-tests.yml`, `rust-tests.yml` | Existing `test.yml` (not edited by this lane); B3 has no JS/Rust |
| Workflows: `repo-guards.yml`, `label-rerun.yml`, `ci-review-comment.yml` | Partially covered by actionlint/gitleaks; PR-comment automation is not packaging |
| Dependabot | Built for Actions/Docker/pip |
