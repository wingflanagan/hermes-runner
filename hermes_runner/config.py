"""Configuration: TOML file merged over built-in defaults.

Lookup order: --config PATH, ./hermes-runner.toml, ~/.config/hermes-runner/config.toml.
See hermes-runner.example.toml for the documented defaults.
"""
from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HANDOFF_PROMPT = (
    "Context rotation is about to happen. Write a handoff document to {handoff_file} so a fresh "
    "session can continue this work with no other context. Cover: the overall goal, what is done, "
    "what is in progress, exact next steps, key decisions and why, important file paths, commands, "
    "open problems, and anything you were told that is not in the repo. Reply 'handoff written' "
    "when the file is saved."
)
RESUME_PROMPT = (
    "Read {handoff_file} in full. It is a handoff from your previous session. Confirm the plan in "
    "one or two sentences, then continue the work from the next steps it lists."
)

DEFAULTS: dict[str, Any] = {
    "hermes": {"command": ["hermes"], "state_db": "~/.hermes/state.db", "match_cwd": True},
    "monitor": {"poll_seconds": 2.0, "quiet_seconds": 5.0},
    "paths": {"handoff_dir": ".hermes-runner"},
    "rule": [{"name": "rotate-after-3-compactions", "metric": "compactions", "gte": 3, "action": "handoff"}],
    "action": {
        "handoff": {
            "steps": [
                {"do": "interrupt"},
                {"do": "send", "text": HANDOFF_PROMPT},
                {"do": "wait_file", "path": "{handoff_file}", "timeout": 900},
                {"do": "wait_quiet"},
                {"do": "send", "text": "/new"},
                {"do": "wait_quiet"},
                {"do": "send", "text": RESUME_PROMPT},
            ]
        }
    },
}

METRICS = ("compactions", "messages", "input_tokens", "elapsed_minutes")
STEPS = ("interrupt", "send", "wait_quiet", "wait_file", "sleep")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    name: str
    metric: str
    gte: float
    action: str


@dataclass(frozen=True)
class Config:
    command: list[str]
    state_db: Path
    match_cwd: bool
    poll_seconds: float
    quiet_seconds: float
    handoff_dir: str
    rules: list[Rule] = field(default_factory=list)
    actions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, val in over.items():
        if key in ("rule",):  # lists replace, never merge
            out[key] = val
        elif isinstance(val, dict) and isinstance(out.get(key), dict) and key != "action":
            out[key] = _merge(out[key], val)
        elif key == "action" and isinstance(val, dict):
            out["action"] = {**out["action"], **val}  # actions replace by name
        else:
            out[key] = val
    return out


def find_config(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        return path
    for cand in (Path("hermes-runner.toml"), Path("~/.config/hermes-runner/config.toml").expanduser()):
        if cand.is_file():
            return cand
    return None


def parse(raw: dict[str, Any]) -> Config:
    data = _merge(DEFAULTS, raw)
    rules = []
    for i, r in enumerate(data["rule"]):
        try:
            rule = Rule(str(r.get("name", f"rule-{i}")), r["metric"], float(r["gte"]), r["action"])
        except KeyError as exc:
            raise ConfigError(f"rule #{i + 1} is missing {exc}") from exc
        if rule.metric not in METRICS:
            raise ConfigError(f"rule '{rule.name}': unknown metric '{rule.metric}' (use one of {METRICS})")
        if rule.action not in data["action"]:
            raise ConfigError(f"rule '{rule.name}': unknown action '{rule.action}'")
        rules.append(rule)
    actions: dict[str, list[dict[str, Any]]] = {}
    for name, body in data["action"].items():
        steps = body.get("steps", [])
        for step in steps:
            if step.get("do") not in STEPS:
                raise ConfigError(f"action '{name}': unknown step '{step.get('do')}' (use one of {STEPS})")
        actions[name] = steps
    cmd = data["hermes"]["command"]
    if not cmd or not all(isinstance(c, str) for c in cmd):
        raise ConfigError("hermes.command must be a non-empty list of strings")
    return Config(
        command=list(cmd),
        state_db=Path(data["hermes"]["state_db"]).expanduser(),
        match_cwd=bool(data["hermes"]["match_cwd"]),
        poll_seconds=float(data["monitor"]["poll_seconds"]),
        quiet_seconds=float(data["monitor"]["quiet_seconds"]),
        handoff_dir=str(data["paths"]["handoff_dir"]),
        rules=rules,
        actions=actions,
    )


def load(explicit: str | None = None) -> Config:
    path = find_config(explicit)
    raw: dict[str, Any] = {}
    if path:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    return parse(raw)
