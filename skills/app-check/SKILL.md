---
name: app-check
description: Headless portal render check — imports the FastHTML portal in-process and renders the full page plus every tab with Starlette's TestClient. Catches syntax errors, missing imports, and runtime exceptions that the /app/healthz endpoint misses. Use when the portal behaves unexpectedly after code changes, when you want to verify the portal loads without errors before restarting, or when debugging a blank/broken portal screen.
---

# app-check

**Path:** `scripts/app_check.py`

Imports `server.py` → `app/main.py` in-process and requests `/app/healthz`, `/app/` and `/app/tab/<slug>` for every entry in `TAB_REGISTRY`, plus every lazily loaded fragment they reference (`hx-get` with a `load` trigger or a lazy expander; `chat/*` and `email/*` are skipped). Any module import failure, non-200 response or inline crash box (`<div class="tab-error"`) counts as a failure; `-v` lists the fragments fetched. Detects errors the HTTP health endpoint cannot catch.

## Arguments

| Flag | Description |
|------|-------------|
| _(none)_ | Run the headless render check and print result |
| `--json` | Also write the result to `memory/app_check_result.json` (read by heartbeat.sh) |

**Exit codes:** `0` = OK, `1` = FAIL, `2` = TIMEOUT (30s), `3` = render check unavailable (FastHTML/Starlette not importable)

## Examples

```bash
# Check if the portal renders cleanly
uv run python scripts/app_check.py

# JSON output for scripting
uv run python scripts/app_check.py --json
```
