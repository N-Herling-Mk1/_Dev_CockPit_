#!/usr/bin/env python3
"""
fleet_supervisor.py -- run a fleet of SRTM ghost OPC UA servers in one process.

Each ghost is a distinct OPC UA endpoint  opc.tcp://127.0.0.<octet>:4841
serving one SRTM_Ghost<NNN> instance. On Linux the whole 127.0.0.0/8 routes
to lo, so binding 200 loopback IPs needs NO root and NO `ip addr add` --
proven in loopback_multibind_poc.py.

This is the v2 architecture (per-IP, port 4841) scaled to a fleet. It reuses
the same address-space + replay idea as the single-board srtm_ghost.py; the
channel set here is a compact stand-in so the file runs standalone. To make a
ghost structurally identical to the real board, generate its variables from
Design.xml's Regs class (161 OpcUa_Double cachevariables) instead of CHANNELS.

Usage:
    python3 fleet_supervisor.py --config config/fleet.yaml
    python3 fleet_supervisor.py --count 200            # quick override
    python3 fleet_supervisor.py --count 5 --first-octet 2   # sandbox-safe
"""
import argparse
import asyncio
import math
import random
import signal
import sys
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

from asyncua import Server

# Compact representative channel set. Swap for the full Design.xml Regs field
# list to be byte-for-byte faithful to the real board's address space.
CHANNELS = [
    ("FPGA_temp", 30.0, 1.5),
    ("FF11_rxpower_0", -3.0, 0.4),
    ("FF12_rxpower_0", -3.2, 0.4),
    ("FF13_rxpower_0", -2.8, 0.4),
    ("VCCINT", 0.85, 0.01),
    ("VCCAUX", 1.80, 0.01),
]


class Ghost:
    """One OPC UA server on one loopback IP. Values drift via Ornstein-Uhlenbeck
    around an anchor so each ghost looks like an independent board, not a clone.
    Replace the OU tick with parquet replay to serve captured real data."""

    def __init__(self, octet: int, port: int, theta: float = 0.15):
        self.ip = f"127.0.0.{octet}"
        self.port = port
        self.name = f"SRTM_Ghost{octet:03d}"
        self.theta = theta
        self.server = Server()
        self.vars = {}
        self._anchor = {}
        self._t0 = time.time()

    async def build(self):
        await self.server.init()
        self.server.set_endpoint(f"opc.tcp://{self.ip}:{self.port}/srtm/")
        self.server.set_server_name(self.name)
        idx = await self.server.register_namespace("srtm")
        obj = await self.server.nodes.objects.add_object(idx, self.name)
        for cname, mean, _sd in CHANNELS:
            v = await obj.add_variable(idx, cname, float(mean))
            await v.set_writable()
            self.vars[cname] = v
            self._anchor[cname] = mean
        # per-ghost monotonic uptime counter (NOT replayed -- own clock)
        self.fpga_up = await obj.add_variable(idx, "FPGA_up", 0)
        await self.fpga_up.set_writable()

    async def start(self):
        await self.server.start()

    async def stop(self):
        await self.server.stop()

    async def tick(self):
        """One OU step per channel + uptime. Called on the fleet clock."""
        for cname, mean, sd in CHANNELS:
            cur = await self.vars[cname].read_value()
            nxt = cur + self.theta * (mean - cur) + sd * random.gauss(0, 1) * 0.3
            await self.vars[cname].write_value(float(nxt))
        await self.fpga_up.write_value(int(time.time() - self._t0))


class Fleet:
    def __init__(self, count, first_octet, port, tick_seconds):
        self.port = port
        self.tick_seconds = tick_seconds
        self.ghosts = [Ghost(first_octet + i, port) for i in range(count)]
        self._stop = asyncio.Event()

    async def boot(self):
        t0 = time.time()
        # build address spaces concurrently, then start listeners concurrently
        await asyncio.gather(*(g.build() for g in self.ghosts))
        await asyncio.gather(*(g.start() for g in self.ghosts))
        span = f"127.0.0.{self.ghosts[0].ip.split('.')[-1]}.." \
               f"{self.ghosts[-1].ip.split('.')[-1]}"
        print(f"[fleet] {len(self.ghosts)} ghosts UP on {span}:{self.port} "
              f"in {time.time()-t0:.1f}s  (no root, no ip-alias)", flush=True)

    async def run(self):
        await self.boot()
        loop = asyncio.get_running_loop()
        for s in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(s, self._stop.set)
        n = 0
        while not self._stop.is_set():
            await asyncio.gather(*(g.tick() for g in self.ghosts))
            n += 1
            if n % 10 == 0:
                sample = await self.ghosts[0].vars["FPGA_temp"].read_value()
                print(f"[fleet] tick {n}  {self.ghosts[0].name}.FPGA_temp="
                      f"{sample:.2f}", flush=True)
            try:
                await asyncio.wait_for(self._stop.wait(), self.tick_seconds)
            except asyncio.TimeoutError:
                pass
        print("[fleet] draining...", flush=True)
        await asyncio.gather(*(g.stop() for g in self.ghosts))
        print("[fleet] all ghosts stopped.", flush=True)


def load_config(path):
    cfg = {"count": 5, "first_octet": 2, "port": 4841, "tick_seconds": 1.0}
    p = Path(path)
    if p.exists() and yaml:
        data = yaml.safe_load(p.read_text()) or {}
        cfg.update({k: data[k] for k in cfg if k in data})
    return cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/fleet.yaml")
    ap.add_argument("--count", type=int)
    ap.add_argument("--first-octet", type=int)
    ap.add_argument("--port", type=int)
    ap.add_argument("--tick-seconds", type=float)
    a = ap.parse_args()
    cfg = load_config(a.config)
    for k in ("count", "first_octet", "port", "tick_seconds"):
        v = getattr(a, k)
        if v is not None:
            cfg[k] = v
    if cfg["first_octet"] + cfg["count"] - 1 > 254:
        sys.exit(f"octet overflow: first_octet={cfg['first_octet']} + "
                 f"count={cfg['count']} exceeds 254")
    print(f"[fleet] config: {cfg}", flush=True)
    asyncio.run(Fleet(cfg["count"], cfg["first_octet"],
                      cfg["port"], cfg["tick_seconds"]).run())


if __name__ == "__main__":
    main()
