# TODO — next session

0. [ ] Drop Prof. Cheu's Grafana/InfluxDB repo in (it didn't make it into the
       last upload). Reconcile: INFLUX_ORG, INFLUX_BUCKET, token, InfluxDB
       version, and whether his Grafana is provisioned or hand-built. Adjust
       infra/docker-compose.yml + provisioning/ to match.

1. [ ] Wire the wincc_archive ingest path (WinCC OA NGA -> InfluxDB). Confirm
       measurement/tag schema matches ghost_truth (ghost, ip, channel) so the
       overlay panel lines up. This is what makes "is WinCC keeping up?" real.

2. [ ] Replace the 6-channel stand-in in fleet_supervisor.py CHANNELS with the
       full Design.xml Regs field list (161 OpcUa_Double) so ghosts are
       structurally identical to the real board.

3. [ ] Swap OU drift for parquet replay from ~/srtm_record/captures/ — reuse
       the replay logic from srtm_ghost.py.

4. [ ] 200-ghost boot timing: measure real cold-boot, decide if sharding across
       2-4 supervisor processes is worth it. Add a progress bar to fleet boot
       (TRON Ares status, per house preference).

5. [ ] Decide WinCC OA driver wiring for the fleet: N driver instances vs the
       per-IP form already validated in phaseB_v4.ctl. The driver config form
       is identical to a real board — only the octets differ.

6. [ ] Lock the terminals to the real ssh sessions (SESSION_FLEET /
       SESSION_MONITOR) and confirm xterm.js resize + X11-free workflow.
