---
paths:
  - "server.py"
  - "app/*.py"
  - "app/**/*.py"
  - "app/static/*"
---

# Web Portal (FastHTML) Development Rules

The portal is a FastHTML + HTMX app served by uvicorn on port 8081 and mounted at `/app/`
(`server.py` → `app/main.py`). uvicorn runs with `--reload --reload-dir /agent/app`, so any `.py`
change under `app/` hot-reloads the portal; a broken module shows an inline error box for that tab only.

- Always validate python syntax after editing with `uv run python -m py_compile <file.py>`, then run
  `uv run python scripts/app_check.py` (renders the full page + every tab headlessly; exit 0 = OK).
- The following tabs are core functionalities and MUST not be removed. Always keep them at the top of
  `TAB_REGISTRY` in `app/main.py`:
  ```
  TAB_REGISTRY = [
      # Agent Console — operational tools
      ("🎛️ Command Center", "commands_tab", "Command Center", "Agent Console", "commands"),
      ("📓 Memory", "memory_tab", "Memory", "Agent Console", "memory"),
      ("🔭 Overview", "overview_tab", "Overview", "Agent Console", "overview"),
      ("🤖 Agents", "agents_tab", "Agents", "Agent Console", "agents"),
      # Core — file / credential / email / system management
      ("📁 Workspace", "workspace_tab", "Workspace", "Core", "workspace"),
      ("🔑 Credentials", "credential_tab", "Credentials", "Core", "credentials"),
      ("📧 Email", "emails_tab", "Email", "Core", "email"),
      ("⚙️ System", "system_tab", "System", "Core", "system"),
      ("🔧 Services & Cron", "services_tab", "Services & Cron", "Core", "services"),
  ]
  ```
  Entry = (label, module under `app/`, display name, group, URL slug). Chat and Quick Glance are
  always-mounted drawer panes (`TOP_SECTIONS`), not registry tabs.

## Module Contract

- A tab module `app/<name>.py` exposes `render(req, sess) -> FT` (required) and optionally
  `register(rt)` to add routes. Route paths are namespaced by the tab slug:
  `@rt("/memory/journal")`, `@rt("/chat/send", methods=["post"])`.
- **Client URLs are always relative** (the page sets `<base href="/app/">`):
  `hx_get="memory/journal"`, never `"/memory/journal"`.
- Build UI with the kit in `app/ui.py` (`section`, `card`, `kpis`/`metric`, `dataframe`, `expander`,
  `tabs`, `fragment`, `pill`, `empty`, form inputs, `btn`/`submit`, `toast`, chart helpers).
  Tab-specific CSS goes in a `Style(...)` scoped under the module's root element id.
- Colours come from CSS tokens in `app/static/style.css` (`var(--success)`, `--warning`, `--danger`,
  `--info`, `--primary`, `--muted`, …). Do not hard-code hex colours.
- Charts use the ApexCharts helpers in `app/ui.py` (`line_chart`, `bar_chart`, `area_chart`,
  `donut_chart`, `heatmap_chart`, `sparkline`, …) — no hand-drawn SVG.
- Per-browser state: `ui.state(sess)` (server-side dict keyed by the session cookie).
- Auto-refresh: `ui.fragment(url, every=N)`; expensive panels load lazily via `ui.fragment(url)` or
  `ui.lazy_expander`. Destructive actions use `hx_confirm=...`.
- Never import from `app/main.py` in a tab module (circular import); the shell imports the tabs.

## Data Loading Rules

- **NEVER** load data directly inside a portal page file (`server.py`, `app/*.py`). This includes:
  - Reading local files (e.g. `open(...)`, `json.load(...)`, `pd.read_csv(...)`)
  - Making API calls (e.g. `requests.get(...)`, `httpx.get(...)`)
  - Calling any 3rd-party library or SDK (e.g. `boto3`, `openai`, `anthropic`, database clients)
- All data operations **MUST** be implemented as functions in a dedicated Python file under `app/data/`.
  - Example: `app/data/goal.py`, `app/data/metrics.py`, `app/data/agents.py`
- All data loading functions inside `app/data/` **MUST** use a cache decorator from
  `app/data/_cache.py` to avoid redundant I/O and keep the portal fast:
  - Use `@_mfile_cache` for single-file caching (invalidated when the file changes).
  - Use `@_mmfile_cache` for multi-file caching (invalidated when any of the watched files change).
  - If neither applies, use `@_cache(ttl=N)`.
- Write operations call `_cache_clear_all()` after mutating data so the next render is fresh.
- Use the path constants in `app/shared.py` (`AGENT_DIR`, `MEMORY_DIR`, …) instead of hard-coded
  `/agent/...` paths (they honour the `AGENT_DIR` env override used for sandboxed testing).

## 3rd-Party Platform Dashboards

- **Always prefer locally-collected data** when building dashboards that display data from 3rd-party platforms (e.g. GitHub, Google, PostHog, Slack, Linear, Stripe, etc.).
  - Many platforms enforce strict API rate limits. Fetching data in real-time during portal rendering causes slow load times, spinner-heavy UIs, and hard-to-diagnose failures — all of which degrade the user experience.
- **Do not fetch from 3rd-party APIs at render time.** If the data you need already exists in a local file (metrics snapshot, event log, exported JSON/CSV, etc.), read that file instead.
- **Pattern for new data sources that must be fetched:**
  1. Create a standalone fetch script under `scripts/` (e.g. `scripts/fetch_github_stats.py`) that calls the external API and saves the result to a local file (e.g. `memory/metrics/github_stats.json`).
  2. Expose the data to the portal through a cached function in `app/data/` that reads the local file.
  3. Schedule the fetch script to run daily using the `scheduler` skill so the local data stays fresh without any real-time API calls from the portal.
- **Example flow:**
  ```
  scripts/fetch_github_stats.py   ← fetches GitHub API → writes memory/metrics/github_stats.json
  app/data/github.py              ← @_mfile_cache reads memory/metrics/github_stats.json
  app/overview_tab.py             ← calls app/data/github.py functions only
  Scheduled daily via scheduler skill
  ```
