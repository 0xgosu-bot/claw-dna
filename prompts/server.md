# Agent Web Portal — Architecture Reference

> **Enum Reference:** See `prompts/enum.md` for all enum values (agent status, message types, etc.) used in the portal.

## Multi-Service Gateway (v1)

```
User Browser → localhost:8080 (Caddy Gateway)
                  ├── /              → /agent/web/index.html (home page)
                  ├── /web/*         → /agent/web/* (static files from /agent/web/)
                  ├── /_/*           → /* (file browser)
                  ├── /webhook/*     → localhost:8082 (webhook receiver)
                  └── /app/*         → localhost:8081 (web portal, mounted at /app/)

bootstrap.sh (PID 1) — process manager with watchdog
  ├── caddy run (port 8080, admin API on 2019)
  └── uv run uvicorn server:asgi --host 0.0.0.0 --port 8081 --reload --reload-dir /agent/app (port 8081)
```

| Service | Port | URL Path | Notes |
|---------|------|----------|-------|
| Caddy | 8080 | `/` (home), `/web/*`, `/_/*`, `/app/*` | Gateway, admin API on 2019 |
| Portal (uvicorn) | 8081 | `/app/` (via Caddy) | Hot-reload (`--reload`), app mounted at `/app/` |

**Caddy admin API:** `http://localhost:2019/config/` (JSON API for dynamic route configuration, internal only)
**Gateway config:** `/agent/Caddyfile`

## Web Portal

**Entry point:** `server.py` (exposes `asgi`, a thin shim over `app/main.py`)
**Framework:** FastHTML (Starlette + HTMX), served by uvicorn; charts via self-hosted ApexCharts
**Hot-reload:** uvicorn `--reload --reload-dir /agent/app` — any `.py` change under `app/` reloads the server
**Port:** `8081` (set by the uvicorn command in `bootstrap.sh`)
**Health check:** `GET http://localhost:8081/app/healthz` → returns `"ok"` when ready
**Render check:** `uv run python scripts/app_check.py` renders the full page + every tab headlessly (exit 0 = OK)
**Development rules:** `.claude/rules/portal-app.md` (module contract, relative URLs, data-loading rules)

### File Layout

```
server.py          — uvicorn entry point (`server:asgi`), re-exports app/main.py
Caddyfile          — Caddy gateway configuration
app/
  __init__.py      — Package marker
  main.py          — Portal shell: tab registry, layout (sidebar | header + tab | drawer), crash isolation, /app mount, /app/healthz
  ui.py            — UI component kit (text/alerts, layout, inputs, tables, metrics, cards, pills, ApexCharts helpers)
  static/          — style.css (design tokens + components), app.js (tabs, drawer, nav helpers), apexcharts.min.js
  first_run.py     — First-run setup screen (shown while cycle_number == 0)
  shared.py        — Path constants + _write_json_atomic + _startup_check + AtomicJSON
  chat.py          — Chat interface (drawer pane, persistent async Claude SDK)
  glance.py        — Quick Glance dashboard (drawer pane, Goals/Inbox/Outbox summary)
  commands_tab.py  — Command Center tab (PROTECTED — do NOT modify)
  memory_tab.py    — Memory tab (journal, logs, goals, memory files, search)
  system_tab.py    — System tab (health, diagnostics, scripts)
  services_tab.py  — Services & Cron tab (service management, scheduled tasks)
  overview_tab.py  — Overview tab (activity, goal stats, evolution balance)
  agents_tab.py    — Agents tab (per-agent chat history, inbox, config, send-message + clear-chat/clear-session)
  workspace_tab.py — Workspace tab (file upload, Caddy file browser)
  credential_tab.py — Credentials tab (KeePass database management)
  emails_tab.py    — Email tab (Google Workspace OAuth setup)
  data/            — Data loading package (mtime-based caching + write operations)
    __init__.py    — Re-exports all public functions for backward compatibility
    _cache.py      — Cache infrastructure (TTL cache, mtime decorators, auto-registration)
    _helpers.py    — Internal helpers (_read_json_safe)
    state.py       — load_state, load_services, load_services_full
    goal.py        — load_goals, load_goal_stats
    cycle.py       — load_cycles, load_cycle_velocity, load_cycle_logs, load_cycle_log_content, load_balance, load_activity
    journal.py     — load_journal (merged journal + archive, paginated)
    message.py     — load_inbox, load_outbox, load_outbox_history, load_history
    log.py         — load_logs, load_log_detail
    memory.py      — load_memory_files, read_memory_file
    workspace.py   — load_workspace_files, read_workspace_file
    system.py      — load_errors, load_system_info, load_validate, load_plugins, load_scheduled_tasks
    script.py      — load_scripts
    search.py      — search (full-text across all sources)
    suggest.py     — load_suggest (ranked action suggestions)
    write.py       — All write operations (14 functions)
```

### Layout & Always-Mounted Sections

The page is a three-column shell built in `app/main.py`: a **sidebar** (brand, grouped tab navigation, live
status card), the **main column** (topbar, KPI header strip, active tab body in `#tab-body`) and a collapsible
**drawer** on the right. Two modules are always mounted in the drawer, regardless of which tab is selected
(toggle with the 💬 Chat / ⚡ Glance buttons; open/closed state persists in the browser):

1. **Quick Glance** (`app/glance.py`) — compact Goals/Inbox/Outbox summary with unified timeline (last 10 items, filterable)
2. **Chat** (`app/chat.py`) — persistent async chat interface using `claude-agent-sdk` with streaming, session resume, and cost tracking

### Tab Registry (TAB_REGISTRY in app/main.py)

8 tabs in 2 groups. Each entry is `(label, module name under app/, display_name, group, slug)`. The sidebar
lists tabs under their group heading; clicking one swaps the main column via HTMX (`nav?tab=<slug>`) and
pushes `?tab=<slug>` to the URL so tabs are bookmarkable. `GET /app/tab/<slug>` returns just a tab body.

| Label | Module | Group |
|-------|--------|-------|
| Command Center | commands_tab | Agent Console |
| Memory | memory_tab | Agent Console |
| Overview | overview_tab | Agent Console |
| Agents | agents_tab | Agent Console |
| Workspace | workspace_tab | Core |
| Credentials | credential_tab | Core |
| Email | emails_tab | Core |
| System | system_tab | Core |
| Services & Cron | services_tab | Core |

The **Agents** tab surfaces every entry in `memory/agents.json` (internal + external). Per-agent it shows: chat history (or for external agents, a synthesized inbox+outbox transcript), live + archived inbox traffic, raw config, and operator actions (send-message, clear-chat, clear-session). All actions go through `services.shared.set_agent_control_flag` / `write_to_inbox`, the same code paths as `scripts/interact_with_agent.py`.

### Header Metrics

KPI strip rendered by `render_header_strip()` in `app/main.py` (re-fetched every 60s via HTMX):

| Metric | Source | Notes |
|--------|--------|-------|
| Status | `state.json` → `agent_status` | Color-coded pill (idle=yellow, running=green, healing=red, bootstrapping=blue, awaiting_first_heartbeat=white) |
| Cycle | `state.json` → `cycle_number` | Current cycle number |
| Heartbeat | `state.json` → `last_heartbeat` | Freshness icon from `heartbeat_freshness()` in `app/shared.py` |
| Velocity | `load_cycle_velocity()` | Cycles per hour (rolling last 10 completed) |
| Services | `load_services()` | Running/total count with status icon |
| Current Goal | `state.json` → `current_goal` | Truncated to 80 chars with tooltip |
| Portal Health | `load_errors()` | 24h error count with severity icon |

### Auto-Refresh

There is no full-page refresh. Regions refresh themselves with HTMX polling:

- Header KPI strip and sidebar status card: every **60 seconds**
- Panels built with `ui.fragment(url, every=N)` re-fetch their own content every N seconds
- Chat: while a reply is streaming, the chat pane polls its stream route (~1s) and stops when the turn ends

A refresh never clobbers a field the user is typing into (`app/static/app.js` skips the swap).

### First-Run Setup

When `cycle_number == 0`, the portal shows a setup screen instead of the main UI:

1. **Goal input:** Text area + timezone selector (from `zoneinfo.available_timezones()`)
2. **On submit:** Calls `write_first_goal()`, `save_portal_config("timezone", tz)`, and `trigger_bootstrap_heartbeat()`
3. **Progress:** Tracks via the per-browser `ui.state(sess)["bootstrap_triggered"]` (or an existing goal), polls `first-run/poll` every 60s and reloads into the full portal once `cycle_number > 0`

### Key Paths

Defined in `app/shared.py`:

| Constant               | Value                                | Purpose                          |
|------------------------|--------------------------------------|----------------------------------|
| `AGENT_DIR`            | `/agent` (env `AGENT_DIR` overrides, e.g. for a sandboxed test copy) | Root agent directory |
| `MEMORY_DIR`           | `/agent/memory`                      | State, journal, capabilities     |
| `LOGS_DIR`             | `/agent/memory/logs`                 | Cycle and service logs           |
| `MESSAGES_DIR`         | `/agent/messages`                    | Inbox/outbox message queues      |
| `SCRIPTS_DIR`          | `/agent/scripts`                     | Utility scripts (.py, .sh)       |
| `GOALS_PATH`           | `/agent/memory/goal.json`            | Persistent goal tracker          |
| `PORTAL_AUDIT_LOG_PATH`| `/agent/memory/logs/portal_commands.log` | Append-only JSONL audit log of portal form submissions |
| `ERROR_LOG_PATH`       | `/agent/memory/server_errors.json`   | Server error log (last 20)       |
| `CHAT_HISTORY_PATH`    | `/agent/memory/chat/main/chat_history.json` | Portal chat history (max 200) — internal agents use the same `/agent/memory/chat/<name>/` layout |
| `PORTAL_CONFIG_PATH`   | `/agent/memory/portal_config.json`   | Portal settings (timezone, etc.) |
| `AGENT_CREDENTIALS_PATH` | `/home/agent/.claude/.credentials.json` | Claude SDK credentials       |

### Data Layer (`app/data/`)

A package of data modules. All public functions are re-exported from `app/data/__init__.py` for backward compatibility (`from app.data import load_state` works unchanged).

Most data loading uses **mtime-based caching** (re-reads only when the source file changes). Only `load_system_info()` retains `@_cache(ttl=60)` — it reads OS resources with no file mtime to track. Write actions call `_cache_clear_all()` to bust stale cache after mutations. Use only the decorators in `_cache.py` (see `.claude/rules/portal-app.md`).

#### Cache Infrastructure (`app/data/_cache.py`)

| Component | Purpose |
|-----------|---------|
| `_TTLCache` | Thread-safe TTL cache using atomic `dict.get()` to avoid cachetools TOCTOU race |
| `@_mfile_cache(path_fn, default_fn)` | Decorator: mtime-based cache for single-file JSON loaders |
| `@_mmfile_cache([path_fns])` | Decorator: mtime-based cache for multi-file derived loaders |
| `@_cache(ttl=seconds)` | Decorator: atomic TTL cache (optimized key strategy for no-arg calls) |
| `_register_cache()` | Create and register a hand-rolled cache dict, auto-cleared by `_cache_clear_all()` |
| `_MFILE_CACHES` | Registry of mtime-cache dicts (populated by decorators at decoration time) |
| `_HAND_CACHES` | Registry of hand-rolled cache dicts (populated by `_register_cache()`) |
| `_cache_clear_all()` | Clears `_GLOBAL_CACHE` + all `_MFILE_CACHES` + all `_HAND_CACHES` |

#### Read Functions — mtime-based (invalidate on file change)

| Function | Module | Source |
|----------|--------|--------|
| `load_state()` | `state.py` | `state.json` |
| `load_services()` | `state.py` | `state.json` mtime + 5s monotonic bucket (PID liveness) |
| `load_services_full()` | `state.py` | `state.json` + `services.json` |
| `load_goals()` | `goal.py` | `goal.json` |
| `load_cycles()` | `cycle.py` | `cycles.json` |
| `load_cycle_logs()` | `cycle.py` | cycle log dir mtime |
| `load_cycle_log_content(num)` | `cycle.py` | per-file mtime (write-once after cycle ends) |
| `load_inbox()` | `message.py` | `inbox.json` |
| `load_outbox()` | `message.py` | `outbox.json` |
| `load_outbox_history()` | `message.py` | `outbox_history.json` |
| `load_journal(limit, offset)` | `journal.py` | `journal.json` + `journal_archive.json` (both mtimes) |
| `load_errors()` | `system.py` | `server_errors.json` |
| `load_validate()` | `system.py` | 6 memory files + 30s heartbeat bucket |
| `load_plugins()` | `system.py` | `.claude/settings.json` |
| `load_scheduled_tasks()` | `system.py` | `scheduled_tasks.json` |
| `load_logs()` | `log.py` | `bash-*.json` in LOGS_DIR + 30s PID bucket for running jobs |
| `load_log_detail(num)` | `log.py` | `bash-N.json` + stdout/stderr mtimes |
| `load_scripts()` | `script.py` | `SCRIPTS_DIR` dir mtime |
| `load_memory_files()` | `memory.py` | `MEMORY_DIR` dir mtime |
| `read_memory_file(filename)` | `memory.py` | per-file mtime |
| `load_workspace_files()` | `workspace.py` | workspace dir mtime |
| `read_workspace_file(path)` | `workspace.py` | per-file mtime |
| `search(query)` | `search.py` | multi-file mtime tuple (journal, archive, goals, cycles, history) |
| `load_suggest()` | `suggest.py` | multi-file mtimes + workspace dir + date bucket |

#### Read Functions — TTL-based (OS resources; no source file to mtime-check)

| Function | Module | TTL | Notes |
|----------|--------|-----|-------|
| `load_system_info()` | `system.py` | 60s | `/proc/meminfo`, `/proc/uptime`, `shutil.disk_usage`, `os.getloadavg()` |

#### Read Functions — multi-file derived (use `@_mmfile_cache`)

| Function | Module | Cache Key |
|----------|--------|-----------|
| `load_cycle_velocity()` | `cycle.py` | `cycles.json` mtime |
| `load_goal_stats()` | `goal.py` | `goal.json` + `cycles.json` mtimes |
| `load_activity()` | `cycle.py` | `inbox_history.json` + `cycles.json` mtimes |
| `load_balance()` | `cycle.py` | `cycles.json` + `journal.json` + `evolution_weights.json` mtimes (hand-rolled `_register_cache`) |

#### Write Actions (`app/data/write.py`)

All write functions call `_cache_clear_all()` after mutation.

| Function | Purpose |
|----------|---------|
| `save_portal_config(key, value)` | Update a single key in `portal_config.json` (AtomicJSON) |
| `queue_to_inbox(content, cmd_type, timestamp, priority)` | Append to `inbox.json` + JSONL audit-log line to `logs/portal_commands.log` (AtomicJSON, priority 1-5) |
| `run_script(script_name, args)` | Execute whitelisted script (30s timeout, 20KB stdout cap) |
| `write_first_goal(content, timestamp)` | Write first goal to `goal.json` on bootstrap (no-op if exists) |
| `trigger_bootstrap_heartbeat()` | Fire `heartbeat.sh` in background for bootstrap cycle |
| `update_goal_status(goal_index, new_status)` | Update goal status by index (AtomicJSON) |
| `delete_inbox_item(item_index)` | Delete single inbox item by index (AtomicJSON) |
| `clear_outbox()` | Archive outbox to `outbox_history.json` (dedup by timestamp), then clear |
| `remove_service(name)` | Stop (if running) and remove a service via `service_manager.py` |
| `stop_service(name)` | Stop running service via `service_manager.py` (15s timeout) |
| `start_service(name)` | Restart dead service using saved command from `services.json` |
| `create_scheduled_task(task_data)` | Add new scheduled task to `scheduled_tasks.json` (AtomicJSON) |
| `update_scheduled_task(task_id, updates)` | Update fields of existing scheduled task |
| `delete_scheduled_task(task_id)` | Delete scheduled task by ID |

### Startup Check (`app/shared.py`)

`_startup_check()` runs once per server process, from the portal's startup event in `app/main.py`:

1. Creates missing critical directories
2. Creates or repairs critical JSON files (backs up corrupt as `.corrupt`)
3. Removes stale `.tmp` files older than 30 seconds

### Atomic Writes

All JSON mutations use `_write_json_atomic()` from `app/shared.py` — writes to a temp file then `os.replace()`. For concurrent read-modify-write operations, `AtomicJSON` context manager provides exclusive file locking via `fcntl.flock`.

### Tab Crash Isolation

`safe_render(module_name, display, req, sess)` in `app/main.py` wraps every module's import and `render()` call (drawer panes and all tabs) in a try/except so one broken section cannot crash the portal. An exception handler does the same for every action/fragment route a module registers. Errors are:

- Displayed inline (user sees an error box in that section/tab only; the rest of the page works)
- Logged to `server_errors.json` (agent detects on next cycle, last 20 kept)
- Detected headlessly by `scripts/app_check.py` (any error box ⇒ exit 1 ⇒ heartbeat `heal:app_error`)

### Critical Files & Defaults

| File | Default |
|------|---------|
| `state.json` | `{cycle_number: 0, agent_status: "idle", current_goal: null, last_cycle_summary: null, last_heartbeat: null, last_cycle_run: null, services: {}}` |
| `cycles.json` | `[]` |
| `goal.json` | `[]` |
| `server_errors.json` | `[]` |
| `inbox.json` | `[]` |
| `outbox.json` | `[]` |
| `journal.json` | `[]` |

### Adding a New Tab (quick reference)

1. Create `app/<module_name>.py` with `render(req, sess)` (and optionally `register(rt)` for routes under `/<slug>/…`)
2. Add one entry to `TAB_REGISTRY` in `app/main.py`: `("🧩 Label", "<module_name>", "Display Name", "Group", "<slug>")`
   - Use an existing group name (e.g. `"Agent Console"`) to place the tab alongside others in that group
   - Use a new group name to create a new sidebar section
3. Verify: `curl -s http://localhost:8081/app/healthz` → `ok`, `curl -s http://localhost:8081/app/tab/<slug>` renders without an error box, and `uv run python scripts/app_check.py` exits 0

No other changes needed — the shell imports every registry module at startup and builds the navigation automatically.

### Data Display Indicator Labels

All data displayed on the portal **must** include a clear indicator label when the data is not live/real. This helps users immediately understand the nature of the data they are viewing.

| Data Type | Required Label | Example |
|-----------|---------------|---------|
| Simulation data | **(Simulation)** | "Cycle Velocity (Simulation)" |
| Placeholder data | **(Placeholder)** | "Goals (Placeholder)" |
| Sample/example data | **(Sample)** | "Activity Log (Sample)" |
| Mock data | **(Mock)** | "System Info (Mock)" |
| Cached/stale data | **(Cached)** | "Services (Cached)" |
| Estimated/projected data | **(Estimated)** | "Balance (Estimated)" |

**Rules:**

- The indicator label must appear **inline** with or immediately adjacent to the data display (e.g., in the section header, metric label, or chart title) — not hidden in a tooltip or footnote.
- Use `ui.caption(...)` or parenthetical text in the `ui.metric` / `ui.section` / chart title to show the indicator.
- When the data source transitions from non-real to real data, the indicator label must be removed automatically.
- Never display synthetic data without an indicator — users must always know what they are looking at.
