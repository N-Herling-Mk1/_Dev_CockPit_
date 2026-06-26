#!/usr/bin/env python3
"""
tunnels.py -- push-button SSH tunnel manager for the cockpit.

The cockpit runs on your Windows box, but everything it talks to (fleet, poller,
InfluxDB, Grafana) lives on bigmem3. This module brings up the SSH local
forwards as a child process and reports whether each forwarded local port is
actually listening -- so the topbar gets a real CONNECT / DISCONNECT button and
a live status light instead of you hand-running `ssh -L ...` in a PuTTY window.

Backends (auto-detected, or pin in cockpit.yaml):
  openssh : ssh -N -L .. user@host                  (built into Windows 10/11)
  plink   : plink -N -L .. -load <session>          (PuTTY; reuses saved session)

PREREQS for non-interactive (button-driven) tunnels:
  1. KEY AUTH to bigmem3. A button can't type a password. Use an SSH key in
     %USERPROFILE%\\.ssh (openssh) or a key loaded in Pageant (plink). With
     openssh we pass BatchMode=yes so it fails fast instead of hanging on a
     password prompt.
  2. HOST KEY ALREADY CACHED. Do ONE manual `ssh`/`plink` connect first to
     accept bigmem3's host key; otherwise the non-interactive process aborts
     on the unknown-host prompt.
"""
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

from netutil import port_listening

IS_WIN = os.name == "nt"

DEFAULT_CFG = {
    "ssh": {
        "backend": "auto",                                  # auto | openssh | plink
        "host": "eepp-bigmem3.physics.arizona.edu",
        "user": "naherlin",
        "plink_session": "",                                # optional PuTTY saved session
    },
    "forwards": [
        {"name": "grafana",  "local": 3000, "remote_host": "localhost", "remote_port": 3000},
        {"name": "influxdb", "local": 8086, "remote_host": "localhost", "remote_port": 8086},
    ],
}


def load_tunnel_config(path) -> dict:
    cfg = {"ssh": dict(DEFAULT_CFG["ssh"]), "forwards": list(DEFAULT_CFG["forwards"])}
    p = Path(path)
    if p.exists() and yaml:
        data = yaml.safe_load(p.read_text()) or {}
        if "ssh" in data:
            cfg["ssh"].update(data["ssh"])
        if "forwards" in data:
            cfg["forwards"] = data["forwards"]
    return cfg


def resolve_backend(cfg) -> str:
    b = cfg["ssh"].get("backend", "auto")
    if b in ("openssh", "plink"):
        return b
    has_ssh = shutil.which("ssh") is not None
    has_plink = shutil.which("plink") is not None
    if cfg["ssh"].get("plink_session") and has_plink:
        return "plink"
    if has_ssh:
        return "openssh"
    if has_plink:
        return "plink"
    return "openssh"   # nothing found; spawn will surface a clear "not found"


def build_command(cfg):
    """Return (backend, argv) for the tunnel process."""
    backend = resolve_backend(cfg)
    ssh, fwds = cfg["ssh"], cfg["forwards"]
    forwards = []
    for f in fwds:
        forwards += ["-L", f"{f['local']}:{f.get('remote_host', 'localhost')}:{f['remote_port']}"]

    if backend == "openssh":
        argv = ["ssh", "-N", "-T",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=3",
                "-o", "BatchMode=yes",
                *forwards,
                f"{ssh['user']}@{ssh['host']}"]
    else:  # plink (PuTTY) -- needs plink >= 0.77 for -N
        argv = ["plink", "-N", "-batch"]
        if ssh.get("plink_session"):
            argv += ["-load", ssh["plink_session"], *forwards]
        else:
            argv += ["-ssh", "-l", ssh["user"], *forwards, ssh["host"]]
    return backend, argv


class Tunnel:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.backend = None
        self.cmd = None
        self.logpath = Path(tempfile.gettempdir()) / "cockpit_tunnel.log"

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> dict:
        if self.is_running():
            return {"ok": False, "msg": "already running", **self.status()}
        self.backend, self.cmd = build_command(self.cfg)
        if shutil.which(self.cmd[0]) is None:
            return {"ok": False, "msg": f"'{self.cmd[0]}' not on PATH — install "
                    f"OpenSSH (built into Win11) or PuTTY (plink)"}
        flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0   # no popup console
        try:
            logf = open(self.logpath, "w")
            self.proc = subprocess.Popen(
                self.cmd, stdout=logf, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=flags)
        except Exception as e:
            return {"ok": False, "msg": f"spawn failed: {e}"}
        time.sleep(1.3)   # let it authenticate and bind the forwards
        if self.proc.poll() is not None:
            return {"ok": False,
                    "msg": "tunnel exited immediately — check key auth / host key",
                    "log": self._log_tail(), "command": " ".join(self.cmd)}
        return {"ok": True, "backend": self.backend,
                "command": " ".join(self.cmd), **self.status()}

    def stop(self) -> dict:
        if not self.is_running():
            return {"ok": False, "msg": "not running"}
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        return {"ok": True}

    def status(self) -> dict:
        running = self.is_running()
        fwds = []
        for f in self.cfg["forwards"]:
            up = port_listening("127.0.0.1", f["local"]) if running else False
            fwds.append({"name": f.get("name", str(f["local"])),
                         "local": f["local"],
                         "remote": f"{f.get('remote_host', 'localhost')}:{f['remote_port']}",
                         "up": up})
        return {"running": running, "forwards": fwds,
                "up": sum(1 for x in fwds if x["up"]), "total": len(fwds)}

    def _log_tail(self, n=12) -> str:
        try:
            lines = self.logpath.read_text(errors="replace").splitlines()
            return "\n".join(lines[-n:])
        except OSError:
            return ""
