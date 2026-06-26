# Ghost Cockpit

A Flask dev console for janky WinCC OA app work. It runs a **fleet of SRTM
ghost OPC UA servers** (one per loopback IP), an **independent ground-truth
poller** into InfluxDB, **Grafana** dashboards, and a **locked in-browser
terminal** — all behind one web UI you can park on GitHub.

The point: when a WinCC OA panel looks frozen, this tells you *which layer* is
actually stale.

```
   GHOST TRUTH            WINCC PANEL              WINCC ARCHIVE
   (what's served)        (what you see)           (what WinCC ingested)
        │                      │                         │
   poller reads          you eyeball it            NGA → InfluxDB
   ghost directly                                  (Cheu's path)
        │                                                │
        └──────────────►  InfluxDB  ◄─────────────────────┘
                             │
                          Grafana  ── overlay ghost_truth vs wincc_archive
                             │
   Grafana fresh + panel frozen → the panel RENDER is stale
   Grafana frozen too           → the DATA PIPELINE is stale
   truth fresh, archive frozen  → WinCC isn't keeping up
```

## What's proven today (run in-sandbox, not hand-waved)

- **200 IPs need no root.** On Linux all of `127.0.0.0/8` routes to `lo`, so a
  ghost per loopback IP binds with no `ip addr add` and no privileges.
  Demonstrated with 5–8 live OPC UA servers on `127.0.0.2..9:4841` read back
  independently — see `fleet/loopback_multibind_poc.py`.
- **Fleet supervisor** boots N ghosts in one process, OU-drifts each channel,
  drains cleanly on SIGTERM. `fleet/fleet_supervisor.py`.
- **Poller** reads every endpoint and emits InfluxDB line-protocol
  (`ghost_truth,ghost=…,ip=…,channel=… value=…`); `--dry-run` needs no
  InfluxDB. `poller/opcua_to_influx.py`.
- **Cockpit** serves all three views; `/api/fleet/status` reported **5/5 up**
  against a live fleet; freshness/Grafana degrade gracefully when the stack
  isn't up yet.

## Repo layout

```
ghost-cockpit/
├── fleet/
│   ├── fleet_supervisor.py        # boot N ghosts on 127.0.0.x:4841 (one process)
│   ├── loopback_multibind_poc.py  # the proof the 200-IP trick works
│   └── config/fleet.yaml          # count / first_octet / port / tick
├── poller/
│   └── opcua_to_influx.py         # ground-truth path: ghosts → InfluxDB
├── webapp/
│   ├── app.py                     # Flask + SocketIO: views, fleet API, pty bridge
│   ├── templates/                 # base / dashboard / terminal / grafana
│   └── static/                    # tron.css + dashboard.js + terminal.js
├── infra/
│   ├── docker-compose.yml         # InfluxDB 2.7 + Grafana 11 (embedding on)
│   └── grafana/                   # provisioned datasource + dashboard
├── requirements.txt
└── run_cockpit.sh
```

## Run it (on bigmem3)

Everything that touches loopback (fleet, poller) must run **on bigmem3** —
`127.0.0.x` only exists on-box. Run the cockpit there too and tunnel the ports.

```bash
pip install -r requirements.txt

# 1. observability stack
docker compose -f infra/docker-compose.yml up -d        # Grafana :3000, Influx :8086

# 2. the fleet (start small, then scale)
cd fleet && python3 fleet_supervisor.py --count 5 --first-octet 2 &

# 3. ground-truth poller
cd ../poller && python3 opcua_to_influx.py --count 5 --first-octet 2 &
#   (add --dry-run to watch points without InfluxDB)

# 4. the cockpit
cd .. && ./run_cockpit.sh                                # http://127.0.0.1:5000
```

From your Windows box:
```
ssh -L 5000:localhost:5000 -L 3000:localhost:3000 -L 8086:localhost:8086 you@eepp-bigmem3.physics.arizona.edu
```
Then open `http://localhost:5000`. The **BOOT FLEET** button can also launch the
supervisor for you.

### Scaling to 200

Set `count: 200` in `fleet/config/fleet.yaml` (or `--count 200`), and
`FLEET_COUNT=200 ./run_cockpit.sh`. One caveat measured in-sandbox: asyncua
init is ~1.1 s/ghost and not fully parallel, so 200 ghosts ≈ ~3–4 min cold
boot. Mitigations if that bites: trim the per-ghost channel set, shard the
fleet across 2–4 supervisor processes, or lazy-build address spaces. Boot once,
run all day — for a dev fleet it's fine.

## The locked terminal

`webapp/app.py` bridges a real server PTY to xterm.js over SocketIO. "Locked"
means each tab runs **one fixed command** defined server-side in `SESSIONS` —
the page can't spawn an arbitrary shell. Pin them to the real two-window
workflow via env:

```bash
export SESSION_FLEET="ssh naherlin@eepp-bigmem3.physics.arizona.edu"
export SESSION_MONITOR="ssh monitor@eepp-bigmem3.physics.arizona.edu"
```

**Security:** an embedded shell is a remote-code-execution surface. The app
binds `127.0.0.1` only; reach it through the SSH tunnel above. Never expose it
on a routable interface.

## Grafana embedding gotchas

Grafana refuses iframes unless `GF_SECURITY_ALLOW_EMBEDDING=true` and anonymous
viewing are set — both are in `infra/docker-compose.yml`. The `/grafana` page
uses `/d-solo/...?panelId=N`; set the real dashboard `uid`/`panelId` once you
adopt your provisioned dashboard (`infra/grafana/dashboards/srtm_overlay.json`,
uid `srtm-overlay`).

## Open items (see TODO_next.md)

1. **Reconcile with Cheu's Grafana/InfluxDB repo** — org/bucket/token/version
   here are placeholders (`atlas-dcs` / `srtm` / `dev-token`).
2. **Wire the `wincc_archive` path** — WinCC OA NGA → InfluxDB — so the overlay
   has its second series. Until then only `ghost_truth` populates.
3. **Faithful address space** — generate ghost variables from `Design.xml`'s
   `Regs` class (161 OpcUa_Double) instead of the 6-channel stand-in.
4. **Replay, not OU** — point ghosts at the parquet captures under
   `~/srtm_record/captures/` so the fleet serves real recorded board data.
