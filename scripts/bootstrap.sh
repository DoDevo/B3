#!/usr/bin/env bash
# B3 one-line installer for Linux, macOS, WSL and Android Termux:
#   curl -fsSL https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.sh | bash
# Clones (or updates) B3 into ~/B3, then runs install.sh. Arguments are
# forwarded, e.g. ... | bash -s -- --skip-setup
# Overrides: B3_DIR=/path B3_BRANCH=main B3_REPO=https://github.com/DoDevo/B3.git
set -e

REPO="${B3_REPO:-https://github.com/DoDevo/B3.git}"
BRANCH="${B3_BRANCH:-main}"
DEST="${B3_DIR:-$HOME/B3}"; COMMIT="${B3_COMMIT:-}"; INSTALL_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --branch|--dir|--commit)
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "bootstrap: $1 needs a value" >&2; exit 2; fi
      case "$1" in --branch) BRANCH="$2" ;; --dir) DEST="$2" ;; --commit) COMMIT="$2" ;; esac; shift 2 ;;
    --branch=*) BRANCH="${1#--branch=}"; shift ;;
    --dir=*) DEST="${1#--dir=}"; shift ;;
    --commit=*) COMMIT="${1#--commit=}"; shift ;;
    *) INSTALL_ARGS+=("$1"); shift ;;
  esac
done
# A leading dash would be parsed as a git option (checkout -f would
# discard local work), never as a branch/commit/repo name.
case "$BRANCH" in -*|"") echo "bootstrap: invalid branch '$BRANCH'" >&2; exit 2 ;; esac
case "$COMMIT" in -*) echo "bootstrap: invalid commit '$COMMIT'" >&2; exit 2 ;; esac
case "$REPO" in -*|"") echo "bootstrap: invalid repo '$REPO'" >&2; exit 2 ;; esac
[ -n "$DEST" ] || { echo "bootstrap: --dir needs a value" >&2; exit 2; }
run_priv() { if [ "$(id -u)" = "0" ]; then "$@"; elif command -v sudo >/dev/null 2>&1; then sudo "$@"; else echo "bootstrap: need root or sudo to install git" >&2; return 1; fi; }
# macOS ships a /usr/bin/git stub that only prompts for Command Line
# Tools; command -v alone would call that a working git.
git_usable() { command -v git >/dev/null 2>&1 || return 1; if [ "$(uname -s)" = "Darwin" ] && [ "$(command -v git)" = "/usr/bin/git" ] && ! xcode-select -p >/dev/null 2>&1; then return 1; fi; }

echo "B3 one-line installer"
if ! git_usable; then
  echo "Git is needed first; trying to install it..."
  if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then
    pkg update -y || true; pkg install -y git python curl || true
  elif [ "$(uname -s)" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then brew install git || true
    else echo "Run 'xcode-select --install' for git, or install Homebrew, then re-run this one-liner."; fi
  elif command -v apt-get >/dev/null 2>&1; then run_priv apt-get update || true; run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y git
  elif command -v dnf >/dev/null 2>&1; then run_priv dnf install -y git
  elif command -v pacman >/dev/null 2>&1; then run_priv pacman -S --noconfirm git
  elif command -v apk >/dev/null 2>&1; then run_priv apk add git
  fi
fi
if ! git_usable; then
  echo "Git still not found. Install git, then run the one-liner again." >&2; exit 1
fi

if [ -e "$DEST/.git" ]; then
  if [ ! -f "$DEST/b3.py" ] || [ ! -f "$DEST/install.sh" ]; then
    echo "$DEST is a git repository but not a B3 clone; refusing to update it." >&2
    echo "Move it aside, or set B3_DIR to another folder, then re-run." >&2; exit 1
  fi
  echo "Updating existing B3 clone in $DEST..."
  if [ -n "$COMMIT" ]; then
    git -C "$DEST" fetch origin "$COMMIT" || git -C "$DEST" fetch origin || true
  elif ! git -C "$DEST" fetch origin "$BRANCH"; then
    echo "Could not fetch (offline?); installing from the existing clone as-is."
  elif [ -n "$(git -C "$DEST" status --porcelain --untracked-files=no 2>/dev/null || true)" ]; then
    echo "Local changes in $DEST; skipping update so nothing is overwritten."
  elif ! git -C "$DEST" checkout "$BRANCH"; then
    # Never pull after a failed checkout: that would fast-forward
    # whatever branch happens to be checked out instead.
    echo "Could not switch to $BRANCH; skipping update, installing as-is."
  else
    git -C "$DEST" pull --ff-only origin "$BRANCH" || echo "Could not fast-forward; installing from the existing clone as-is."
  fi
elif [ -d "$DEST" ] && [ -z "$(ls -A "$DEST" 2>/dev/null)" ]; then
  echo "Cloning B3 into $DEST..."
  git clone --branch "$BRANCH" -- "$REPO" "$DEST"
elif [ -e "$DEST" ]; then
  echo "$DEST already exists but is not a B3 clone." >&2
  echo "Move it aside, or set B3_DIR to another folder, then re-run." >&2; exit 1
else
  echo "Cloning B3 into $DEST..."
  git clone --branch "$BRANCH" -- "$REPO" "$DEST"
fi

cd "$DEST"; if [ -n "$COMMIT" ]; then git fetch origin "$COMMIT" || true; git checkout --detach "$COMMIT"; fi
# Under curl | bash, stdin is the script; reconnect the installer to the
# terminal so it can offer setup interactively.
if [ -r /dev/tty ]; then
  bash install.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"} < /dev/tty
else
  bash install.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"}
fi
