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
PATH_LINE="export PATH=\"$BIN_DIR:\$PATH\""
COMP_MARKER="# B3 completion (added by B3 installer)"

remove_marked_lines() {
  # $1 = rc file; drop our marker line and the line after it.
  [ -f "$1" ] || return 0
  tmp="$(mktemp)"
  awk -v a="$PATH_MARKER" -v b="$COMP_MARKER" '$0==a||$0==b{skip=1;next} skip{skip=0;next} {print}' "$1" > "$tmp"
  cat "$tmp" > "$1"; rm -f "$tmp"
}

if [ "$ACTION" = uninstall ]; then
  rm -f "$BIN_DIR/B3" "$BIN_DIR/b3"
  remove_marked_lines "$HOME/.bashrc"; remove_marked_lines "$HOME/.zshrc"
  rm -f "$HOME/.config/fish/completions/b3.fish" "$HOME/.config/fish/conf.d/b3-path.fish" "$HOME/.zsh/completions/_b3"
  echo "B3 launchers, PATH lines and completions removed."
  echo "Your clone ($B3_DIR) and B3 data were kept; delete them manually if you want."
  exit 0
fi
[ "$ACTION" = repair ] && echo "Repairing B3 launchers, PATH and completions..."

python_ok() {
  command -v python3 >/dev/null 2>&1 || return 1
  python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null
}
need_python=0; python_ok || need_python=1
need_git=0; command -v git >/dev/null 2>&1 || need_git=1
if [ "$need_python" -eq 1 ] || [ "$need_git" -eq 1 ]; then
  echo "Installing missing tools (Python 3.10+ / git)..."
  if [ "$IS_TERMUX" -eq 1 ]; then
    pkg update -y || true; pkg install -y python git || true
  elif [ "$OS_NAME" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then brew install python@3.12 git || true
    else echo "Install Homebrew (brew.sh) then run: brew install python@3.12 git"; echo "For git alone: xcode-select --install"; fi
  elif command -v apt-get >/dev/null 2>&1; then sudo apt-get update && sudo apt-get install -y python3 git
  elif command -v dnf >/dev/null 2>&1; then sudo dnf install -y python3 git
  elif command -v pacman >/dev/null 2>&1; then sudo pacman -Sy --noconfirm python git
  elif command -v apk >/dev/null 2>&1; then sudo apk add python3 git
  else echo "No supported package manager found. Install Python 3.10+ and git, then re-run."; fi
fi
if ! python_ok; then
  echo "Python 3.10+ is required but was not found: $(python3 --version 2>&1 || echo none)" >&2
  echo "Install a newer Python, then run this installer again." >&2; exit 1
fi
command -v git >/dev/null 2>&1 || echo "Note: git not found; B3 runs, but auto-upgrade needs git."

echo "Python: $(python3 --version)"
mkdir -p "$BIN_DIR"
for name in B3 b3; do
  cat > "$BIN_DIR/$name" <<EOF
#!/usr/bin/env bash
exec python3 "$B3_DIR/b3.py" "\$@"
EOF
  chmod +x "$BIN_DIR/$name"
done
echo "Launchers installed: $BIN_DIR/B3 and $BIN_DIR/b3"

add_path_to_rc() {
  [ -f "$1" ] || touch "$1"
  if grep -qxF "$PATH_MARKER" "$1" 2>/dev/null; then echo "PATH already set in $1"; return 0; fi
  printf '\n%s\n%s\n' "$PATH_MARKER" "$PATH_LINE" >> "$1"
  echo "Added $BIN_DIR to PATH in $1"
}
if [ "$IS_TERMUX" -eq 0 ]; then
  case ":$PATH:" in *":$BIN_DIR:"*) echo "$BIN_DIR is already on PATH." ;;
    *)
      # Update the rc files the user actually has, plus their login shell's.
      [ -f "$HOME/.bashrc" ] && add_path_to_rc "$HOME/.bashrc"
      [ -f "$HOME/.zshrc" ] && add_path_to_rc "$HOME/.zshrc"
      case "${SHELL:-}" in
        */zsh) [ -f "$HOME/.zshrc" ] || add_path_to_rc "$HOME/.zshrc" ;;
        */bash) [ -f "$HOME/.bashrc" ] || add_path_to_rc "$HOME/.bashrc" ;;    */fish) mkdir -p "$HOME/.config/fish/conf.d"; printf 'fish_add_path %s
' "$BIN_DIR" > "$HOME/.config/fish/conf.d/b3-path.fish"; echo "Added $BIN_DIR to fish PATH" ;;
        *) [ -f "$HOME/.bashrc" ] || [ -f "$HOME/.zshrc" ] || add_path_to_rc "$HOME/.bashrc" ;;
      esac ;;
  esac
fi
export PATH="$BIN_DIR:$PATH"

if [ "$WANT_COMPLETIONS" -eq 1 ]; then
  if [ -f "$B3_DIR/scripts/completions/b3.bash" ]; then
    touch "$HOME/.bashrc"
    if ! grep -qxF "$COMP_MARKER" "$HOME/.bashrc" 2>/dev/null; then
      printf '\n%s\n[ -f "%s/scripts/completions/b3.bash" ] && source "%s/scripts/completions/b3.bash"\n' "$COMP_MARKER" "$B3_DIR" "$B3_DIR" >> "$HOME/.bashrc"
      echo "Bash completion enabled in ~/.bashrc"
    fi
  fi
  if [ -f "$B3_DIR/scripts/completions/_b3" ]; then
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
if "$BIN_DIR/B3" --no-upgrade --check; then echo "B3 self-check passed.";
else echo "Warning: B3 --check reported a problem; run 'B3 doctor' for details." >&2; fi

run_setup=0
if [ "$FORCE_SETUP" -eq 1 ]; then run_setup=1
elif [ "$SKIP_SETUP" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
  printf 'Run B3 setup now? [Y/n] '; read -r reply || reply=n
  case "$reply" in n|N|no|NO) run_setup=0 ;; *) run_setup=1 ;; esac
fi
if [ "$run_setup" -eq 1 ]; then "$BIN_DIR/B3" --no-upgrade setup || echo "Setup did not finish; run 'B3 setup' any time."; fi

echo ""
echo "Done. Open a NEW terminal and just type:  B3"
echo "(Lowercase b3 works too. Repair: bash install.sh --repair  Uninstall: bash install.sh --uninstall)"
