"""Read-only view of Hermes' SQLite session store (~/.hermes/state.db).

A compaction ends the old session with end_reason='compression' and starts a child session,
so compactions since a baseline are the rows with that end_reason and ended_at >= baseline.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Snapshot:
    compactions: int = 0
    messages: int = 0
    input_tokens: int = 0
    elapsed_minutes: float = 0.0
    session_id: str | None = None

    def metric(self, name: str) -> float:
        return float(getattr(self, name))


class StateMonitor:
    def __init__(self, db_path: Path, cwd: str, match_cwd: bool = True, clock=time.time):
        self.db_path = db_path
        self.cwd = cwd
        self.match_cwd = match_cwd
        self._clock = clock
        # Small slack so a session created just before we noticed the launch still counts.
        self.baseline = clock() - 2.0
        self.baseline_mono = time.monotonic()

    def reset_baseline(self) -> None:
        self.baseline = self._clock()
        self.baseline_mono = time.monotonic()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        return conn

    def poll(self) -> Snapshot | None:
        """Return the current metrics, or None while the database is missing or locked."""
        if not self.db_path.exists():
            return None
        where, params = "", []
        if self.match_cwd:
            where, params = " AND cwd = ?", [self.cwd]
        try:
            with closing(self._connect()) as conn:
                compactions = conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE end_reason = 'compression' "
                    "AND ended_at >= ?" + where,
                    [self.baseline, *params],
                ).fetchone()[0]
                cur = conn.execute(
                    "SELECT id, message_count, input_tokens FROM sessions "
                    "WHERE (ended_at IS NULL OR ended_at >= ?)" + where
                    + " ORDER BY started_at DESC LIMIT 1",
                    [self.baseline, *params],
                ).fetchone()
        except sqlite3.Error:
            return None
        elapsed = (time.monotonic() - self.baseline_mono) / 60.0
        if cur is None:
            return Snapshot(compactions=compactions, elapsed_minutes=elapsed)
        return Snapshot(
            compactions=compactions,
            messages=cur["message_count"] or 0,
            input_tokens=cur["input_tokens"] or 0,
            elapsed_minutes=elapsed,
            session_id=cur["id"],
        )
