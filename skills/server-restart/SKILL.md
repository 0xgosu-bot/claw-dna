---
name: server-restart
description: Trigger a portal hot-reload by touching app/main.py, causing uvicorn's --reload file-watcher to restart the portal worker without restarting the process manager. Use after editing portal code to apply changes, when the portal is stale or showing old UI, or with --verify to confirm the portal responds after reload.
---

# server-restart

**Path:** `scripts/server_restart.sh`

Triggers uvicorn's automatic file-watch reload (`--reload --reload-dir /agent/app`) by `touch`ing `app/main.py`. The worker re-imports `server.py` and every tab module. Much faster than a full process restart — a second or two of downtime.

## Arguments

| Flag | Description |
|------|-------------|
| _(none)_ | Touch app/main.py to trigger reload |
| `--verify` | Check `http://localhost:8081/app/healthz` after the reload to confirm the portal is responding |

## Examples

```bash
# Trigger a hot reload
bash scripts/server_restart.sh

# Reload and verify portal is up
bash scripts/server_restart.sh --verify
```
