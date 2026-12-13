#!/bin/sh
# B3 developer check for Linux and Termux.
#
# Runs the same three steps a contributor should pass before committing:
#   1. compile every Python file
#   2. run the unit tests (network is mocked, no API key needed)
#   3. run B3's own self-check
#
# Usage, from anywhere:
#   sh scripts/check.sh
#
# Exits non-zero at the first failing step.
set -eu

# Always run from the repository root, wherever this script was called from.
cd "$(dirname "$0")/.."

# Termux and some Linux installs only provide "python"; most provide python3.
if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "check.sh: Python 3.10 or newer was not found on PATH." >&2
  exit 1
fi

echo "== Python =="
"$PYTHON" --version

echo "== Compile =="
"$PYTHON" -m compileall -q b3.py b3_agent tests

echo "== Unit tests =="
"$PYTHON" -m unittest discover -s tests -v

echo "== B3 self-check =="
"$PYTHON" b3.py --check

echo "All B3 checks passed."
