# Installing B3

B3 runs in the terminal you already have. After installing, open a **new**
terminal window and just type:

```text
B3
```

Lowercase `b3` works too. You need Python 3.10 or newer and Git. B3 has no
required third-party Python packages, so there is nothing else to install
before first run. On first launch B3 walks you through setup (provider and
API key); you can re-run it any time with `B3 setup`.

## Windows (PowerShell)

```powershell
git clone https://github.com/DoDevo/B3.git
cd B3
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

The installer checks for Python and Git, creates `B3.cmd` and `b3.cmd`
launchers in `%USERPROFILE%\.local\bin`, and adds that folder to your user
PATH. Close PowerShell, open a new window, then type `B3`.

If PowerShell says scripts are disabled, the `-ExecutionPolicy Bypass` flag
above covers this one run only; you do not need to change your system policy.
If Python is missing, install it from python.org and tick "Add python.exe to
PATH", then run the installer again.

## Windows (cmd.exe)

```bat
git clone https://github.com/DoDevo/B3.git
cd B3
install.bat
```

`install.bat` simply runs the same PowerShell installer for you and pauses so
you can read the result. Open a new cmd window afterwards and type `B3`.

## Linux

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

On Debian/Ubuntu the installer can install Python and Git with `apt` if they
are missing (it will ask for sudo). It writes `B3` and `b3` launchers into
`~/.local/bin`. Open a new terminal and type `B3`.

## Android (Termux)

Install Termux from F-Droid, then:

```bash
pkg update && pkg install -y git python
termux-setup-storage   # optional, for access to shared storage
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

The installer detects Termux and puts the launchers in `$PREFIX/bin`, which
is already on PATH, so `B3` works in the same session once it finishes
(open a new Termux session if it does not). Keep the phone awake during long
tasks with `termux-wake-lock`, and release it with `termux-wake-unlock`.

## macOS

```bash
# If needed: xcode-select --install   (provides git)
# If needed: brew install python@3.12

git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

The installer writes `B3` and `b3` launchers into `~/.local/bin`. macOS does
not always put that folder on PATH, so if `B3` is not found, add it once:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
source ~/.zshrc
```

Then type `B3`. Note the built-in `/usr/bin/python3` on older macOS versions
may be too old; `python3 --version` should print 3.10 or newer.

## "B3: command not found" — PATH troubleshooting

The launchers exist, but your shell cannot see their folder yet. A terminal
that was open during installation never picks up the new PATH, so always try
a brand-new window first.

- **Windows:** run `where B3`. If it prints nothing, check that
  `%USERPROFILE%\.local\bin` is listed under Settings > System > About >
  Advanced system settings > Environment Variables > Path (user). Add it if
  missing, then open a new terminal. `echo %PATH%` (cmd) or `$env:Path`
  (PowerShell) shows what the current window sees.
- **Linux:** run `which B3` and `echo $PATH`. If `~/.local/bin` is missing,
  add `export PATH="$HOME/.local/bin:$PATH"` to `~/.bashrc` (bash) or
  `~/.zshrc` (zsh), then `source` that file or open a new terminal.
- **Termux:** run `which B3`; it should point inside `$PREFIX/bin`. If not,
  re-run `bash install.sh` from the cloned folder and open a new session.
  Do not copy launchers into Android shared storage — it cannot run them.
- **macOS:** run `which B3` and `echo $PATH`. zsh reads `~/.zshrc`; bash
  reads `~/.bash_profile`. Add the export line from the macOS section to the
  file your shell actually uses, then open a new terminal.

As a one-off check on any device you can always run B3 from the clone:
`python b3.py` (Windows) or `python3 b3.py` (Linux, Termux, macOS).

## Verify the install

```text
B3 --version
B3 --check
B3 doctor
```

`--check` verifies the installation and exits; `doctor` reports platform and
configuration problems with suggested fixes.

## Automatic upgrades

B3 checks for a newer version when it starts and upgrades itself in place
from its own clone, so you normally never re-run the installer. To skip the
check for a single run (offline, metered connection, or debugging), start it
with:

```text
B3 --no-upgrade
```

You can also upgrade on demand with `B3 update` or `B3 upgrade`. Because
upgrades happen inside the clone, keep the cloned folder where it is; if you
move it, re-run the installer from the new location so the launchers point
at the right place.

## Shell completions (optional)

Tab-completion for subcommands (`setup`, `model`, `doctor`, `gateway`,
`cron`, `update`, `upgrade`) and flags ships in `scripts/completions/`:

- **bash:** add `source ~/B3/scripts/completions/b3.bash` to `~/.bashrc`
  (adjust the path to your clone), then open a new terminal.
- **zsh:** copy `scripts/completions/_b3` into a folder on your `$fpath`
  (for example `~/.zsh/completions/`, added with
  `fpath=(~/.zsh/completions $fpath)` in `~/.zshrc` before `compinit`).
- **fish:** copy `scripts/completions/b3.fish` to
  `~/.config/fish/completions/b3.fish`.
- **PowerShell:** add this line to your profile (`$PROFILE`):
  `. "$HOME\B3\scripts\completions\b3.ps1"` (adjust the path to your clone).

cmd.exe has no completion mechanism, so there is nothing to enable there.
