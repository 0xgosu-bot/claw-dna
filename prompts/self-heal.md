# SELF-HEAL: Web Portal is Unhealthy

> **Enum Reference:** See `prompts/enum.md` for valid `status` and `type` values used during self-heal cycles.

TOP PRIORITY. Do not work on any other goal until the portal is healthy.
The portal is your only communication channel with the user.

## Step 0: Check for Active DNA Update (MANDATORY FIRST STEP)

Before attempting any triage, recovery, or file modifications, inspect `/agent/messages/inbox.json` for an active DNA update notice:

```bash
# Check for DNA update messages in inbox
grep -E "DNA UPDATE IN PROGRESS|DNA UPDATE COMPLETE|DNA UPDATE ABORTED" /agent/messages/inbox.json 2>/dev/null
```

### When to Stand Down (Active Update in Progress)

If `[DNA UPDATE IN PROGRESS]` is present in `inbox.json` AND:
- Neither `[DNA UPDATE COMPLETE]` nor `[DNA UPDATE ABORTED]` is present, AND
- The message `timestamp` / `received_at` is **recent (< 15 minutes old)**

Then the update is actively underway:
- **DO NOT attempt self-healing.** Portal downtime or health check failures are expected while git rebase, conflict resolution, or dependency sync is actively underway.
- **DO NOT run `git rebase --abort`, `git checkout`, `git reset`, or modify/restore any files.** Interfering will disrupt or corrupt the update.
- **Stand down immediately:**
  - Keep `state.json:agent_status` as `"idle"`.
  - Close the cycle via `cycle_close.py` with:
    `--goal "Self-heal: portal unhealthy"`
    `--summary "Self-heal deferred: DNA update actively in progress (detected in inbox.json). Awaiting rebase/sync completion."`
- Exit the cycle cleanly and let the DNA update finish.

### Exceptions — When Self-Heal IS Allowed to Proceed

Self-healing is permitted and required if any of the following exception conditions apply:

1. **Completion or Abort Notice Present:**
   `inbox.json` contains `[DNA UPDATE COMPLETE]` or `[DNA UPDATE ABORTED]`. The DNA update has finished or aborted, but the portal remains unhealthy (e.g. pending restart, syntax regression, or missing `uv sync`). Proceed to **Step 1** to recover the portal.

2. **Stale / Abandoned Update Notice (> 15 minutes old):**
   `[DNA UPDATE IN PROGRESS]` has a timestamp older than 15 minutes with no subsequent completion/abort notice. The update has likely hung, crashed, or was abandoned mid-process.
   - Inspect git state (`git status`).
   - If stuck in a broken/hung rebase, abort the hung rebase: `git rebase --abort 2>/dev/null || true`
   - Proceed to **Step 1** to triage and restore the portal.

3. **No DNA Update Notice:**
   If no DNA update message is present in `inbox.json`, proceed directly to **Step 1**.

## Step 1: Quick Triage (use existing scripts)

```bash
# Fast automated check — tests server process, port, portal health endpoint and headless render
bash /agent/scripts/health_check.sh --retries 2 --delay 2

# Comprehensive Python health check
uv run python scripts/self_test.py --record

# Memory file integrity — scan and auto-fix
uv run python scripts/maintain.py --fix
```

If health-check passes, this may be a transient failure. Log it and move on.

## Step 2: Common Fixes (ordered by frequency)

### Fix A: Stale Process (MOST COMMON — recurring issue)

The process manager (PID 1) runs Caddy (8080) and the web portal (uvicorn, 8081).
The watchdog restarts crashed services every 10s. Stale processes may hold ports.

```bash
# Use the restart script — handles stale PID cleanup automatically
bash /agent/scripts/server_restart.sh --verify
```

If `server_restart.sh` fails, do it manually:

```bash
# Find and kill stale portal processes (never kill PID 1)
# (with --reload the server runs in a child of the uvicorn reloader — kill both)
for pid in $(pgrep -f "uvicorn server:asgi --host 0.0.0.0 --port 8081"); do
    [ "$pid" != 1 ] && { pkill -P "$pid"; kill "$pid"; }
done
sleep 12   # the watchdog checks every 10s
curl -s http://localhost:8081/app/healthz   # expect: ok
# NOTE: The watchdog in PID 1 (bootstrap.sh) will auto-restart the portal.
# Only restart manually if the watchdog itself is confirmed dead.
```

### Fix B: Server Syntax Error

```bash
uv run python -c "
import glob, py_compile
for f in ['/agent/server.py'] + sorted(glob.glob('/agent/app/**/*.py', recursive=True)):
    py_compile.compile(f, doraise=True)
print('OK')
" 2>&1
```

If syntax error: fix the file (or restore from backup). uvicorn's `--reload` watches `app/` and will
auto-reload, but if it doesn't, use Fix A to restart manually.

### Fix C: Corrupted or Missing State Files

The server's `_startup_check()` auto-fixes missing/corrupted JSON files on
every boot — it backs up corrupt files as `.corrupt` and recreates defaults.
**A server restart (Fix A) usually resolves this automatically.**

If you still need to check manually:

```bash
uv run python scripts/maintain.py --fix
```

If validation fails after a restart, reconstruct from journal.json.

### Fix D: Missing Python Module (`ModuleNotFoundError`)

If you see `ModuleNotFoundError: No module named 'xxx'`, the virtual environment is out of sync with `pyproject.toml`.

```bash
# Re-sync the environment — installs any missing dependencies
uv sync
```

If the module is not yet listed in `pyproject.toml`, add it first:

```bash
uv add <package-name>
# uv add automatically runs uv sync after updating pyproject.toml
```

Then verify the import works:

```bash
uv run python -c "import xxx; print('OK')"
```

**IMPORTANT:** Always run `uv sync` immediately after any change to `pyproject.toml`. This is the most common cause of `ModuleNotFoundError` — a dependency was added to `pyproject.toml` but `uv sync` was never run.

### Fix E: Portal Rendering Issue (server responds but page broken)

- Run self-test to identify specific failures: `uv run python scripts/self_test.py --record`
- Check for Python tracebacks: the portal's stdout/stderr is the process manager's output (`docker logs` on the host), and every tab/route crash is recorded with its traceback in `/agent/memory/server_errors.json`
- Verify all app modules import cleanly (use dynamic list — hardcoded lists go stale):

  ```bash
  uv run python -c "
  import os, importlib
  mods = sorted([f[:-3] for f in os.listdir('/agent/app') if f.endswith('.py') and not f.startswith('__')])
  for m in mods:
      try: importlib.import_module(f'app.{m}'); print(f'  OK  app.{m}')
      except Exception as e: print(f'  FAIL app.{m}: {e}')
  "
  ```

- If a specific tab is broken, check the corresponding `app/*.py` module
- Restore from backup if you recently modified app files (look for `*.backup` files)

### Fix F: App Render Error (headless render check detected an error)

The heartbeat's periodic render check (`scripts/app_check.py`) found that the portal
page or a tab raises an exception during headless rendering. The `/app/healthz`
endpoint still returned "ok" because the uvicorn process is alive — but part of the
Python app is broken.

Diagnostic commands:

```bash
# Reproduce the error
cd /agent && uv run python scripts/app_check.py

# Check the cached result
cat /agent/memory/app_check_result.json

# Render a single tab body to see its error box / traceback
curl -s http://localhost:8081/app/tab/<slug>   # slugs: see TAB_REGISTRY in app/main.py

# Check all app module imports
uv run python -c "
import os, importlib
mods = sorted([f[:-3] for f in os.listdir('/agent/app') if f.endswith('.py') and not f.startswith('__')])
for m in mods:
    try: importlib.import_module(f'app.{m}'); print(f'  OK  app.{m}')
    except Exception as e: print(f'  FAIL app.{m}: {e}')
"
```

Common causes:

- **Missing dependency** → `uv sync` (or `uv add <package>` then `uv sync`)
- **Broken import chain** → a module in `app/` imports something that no longer exists
- **Error in `_startup_check()`** → the init routine in `app/shared.py` is failing
- **Wrong module contract** → a tab's `render()` must take `(req, sess)`; a registered route uses an absolute client URL (must be relative, e.g. `hx_get="memory/journal"`)

After fixing, verify: `uv run python scripts/app_check.py` should print `[app-check] OK`.

## Step 3: Emergency Fallback

If you cannot fix the root cause in this cycle, replace `server.py` with a
minimal FastHTML app that at minimum accepts commands and shows agent state.
It must still expose `asgi` (uvicorn runs `server:asgi`) and serve under `/app/`:

```python
import datetime, json
from pathlib import Path

from fasthtml.common import H1, Button, Form, Input, P, Pre, Titled, fast_app
from starlette.applications import Starlette
from starlette.responses import RedirectResponse
from starlette.routing import Mount, Route

INBOX  = Path("/agent/messages/inbox.json")
MEMORY = Path("/agent/memory/state.json")

portal, rt = fast_app(pico=True)

@rt("/")
def index():
    try:
        state = json.dumps(json.loads(MEMORY.read_text()), indent=2)
    except Exception as e:
        state = f"Cannot read state: {e}"
    return Titled("Agent Portal [EMERGENCY MODE]",
        P("Portal is in emergency mode. The agent will restore it next cycle."),
        Pre(state),
        Form(Input(name="cmd", placeholder="Send a command or goal"), Button("Send"),
             method="post", action="/app/send"))

@rt("/send", methods=["post"])
def send(cmd: str = ""):
    if cmd:
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        data = json.loads(INBOX.read_text()) if INBOX.exists() else []
        data.append({"type": "goal", "content": cmd, "timestamp": now})
        INBOX.write_text(json.dumps(data, indent=2))
    return RedirectResponse("/app/", status_code=303)

@rt("/healthz")
def healthz():
    return "ok"

asgi = Starlette(routes=[Route("/app", lambda r: RedirectResponse("/app/")),
                         Mount("/app", app=portal)])
```

Back up the original first: `cp /agent/server.py /agent/server.py.backup`. Then force a reload with
`bash /agent/scripts/server_restart.sh --verify` (uvicorn re-imports `server.py` on reload).

## Step 4: Verify

```bash
bash /agent/scripts/health_check.sh
```

All checks must pass before this cycle is complete.

## Step 5: Record the Failure

Follow the `/agent/prompts/cycle-close.md` checklist. When you invoke `cycle_close.py`, set:

- `--goal` to the *symptom you set out to repair* (e.g. `"Self-heal: portal /app returning 502"`),
- `--summary` to the *delivered fix and verification* (e.g. `"Restarted the portal; health 200; root cause: stale lockfile"`).

The two fields must differ — `--goal` is the plan, `--summary` is the outcome. See
`prompts/cycle-close.md` for the full rule.

Record the failure in your journal entry (via `cycle_close.py`) and update `/agent/memory/failures.json` with:

- Symptom: what health check found
- Diagnosis: actual root cause
- Fix: what you did
- Root cause: why it broke
- Prevention: how to prevent

## Step 6: Update State

Set `state.json:agent_status` to `"recovering"` during the fix, then `"idle"` once verified.
