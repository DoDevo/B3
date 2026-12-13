# Installing B3

Install once with one line, then open a **new** terminal and just type:

```text
B3
```

Lowercase `b3` works too. B3 needs Python 3.10+ and Git; the installers
check for them and install them where they safely can (winget on Windows,
apt/dnf/pacman/apk on Linux, pkg on Termux, Homebrew on macOS). There are
no required third-party Python packages. The installer verifies itself
with `B3 --check`, enables shell completion, and offers to run setup
(provider and API key); re-run setup any time with `B3 setup`.

## One-line install (recommended)

**Windows (PowerShell):**

```powershell
irm https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.ps1 | iex
```

**Linux, macOS, WSL, Android Termux:**

```bash
curl -fsSL https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.sh | bash
```

On Termux, install the basics first if curl is missing:
`pkg install -y git python curl`, then run the one-liner.

The bootstrap clones B3 into `~/B3` (Windows: `$HOME\B3`), or updates the
existing clone, then runs the installer. To install somewhere else set
`B3_DIR` first (PowerShell: `$env:B3_DIR = "D:\\B3"`). To skip the setup
prompt: `curl ... | bash -s -- --skip-setup`, or on Windows set
`$env:B3_SKIP_SETUP = "1"` before the one-liner.

Then open a new terminal and type `B3`.

## Install from a clone (alternative)

**Windows PowerShell:**

```powershell
git clone https://github.com/DoDevo/B3.git
cd B3
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

The `-ExecutionPolicy Bypass` flag covers this one run only; you do not
need to change your system policy. The installer creates `B3.cmd`/`b3.cmd`
in `%USERPROFILE%\.local\bin`, adds that folder to your user PATH, and
enables PowerShell completion in your `$PROFILE`.

**Windows cmd.exe:**

```bat
git clone https://github.com/DoDevo/B3.git
cd B3
install.bat
```

`install.bat` runs the same PowerShell installer and forwards arguments
(for example `install.bat -SkipSetup`); it only pauses when double-clicked
with no arguments.

**Linux / WSL / macOS / Termux:**

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Launchers go to `~/.local/bin` (Termux: `$PREFIX/bin`, already on PATH).
On Linux/macOS/WSL the installer adds `~/.local/bin` to `~/.bashrc` and/or
`~/.zshrc` if needed (idempotently — re-running never duplicates lines)
and enables bash/zsh/fish completion. macOS note: the built-in
`/usr/bin/python3` may be older than 3.10; `brew install python@3.12`
fixes that, and the installer will do it for you if Homebrew is present.

## Installer options

| Goal | Linux/macOS/WSL/Termux | Windows |
| --- | --- | --- |
| Skip setup prompt | `bash install.sh --skip-setup` | `.\install.ps1 -SkipSetup` |
| Run setup immediately | `bash install.sh --setup` | `.\install.ps1 -Setup` |
| No shell completion | `bash install.sh --no-completions` | `.\install.ps1 -NoCompletions` |
| Repair launchers/PATH/completion | `bash install.sh --repair` | `.\install.ps1 -Repair` |
| Uninstall | `bash install.sh --uninstall` | `.\install.ps1 -Uninstall` |

Uninstall removes the launchers, PATH lines and completions. It keeps your
clone and B3 data; delete those manually if you want them gone.

## "B3: command not found" — PATH troubleshooting

A terminal that was open during installation never picks up the new PATH,
so always try a brand-new window first.

- **Windows:** `where B3` should print the launcher path. If not, check
  `%USERPROFILE%\.local\bin` is under Settings > System > About > Advanced
  system settings > Environment Variables > Path (user), or just re-run
  `.\install.ps1 -Repair` and open a new terminal.
- **Linux/WSL:** `which B3` and `echo $PATH`. If `~/.local/bin` is missing,
  re-run `bash install.sh --repair`, then open a new terminal (bash reads
  `~/.bashrc`, zsh reads `~/.zshrc`; the installer updates both).
- **macOS:** same as Linux; zsh is the default shell, so `~/.zshrc` is the
  file that matters. `which B3` should print `~/.local/bin/B3`.
- **Termux:** `which B3` should point inside `$PREFIX/bin`. If not, re-run
  `bash install.sh --repair` and open a new Termux session. Do not copy
  launchers into Android shared storage — it cannot run them.

One-off check on any device, from the clone: `python b3.py` (Windows) or
`python3 b3.py` (Linux, WSL, Termux, macOS).

## Verify the install

```text
B3 --version
B3 --check
B3 doctor
B3 --platform
```

`--check` verifies the installation, `doctor` reports problems with
suggested fixes, and `--platform` shows your device, CPU architecture,
shell and data directory.

## Automatic upgrades

B3 checks for a newer version when it starts and upgrades itself in place
from its own clone, so you normally never re-run the installer. Skip the
check for one run (offline, metered connection, debugging) with
`B3 --no-upgrade`, or upgrade on demand with `B3 update` / `B3 upgrade`.
Keep the cloned folder where it is; if you move it, re-run the installer
(or `--repair`) from the new location so launchers point at the right place.

## Shell completions

The installers enable completion automatically (unless you opted out) for
subcommands (`setup`, `model`, `doctor`, `gateway`, `cron`, `update`,
`upgrade`) and flags. The files live in `scripts/completions/` if you ever
want to wire them up by hand:

- **bash:** `source ~/B3/scripts/completions/b3.bash` from `~/.bashrc`
- **zsh:** copy `_b3` into a folder on your `$fpath`
- **fish:** copy `b3.fish` to `~/.config/fish/completions/b3.fish`
- **PowerShell:** dot-source `b3.ps1` from your `$PROFILE`

cmd.exe has no completion mechanism, so there is nothing to enable there.
