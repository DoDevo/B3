#!/usr/bin/env bash
# B3 installer for Linux, macOS, WSL and Android Termux.
# After this, open a new terminal and just type: B3
# Options: --setup --skip-setup --no-completions --repair --uninstall --yes --help
set -e

cd "$(dirname "$0")"
B3_DIR="$(pwd)"
ACTION=install; SKIP_SETUP=0; FORCE_SETUP=0; WANT_COMPLETIONS=1; ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --uninstall) ACTION=uninstall ;;
    --repair) ACTION=repair ;;
    --skip-setup) SKIP_SETUP=1 ;;
    --setup) FORCE_SETUP=1 ;;
    --no-completions) WANT_COMPLETIONS=0 ;;
    -y|--yes|--non-interactive) ASSUME_YES=1; SKIP_SETUP=1 ;;
    -h|--help) echo "Usage: bash install.sh [--setup|--skip-setup] [--no-completions] [--repair] [--uninstall] [--yes]"; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ] || case "${PREFIX:-}" in *com.termux*) true;; *) false;; esac; then
  IS_TERMUX=1
fi
OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
ARCH="$(uname -m 2>/dev/null || echo unknown)"
IS_WSL=0
if [ "$OS_NAME" = Linux ] && { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; }; then IS_WSL=1; fi
if [ "$IS_TERMUX" -eq 1 ]; then PLATFORM="Android Termux"; BIN_DIR="${PREFIX:-$HOME}/bin"
elif [ "$OS_NAME" = Darwin ]; then PLATFORM="macOS"; BIN_DIR="$HOME/.local/bin"
elif [ "$IS_WSL" -eq 1 ]; then PLATFORM="Windows WSL (Linux)"; BIN_DIR="$HOME/.local/bin"
else PLATFORM="Linux"; BIN_DIR="$HOME/.local/bin"; fi
echo "Detected device: $PLATFORM ($OS_NAME $ARCH)"

PATH_MARKER="# B3 PATH (added by B3 installer)"
# %q-quote so a BIN_DIR with spaces, $ or quotes still works in rc files
PATH_LINE="export PATH=$(printf '%q' "$BIN_DIR"):$PATH"
COMP_MARKER="# B3 completion (added by B3 installer)"

remove_marked_lines() {
  # $1 = rc file; drop our marker line and the line after it.
  [ -f "$1" ] || return 0
  tmp="$(mktemp)"
  awk -v a="${2:-$PATH_MARKER}" -v b="${2:-$COMP_MARKER}" '$0==a||$0==b{skip=1;next} skip{skip=0;next} {print}' "$1" > "$tmp"
  cat "$tmp" > "$1"; rm -f "$tmp"
}

if [ -z "${HOME:-}" ]; then echo "HOME is not set; cannot install B3 launchers." >&2; exit 1; fi
if [ "$ACTION" != uninstall ] && [ ! -f "$B3_DIR/b3.py" ]; then
  # Piped (curl | bash) or run from elsewhere: there is no clone here,
  # so a launcher would point at a b3.py that does not exist.
  echo "No B3 clone found in $B3_DIR (b3.py is missing)." >&2
  echo "Use the one-line installer instead:" >&2
  echo "  curl -fsSL https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.sh | bash" >&2
  exit 1
fi
if [ "$ACTION" = uninstall ]; then
  for name in B3 b3; do
    if [ -f "$BIN_DIR/$name" ] && grep -q 'b3.py' "$BIN_DIR/$name" 2>/dev/null; then rm -f "$BIN_DIR/$name"
    elif [ -e "$BIN_DIR/$name" ]; then echo "Kept $BIN_DIR/$name (not a B3 launcher)"; fi
  done
  remove_marked_lines "$HOME/.bashrc"; remove_marked_lines "$HOME/.zshrc"; remove_marked_lines "$HOME/.bash_profile"
  rm -f "$HOME/.config/fish/completions/b3.fish" "$HOME/.config/fish/conf.d/b3-path.fish" "$HOME/.zsh/completions/_b3"
  echo "B3 launchers, PATH lines and completions removed."
  echo "Your clone ($B3_DIR) and B3 data were kept; delete them manually if you want."
  exit 0
fi
[ "$ACTION" = repair ] && echo "Repairing B3 launchers, PATH and completions..."

run_priv() { if [ "$(id -u)" = "0" ]; then "$@"; elif command -v sudo >/dev/null 2>&1; then sudo "$@"; else echo "Need root or sudo to install Python/git" >&2; return 1; fi; }
PYTHON_BIN=""
python_ok() {
  # python3 first, then versioned names: an old python3 (e.g. macOS
  # 3.9) must not hide a usable python3.12 already installed. The
  # macOS /usr/bin/python3 stub only prompts for Command Line Tools.
  for cand in python3 python3.13 python3.12 python3.11 python3.10 python; do
    path="$(command -v "$cand" 2>/dev/null || true)"; [ -n "$path" ] || continue
    if [ "$OS_NAME" = Darwin ] && [ "$path" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
    if "$path" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PYTHON_BIN="$path"; return 0; fi
  done; return 1
}
git_ok() { command -v git >/dev/null 2>&1 || return 1; if [ "$OS_NAME" = Darwin ] && [ "$(command -v git)" = "/usr/bin/git" ] && ! xcode-select -p >/dev/null 2>&1; then return 1; fi; }
need_python=0; python_ok || need_python=1
need_git=0; git_ok || need_git=1
if [ "$need_python" -eq 1 ] || [ "$need_git" -eq 1 ]; then
  echo "Installing missing tools (Python 3.10+ / git)..."
  if [ "$IS_TERMUX" -eq 1 ]; then
    pkg update -y || true; pkg install -y python git || true
  elif [ "$OS_NAME" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then brew install python@3.12 git || true
    else echo "Install Homebrew (brew.sh) then run: brew install python@3.12 git"; echo "For git alone: xcode-select --install"; fi
  elif command -v apt-get >/dev/null 2>&1; then run_priv apt-get update || true; run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y python3 git
  elif command -v dnf >/dev/null 2>&1; then run_priv dnf install -y python3 git
  elif command -v pacman >/dev/null 2>&1; then run_priv pacman -S --noconfirm python git
  elif command -v apk >/dev/null 2>&1; then run_priv apk add python3 git
  else echo "No supported package manager found. Install Python 3.10+ and git, then re-run."; fi
fi
if ! python_ok; then
  echo "Python 3.10+ is required but was not found on PATH." >&2
  echo "Install a newer Python, then run this installer again." >&2; exit 1
fi
git_ok || echo "Note: git not found; B3 runs, but auto-upgrade needs git."

echo "Python: $("$PYTHON_BIN" --version) ($PYTHON_BIN)"
mkdir -p "$BIN_DIR"
for name in B3 b3; do
  if [ -e "$BIN_DIR/$name" ] && ! grep -q 'b3.py' "$BIN_DIR/$name" 2>/dev/null; then
    mv "$BIN_DIR/$name" "$BIN_DIR/$name.pre-b3-backup"
    echo "Existing $BIN_DIR/$name was not B3; backed up to $name.pre-b3-backup"
  fi
  # %q-quote both paths: spaces/$/quotes in HOME or the clone path
  # must not break (or inject into) the launcher.
  printf '#!/usr/bin/env bash\nexec %q %q "$@"\n' "$PYTHON_BIN" "$B3_DIR/b3.py" > "$BIN_DIR/$name"
  chmod +x "$BIN_DIR/$name"
done
echo "Launchers installed: $BIN_DIR/B3 and $BIN_DIR/b3"

add_path_to_rc() {
  [ -f "$1" ] || touch "$1"
  if grep -qxF "$PATH_MARKER" "$1" 2>/dev/null && grep -qxF "$PATH_LINE" "$1" 2>/dev/null; then echo "PATH already set in $1"; return 0; fi
  # Marker with a different line is stale (clone/HOME moved): repair.
  remove_marked_lines "$1" "$PATH_MARKER"
  printf '\n%s\n%s\n' "$PATH_MARKER" "$PATH_LINE" >> "$1"
  echo "Added $BIN_DIR to PATH in $1"
}
if [ "$IS_TERMUX" -eq 0 ]; then
  # Always persist, even if this session already has BIN_DIR on PATH
  # (exported by hand, another shell): a new terminal must find B3.
  [ -f "$HOME/.bashrc" ] && add_path_to_rc "$HOME/.bashrc"
  [ -f "$HOME/.zshrc" ] && add_path_to_rc "$HOME/.zshrc"
  # macOS bash is a login shell: it reads .bash_profile, not .bashrc.
  if [ "$OS_NAME" = Darwin ] && [ -f "$HOME/.bash_profile" ]; then add_path_to_rc "$HOME/.bash_profile"; fi
  case "${SHELL:-}" in
    */zsh) [ -f "$HOME/.zshrc" ] || add_path_to_rc "$HOME/.zshrc" ;;
    */bash) if [ ! -f "$HOME/.bashrc" ]; then if [ "$OS_NAME" = Darwin ]; then add_path_to_rc "$HOME/.bash_profile"; else add_path_to_rc "$HOME/.bashrc"; fi; fi ;;
    */fish) mkdir -p "$HOME/.config/fish/conf.d"; printf 'fish_add_path %s\n' "$(printf '%q' "$BIN_DIR")" > "$HOME/.config/fish/conf.d/b3-path.fish"; echo "Added $BIN_DIR to fish PATH" ;;
    *) [ -f "$HOME/.bashrc" ] || [ -f "$HOME/.zshrc" ] || add_path_to_rc "$HOME/.bashrc" ;;
  esac
fi
export PATH="$BIN_DIR:$PATH"

if [ "$WANT_COMPLETIONS" -eq 1 ]; then
  # Only shells the user has (rc exists or it is their login shell):
  # creating ~/.zshrc for a bash user suppresses zsh first-run setup
  # and adds a compinit they never asked for.
  want_bash_rc=0; want_zsh_rc=0
  [ -f "$HOME/.bashrc" ] && want_bash_rc=1
  [ -f "$HOME/.zshrc" ] && want_zsh_rc=1
  case "${SHELL:-}" in */bash) want_bash_rc=1 ;; */zsh) want_zsh_rc=1 ;; esac
  if [ "$want_bash_rc" -eq 1 ] && [ -f "$B3_DIR/scripts/completions/b3.bash" ]; then
    touch "$HOME/.bashrc"
    comp_line="[ -f $(printf '%q' "$B3_DIR")/scripts/completions/b3.bash ] && source $(printf '%q' "$B3_DIR")/scripts/completions/b3.bash"
    if ! grep -qxF "$COMP_MARKER" "$HOME/.bashrc" 2>/dev/null || ! grep -qxF "$comp_line" "$HOME/.bashrc" 2>/dev/null; then
      remove_marked_lines "$HOME/.bashrc" "$COMP_MARKER"
      printf '\n%s\n%s\n' "$COMP_MARKER" "$comp_line" >> "$HOME/.bashrc"
      echo "Bash completion enabled in ~/.bashrc"
    fi
  fi
  if [ "$want_zsh_rc" -eq 1 ] && [ -f "$B3_DIR/scripts/completions/_b3" ]; then
    mkdir -p "$HOME/.zsh/completions"; cp "$B3_DIR/scripts/completions/_b3" "$HOME/.zsh/completions/_b3"
    touch "$HOME/.zshrc"
    if ! grep -qxF "$COMP_MARKER" "$HOME/.zshrc" 2>/dev/null; then
      printf '\n%s\nfpath=(~/.zsh/completions $fpath); autoload -Uz compinit; compinit\n' "$COMP_MARKER" >> "$HOME/.zshrc"
      echo "Zsh completion installed (keep the fpath line before compinit in ~/.zshrc)"
    fi
  fi
  if [ -f "$B3_DIR/scripts/completions/b3.fish" ]; then
    mkdir -p "$HOME/.config/fish/completions"; cp "$B3_DIR/scripts/completions/b3.fish" "$HOME/.config/fish/completions/b3.fish"
    echo "Fish completion installed"
  fi
fi

echo "Verifying installation..."
check_failed=0
if "$BIN_DIR/B3" --no-upgrade --check; then echo "B3 self-check passed.";
else check_failed=1; echo "Warning: B3 --check reported a problem; run 'B3 doctor' for details." >&2; fi

run_setup=0
if [ "$FORCE_SETUP" -eq 1 ]; then run_setup=1
elif [ "$SKIP_SETUP" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
  printf 'Run B3 setup now? [Y/n] '; read -r reply || reply=n
  case "$reply" in n|N|no|NO) run_setup=0 ;; *) run_setup=1 ;; esac
fi
if [ "$run_setup" -eq 1 ]; then
  "$BIN_DIR/B3" --no-upgrade setup || echo "Setup did not finish; run 'B3 setup' any time."
  if [ "$check_failed" -eq 1 ] && "$BIN_DIR/B3" --no-upgrade --check; then check_failed=0; echo "B3 self-check passed after setup."; fi
fi

echo ""
if [ "$check_failed" -eq 1 ]; then
  echo "Launchers/PATH are installed, but the self-check failed; fix the problem above, then run: bash install.sh --repair" >&2
  exit 1
fi
echo "Done. Open a NEW terminal and just type:  B3"
echo "(Lowercase b3 works too. Repair: bash install.sh --repair  Uninstall: bash install.sh --uninstall)"
