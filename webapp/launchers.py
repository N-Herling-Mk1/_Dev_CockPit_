#!/usr/bin/env python3
"""
launchers.py -- open native PuTTY windows from the cockpit (Windows).

Instead of embedding a terminal in the page, the cockpit launches real PuTTY
instances: your saved sessions, your X11 config (which the WinCC `monitor`
panels need), each compartmentalized in its own OS window. Fire-and-forget --
you manage and close the windows; the cockpit just opens them.

A session in cockpit.yaml is either:
  - { name: "...", load: "MySavedSession" }   -> putty -load MySavedSession
  - { name: "...", user: monitor }            -> putty -ssh -l monitor <ssh.host>
  - { name: "...", user: x, host: y }         -> putty -ssh -l x y
Use `load` for the monitor session so its X11 forwarding config is preserved.
"""
import os
import shutil
import subprocess
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

IS_WIN = os.name == "nt"

DEFAULT = {
    "ssh": {"host": "eepp-bigmem3.physics.arizona.edu", "user": "naherlin"},
    "putty": {
        "exe": "",
        "sessions": [
            {"name": "naherlin (fleet)", "user": "naherlin"},
            {"name": "monitor (WinCC, X11)", "user": "monitor"},
        ],
    },
}

_COMMON_PUTTY_PATHS = [
    r"C:\Program Files\PuTTY\putty.exe",
    r"C:\Program Files (x86)\PuTTY\putty.exe",
]


def load_putty_config(path) -> dict:
    cfg = {"ssh": dict(DEFAULT["ssh"]),
           "putty": {"exe": "", "sessions": list(DEFAULT["putty"]["sessions"])}}
    p = Path(path)
    if p.exists() and yaml:
        data = yaml.safe_load(p.read_text()) or {}
        if "ssh" in data:
            cfg["ssh"].update(data["ssh"])
        if data.get("putty"):
            cfg["putty"].update(data["putty"])
    return cfg


class PuttyLauncher:
    def __init__(self, cfg):
        self.ssh = cfg.get("ssh", DEFAULT["ssh"])
        self.putty = cfg.get("putty", DEFAULT["putty"])

    def find_exe(self):
        hint = self.putty.get("exe") or ""
        if hint and Path(hint).exists():
            return hint
        found = shutil.which("putty")
        if found:
            return found
        for p in _COMMON_PUTTY_PATHS:
            if Path(p).exists():
                return p
        return None

    def sessions(self):
        out = []
        for i, s in enumerate(self.putty.get("sessions", [])):
            label = s.get("name") or s.get("load") or s.get("user") or f"session {i}"
            out.append({"id": i, "name": label})
        return out

    def build_cmd(self, session, exe):
        if session.get("load"):
            return [exe, "-load", session["load"]]
        user = session.get("user", self.ssh.get("user"))
        host = session.get("host", self.ssh.get("host"))
        return [exe, "-ssh", "-l", user, host]

    def launch(self, sid):
        sessions = self.putty.get("sessions", [])
        if sid < 0 or sid >= len(sessions):
            return {"ok": False, "msg": f"no session #{sid}"}
        exe = self.find_exe()
        if not exe:
            return {"ok": False, "msg": "putty.exe not found — set putty.exe in "
                    "cockpit.yaml or add PuTTY to PATH"}
        cmd = self.build_cmd(sessions[sid], exe)
        try:
            # GUI app: its own window/process, detached, don't wait on it
            flags = subprocess.DETACHED_PROCESS if IS_WIN else 0
            subprocess.Popen(cmd, creationflags=flags, close_fds=True)
        except Exception as e:
            return {"ok": False, "msg": f"launch failed: {e}"}
        return {"ok": True, "launched": sessions[sid].get("name"),
                "command": " ".join(cmd)}
