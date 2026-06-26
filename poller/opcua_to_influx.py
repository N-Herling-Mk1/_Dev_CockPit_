#!/usr/bin/env python3
"""
opcua_to_influx.py -- the GROUND-TRUTH path of the diagnostic triangle.

Polls every ghost OPC UA endpoint directly and writes the values to InfluxDB
under measurement `ghost_truth`. This is independent of WinCC OA: it reads the
ghost exactly as the ghost serves it. Grafana then overlays `ghost_truth`
against `wincc_archive` (what WinCC actually ingested, via Cheu's NGA path) so
you can SEE whether WinCC is keeping up -- the whole point of the cockpit.

Tags per point:  ghost=SRTM_Ghost007, ip=127.0.0.7, channel=FPGA_temp
Fields:          value (float)

Run modes:
    --dry-run                    print points instead of writing (no InfluxDB needed)
    (default)                    write to InfluxDB using env/flags below

Env (override with flags):
    INFLUX_URL    (default http://127.0.0.1:8086)
    INFLUX_TOKEN  (default dev-token, matches infra/docker-compose.yml)
    INFLUX_ORG    (default atlas-dcs)
    INFLUX_BUCKET (default srtm)
"""
import argparse
import asyncio
import os
import time

from asyncua import Client

# Channels to sample per ghost. Keep in sync with the fleet's address space.
CHANNELS = ["FPGA_temp", "FF11_rxpower_0", "FF12_rxpower_0",
            "FF13_rxpower_0", "VCCINT", "VCCAUX"]


def endpoints(first_octet, count, port):
    return [(f"127.0.0.{first_octet + i}", port) for i in range(count)]


async def read_ghost(ip, port):
    """Return {channel: value} for one ghost, or {} if unreachable."""
    name = f"SRTM_Ghost{int(ip.split('.')[-1]):03d}"
    out = {}
    try:
        async with Client(f"opc.tcp://{ip}:{port}/srtm/", timeout=4) as cli:
            ns = await cli.get_namespace_index("srtm")
            for ch in CHANNELS:
                node = await cli.nodes.root.get_child(
                    ["0:Objects", f"{ns}:{name}", f"{ns}:{ch}"])
                out[ch] = float(await node.read_value())
    except Exception as e:
        print(f"[poll] {ip}:{port} unreachable: {e.__class__.__name__}")
    return name, out


def make_writer(args):
    """Return a function point_batch -> None. Lazy-imports influxdb_client so
    --dry-run works with zero extra deps installed."""
    if args.dry_run:
        def write(points):
            for p in points:
                print(f"[dry] ghost_truth,ghost={p['ghost']},ip={p['ip']},"
                      f"channel={p['channel']} value={p['value']:.4f}")
        return write

    from influxdb_client import InfluxDBClient, Point
    from influxdb_client.client.write_api import SYNCHRONOUS
    client = InfluxDBClient(url=args.url, token=args.token, org=args.org)
    wapi = client.write_api(write_options=SYNCHRONOUS)

    def write(points):
        pts = [
            Point("ghost_truth")
            .tag("ghost", p["ghost"]).tag("ip", p["ip"]).tag("channel", p["channel"])
            .field("value", p["value"])
            for p in points
        ]
        wapi.write(bucket=args.bucket, org=args.org, record=pts)
    return write


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--first-octet", type=int, default=2)
    ap.add_argument("--port", type=int, default=4841)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true", help="poll once then exit")
    ap.add_argument("--url", default=os.getenv("INFLUX_URL", "http://127.0.0.1:8086"))
    ap.add_argument("--token", default=os.getenv("INFLUX_TOKEN", "dev-token"))
    ap.add_argument("--org", default=os.getenv("INFLUX_ORG", "atlas-dcs"))
    ap.add_argument("--bucket", default=os.getenv("INFLUX_BUCKET", "srtm"))
    args = ap.parse_args()

    write = make_writer(args)
    eps = endpoints(args.first_octet, args.count, args.port)
    print(f"[poll] {len(eps)} endpoints, interval={args.interval}s, "
          f"{'DRY-RUN' if args.dry_run else 'writing to ' + args.url}")

    while True:
        t0 = time.time()
        results = await asyncio.gather(*(read_ghost(ip, p) for ip, p in eps))
        points = []
        for (ip, port), (name, vals) in zip(eps, results):
            for ch, v in vals.items():
                points.append({"ghost": name, "ip": ip, "channel": ch, "value": v})
        if points:
            write(points)
        print(f"[poll] wrote {len(points)} points from {len(eps)} ghosts "
              f"in {time.time()-t0:.2f}s")
        if args.once:
            break
        await asyncio.sleep(max(0, args.interval - (time.time() - t0)))


if __name__ == "__main__":
    asyncio.run(main())
