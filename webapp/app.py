#!/usr/bin/env python3
"""
app.py -- Ghost Cockpit: a local (Windows) Flask dev console for janky WinCC OA
work. Runs on your box; reaches bigmem3 over a push-button SSH tunnel.

Views:
  /            dashboard -- fleet grid + freshness
  /terminal    SESSIONS  -- launch native PuTTY windows (your saved sessions /
                            X11 config), compartmentalized in their own windows
  /grafana     embedded Grafana panels (ghost_truth vs wincc_archive overlay)

No embedded shell, no SocketIO: terminals are real PuTTY instances launched as
separate processes. That keeps your PuTTY session config (incl. X11 for the
WinCC `monitor` account) and avoids a POSIX-only PTY bridge that can't run on
Windows in the first place.

This app binds 127.0.0.1 only.
"""
import os
import socket
import subprocess
import sys
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, render_template, jsonify, send_from_directory
from flask_sock import Sock

from netutil import find_free_port
from tunnels import Tunnel, load_tunnel_config
from launchers import PuttyLauncher, load_putty_config
import ptybridge

ROOT = Path(__file__).resolve().parent
FLEET_DIR = ROOT.parent / "fleet"
ASSETS_DIR = ROOT.parent / "assets"
COCKPIT_YAML = ROOT.parent / "cockpit.yaml"

# push-button SSH tunnel + native PuTTY launcher (both read cockpit.yaml)
TUNNEL = Tunnel(load_tunnel_config(COCKPIT_YAML))
PUTTY = PuttyLauncher(load_putty_config(COCKPIT_YAML))

# fleet topology (matches fleet.yaml / how the fleet was launched on bigmem3)
FLEET_FIRST_OCTET = int(os.getenv("FLEET_FIRST_OCTET", "2"))
FLEET_COUNT = int(os.getenv("FLEET_COUNT", "5"))
FLEET_PORT = int(os.getenv("FLEET_PORT", "4841"))
GRAFANA_URL = os.getenv("GRAFANA_URL", "http://localhost:3000")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-ghost-cockpit")
sock = Sock(app)
TERMINAL = ptybridge.load_terminal_config(COCKPIT_YAML)
SESSIONS = ptybridge.SessionManager()
_fleet_proc = {"proc": None}


# --------------------------------------------------------------------------
#  static assets
# --------------------------------------------------------------------------
@app.route("/assets/<path:filename>")
def assets(filename):
    """Serve project imagery from repo-root assets/ (logo, favicon)."""
    return send_from_directory(ASSETS_DIR, filename)


# --------------------------------------------------------------------------
#  views
# --------------------------------------------------------------------------
@app.route("/")
def dashboard():
    return render_template("dashboard.html", active="dashboard")


@app.route("/terminal")
def terminal():
    return render_template("terminal.html", active="terminal",
                           sessions=TERMINAL["sessions"])


@sock.route("/ws/terminal")
def ws_terminal(ws):
    """Attach this WebSocket to a persistent server-side shell. Navigating away
    or refreshing detaches (the shell keeps running and buffering); reconnecting
    replays history and resumes. Client sends JSON {type:'input'|'resize'|'kill'};
    server streams raw pty output back as text."""
    from flask import request
    try:
        idx = int(request.args.get("session", "0"))
    except ValueError:
        idx = 0
    sessions = TERMINAL["sessions"]
    sess = sessions[idx] if 0 <= idx < len(sessions) else sessions[0]
    key = sess.get("name", str(idx))
    argv = ptybridge.session_argv(sess, TERMINAL["host"], TERMINAL["backend"])

    try:
        ts = SESSIONS.get_or_create(key, argv)
    except Exception as e:
        ws.send(f"\r\n[cockpit] could not start terminal: {e}\r\n")
        return

    send = lambda data: ws.send(data)
    ts.attach(send)                      # replays scrollback, becomes live subscriber

    kill_on_exit = False
    try:
        while True:
            msg = ws.receive()
            if msg is None:
                break
            m = json.loads(msg)
            t = m.get("type")
            if t == "input":
                ts.write(m["data"])
            elif t == "resize":
                ts.resize(int(m["rows"]), int(m["cols"]))
            elif t == "kill":
                kill_on_exit = True
                break
    except Exception:
        pass
    finally:
        ts.detach(send)                  # leave the shell running for next attach
        if kill_on_exit:
            SESSIONS.kill(key)


@app.route("/grafana")
def grafana():
    return render_template("grafana.html", active="grafana", grafana_url=GRAFANA_URL)


# --------------------------------------------------------------------------
#  push-button SSH tunnel to bigmem3
# --------------------------------------------------------------------------
@app.route("/api/tunnel/status")
def tunnel_status():
    return jsonify(TUNNEL.status())


@app.route("/api/tunnel/start", methods=["POST"])
def tunnel_start():
    return jsonify(TUNNEL.start())


@app.route("/api/tunnel/stop", methods=["POST"])
def tunnel_stop():
    return jsonify(TUNNEL.stop())


# --------------------------------------------------------------------------
#  native PuTTY launcher
# --------------------------------------------------------------------------
@app.route("/api/putty/sessions")
def putty_sessions():
    return jsonify({"found": bool(PUTTY.find_exe()), "sessions": PUTTY.sessions()})


@app.route("/api/putty/launch", methods=["POST"])
def putty_launch():
    from flask import request
    sid = int((request.get_json(silent=True) or {}).get("id", -1))
    return jsonify(PUTTY.launch(sid))


# --------------------------------------------------------------------------
#  fleet status / control
#  NOTE: probes 127.0.0.x:4841 -- correct only when the cockpit runs ON
#  bigmem3. From Windows these are bigmem3 loopback and read empty; the proper
#  fix is a one-port status-agent on bigmem3, tunnelled like Grafana (TODO).
# --------------------------------------------------------------------------
def _probe(ip, port, timeout=0.4):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def fleet_endpoints():
    return [(f"127.0.0.{FLEET_FIRST_OCTET + i}",
             f"SRTM_Ghost{FLEET_FIRST_OCTET + i:03d}")
            for i in range(FLEET_COUNT)]


@app.route("/api/fleet/status")
def fleet_status():
    eps = fleet_endpoints()
    with ThreadPoolExecutor(max_workers=64) as ex:
        ups = list(ex.map(lambda e: _probe(e[0], FLEET_PORT), eps))
    rows = [{"ip": ip, "name": name, "up": up, "port": FLEET_PORT}
            for (ip, name), up in zip(eps, ups)]
    return jsonify({"count": len(rows), "up": sum(ups), "ghosts": rows})


@app.route("/api/fleet/start", methods=["POST"])
def fleet_start():
    if _fleet_proc["proc"] and _fleet_proc["proc"].poll() is None:
        return jsonify({"ok": False, "msg": "fleet already running"}), 409
    cmd = [sys.executable, "fleet_supervisor.py",
           "--count", str(FLEET_COUNT), "--first-octet", str(FLEET_FIRST_OCTET),
           "--port", str(FLEET_PORT)]
    _fleet_proc["proc"] = subprocess.Popen(cmd, cwd=str(FLEET_DIR))
    return jsonify({"ok": True, "pid": _fleet_proc["proc"].pid})


@app.route("/api/fleet/stop", methods=["POST"])
def fleet_stop():
    p = _fleet_proc["proc"]
    if not p or p.poll() is not None:
        return jsonify({"ok": False, "msg": "fleet not running"}), 409
    p.terminate()
    return jsonify({"ok": True})


@app.route("/api/freshness")
def freshness():
    """Age (s) since the newest ghost_truth point in InfluxDB (reached through
    the tunnel). Returns null age if InfluxDB isn't reachable, so the UI
    degrades gracefully when the tunnel is down."""
    try:
        from influxdb_client import InfluxDBClient
        url = os.getenv("INFLUX_URL", "http://127.0.0.1:8086")
        token = os.getenv("INFLUX_TOKEN", "dev-token")
        org = os.getenv("INFLUX_ORG", "atlas-dcs")
        bucket = os.getenv("INFLUX_BUCKET", "srtm")
        q = (f'from(bucket:"{bucket}") |> range(start:-1h) '
             f'|> filter(fn:(r)=>r._measurement=="ghost_truth") '
             f'|> last() |> keep(columns:["_time"]) |> last(column:"_time")')
        import datetime as dt
        with InfluxDBClient(url=url, token=token, org=org) as c:
            tables = c.query_api().query(q, org=org)
            newest = None
            for t in tables:
                for rec in t.records:
                    ts = rec.get_time()
                    if newest is None or ts > newest:
                        newest = ts
            if newest is None:
                return jsonify({"age_s": None, "source": "ghost_truth",
                                "msg": "no points in last hour"})
            age = (dt.datetime.now(dt.timezone.utc) - newest).total_seconds()
            return jsonify({"age_s": round(age, 1), "source": "ghost_truth"})
    except Exception as e:
        return jsonify({"age_s": None, "error": e.__class__.__name__})


if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")   # localhost only
    port = find_free_port(host, int(os.getenv("PORT", "5000")), log=print)
    print(f"[cockpit] http://{host}:{port}")
    print(f"[cockpit] use the CONNECT button to tunnel Grafana/InfluxDB from bigmem3")
    app.run(host=host, port=port, threaded=True)
