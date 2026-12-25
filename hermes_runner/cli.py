"""hermes-runner entry point."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading

from . import __version__
from .actions import ActionRunner
from .config import ConfigError, load
from .engine import Engine
from .monitor import StateMonitor
from .ptyproxy import PtyProxy


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hermes-runner", description=__doc__)
    p.add_argument("--config", help="path to a TOML config (default: ./hermes-runner.toml)")
    p.add_argument("--log-file", default=None, help="log file (default: .hermes-runner/runner.log)")
    p.add_argument("--check", action="store_true", help="validate config, print one poll, and exit")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("hermes_args", nargs=argparse.REMAINDER,
                   help="arguments passed to hermes; put them after --")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load(args.config)
    except ConfigError as exc:
        print(f"hermes-runner: config error: {exc}", file=sys.stderr)
        return 2
    cwd = os.getcwd()
    monitor = StateMonitor(cfg.state_db, cwd, cfg.match_cwd)
    if args.check:
        print(f"config ok: {len(cfg.rules)} rule(s), actions {sorted(cfg.actions)}")
        print(f"state db: {cfg.state_db} ({'found' if cfg.state_db.exists() else 'MISSING'})")
        print(f"poll: {monitor.poll()}")
        return 0

    hermes_args = args.hermes_args[1:] if args.hermes_args[:1] == ["--"] else args.hermes_args
    log_path = args.log_file or os.path.join(cwd, cfg.handoff_dir, "runner.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    # Log to a file only: the terminal belongs to Hermes.
    logging.basicConfig(filename=log_path, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    proxy = PtyProxy(cfg.command + hermes_args, cwd)
    stop = threading.Event()
    runner = ActionRunner(proxy, cwd, cfg.handoff_dir, cfg.quiet_seconds)
    engine = Engine(cfg, monitor, runner, proxy.hold_user_input, stop)
    worker = threading.Thread(target=engine.loop, name="engine", daemon=True)
    worker.start()
    try:
        code = proxy.run()
    except RuntimeError as exc:
        print(f"hermes-runner: {exc}", file=sys.stderr)
        code = 2
    finally:
        stop.set()
    return code
