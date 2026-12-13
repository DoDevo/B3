# Terminal backends, sessions, profiles and personas

B3 runs commands through a small backend layer (`b3_agent/backends.py`)
and can keep state between commands with persistent sessions
(`b3_agent/terminal_session.py`). Everything is Python standard
library only: non-local backends shell out to the system `docker`,
`ssh`, `rsync`/`scp` or `apptainer`/`singularity` commands.

## Safety model

- **Local is the default.** Docker, SSH and Singularity stay disabled
  until explicitly enabled (`B3_BACKEND_ENABLED=1`); a disabled backend
  raises instead of running anything.
- **Approval hook.** Every backend and session accepts
  `approval(name, command) -> bool`. A refusal returns exit code 126
  and executes nothing. The CLI/agent owns the user prompt.
- **Timeouts.** Commands time out (exit 124); a missing binary is 127.
- **No secret leakage.** Docker environment values are passed by name
  (`-e KEY`), never in the argument list. Profile exports strip
  credential-looking config keys and secret-named files.

## One-shot backends (`backends.py`)

| Kind | Runs via | Notes |
| --- | --- | --- |
| `local` | platform shell | default; remembered `cd` |
| `docker` | `docker run --rm` | `--network none`, `--cap-drop ALL`, `no-new-privileges`, optional mounts |
| `ssh` | system `ssh` | `BatchMode=yes` (fails fast, never hangs on a password), host/user/port validated |
| `singularity` | `apptainer`/`singularity exec` | for HPC-style images |
| `modal`, `daytona`, `vercel` | — | **unavailable**: these need vendor SDKs, accounts and billing, which a stdlib-only terminal tool cannot provide. Selecting one raises `BackendUnavailable` with that explanation instead of silently running locally. |

Settings (environment):

```text
B3_BACKEND=local|docker|ssh|singularity
B3_BACKEND_ENABLED=1          # required for any non-local backend
B3_BACKEND_TIMEOUT=120
B3_DOCKER_IMAGE=python:3.12
B3_DOCKER_NETWORK=none
B3_DOCKER_WORKDIR=/workspace
B3_SSH_HOST=example.com
B3_SSH_USER=dev
B3_SSH_PORT=22
B3_SSH_IDENTITY=~/.ssh/id_ed25519
B3_SSH_CWD=/srv/app
B3_SINGULARITY_IMAGE=/path/to/image.sif
```

## Persistent sessions (`terminal_session.py`)

### ShellSession — PTY shell state

One long-lived shell process. On POSIX it runs on a real PTY (echo
disabled, `TERM=dumb`); on Windows it uses pipes to `cmd`. Because it
is the same process, `cd`, `export`/`set`, aliases and functions
persist between commands. Each command is followed by a unique marker
line carrying the exit code, so output boundaries are exact without
scraping a prompt. On timeout the session is interrupted (SIGINT to
the process group) and stays usable; `send_input()` answers
interactive prompts; `SessionManager` keeps named sessions.

### ContainerSession — reuse and snapshots

A named container (`b3-<session>`, labelled `b3.session=<session>`)
is created once with the same hardening as the one-shot backend
(network off by default, capabilities dropped) running
`sleep infinity`, then reused via `docker exec`, so installed packages
and files persist. `snapshot(tag)` commits the filesystem to
`b3-snapshot:<tag>`; `restore(tag)` replaces the container with a
fresh one from that image; `list_snapshots()` and `stop(remove=...)`
round it out. Disabled unless explicitly enabled; snapshot/restore
are approval-gated.

### SSHSession — ControlMaster multiplexing and file sync

On POSIX, commands reuse one authenticated connection via OpenSSH
`ControlMaster=auto` with a short hashed `ControlPath` in the temp
directory and `ControlPersist=600`; `check_master()` / `close_master()`
manage it. Windows OpenSSH has no ControlMaster sockets, so sessions
there simply open a connection per command. Remote `cd` and `export`
are tracked and replayed as a quoted prefix. `sync(local, remote,
direction="up"|"down", delete=False)` uses `rsync -az` when present
(riding the multiplexed connection) and falls back to `scp -r`.
Disabled unless explicitly enabled; sync is approval-gated.

## Profiles and personas (`profiles.py`)

A profile is an isolated home under `<data dir>/profiles/<name>/`:

```text
config.json   # model/provider/persona settings (never API keys)
persona.md    # persona text, read fresh on every use
memory/       # this profile's memory only
skills/       # this profile's skills only
sessions/     # this profile's session data
```

`ProfileStore` creates, lists, switches, clones (fresh memory) and
deletes profiles; `compose_system_prompt()` puts the persona first,
ahead of the base system prompt; `apply_to_config()` overlays profile
fields, the composed prompt and the isolated directories onto a config
object or dict; `profile_env()` points child processes at the profile
(`B3_PROFILE`, `B3_PROFILE_DIR`, `B3_MEMORY_DIR`, `B3_SKILLS_DIR`).
Builtin personas: `default`, `concise`, `teacher`, `reviewer`,
`planner`, plus user-registered named personas.

Suggested CLI wiring (owned by the CLI lane): `B3 --profile <name>`,
`/profile [list|create|switch|delete]`, `/persona [name|text]`, and
routing `/run` plus the terminal tool through
`backend_from_env(approval=<prompt>)` or a `ShellSession`.

## Profile distributions (`profile_dist.py`)

`export_profile(store, name, dest)` writes a shareable bundle — a
`.zip` file or a directory (git-friendly) — containing `config.json`,
`persona.md`, `skills/…` and a `distribution.json` manifest
(`format: b3-profile/1`, version, per-file SHA-256 checksums, and
`env_requirements` listing variable **names** such as `B3_API_KEY`,
never values). Memory is excluded unless `include_memory=True`.
Credential-looking config keys are stripped recursively and
secret-named files (`.env`, `*.key`, `id_rsa`, …) and symlinks are
excluded.

`import_profile(store, source, name=None, overwrite=False)` validates
the manifest format, verifies checksums, rejects absolute/`..` paths
and symlinks (a bundle can never write outside the new profile),
strips secrets again on the way in, and refuses to overwrite an
existing profile unless asked. `inspect_distribution(source)`
validates and returns the manifest without importing.

## Known limits

- Cloud sandboxes (Modal, Daytona, Vercel) remain unavailable: vendor
  SDKs/accounts/billing are out of scope for a stdlib-only tool.
- Container snapshots are filesystem commits, not live process/memory
  snapshots; restoring starts a fresh container from the image.
- SSH multiplexing is POSIX-only (OpenSSH on Windows lacks
  ControlMaster); file sync still works there via rsync/scp.
- The PTY session is a command channel with exact exit codes, not a
  full-screen terminal emulator for curses-style programs.


## Audit mapping (Hermes terminal_backends, file by file)

| Hermes area | B3 equivalent / status |
| --- | --- |
| backends.py, config.py | `backends.py`: factory, env config, approval, timeouts |
| local.py, local_env_policy.py, env_passthrough.py, credential_files.py | `LocalBackend`, `scrub_env(allow=...)`, secret-file exclusion in distributions |
| docker.py, docker_ownership.py | one-shot `DockerBackend`; reusable labelled `ContainerSession`, snapshots, `prune_orphan_containers` |
| docker_mount_guard.py | `guard_mounts` (refuses `/`, home, credential dirs, docker.sock, relative paths) |
| docker_egress.py | network off by default (`--network none`); no egress proxy (documented limit) |
| ssh.py, file_sync.py, remote_common.py | `SSHBackend`, `SSHSession` ControlMaster + tracked cwd/env, rsync/scp `sync` |
| environment.py, environment_* (foreground/output/processes/session_env/wait), fd_wait.py, streams.py, pty_query_responder.py | `ShellSession` PTY + marker exit codes, interrupt, `send_input`, `truncate_output`, `BackgroundRegistry` |
| process_registry*.py | `BackgroundRegistry` start/poll/running/stop; no cross-restart checkpointing (documented limit) |
| conformance.py | `backend_conformance` smoke check |
| lifecycle.py, teardown_scope.py, terminal_scope.py, hosted_scope.py | session/container/SSH close, stop, close_master, prune |
| path_utils.py, workspace_paths.py | profile dirs, mount guard, distribution path-traversal checks |
| sudo.py, sudo_askpass.py | not built in: commands run unprivileged; approval hook is the gate (documented) |
| device.py, macos_open.py | platform helpers outside this lane (no terminal-backend equivalent needed) |
| daytona.py, modal.py, managed_modal.py, vercel_sandbox.py | unavailable: vendor SDK/account/billing, stdlib-only (raises with explanation) |
| Singularity (external plugin in Hermes) | `SingularityBackend` via system apptainer/singularity |
| Profiles/personas/distributions | `profiles.py` isolated dirs + persona-first prompt + rename/clone; `profile_dist.py` export/import/inspect/update without secrets |
