#!/usr/bin/env bash
# Convenience launcher. Run from repo root on bigmem3.
set -euo pipefail
export FLEET_COUNT="${FLEET_COUNT:-5}"
export FLEET_FIRST_OCTET="${FLEET_FIRST_OCTET:-2}"
export FLEET_PORT="${FLEET_PORT:-4841}"
# To pin the locked terminals to the real workflow, uncomment:
# export SESSION_FLEET="ssh naherlin@eepp-bigmem3.physics.arizona.edu"
# export SESSION_MONITOR="ssh monitor@eepp-bigmem3.physics.arizona.edu"
cd webapp && exec python3 app.py
