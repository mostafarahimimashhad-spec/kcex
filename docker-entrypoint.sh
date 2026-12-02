#!/bin/sh
set -eu

mkdir -p /app/data

# One-time migration: seed the persistent volume with the repository's
# existing state file, but never overwrite an already persisted state.
if [ ! -f /app/data/state.json ] && [ -f /app/state.json ]; then
  cp /app/state.json /app/data/state.json
  echo "Initialized persistent state from bundled state.json"
fi

exec python -u worker.py
