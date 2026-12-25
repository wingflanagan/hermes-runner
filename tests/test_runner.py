import json
import os
import pty
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from hermes_runner import config
from hermes_runner.actions import ActionError, ActionRunner
from hermes_runner.engine import Engine, due_rules
from hermes_runner.monitor import Snapshot, StateMonitor

ROOT = Path(__file__).resolve().parent.parent


def make_db(path: Path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (id TEXT, cwd TEXT, started_at REAL, ended_at REAL, "
                 "end_reason TEXT, message_count INT, input_tokens INT)")
    conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = config.parse({})
        self.assertEqual(cfg.rules[0].gte, 3)
        self.assertIn("handoff", cfg.actions)

    def test_override_rule_replaces_default(self):
        cfg = config.parse({"rule": [{"name": "a", "metric": "messages", "gte": 10, "action": "handoff"}]})
        self.assertEqual([r.name for r in cfg.rules], ["a"])

    def test_bad_metric(self):
        with self.assertRaises(config.ConfigError):
            config.parse({"rule": [{"metric": "nope", "gte": 1, "action": "handoff"}]})

    def test_bad_step(self):
        with self.assertRaises(config.ConfigError):
            config.parse({"action": {"x": {"steps": [{"do": "explode"}]}}})

    def test_unknown_action(self):
        with self.assertRaises(config.ConfigError):
            config.parse({"rule": [{"metric": "messages", "gte": 1, "action": "missing"}]})


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "state.db"
        self.addCleanup(self.tmp.cleanup)

    def test_counts_compactions_for_cwd_since_baseline(self):
        now = time.time()
        make_db(self.db, [
            ("old", "/p", now - 9000, now - 8000, "compression", 5, 1),   # before baseline
            ("a", "/p", now - 1, now + 5, "compression", 5, 1),
            ("b", "/p", now + 5, now + 9, "compression", 6, 2),
            ("c", "/p", now + 9, None, None, 7, 300),
            ("other", "/q", now + 1, now + 2, "compression", 1, 1),      # other cwd
        ])
        mon = StateMonitor(self.db, "/p", clock=lambda: now)
        snap = mon.poll()
        self.assertEqual(snap.compactions, 2)
        self.assertEqual((snap.session_id, snap.messages, snap.input_tokens), ("c", 7, 300))

    def test_reset_baseline(self):
        now = time.time()
        make_db(self.db, [("a", "/p", now, now + 1, "compression", 1, 1)])
        clock = [now]
        mon = StateMonitor(self.db, "/p", clock=lambda: clock[0])
        self.assertEqual(mon.poll().compactions, 1)
        clock[0] = now + 10
        mon.reset_baseline()
        self.assertEqual(mon.poll().compactions, 0)

    def test_missing_db(self):
        self.assertIsNone(StateMonitor(self.db, "/p").poll())

    def test_match_cwd_off(self):
        now = time.time()
        make_db(self.db, [("a", None, now, now + 1, "compression", 1, 1)])
        mon = StateMonitor(self.db, "/p", match_cwd=False, clock=lambda: now)
        self.assertEqual(mon.poll().compactions, 1)


class FakeTerm:
    def __init__(self, quiet=100.0):
        self.alive, self.quiet, self.sent, self.interrupts = True, quiet, [], 0

    def quiet_for(self):
        return self.quiet

    def interrupt(self):
        self.interrupts += 1
        self.quiet = 100.0

    def send_line(self, text):
        self.sent.append(text)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def runner(self, term):
        return ActionRunner(term, self.tmp.name, ".hr", 1.0, sleep=lambda s: None)

    def test_interrupt_only_when_busy(self):
        idle, busy = FakeTerm(100.0), FakeTerm(0.0)
        self.runner(idle).run([{"do": "interrupt"}])
        self.runner(busy).run([{"do": "interrupt"}])
        self.assertEqual((idle.interrupts, busy.interrupts), (0, 1))

    def test_template_and_numbering(self):
        term = FakeTerm()
        r = self.runner(term)
        (Path(self.tmp.name) / ".hr").mkdir()
        (Path(self.tmp.name) / ".hr" / "handoff-4.md").write_text("x")
        r.run([{"do": "send", "text": "write {handoff_file} n={n}"}])
        self.assertIn("handoff-5.md n=5", term.sent[0])

    def test_wait_file_times_out(self):
        with self.assertRaises(ActionError):
            ActionRunner(FakeTerm(), self.tmp.name, ".hr", 0.0).run(
                [{"do": "wait_file", "path": "{handoff_file}", "timeout": 0.2}])

    def test_exit_aborts(self):
        term = FakeTerm()
        term.alive = False
        with self.assertRaises(ActionError):
            self.runner(term).run([{"do": "send", "text": "x"}])


class EngineTests(unittest.TestCase):
    def test_due_rules(self):
        cfg = config.parse({})
        self.assertEqual(due_rules(cfg.rules, Snapshot(compactions=2)), [])
        self.assertEqual(len(due_rules(cfg.rules, Snapshot(compactions=3))), 1)

    def test_tick_runs_action_and_resets(self):
        class Mon:
            resets = 0
            def poll(self): return Snapshot(compactions=3)
            def reset_baseline(self): Mon.resets += 1
        class Run:
            ran = 0
            def run(self, steps): Run.ran += 1
        holds = []
        eng = Engine(config.parse({}), Mon(), Run(), holds.append, None)
        self.assertTrue(eng.tick())
        self.assertEqual((Run.ran, Mon.resets, holds), (1, 1, [True, False]))

    def test_failed_action_still_resets(self):
        class Mon:
            resets = 0
            def poll(self): return Snapshot(compactions=3)
            def reset_baseline(self): Mon.resets += 1
        class Run:
            def run(self, steps): raise ActionError("boom")
        eng = Engine(config.parse({}), Mon(), Run(), lambda h: None, None)
        eng.tick()
        self.assertEqual(Mon.resets, 1)


class EndToEndTest(unittest.TestCase):
    """Runs hermes-runner in a real pty against a fake Hermes and a fake state.db."""

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            db, log = Path(tmp, "state.db"), Path(tmp, "fake.log")
            make_db(db, [])
            cfg = Path(tmp, "c.toml")
            cfg.write_text(f'''
[hermes]
command = [{json.dumps(sys.executable)}, {json.dumps(str(ROOT / "tests/fake_hermes.py"))}]
state_db = {json.dumps(str(db))}
[monitor]
poll_seconds = 0.2
quiet_seconds = 0.5
[[rule]]
name = "t"
metric = "compactions"
gte = 2
action = "handoff"
''')
            env = {**os.environ, "FAKE_HERMES_LOG": str(log), "PYTHONPATH": str(ROOT)}
            pid, fd = pty.fork()
            if pid == 0:
                os.chdir(tmp)
                os.execvpe(sys.executable, [sys.executable, "-m", "hermes_runner", "--config", str(cfg)], env)
            try:
                time.sleep(1.0)
                now = time.time()
                conn = sqlite3.connect(db)
                conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", [
                    ("a", tmp, now, now + 1, "compression", 1, 1),
                    ("b", tmp, now + 1, now + 2, "compression", 1, 1)])
                conn.commit()
                conn.close()
                deadline, out = time.time() + 20, b""
                while time.time() < deadline and len(log.read_text().splitlines() if log.exists() else []) < 3:
                    if select.select([fd], [], [], 0.2)[0]:
                        try:
                            out += os.read(fd, 4096)
                        except OSError:
                            break
                lines = log.read_text().splitlines()
                self.assertEqual(len(lines), 3, f"got {lines}\n{out!r}")
                self.assertIn("handoff-1.md", lines[0])
                self.assertEqual(lines[1], "/new")
                self.assertIn("Read ", lines[2])
                self.assertTrue(Path(tmp, ".hermes-runner", "handoff-1.md").exists())
                self.assertIn(b"ROTATING CONTEXT", out)
                os.write(fd, b"/quit\r")
            finally:
                try:
                    os.kill(pid, 15)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)


if __name__ == "__main__":
    unittest.main()
