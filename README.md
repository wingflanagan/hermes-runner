# hermes-runner

Runs the [Hermes agent](https://github.com/NousResearch/hermes-agent) inside a pseudo-terminal and
rotates its context automatically. After a configurable number of compactions it interrupts Hermes,
has it write a handoff document, sends `/new`, and tells the fresh session to read the document and continue.

Platforms: Linux, macOS, WSL. Native Windows is not supported (it would need ConPTY and a third-party package).
Requires Python 3.11+. No third-party dependencies.

## Usage

```bash
cd your-project
python3 -m hermes_runner                    # or: pip install -e . && hermes-runner
python3 -m hermes_runner -- --resume latest # arguments after -- go to hermes
python3 -m hermes_runner --check            # validate config, show current metrics, exit
```

Use it like normal Hermes. During a rotation a yellow banner ("ROTATING CONTEXT ... Keyboard paused") appears on the top
terminal row. Your keystrokes are dropped while it shows, so they cannot mix with injected text. When the rotation ends,
the banner is removed and Hermes is told to repaint (SIGWINCH). Rotation progress is logged to `.hermes-runner/runner.log`, never to the terminal.
Handoff documents are written to `.hermes-runner/handoff-<n>.md`.

## How it works

1. A PTY proxy starts `hermes` and relays terminal I/O.
2. A background thread polls `~/.hermes/state.db` read-only. A compaction ends the old session with
   `end_reason = 'compression'`, so compactions are counted from those rows (filtered by launch directory).
3. When a rule fires, the action steps run against the PTY: interrupt if busy, send the handoff prompt,
   wait for the file, send `/new`, send the resume prompt. Idle detection is "no terminal output for `quiet_seconds`".
4. The baseline resets after every action, even a failed one, so a broken action cannot loop.

Details and diagram: [doc/ARCHITECTURE.md](doc/ARCHITECTURE.md).

## Configuration

Copy [hermes-runner.example.toml](hermes-runner.example.toml) to `./hermes-runner.toml` or
`~/.config/hermes-runner/config.toml`. Rules (`metric >= gte -> action`) and actions (ordered steps) are both
configurable, so you can trigger on `messages`, `input_tokens` or `elapsed_minutes` instead, or define other actions
such as sending `/compress` or `/title`.

## Limitations

- Two Hermes sessions in the same directory at once confuse the counter. Use separate directories or `match_cwd`.
- The banner overwrites the top terminal row and is redrawn after each burst of Hermes output. Rarely, a redraw landing
  mid-escape-sequence could garble a few characters until the next repaint.
- Idle detection is by terminal silence, so a long silent tool call can be mistaken for idle. Raise `quiet_seconds` if needed.
- The Hermes slash commands and prompt behavior were checked against v0.17.0. A real rotation was not run end to end
  against a live model (it would spend tokens); the full sequence is tested against a fake Hermes in a real PTY.

## Tests

```bash
python3 -m unittest discover -s tests -v   # 17 tests
```

| Doc | Purpose |
|---|---|
| [doc/ARCHITECTURE.md](doc/ARCHITECTURE.md) | Design, data flow, decisions |
| [hermes-runner.example.toml](hermes-runner.example.toml) | Documented configuration |
