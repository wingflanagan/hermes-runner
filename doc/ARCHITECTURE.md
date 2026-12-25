# Architecture

## Components

```
 terminal (you)
      |  keystrokes / screen
      v
+---------------------+   Ctrl+C, typed lines   +-------------+
| ptyproxy.PtyProxy   |------------------------>|   hermes    |
| (main thread)       |<------------------------| (child, PTY)|
+---------------------+   output                +-------------+
      ^   quiet_for(), send_line(), interrupt()
      |
+---------------------+  runs steps   +--------------------+
| engine.Engine       |-------------->| actions.ActionRunner|
| (worker thread)     |               +--------------------+
+---------------------+
      | poll()  ^ reset_baseline()
      v         |
+---------------------+  read-only SQL  +----------------------+
| monitor.StateMonitor|---------------->| ~/.hermes/state.db   |
+---------------------+                 +----------------------+
 config.py loads TOML -> Config(rules, actions); cli.py wires everything together.
```

| File | Role |
|---|---|
| `hermes_runner/cli.py` | Argument parsing, wiring, logging to `.hermes-runner/runner.log` |
| `hermes_runner/config.py` | TOML loading, defaults, validation |
| `hermes_runner/monitor.py` | `Snapshot` metrics from `state.db` |
| `hermes_runner/engine.py` | Poll loop, rule evaluation, baseline reset |
| `hermes_runner/actions.py` | Step execution (`interrupt`, `send`, `wait_quiet`, `wait_file`, `sleep`) |
| `hermes_runner/ptyproxy.py` | PTY passthrough, input injection, rotation banner (Unix only) |

## Rotation sequence

```
compactions >= N -> hold user input -> interrupt (if busy) -> send handoff prompt
  -> wait for handoff-<n>.md (non-empty, size stable) -> wait quiet -> send /new
  -> wait quiet -> send resume prompt -> reset baseline -> release user input
```

## Rotation indicator

`PtyProxy.hold_user_input(True)` drops keystrokes and paints a banner on terminal row 1 (save cursor, move, draw, restore
cursor). The pump redraws it after every chunk of child output and on each 0.5 s loop so Hermes repaints cannot erase it.
`hold_user_input(False)` clears the row and sends SIGWINCH to Hermes so its TUI repaints. Writes to the user's terminal
share a lock (`_out_lock`) so banner sequences never interleave with a single output write.

## Decisions

- **PTY, not pipes.** Hermes' TUI needs a tty. A PTY lets the user keep the normal interface.
- **Polling `state.db`, not a Hermes plugin.** Nothing is installed into Hermes. A compaction ends a session with
  `end_reason = 'compression'` (see `agent/conversation_compression_store.py` in Hermes). The alternative, the
  `post_compaction` plugin hook, is more precise but intrusive.
- **Idle = terminal silence.** The state DB has no reliable per-turn idle flag, so output quiescence is used.
- **Interrupt only if busy.** Ctrl+C at an idle prompt can clear input or exit Hermes.
- **Banner on the top row.** An in-band overlay is the only option inside a PTY proxy; the terminal title would be too subtle.
- **Baseline reset after every action**, including failures, to prevent retry loops.
- **No Windows.** Would need ConPTY via `pywinpty`; deferred.
- **Handoff files are numbered and never overwritten.**

## Status

| Item | State |
|---|---|
| Unit and PTY integration tests (fake Hermes) | 17 passing |
| Launch of real Hermes under the proxy | verified |
| Live rotation against a real model | not run |
