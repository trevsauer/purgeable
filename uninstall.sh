#!/bin/bash
# ══════════════════════════════════════════════════════════════════════════
#  purgeable — uninstaller
#
#  Removes the executable. Deliberately LEAVES the ledger in place: it
#  records what was deleted and how much actually came back, and that is the
#  one thing a reinstall cannot reconstruct.
# ══════════════════════════════════════════════════════════════════════════

set -u

BIN_DIR="${PURGEABLE_BIN_DIR:-$HOME/.local/bin}"
TARGET="$BIN_DIR/purgeable"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/purgeable"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/purgeable"

printf '\npurgeable uninstaller\n\n'

if [ -f "$TARGET" ]; then
  if rm "$TARGET"; then
    printf '  [ok]   removed %s\n' "$TARGET"
  else
    printf '  [FAIL] could not remove %s\n' "$TARGET"
    exit 1
  fi
else
  printf '  [ok]   nothing installed at %s\n' "$TARGET"
fi

printf '\n'

if [ -d "$STATE" ]; then
  printf 'Kept: %s\n' "$STATE"
  printf '  This holds the ledger of what was deleted and how much space\n'
  printf '  actually came back, plus your saved surveys. A reinstall cannot\n'
  printf '  rebuild it. Remove it yourself if you want it gone:\n\n'
  printf '      rm -r "%s"\n\n' "$STATE"
fi

if [ -d "$CONFIG" ]; then
  printf 'Kept: %s\n' "$CONFIG"
  printf '  Your never-list lives here. Remove it yourself if you want:\n\n'
  printf '      rm -r "%s"\n\n' "$CONFIG"
fi

printf 'Anything purgeable moved to the Trash is still in the Trash.\n\n'
