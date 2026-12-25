"""Action runner: executes the configured steps against a terminal (the PtyProxy or a test fake)."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable, Protocol

log = logging.getLogger("hermes_runner")


class Terminal(Protocol):
    alive: bool

    def quiet_for(self) -> float: ...
    def interrupt(self) -> None: ...
    def send_line(self, text: str) -> None: ...


class ActionError(RuntimeError):
    pass


class ActionRunner:
    def __init__(self, term: Terminal, cwd: str, handoff_dir: str, quiet_seconds: float,
                 sleep: Callable[[float], None] = time.sleep):
        self.term = term
        self.cwd = Path(cwd)
        self.handoff_dir = self.cwd / handoff_dir
        self.quiet_seconds = quiet_seconds
        self._sleep = sleep

    def next_handoff_number(self) -> int:
        nums = [int(p.stem.split("-")[1]) for p in self.handoff_dir.glob("handoff-*.md")
                if p.stem.split("-")[1].isdigit()]
        return max(nums, default=0) + 1

    def run(self, steps: list[dict[str, Any]]) -> None:
        self.handoff_dir.mkdir(parents=True, exist_ok=True)
        n = self.next_handoff_number()
        ctx = {"handoff_file": str(self.handoff_dir / f"handoff-{n}.md"), "n": n, "cwd": str(self.cwd)}
        for step in steps:
            if not self.term.alive:
                raise ActionError("Hermes exited during the action")
            self._step(step, ctx)

    def _step(self, step: dict[str, Any], ctx: dict[str, Any]) -> None:
        kind = step["do"]
        timeout = float(step.get("timeout", 300))
        if kind == "interrupt":
            # Only interrupt a busy session: Ctrl+C at an idle prompt can clear input or quit.
            if self.term.quiet_for() < self.quiet_seconds:
                log.info("interrupting busy Hermes")
                self.term.interrupt()
            self._wait_quiet(timeout)
        elif kind == "send":
            text = step["text"].format(**ctx)
            log.info("send: %s", text[:80])
            self.term.send_line(text)
            self._sleep(1.0)  # let the TUI start working so wait_quiet does not see the pre-reply lull
        elif kind == "wait_quiet":
            self._wait_quiet(timeout)
        elif kind == "wait_file":
            self._wait_file(Path(step["path"].format(**ctx)), timeout)
        elif kind == "sleep":
            self._sleep(float(step.get("seconds", 1)))

    def _wait_quiet(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while self.term.quiet_for() < self.quiet_seconds:
            if not self.term.alive:
                raise ActionError("Hermes exited during the action")
            if time.monotonic() > deadline:
                raise ActionError(f"Hermes still producing output after {timeout:.0f}s")
            self._sleep(0.25)

    def _wait_file(self, path: Path, timeout: float) -> None:
        """Wait for a non-empty file whose size is stable for one quiet period."""
        deadline = time.monotonic() + timeout
        last_size, stable_since = -1, time.monotonic()
        while True:
            size = path.stat().st_size if path.exists() else 0
            if size != last_size:
                last_size, stable_since = size, time.monotonic()
            elif size > 0 and time.monotonic() - stable_since >= min(self.quiet_seconds, 3.0):
                return
            if not self.term.alive:
                raise ActionError("Hermes exited during the action")
            if time.monotonic() > deadline:
                raise ActionError(f"{path} was not written within {timeout:.0f}s")
            self._sleep(0.5)
