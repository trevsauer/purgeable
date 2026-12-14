#!/bin/bash
# ══════════════════════════════════════════════════════════════════════════
#  purgeable — installer
#
#  Builds a single self-contained executable from the sources next to this
#  script and puts it in ~/.local/bin. No network access, no packages, no
#  sudo, nothing written outside your home directory.
#
#  That matters: this tool exists for a disk too full to install anything.
#  An installer that needs to download a dependency is useless at the exact
#  moment you reach for it.
# ══════════════════════════════════════════════════════════════════════════

set -u

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${PURGEABLE_BIN_DIR:-$HOME/.local/bin}"
TARGET="$BIN_DIR/purgeable"

PASS=0
FAIL=0

say()  { printf '%s\n' "$*"; }
ok()   { PASS=$((PASS + 1)); printf '  [ok]   %s\n' "$*"; }
bad()  { FAIL=$((FAIL + 1)); printf '  [FAIL] %s\n' "$*"; }

say ""
say "purgeable installer"
say ""

# ── 1. find a usable python ───────────────────────────────────────────────
# Prefer the python macOS ships. It is always present, and the tool is
# written to 3.9 precisely so this works on a bare machine.
PYTHON=""
for candidate in /usr/bin/python3 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
      PYTHON="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON" ]; then
  bad "no python 3.9 or newer found"
  say ""
  say "macOS ships python 3 at /usr/bin/python3. If that is missing, install"
  say "the Command Line Tools with:  xcode-select --install"
  exit 1
fi
ok "python: $PYTHON ($("$PYTHON" -c 'import platform; print(platform.python_version())'))"

# ── 2. check the sources are here ─────────────────────────────────────────
if [ ! -d "$DIR/src/purgeable" ]; then
  bad "src/purgeable not found next to this script"
  say ""
  say "Keep install.sh inside the purgeable folder. If you unzipped only"
  say "part of the archive, unzip it again."
  exit 1
fi
ok "sources found in $DIR/src"

# ── 3. build a single-file executable ─────────────────────────────────────
# zipapp is in the standard library, so this needs nothing installed.
mkdir -p "$BIN_DIR" || { bad "cannot create $BIN_DIR"; exit 1; }

BUILD="$(mktemp -d)" || { bad "cannot create a temporary directory"; exit 1; }
trap 'rm -rf "$BUILD"' EXIT

cp -R "$DIR/src/purgeable" "$BUILD/purgeable" || { bad "cannot stage the sources"; exit 1; }
find "$BUILD" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null

cat > "$BUILD/__main__.py" <<'ENTRY'
import sys
from purgeable.cli import main
sys.exit(main())
ENTRY

if "$PYTHON" -m zipapp "$BUILD" -o "$TARGET" -p "/usr/bin/env python3" 2>/dev/null; then
  chmod +x "$TARGET"
  ok "installed: $TARGET"
else
  bad "could not build the executable"
  exit 1
fi

# ── 4. prove it actually runs ─────────────────────────────────────────────
# Installing a file is not the same as installing a working program.
if VERSION="$("$TARGET" --version 2>/dev/null)"; then
  ok "runs: $VERSION"
else
  bad "the installed file does not run"
  exit 1
fi

if "$TARGET" doctor >/dev/null 2>&1; then
  ok "doctor passes"
else
  # doctor exits non-zero only on a hard failure, which is worth surfacing.
  bad "doctor reports a problem — run: $TARGET doctor"
fi

# ── 5. PATH ───────────────────────────────────────────────────────────────
case ":${PATH}:" in
  *":$BIN_DIR:"*)
    ok "$BIN_DIR is on your PATH"
    ;;
  *)
    printf '  [warn] %s is NOT on your PATH\n' "$BIN_DIR"
    say ""
    say "        Add this line to your ~/.zshrc, then open a new terminal:"
    say ""
    say "            export PATH=\"\$HOME/.local/bin:\$PATH\""
    say ""
    say "        Until then, call it by its full path: $TARGET"
    ;;
esac

say ""
if [ "$FAIL" -gt 0 ]; then
  say "purgeable — $PASS check(s) passed, $FAIL FAILED. Do not use it yet."
  exit 1
fi

say "purgeable installed — all $PASS checks passed"
say ""
say "Start with:"
say ""
say "    purgeable walkthrough"
say ""
say "Seven guided steps. Nothing is deleted without you saying yes."
say ""
