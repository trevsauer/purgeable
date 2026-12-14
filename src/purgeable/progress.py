"""Progress output, on stderr so that stdout stays machine-readable.

A whole-volume scan can run for minutes. Silence during that time reads as a
hang, and the usual reaction is to kill it. So the tool says what it is doing,
continuously, and says it on stderr -- stdout carries the result, which may be
JSON an agent is parsing.

Nothing here is required for correctness. A Progress that is switched off is a
set of no-ops, and every caller works identically without it.
"""

from __future__ import annotations

import sys
import time
from typing import IO, Optional


class Progress:
    """Step counter plus a transient status line.

    Interactive output rewrites one line with \\r. Non-interactive output
    prints each step once, because a log full of carriage returns is unreadable
    and an agent reading stderr gets one line per event instead of noise.
    """

    def __init__(
        self,
        enabled: bool = True,
        stream: Optional[IO[str]] = None,
        total_steps: int = 0,
        interactive: Optional[bool] = None,
    ) -> None:
        self.stream = stream if stream is not None else sys.stderr
        self.enabled = enabled
        self.total_steps = total_steps
        self.step_number = 0
        self._dirty = False
        self._last_update = 0.0
        if interactive is None:
            try:
                interactive = bool(self.stream.isatty())
            except (AttributeError, ValueError):
                interactive = False
        self.interactive = interactive

    # -- steps --------------------------------------------------------------

    def step(self, message: str) -> None:
        """Announce a new stage. Always printed, even non-interactively."""
        if not self.enabled:
            return
        self._clear()
        self.step_number += 1
        if self.total_steps:
            prefix = "[%d/%d]" % (self.step_number, self.total_steps)
        else:
            prefix = "[%d]" % self.step_number
        self._write("%s %s\n" % (prefix, message))

    def note(self, message: str) -> None:
        if not self.enabled:
            return
        self._clear()
        self._write("      %s\n" % message)

    # -- transient status ---------------------------------------------------

    def update(self, message: str, throttle: float = 0.1) -> None:
        """A status line that will be overwritten.

        Throttled: redrawing on every one of a million paths costs more than
        the work being reported.
        """
        if not self.enabled:
            return
        now = time.time()
        if self.interactive:
            if now - self._last_update < throttle:
                return
            self._last_update = now
            self._clear()
            text = message[:110]
            self._write("      " + text + "\r")
            self._dirty = True
        else:
            # Non-interactive: keep it rare so a log stays readable.
            if now - self._last_update < 5.0:
                return
            self._last_update = now
            self._write("      %s\n" % message)

    def done(self, message: str = "") -> None:
        if not self.enabled:
            return
        self._clear()
        if message:
            self._write("      %s\n" % message)

    # -- internals ----------------------------------------------------------

    def _clear(self) -> None:
        if self._dirty:
            self._write("\r" + " " * 118 + "\r")
            self._dirty = False

    def _write(self, text: str) -> None:
        try:
            self.stream.write(text)
            self.stream.flush()
        except (OSError, ValueError):
            # A closed or broken stderr must never take the run down.
            self.enabled = False


SILENT = Progress(enabled=False)
