"""Running a program of the playground, its output streamed as it comes.

The program gets no terminal: stdin is /dev/null (sharing the app's terminal
would break it), stdout and stderr one pipe. It runs in a process group of its
own, so that stopping it (a new save, a timeout, leaving) ends whatever it
started too, such as the program Cargo runs.
"""

from __future__ import annotations

import codecs
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path


class Run:
    """One run of a command. ``on_output`` gets text as it comes, ``on_done``
    the exit code (None if it could not start or was stopped) and whether it
    timed out. Both are called from the run's thread."""

    def __init__(
        self,
        words: list[str],
        cwd: Path,
        on_output: Callable[[str], None],
        on_done: Callable[[int | None, bool], None],
        env: dict[str, str] | None = None,
        timeout: float = 10.0,
        limit: int = 1_000_000,
    ) -> None:
        self.words, self.cwd, self.env, self.timeout, self.limit = words, cwd, env, timeout, limit
        self.on_output, self.on_done = on_output, on_done
        self.process: subprocess.Popen | None = None
        self.started = 0.0
        self.seconds = 0.0
        self.stopped = False
        self.timed_out = False
        self._thread: threading.Thread | None = None

    def start(self) -> Run:
        self.started = time.monotonic()
        self._thread = threading.Thread(target=self._go, name=f"playground {self.words[0]}", daemon=True)
        self._thread.start()
        return self

    def _go(self) -> None:
        try:
            self.process = subprocess.Popen(
                self.words, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
            )
        except OSError as exc:
            self.on_output(f"Could not start {self.words[0]}: {exc}\n")
            self.seconds = time.monotonic() - self.started
            self.on_done(None, False)
            return
        timer = threading.Timer(self.timeout, self._time_out)
        timer.daemon = True
        timer.start()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        given = 0
        stream = self.process.stdout
        assert stream is not None
        try:
            while True:
                chunk = stream.read1(65536)  # type: ignore[attr-defined]
                if not chunk:
                    break
                if given >= self.limit:
                    continue  # read on, so that the program is not stuck on a full pipe
                text = decoder.decode(chunk)
                if given + len(text) >= self.limit:
                    text = text[: self.limit - given] + f"\n… output cut at {self.limit:,} characters\n"
                given += len(text)
                if text and not self.stopped:
                    self.on_output(text)
            code = self.process.wait()
        finally:
            timer.cancel()
            stream.close()
        self.seconds = time.monotonic() - self.started
        self.on_done(None if self.stopped and not self.timed_out else code, self.timed_out)

    def _time_out(self) -> None:
        self.timed_out = True
        self.stop()

    def stop(self) -> None:
        """End the program and whatever it started."""
        self.stopped = True
        process = self.process
        if process is None or process.poll() is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            try:
                process.wait(0.5)
                return
            except subprocess.TimeoutExpired:
                continue

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)
