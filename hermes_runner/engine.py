"""Polls the monitor, evaluates rules, and runs actions on a background thread."""
from __future__ import annotations

import logging
import threading
from typing import Callable

from .actions import ActionError, ActionRunner
from .config import Config, Rule
from .monitor import Snapshot, StateMonitor

log = logging.getLogger("hermes_runner")


def due_rules(rules: list[Rule], snap: Snapshot) -> list[Rule]:
    return [r for r in rules if snap.metric(r.metric) >= r.gte]


class Engine:
    def __init__(self, cfg: Config, monitor: StateMonitor, runner: ActionRunner,
                 hold_input: Callable[[bool], None], stop: threading.Event):
        self.cfg, self.monitor, self.runner = cfg, monitor, runner
        self.hold_input, self.stop = hold_input, stop

    def tick(self) -> bool:
        """One poll. Returns True if an action ran."""
        snap = self.monitor.poll()
        if snap is None:
            return False
        due = due_rules(self.cfg.rules, snap)
        if not due:
            return False
        rule = due[0]  # one action per tick; the baseline reset clears the others
        log.info("rule '%s' fired (%s=%s)", rule.name, rule.metric, snap.metric(rule.metric))
        self.hold_input(True)
        try:
            self.runner.run(self.cfg.actions[rule.action])
        except ActionError as exc:
            log.error("action '%s' failed: %s", rule.action, exc)
        finally:
            self.hold_input(False)
            self.monitor.reset_baseline()  # also after failure, so a broken action cannot loop
        return True

    def loop(self) -> None:
        while not self.stop.wait(self.cfg.poll_seconds):
            try:
                self.tick()
            except Exception:  # keep the passthrough alive whatever happens here
                log.exception("engine tick failed")
