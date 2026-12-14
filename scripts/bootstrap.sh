#!/usr/bin/env bash
# B3 one-line installer for Linux, macOS, WSL and Android Termux:
#   curl -fsSL https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.sh | bash
# Clones (or updates) B3 into ~/B3, then runs install.sh. Arguments are
# forwarded, e.g. ... | bash -s -- --skip-setup
# Overrides: B3_DIR=/path B3_BRANCH=main B3_REPO=https://github.com/DoDevo/B3.git
set -e

REPO="${B3_REPO:-https://github.com/DoDevo/B3.git}"
BRANCH="${B3_BRANCH:-main}"
DEST="${B3_DIR:-$HOME/B3}"; COMMIT="${B3_COMMIT:-}"; INSTALL_ARGS=(); while [ $# -gt 0 ]; do case "$1" in --branch) BRANCH="$2"; shift 2 ;; --dir) DEST="$2"; shift 2 ;; --commit) COMMIT="$2"; shift 2 ;; *) INSTALL_ARGS+=("$1"); shift ;; esac; done

echo "B3 one-line installer"
if ! command -v git >/dev/null 2>&1; then
  echo "Git is needed first; trying to install it..."
  if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then
    pkg update -y || true; pkg install -y git python curl || true
  elif [ "$(uname -s)" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then brew install git || true
    else echo "Run 'xcode-select --install' for git, or install Homebrew, then re-run this one-liner."; fi
  elif command -v apt-get >/dev/null 2>&1; then sudo apt-get update && sudo apt-get install -y git
  elif command -v dnf >/dev/null 2>&1; then sudo dnf install -y git
  elif command -v pacman >/dev/null 2>&1; then sudo pacman -Sy --noconfirm git
  elif command -v apk >/dev/null 2>&1; then sudo apk add git
  fi
fi
if ! command -v git >/dev/null 2>&1; then
  echo "Git still not found. Install git, then run the one-liner again." >&2; exit 1
fi

if [ -d "$DEST/.git" ]; then
  echo "Updating existing B3 clone in $DEST..."
  git -C "$DEST" fetch origin "$BRANCH" || true
  git -C "$DEST" checkout "$BRANCH" || true
  git -C "$DEST" pull --ff-only origin "$BRANCH" || echo "Could not fast-forward; installing from the existing clone as-is."
elif [ -e "$DEST" ]; then
  echo "$DEST already exists but is not a B3 clone." >&2
  echo "Move it aside, or set B3_DIR to another folder, then re-run." >&2; exit 1
else
  echo "Cloning B3 into $DEST..."
  git clone --branch "$BRANCH" "$REPO" "$DEST"
fi

cd "$DEST"; if [ -n "$COMMIT" ]; then git fetch origin "$COMMIT" || true; git checkout --detach "$COMMIT"; fi
# Under curl | bash, stdin is the script; reconnect the installer to the
# terminal so it can offer setup interactively.
if [ -r /dev/tty ]; then
  bash install.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"} < /dev/tty
else
  bash install.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"}
fi
