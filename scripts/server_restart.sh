#!/bin/bash
set -euo pipefail
# server_restart.sh — Trigger a portal hot-reload
#
# The portal (uvicorn, managed by bootstrap.sh) runs with --reload and watches
# .py files under /agent/app, reloading automatically when they change.
# Touching app/main.py (the portal shell) is the standard way to force a reload.
#
# Usage: ./server_restart.sh [--verify]

VERIFY=false
[ "$1" = "--verify" ] && VERIFY=true

echo "=== Server Reload ==="
echo "Timestamp: $(date -Iseconds)"

# Trigger a hot-reload by touching the portal shell (watched by uvicorn --reload)
echo "Triggering portal hot-reload (touching app/main.py)..."
touch /agent/app/main.py
sleep 3  # uvicorn typically reloads within 1-3 seconds

if $VERIFY; then
  echo ""
  echo "--- Verification ---"
  HEALTH=$(curl -s --max-time 5 http://localhost:8081/app/healthz 2>/dev/null || echo "")
  if [ "$HEALTH" = "ok" ]; then
    echo "Health check: OK"
  else
    echo "Health check: FAILED (got: '$HEALTH')"
    exit 1
  fi
fi

echo ""
echo "Server reload complete."
