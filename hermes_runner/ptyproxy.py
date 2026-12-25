"""Run a command in a pseudo-terminal, pass the user's terminal through, and allow injected input.

Unix only (Linux, macOS, WSL). Plain pipes do not work for Hermes: its TUI needs a real tty.
"""
from __future__ import annotations

import errno
import fcntl
import os
import pty
import select
import signal
import struct
import sys
import termios
import threading
import time
import tty


BANNER_TEXT = " hermes-runner: ROTATING CONTEXT (handoff, /new, resume). Keyboard paused; back shortly. "


class PtyProxy:
    SUBMIT_DELAY = 0.3  # gap between typed text and Enter so the TUI does not treat it as a paste

    def __init__(self, argv: list[str], cwd: str | None = None):
        self.argv = argv
        self.cwd = cwd
        self.master_fd = -1
        self.pid = -1
        self.exit_code: int | None = None
        self._last_output = time.monotonic()
        self._write_lock = threading.Lock()
        self._block_user_input = threading.Event()
        self._winch = False
        self._out_lock = threading.Lock()  # serializes writes to the user's terminal
        self._banner: str | None = None

    # ---- queries used by actions -------------------------------------------------
    def quiet_for(self) -> float:
        """Seconds since the child last produced output. Small values mean it is busy."""
        return time.monotonic() - self._last_output

    @property
    def alive(self) -> bool:
        return self.exit_code is None

    # ---- injection ---------------------------------------------------------------
    def _write(self, data: bytes) -> None:
        with self._write_lock:
            while data:
                n = os.write(self.master_fd, data)
                data = data[n:]

    def interrupt(self) -> None:
        self._write(b"\x03")

    def send_line(self, text: str) -> None:
        """Type one line and press Enter. Newlines are collapsed so one call is one submission."""
        self._write(" ".join(text.split()).encode())
        time.sleep(self.SUBMIT_DELAY)
        self._write(b"\r")

    def hold_user_input(self, hold: bool) -> None:
        """Start or end a rotation as the user sees it.

        While held, keystrokes are dropped so they cannot interleave with injected text, and a
        banner is drawn on the top terminal row. Releasing removes the banner and makes Hermes repaint.
        """
        if hold:
            self._block_user_input.set()
            self._banner = BANNER_TEXT
            self._draw_banner()
        else:
            self._block_user_input.clear()
            self._banner = None
            self._clear_banner()

    def _term_cols(self) -> int:
        try:
            return os.get_terminal_size(sys.stdout.fileno()).columns or 80
        except OSError:
            return 80

    def _draw_banner(self) -> None:
        """Paint the banner on row 1 without disturbing the cursor. Hermes repaints can erase it, so
        the pump redraws it after every chunk of child output."""
        if not self._banner:
            return
        text = self._banner[: self._term_cols()].ljust(self._term_cols())
        seq = f"\x1b7\x1b[1;1H\x1b[1;30;43m{text}\x1b[0m\x1b8"
        with self._out_lock:
            os.write(sys.stdout.fileno(), seq.encode())

    def _clear_banner(self) -> None:
        with self._out_lock:
            os.write(sys.stdout.fileno(), b"\x1b7\x1b[1;1H\x1b[2K\x1b8")
        try:  # SIGWINCH makes the Hermes TUI repaint the row we overwrote
            os.kill(self.pid, signal.SIGWINCH)
        except (ProcessLookupError, OSError):
            pass

    # ---- main loop ---------------------------------------------------------------
    def _sync_winsize(self) -> None:
        try:
            size = fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, b"\0" * 8)
            fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, size)
        except OSError:
            pass

    def run(self) -> int:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise RuntimeError("hermes-runner must be run from an interactive terminal")
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                if self.cwd:
                    os.chdir(self.cwd)
                os.execvp(self.argv[0], self.argv)
            except OSError as exc:
                os.write(2, f"hermes-runner: cannot start {self.argv[0]}: {exc}\n".encode())
                os._exit(127)
        self.pid, self.master_fd = pid, fd
        self._sync_winsize()
        old_handlers = {
            signal.SIGWINCH: signal.signal(signal.SIGWINCH, lambda *_: setattr(self, "_winch", True)),
            signal.SIGTERM: signal.signal(signal.SIGTERM, lambda *_: os.kill(self.pid, signal.SIGTERM)),
        }
        stdin_fd = sys.stdin.fileno()
        saved = termios.tcgetattr(stdin_fd)
        try:
            tty.setraw(stdin_fd)
            self._pump(stdin_fd)
        finally:
            termios.tcsetattr(stdin_fd, termios.TCSAFLUSH, saved)
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)
            os.close(self.master_fd)
        return self.exit_code if self.exit_code is not None else 0

    def _pump(self, stdin_fd: int) -> None:
        stdout_fd = sys.stdout.fileno()
        while True:
            if self._winch:
                self._winch = False
                self._sync_winsize()
            self._draw_banner()  # keeps the banner up through quiet periods
            try:
                ready, _, _ = select.select([stdin_fd, self.master_fd], [], [], 0.5)
            except InterruptedError:
                continue
            if self.master_fd in ready:
                try:
                    data = os.read(self.master_fd, 65536)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    data = b""
                if not data:
                    break
                self._last_output = time.monotonic()
                with self._out_lock:
                    os.write(stdout_fd, data)
                self._draw_banner()
            if stdin_fd in ready:
                data = os.read(stdin_fd, 65536)
                if data and not self._block_user_input.is_set():
                    self._write(data)
        _, status = os.waitpid(self.pid, 0)
        self.exit_code = os.waitstatus_to_exitcode(status)
