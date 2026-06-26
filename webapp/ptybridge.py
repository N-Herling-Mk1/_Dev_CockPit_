#!/usr/bin/env python3
"""
ptybridge.py -- spawn an interactive login shell on bigmem3 inside a local
pseudo-terminal, for the embedded xterm.js terminal.

Cross-platform PTY: pywinpty (ConPTY) on Windows, ptyprocess on POSIX, both
exposing .read/.write/.setwinsize/.isalive/.terminate with str payloads.

Because this is a REAL interactive pty, `ssh`/`plink` can prompt for your
password right in the browser terminal -- so you can sign in to bigmem3 with NO
SSH key. (The key is only needed for the non-interactive CONNECT tunnel.)

NOTE: text only. X11 GUI apps (the WinCC `monitor` panels) cannot render in an
embedded terminal -- use native PuTTY + VcXsrv for those.
"""
import os
import re
import shutil
import threading
from collections import deque
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

IS_WIN = os.name == "nt"
if IS_WIN:
    from winpty import PtyProcess            # pywinpty
else:
    from ptyprocess import PtyProcessUnicode as PtyProcess   # dev/Linux

DEFAULTS = {
    "host": "eepp-bigmem3.physics.arizona.edu",
    "backend": "auto",                       # auto | openssh | plink
    "sessions": [
        {"name": "windows",  "local": True},          # local PowerShell/cmd
        {"name": "naherlin", "user": "naherlin"},     # ssh bigmem3
        {"name": "monitor",  "user": "monitor"},
    ],
}


def load_terminal_config(path) -> dict:
    cfg = {**DEFAULTS, "sessions": list(DEFAULTS["sessions"])}
    p = Path(path)
    if p.exists() and yaml:
        d = yaml.safe_load(p.read_text()) or {}
        cfg["host"] = d.get("ssh", {}).get("host", cfg["host"])
        t = d.get("terminal") or {}
        cfg["backend"] = t.get("backend", cfg["backend"])
        if t.get("sessions"):
            cfg["sessions"] = t["sessions"]
    return cfg


def _resolve_backend(backend: str) -> str:
    if backend in ("openssh", "plink"):
        return backend
    if shutil.which("ssh"):
        return "openssh"
    if shutil.which("plink"):
        return "plink"
    return "openssh"


def login_argv(user: str, host: str, backend: str = "auto"):
    """Argv for an interactive login that will prompt for a password if needed."""
    if _resolve_backend(backend) == "plink":
        return ["plink", "-ssh", f"{user}@{host}"]
    # -tt forces a remote tty so you get a real interactive shell
    return ["ssh", "-tt", f"{user}@{host}"]


def local_shell_argv():
    """A local shell for the 'windows' session: PowerShell, else cmd, else bash."""
    if IS_WIN:
        ps = shutil.which("powershell")
        if ps:
            return [ps, "-NoLogo"]
        return [os.environ.get("COMSPEC", "cmd.exe")]
    return [os.environ.get("SHELL", "/bin/bash")]


def session_argv(sess: dict, host: str, backend: str = "auto"):
    """Resolve a terminal session to an argv: local shell, explicit command,
    or an ssh/plink login to bigmem3."""
    if sess.get("local"):
        return local_shell_argv()
    if sess.get("command"):
        c = sess["command"]
        return c if isinstance(c, list) else c.split()
    return login_argv(sess.get("user", "naherlin"), host, backend)


def spawn(argv, rows: int = 24, cols: int = 80):
    if IS_WIN:
        return PtyProcess.spawn(argv, dimensions=(rows, cols))
    proc = PtyProcess.spawn(argv)
    try:
        proc.setwinsize(rows, cols)
    except Exception:
        pass
    return proc


def close(proc):
    """Terminate a pty process across pywinpty/ptyprocess API differences."""
    for attempt in (lambda: proc.terminate(force=True),
                    lambda: proc.terminate(),
                    lambda: proc.close()):
        try:
            attempt()
            return
        except Exception:
            continue


# --------------------------------------------------------------------------
# Persistent server-side sessions: a PTY's life is decoupled from any single
# WebSocket. Navigating away / refreshing detaches; the shell keeps running and
# its output is buffered, so reattaching replays history and resumes the same
# process. Survives navigation, refresh, browser close -- but NOT a restart of
# this Flask process (the PTYs are its children).
# --------------------------------------------------------------------------

# Sequences that make a terminal emit a reply. Stripped from REPLAY only so a
# reattaching xterm doesn't re-answer them and inject the response as input.
_REPLAY_STRIP = re.compile(
    r"\x1b\[[0-9;>?!]*[cn]"                 # CSI Device Attributes (c) / Status Reports (n)
    r"|\x1b\][0-9;]*;?\?(?:\x07|\x1b\\)"    # OSC color/query  ...? BEL or ST
)


def _sanitize_replay(s: str) -> str:
    return _REPLAY_STRIP.sub("", s)


class TerminalSession:
    def __init__(self, key, argv, rows=24, cols=80, bufcap=200_000):
        self.key = key
        self.argv = argv
        self.proc = spawn(argv, rows, cols)
        self.lock = threading.Lock()
        self._buf = deque()           # str chunks (scrollback for replay)
        self._buflen = 0
        self._bufcap = bufcap
        self._subscriber = None       # callable(str) -> the attached ws.send
        self.alive = True
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _append(self, chunk):
        self._buf.append(chunk)
        self._buflen += len(chunk)
        while self._buflen > self._bufcap and len(self._buf) > 1:
            self._buflen -= len(self._buf.popleft())

    def _read_loop(self):
        try:
            while self.alive:
                data = self.proc.read(2048)      # str; blocks
                if not data:
                    continue
                with self.lock:
                    self._append(data)
                    sub = self._subscriber
                    if sub:
                        try:
                            sub(data)
                        except Exception:
                            self._subscriber = None
        except EOFError:
            pass
        except Exception:
            pass
        finally:
            self.alive = False
            with self.lock:
                sub = self._subscriber
            if sub:
                try:
                    sub("\r\n[cockpit] session ended.\r\n")
                except Exception:
                    pass

    def attach(self, send):
        """Replay scrollback to the new ws, then make it the live subscriber.
        Held under the lock so the reader can't interleave mid-replay.

        The replay is sanitized: terminal *query* sequences (Device Attributes,
        cursor/status reports, color queries) are stripped, because a fresh xterm
        would otherwise re-answer them and inject the reply (e.g. '[?1;2c') as
        input at the live prompt. These sequences are zero-width, so scrollback
        looks identical. The live stream is never sanitized -- real-time queries
        still get answered and consumed normally."""
        with self.lock:
            history = _sanitize_replay("".join(self._buf))
            if history:
                try:
                    send(history)
                except Exception:
                    pass
            self._subscriber = send

    def detach(self, send):
        with self.lock:
            if self._subscriber is send:
                self._subscriber = None      # PTY keeps running, just unwatched

    def write(self, data):
        try:
            self.proc.write(data)
        except Exception:
            pass

    def resize(self, rows, cols):
        try:
            self.proc.setwinsize(rows, cols)
        except Exception:
            pass

    def kill(self):
        self.alive = False
        close(self.proc)


class SessionManager:
    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()

    def get_or_create(self, key, argv, rows=24, cols=80) -> TerminalSession:
        with self._lock:
            s = self._sessions.get(key)
            if s and s.alive:
                return s
            s = TerminalSession(key, argv, rows, cols)
            self._sessions[key] = s
            return s

    def kill(self, key):
        with self._lock:
            s = self._sessions.pop(key, None)
        if s:
            s.kill()

    def kill_all(self):
        with self._lock:
            items = list(self._sessions.values())
            self._sessions.clear()
        for s in items:
            s.kill()
