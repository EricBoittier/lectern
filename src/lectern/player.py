"""Playing music and video: mpv through its JSON IPC socket, else ffplay, else the desktop.

One player at a time with a queue. mpv holds the whole queue as its playlist,
so that next and previous, pause, seeking and the volume go to it over the
socket. ffplay plays one track at a time and is told little (pause stops the
process); the desktop's opener is told nothing. Every process is started
detached from the terminal: stdin, stdout and stderr go nowhere, and mpv is
told to leave the terminal alone.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from lectern.media import Track

MPV_HINT = "mpv plays with a queue and controls: brew install mpv yt-dlp (or apt install mpv yt-dlp)"
WEB_HINT = "video sites play in mpv with yt-dlp: brew install mpv yt-dlp (or apt install mpv yt-dlp)"
SOCKET_WAIT = 0.5  # seconds an answer of mpv may take
START_GRACE = 8.0  # seconds a player started in a kitty window has to open its socket
SEEK = 10
VOLUME_STEP = 5


def ipc_message(command: list, request_id: int = 0) -> bytes:
    """One command for mpv's JSON IPC, a line of JSON."""
    return (json.dumps({"command": command, "request_id": request_id}, ensure_ascii=False) + "\n").encode()


def ipc_answer(data: bytes, request_id: int) -> dict | None:
    """mpv's answer to a request among the lines it sent (events are skipped)."""
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("request_id") == request_id and "error" in message:
            return message
    return None


def ipc_send(path: str, command: list, request_id: int = 1, timeout: float = SOCKET_WAIT) -> dict | None:
    """Send a command to mpv at ``path`` and wait for its answer; None if it is not there."""
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except (AttributeError, OSError):  # no Unix sockets (Windows): not controlled
        return None
    try:
        client.settimeout(timeout)
        client.connect(path)
        client.sendall(ipc_message(command, request_id))
        data = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
            answer = ipc_answer(data, request_id)
            if answer is not None:
                return answer
        return None
    except OSError:
        return None
    finally:
        client.close()


def socket_path(directory: Path | None = None) -> str:
    """Where mpv listens: the data directory, or the temporary one where its path would be too long."""
    name = f"mpv-{os.getpid()}.sock"
    if directory is not None and len(str(directory / name)) < 100:
        return str(directory / name)
    return str(Path(tempfile.gettempdir()) / f"lectern-{name}")


def clock(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


class Player:
    """The queue and whatever plays it."""

    def __init__(
        self,
        command: str = "",
        video_in_terminal: bool = False,
        socket_dir: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        send: Callable[..., dict | None] = ipc_send,
        opener: Callable[[str], None] | None = None,
        kitty: Callable[[], bool] | None = None,
    ) -> None:
        self.command = command  # mpv's command, with options; empty: mpv on the PATH
        self.video_in_terminal = video_in_terminal
        self.socket = socket_path(socket_dir)
        self._which, self._popen, self._send = which, popen, send
        self._opener = opener
        self._kitty = kitty
        self.queue: list[Track] = []
        self.index = -1  # the track playing, or last played
        self.backend = ""  # mpv, ffplay, desktop, or "" when nothing plays
        self.paused = False
        self.position: float | None = None
        self.duration: float | None = None
        self.title = ""  # what mpv calls the track (a web page's title)
        self._process: subprocess.Popen | None = None
        self._detached = False  # mpv runs in a kitty window: not a child, known by its socket
        self._started = 0.0
        self._video = False  # mpv was started for video
        self._stopping = False
        self._lock = threading.RLock()
        self._exit_hook = False
        self._log = None

    # -- what to use -------------------------------------------------------

    def mpv(self) -> list[str] | None:
        """mpv's command line start, if mpv is there."""
        parts = shlex.split(self.command) if self.command.strip() else ["mpv"]
        found = self._which(parts[0])
        return [found, *parts[1:]] if found else None

    def ytdl(self) -> bool:
        return bool(self._which("yt-dlp") or self._which("youtube-dl"))

    def backend_for(self, track: Track) -> str:
        """mpv if it can; else ffplay for files and media addresses; else the desktop."""
        if self.mpv() and (not track.web or self.ytdl()):
            return "mpv"
        if not track.web and self._which("ffplay"):
            return "ffplay"
        return "desktop"

    def in_kitty(self) -> bool:
        """Whether video may go to a kitty window of its own (remote control on, kitty found)."""
        if self._kitty is not None:
            return self._kitty()
        from lectern import graphics

        return bool(graphics.supported() and os.environ.get("KITTY_LISTEN_ON") and self._which("kitty"))

    def mpv_command(self, tracks: list[Track], start: int, video: bool, kitty: bool = False) -> list[str]:
        """mpv's command line: the queue as its playlist, controlled over the socket."""
        base = self.mpv() or ["mpv"]
        args = [
            f"--input-ipc-server={self.socket}", "--really-quiet", "--no-input-terminal",
            "--keep-open=no", "--idle=no", f"--playlist-start={start}", "--audio-display=no",
        ]
        if not kitty:
            args.append("--no-terminal")
        if video:
            args += ["--force-window=immediate", "--title=${media-title} — lectern"]
            if kitty:
                args.append("--vo=kitty")
        else:
            args += ["--no-video", "--force-window=no", "--ytdl-format=bestaudio/best"]
        command = [*base, *args, "--", *(track.url for track in tracks)]
        if kitty:
            return ["kitty", "@", "--to", os.environ.get("KITTY_LISTEN_ON", ""), "launch", "--type=overlay", "--title", "video", *command]
        return command

    def ffplay_command(self, track: Track) -> list[str]:
        command = [self._which("ffplay") or "ffplay", "-hide_banner", "-loglevel", "quiet", "-autoexit"]
        command += ["-window_title", track.title] if track.video else ["-nodisp"]
        return [*command, track.url]

    # -- starting and stopping -------------------------------------------

    def _spawn(self, command: list[str]) -> subprocess.Popen:
        """Start a process detached from the terminal; nothing of it reaches the screen."""
        if not self._exit_hook:
            atexit.register(self.shutdown)
            self._exit_hook = True
        options: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
        if sys.platform == "win32":
            options["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            options["start_new_session"] = True  # no controlling terminal: it cannot read the keyboard
        return self._popen(command, **options)

    def _start(self, index: int) -> str:
        """Play the queue from ``index``; what to tell the user."""
        self._halt()
        track = self.queue[index]
        self.index, self.paused, self.position, self.duration, self.title = index, False, None, None, ""
        backend = self.backend_for(track)
        hint = ""
        if backend == "mpv":
            # mpv takes the rest of the queue; tracks it cannot play are left to it to skip
            self._video = track.video
            kitty = track.video and self.video_in_terminal and self.in_kitty()
            _unlink(self.socket)  # left from before
            self._process = self._spawn(self.mpv_command(self.queue, index, track.video, kitty))
            self._detached = kitty
            if track.video and self.video_in_terminal and not kitty:
                hint = "video in the terminal needs kitty with remote control (listen_on); mpv's window instead"
        elif backend == "ffplay":
            self._process = self._spawn(self.ffplay_command(track))
            self._detached = False
            hint = "with ffplay: " + (WEB_HINT if any(t.web for t in self.queue) else MPV_HINT)
        else:
            (self._opener or _open_url)(track.url)
            self._process = None
            hint = WEB_HINT if track.web else MPV_HINT
            hint = f"opened outside, without controls; {hint}"
        self.backend = backend
        self._started = time.monotonic()
        self._stopping = False
        what = f"{'Video' if track.video else 'Playing'}: {track.title}"
        if len(self.queue) - index > 1:
            what += f" (+{len(self.queue) - index - 1} queued)"
        return f"{what} — {hint}" if hint else what

    def _halt(self) -> None:
        """Stop what plays, as quietly as possible."""
        self._stopping = True
        process, self._process = self._process, None
        if self.backend == "mpv":
            self._send(self.socket, ["quit"])
        if process is not None and process.poll() is None:
            try:
                if self.backend == "ffplay" and self.paused and hasattr(signal, "SIGCONT"):
                    process.send_signal(signal.SIGCONT)
                process.terminate()
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            except OSError:
                pass
        self.backend = ""
        self._detached = False
        self.paused = False

    def alive(self) -> bool:
        """Whether something still plays."""
        if self.backend == "mpv" and self._detached:
            if time.monotonic() - self._started < START_GRACE:
                return True
            return self._send(self.socket, ["get_property", "pid"]) is not None
        if self.backend in ("mpv", "ffplay"):
            return self._process is not None and self._process.poll() is None
        return False

    # -- the queue ---------------------------------------------------------

    def play(self, tracks: list[Track], start: int = 0) -> str:
        """Play these tracks now, instead of the queue."""
        if not tracks:
            return "Nothing to play"
        with self._lock:
            self.queue = list(tracks)
            return self._start(max(0, min(start, len(tracks) - 1)))

    def enqueue(self, tracks: list[Track]) -> str:
        """Add to the end of the queue; play at once if nothing plays."""
        if not tracks:
            return "Nothing to play"
        with self._lock:
            first = len(self.queue)
            self.queue += tracks
            if not self.alive():
                return self._start(first)
            if self.backend == "mpv":
                for track in tracks:
                    self._send(self.socket, ["loadfile", track.url, "append"])
            names = tracks[0].title if len(tracks) == 1 else f"{len(tracks)} tracks"
            return f"Queued: {names} ({len(self.queue) - self.index - 1} after this one)"

    def jump(self, step: int) -> str:
        """Next (1) or previous (-1) in the queue."""
        with self._lock:
            target = self.index + step
            if not 0 <= target < len(self.queue):
                return "End of the queue" if step > 0 else "Start of the queue"
            if self.backend == "mpv" and self.alive():
                self._send(self.socket, ["playlist-play-index", target])
                self.index, self.position, self.duration, self.title = target, None, None, ""
                return f"Playing: {self.queue[target].title}"
            return self._start(target)

    def play_index(self, index: int) -> str:
        with self._lock:
            if not 0 <= index < len(self.queue):
                return "Not in the queue"
            return self.jump(index - self.index) if index != self.index else self._start(index)

    def remove(self, index: int) -> None:
        with self._lock:
            if not 0 <= index < len(self.queue) or index == self.index and self.alive():
                return
            del self.queue[index]
            if self.backend == "mpv":
                self._send(self.socket, ["playlist-remove", index])
            if index < self.index:
                self.index -= 1

    def clear(self) -> None:
        """Stop and forget the queue."""
        with self._lock:
            self._halt()
            self.queue, self.index = [], -1

    # -- controls ----------------------------------------------------------

    def toggle_pause(self) -> str:
        with self._lock:
            if not self.alive():
                if 0 <= self.index < len(self.queue):
                    return self._start(self.index)
                return "Nothing plays"
            if self.backend == "mpv":
                self._send(self.socket, ["cycle", "pause"])
                self.paused = not self.paused
            elif self.backend == "ffplay" and self._process is not None and hasattr(signal, "SIGSTOP"):
                self._process.send_signal(signal.SIGCONT if self.paused else signal.SIGSTOP)
                self.paused = not self.paused
            else:
                return "This player cannot be paused from here; " + MPV_HINT
            return "Paused" if self.paused else "Playing"

    def seek(self, seconds: float) -> str:
        with self._lock:
            if self.backend != "mpv" or not self.alive():
                return "Seeking needs mpv; " + MPV_HINT if self.alive() else "Nothing plays"
            self._send(self.socket, ["seek", seconds, "relative"])
            return f"{'+' if seconds > 0 else '−'}{abs(seconds):g}s"

    def volume(self, step: int) -> str:
        with self._lock:
            if self.backend != "mpv" or not self.alive():
                return "The volume needs mpv; " + MPV_HINT if self.alive() else "Nothing plays"
            self._send(self.socket, ["add", "volume", step])
            answer = self._send(self.socket, ["get_property", "volume"])
            level = answer.get("data") if answer else None
            return f"Volume {level:.0f}%" if isinstance(level, (int, float)) else f"Volume {'+' if step > 0 else '−'}{abs(step)}"

    def stop(self) -> str:
        with self._lock:
            if not self.alive():
                self._halt()
                return "Nothing plays"
            self._halt()
            return "Stopped"

    def shutdown(self) -> None:
        """Stop everything, for the app's exit: no player is left behind."""
        with contextlib.suppress(Exception):  # at exit
            self._halt()
        _unlink(self.socket)

    # -- following it ------------------------------------------------------

    def poll(self) -> None:
        """Learn where mpv is; move ffplay on to the next track when one ends. Blocking, briefly."""
        with self._lock:
            if not self.backend:
                return
            if not self.alive():
                ended = not self._stopping and self.backend == "ffplay" and self._process is not None and self._process.returncode == 0
                if ended and self.index + 1 < len(self.queue):
                    self._start(self.index + 1)
                    return
                self.backend, self._process, self.paused, self.position = "", None, False, None
                return
            if self.backend != "mpv":
                return
            values = {}
            for name in ("playlist-pos", "pause", "time-pos", "duration", "media-title"):
                answer = self._send(self.socket, ["get_property", name])
                values[name] = answer.get("data") if answer and answer.get("error") == "success" else None
            pos = values["playlist-pos"]
            if isinstance(pos, int) and 0 <= pos < len(self.queue):
                if pos != self.index:
                    self.title = ""
                self.index = pos
                if self.queue[pos].video and not self._video:  # video after audio: let it show
                    self._send(self.socket, ["set_property", "vid", "auto"])
                    self._send(self.socket, ["set_property", "force-window", "yes"])
                    self._video = True
            self.paused = bool(values["pause"])
            self.position = values["time-pos"] if isinstance(values["time-pos"], (int, float)) else None
            self.duration = values["duration"] if isinstance(values["duration"], (int, float)) else None
            title = values["media-title"]
            self.title = title if isinstance(title, str) else self.title

    def current(self) -> Track | None:
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    def line(self) -> str:
        """The now-playing line: ▶ title 1:23 / 4:56 · 2 of 5; empty when nothing plays."""
        track = self.current()
        if track is None or not self.backend:
            return ""
        if self.backend == "desktop":
            return ""
        title = track.title if not track.web or not self.title else self.title
        out = f"{'⏸' if self.paused else '▶'} {title}"
        if self.position is not None:
            out += f"  {clock(self.position)}" + (f" / {clock(self.duration)}" if self.duration else "")
        if len(self.queue) > 1:
            out += f"  · {self.index + 1} of {len(self.queue)}"
        return out + "  · space m"


def _open_url(url: str) -> None:
    from lectern import notes

    notes.open_url(url)


def _unlink(path: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)
