#!/usr/bin/env bash
# B3 installer for Linux and Android Termux.
# Detects the device first, installs Python/git if missing, creates
# `b3` and `B3` launchers on PATH, and runs the self-check.
# After this, open a terminal and just type: b3
set -e

cd "$(dirname "$0")"
B3_DIR="$(pwd)"

IS_TERMUX=0
if [ -n "$TERMUX_VERSION" ] || [ -d /data/data/com.termux ] || \
   case "$PREFIX" in *com.termux*) true;; *) false;; esac; then
  IS_TERMUX=1
fi

if [ "$IS_TERMUX" -eq 1 ]; then
  echo "Detected device: Android Termux"
else
  echo "Detected device: Linux ($(uname -s) $(uname -m))"
fi

need_python=0
command -v python3 >/dev/null 2>&1 || need_python=1
need_git=0
command -v git >/dev/null 2>&1 || need_git=1

if [ "$need_python" -eq 1 ] || [ "$need_git" -eq 1 ]; then
  echo "Installing missing tools (python3/git)..."
  if [ "$IS_TERMUX" -eq 1 ]; then
    pkg update -y
    pkg install -y python git
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update && sudo apt-get install -y python3 git
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 git
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -Sy --noconfirm python git
  elif command -v apk >/dev/null 2>&1; then
    sudo apk add python3 git
  else
    echo "Please install Python 3.10+ and git, then run this again." >&2
    exit 1
  fi
fi

echo "Python: $(python3 --version)"

if [ "$IS_TERMUX" -eq 1 ]; then
  BIN_DIR="$PREFIX/bin"
else
  BIN_DIR="$HOME/.local/bin"
fi
mkdir -p "$BIN_DIR"

cat > "$BIN_DIR/b3" <<EOF
#!/usr/bin/env bash
exec python3 "$B3_DIR/b3.py" "\$@"
EOF
chmod +x "$BIN_DIR/b3"
ln -sf "$BIN_DIR/b3" "$BIN_DIR/B3"
echo "Launchers installed: $BIN_DIR/b3 and $BIN_DIR/B3"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: add $BIN_DIR to your PATH to run 'b3' from anywhere." ;;
esac

echo "Running B3 self-check..."
python3 "$B3_DIR/b3.py" --check

echo ""
echo "B3 is installed. Open a terminal and just type:"
echo "  b3"
echo "First run guides you through API setup inside the terminal."
echo "B3 updates itself automatically on open when GitHub has"
echo "something new; run 'b3 upgrade' to check immediately."
echo "Open a new terminal and type B3."
