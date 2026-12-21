"""Tab: System — health, metrics collector, token usage, run-script, tab errors,
validation, memory files, scripts, cycle logs.

Layout: System Health renders inline (cheap /proc reads); every other panel
loads as an HTMX fragment from ``system/sec/<key>`` so a slow or failing
panel never blocks or breaks the rest of the tab.

Routes (slug "system"):
    GET  /system/sec/{key}            → one panel body
    GET  /system/run-script/args      → argument controls for the chosen script
    POST /system/run-script           → run the script, return output
    GET  /system/errors/download      → server_errors.json as a download
    POST /system/errors/clear         → empty server_errors.json (hx-confirm)
    POST /system/validation/run       → clear validation cache, re-render panel
    GET  /system/cycle-log            → selected cycle log viewer
    GET  /system/cycle-log/download   → cycle-N.log as a download
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from fasthtml.common import Code, Div, Form, Span, Strong, Style
from starlette.responses import Response

from app import ui
from app.data import (
    load_cycle_logs,
    load_errors,
    load_scripts,
    load_system_info,
    load_validate,
    run_script,
)
from app.data.system_tab_data import (
    MEMORY_FILE_LABELS,
    clear_tab_errors,
    read_cycle_log_head,
)
from app.shared import LOGS_DIR, MEMORY_DIR, SCRIPTS_DIR, parse_dt

_CATEGORY_ORDER = [
    "Cycle Management",
    "Memory",
    "Diagnostics",
    "Services",
    "Other",
]

_CATEGORY_ICONS = {
    "Cycle Management": "🔄",
    "Memory": "🗄️",
    "Diagnostics": "🩺",
    "Services": "⚙️",
    "Other": "📦",
}

# ── Script argument definitions for Run Script UI ─────────
# "type": "select" → selectbox for mutually exclusive actions/subcommands
# dict with "flag" only → checkbox (boolean flag)
# dict with "flag" + "placeholder" → text input (value argument)
_SCRIPT_ARGS: dict[str, list] = {
    # Cycle Management
    "cycle_start.py": [
        {"flag": "--short", "help": "One-liner summary only"},
        {"flag": "--json", "help": "Machine-readable JSON output"},
        {"flag": "--no-repair", "help": "Skip memory repair step"},
        {"flag": "--clear-old-errors", "help": "Purge tab errors older than 1h"},
        {"flag": "--clear-all-errors", "help": "Purge ALL tab errors"},
    ],
    "cycle_close.py": [
        {
            "flag": "--type",
            "help": "evolve | goal | self-heal",
            "placeholder": "evolve",
        },
        {
            "flag": "--summary",
            "help": "1-2 sentence summary (required)",
            "placeholder": "text",
        },
        {
            "flag": "--cycle",
            "help": "Cycle number (auto-detect if omitted)",
            "placeholder": "N",
        },
        {
            "flag": "--category",
            "help": "For evolve: reliability | observability | capability | efficiency",
            "placeholder": "capability",
        },
        {
            "flag": "--status",
            "help": "completed (default) | failed",
            "placeholder": "completed",
        },
        {"flag": "--no-normalize", "help": "Skip cycles.json normalization step"},
        {"flag": "--dry-run", "help": "Preview what would be written"},
    ],
    "cycle_report.py": [
        {"flag": "--last", "help": "Show last N cycles only", "placeholder": "10"},
        {"flag": "--format", "help": "Output format: md or json", "placeholder": "md"},
    ],
    # Memory
    "memory_stats.py": [
        {"flag": "--json", "help": "Machine-readable JSON output"},
        {"flag": "--short", "help": "One-liner summary only"},
    ],
    "memory_repair.py": [
        {"flag": "--dry-run", "help": "Scan only, no writes"},
        {"flag": "--backup", "help": "Create backups only (no repair)"},
        {"flag": "--quiet", "help": "Only print summary line"},
        {"flag": "--json", "help": "Machine-readable JSON output"},
    ],
    "memory_backup.py": [
        {"flag": "--list", "help": "List all backups"},
        {"flag": "--check", "help": "Show age of most recent backup"},
        {"flag": "--dry-run", "help": "Preview what restore would do"},
        {"flag": "--json", "help": "Output as JSON"},
        {"flag": "--quiet", "help": "Suppress output"},
        {
            "flag": "--restore",
            "help": "Restore a backup (timestamp or 'latest')",
            "placeholder": "latest",
        },
        {
            "flag": "--prune",
            "help": "Keep only N most recent backups",
            "placeholder": "5",
        },
        {
            "flag": "--label",
            "help": "Label for the backup",
            "placeholder": "pre-deploy",
        },
    ],
    "journal_archive.py": [
        {"flag": "--dry-run", "help": "Preview without modifying files"},
        {"flag": "--list", "help": "Show entry counts and file sizes"},
        {"flag": "--json", "help": "Output as JSON"},
        {"flag": "--keep", "help": "Keep N most recent entries", "placeholder": "20"},
        {
            "flag": "--search",
            "help": "Search across journal by keyword",
            "placeholder": "keyword",
        },
    ],
    "memory_ask.py": [
        {"flag": "--k", "help": "Max retrieval results", "placeholder": "20"},
        {
            "flag": "--context-only",
            "help": "Show retrieved context without Claude synthesis",
        },
        {"flag": "--json", "help": "Output as JSON"},
    ],
    "memory_recall.py": [
        {"flag": "--k", "help": "Number of results to return", "placeholder": "5"},
        {
            "flag": "--timeline",
            "help": "Show timeline entries instead of semantic search",
        },
        {
            "flag": "--since",
            "help": "Filter entries since date (ISO format)",
            "placeholder": "2024-01-01",
        },
        {
            "flag": "--until",
            "help": "Filter entries until date (ISO format)",
            "placeholder": "2024-12-31",
        },
        {"flag": "--json", "help": "Output as JSON"},
    ],
    "memory_ingest.py": [
        {
            "type": "select",
            "label": "Mode",
            "options": [
                ("--build", "Rebuild .mv2 index from scratch"),
                ("--append-json", "Append a single entry (JSON string or @file.json)"),
                ("--append-text", "Ingest raw text directly"),
                ("--append-file", "Ingest a file (PDF, DOCX, TXT, MD, etc.)"),
            ],
        },
        {
            "flag": "--title",
            "help": "Title for appended entry",
            "placeholder": "My note",
        },
        {"flag": "--dry-run", "help": "Preview without writing"},
        {"flag": "--json", "help": "Output as JSON"},
        {"flag": "--quiet", "help": "Suppress progress output"},
    ],
    "memory_sync.py": [
        {"flag": "--dry-run", "help": "Preview only, do not write .md files"},
        {
            "flag": "--only",
            "help": "Comma-separated sync targets",
            "placeholder": "capabilities,services,state",
        },
    ],
    # Diagnostics
    "self_test.py": [
        {"flag": "--json", "help": "Output results as JSON"},
        {"flag": "--record", "help": "Record failures to journal.json"},
        {"flag": "--fail-fast", "help": "Stop on first failure"},
        {"flag": "--quiet", "help": "Only print summary"},
        {"flag": "--list-suites", "help": "List available test suites"},
        {
            "flag": "--suite",
            "help": "Run specific test suite only",
            "placeholder": "suite_name",
        },
        {
            "flag": "--cycle",
            "help": "Cycle number for failure recording",
            "placeholder": "N",
        },
    ],
    "maintain.py": [
        {"flag": "--fix", "help": "Run checks and apply fixes (default: report only)"},
        {"flag": "--json", "help": "Output results as JSON"},
        {
            "flag": "--check",
            "help": "Run specific check only",
            "placeholder": "check_name",
        },
    ],
    "metrics_collector.py": [
        {"flag": "--report", "help": "Print last snapshots as table"},
        {"flag": "--json", "help": "Print last snapshot as JSON"},
        {"flag": "--summary", "help": "One-line summary (averages)"},
        {"flag": "--regressions", "help": "Detect performance regressions"},
        {"flag": "--limit", "help": "Report on last N snapshots", "placeholder": "10"},
    ],
    "app_check.py": [
        {"flag": "--json", "help": "Output result as JSON"},
    ],
    # Services / Portal
    "service_manager.py": [
        {
            "type": "select",
            "label": "Command",
            "options": [
                ("list", "Show all managed services"),
                ("health", "Health check all services"),
                ("cleanup", "Remove dead entries"),
                ("start", "Start a service (add: name port -- cmd...)"),
                ("stop", "Stop a service (add: name)"),
                ("status", "Check one service (add: name)"),
            ],
        },
    ],
    "portal_config.py": [
        {
            "type": "select",
            "label": "Subcommand",
            "options": [
                ("hostname", "Manage public hostname"),
                ("timezone", "Manage timezone"),
                ("auth", "Manage authentication"),
            ],
        },
        {
            "flag": "--set",
            "help": "Set value (hostname URL, timezone, or auth user:pass)",
            "placeholder": "value",
        },
        {"flag": "--show", "help": "Show current value"},
        {"flag": "--clear", "help": "Clear value (hostname/timezone only)"},
        {
            "flag": "--enable",
            "help": "Enable auth (auth subcommand only)",
            "placeholder": "user:pass",
        },
        {"flag": "--disable", "help": "Disable auth (auth subcommand only)"},
        {
            "flag": "--reapply",
            "help": "Re-apply auth from saved creds (auth subcommand only)",
        },
        {
            "flag": "--rollback",
            "help": "Force-remove auth route (auth subcommand only)",
        },
    ],
    "scheduler.py": [
        {
            "type": "select",
            "label": "Action",
            "options": [
                ("--check", "Evaluate and inject due tasks"),
                ("--list", "List all scheduled tasks"),
            ],
        },
    ],
    "keepass.py": [
        {
            "type": "select",
            "label": "Command",
            "options": [
                ("init", "Create KeePass database"),
                ("list", "List all entries"),
                ("get", "Get entry (add: title)"),
                (
                    "store",
                    "Store credential (add: --title T --username U --password P)",
                ),
                ("delete", "Delete entry (add: title)"),
                ("groups", "List all groups"),
                ("search", "Search entries (add: query)"),
            ],
        },
        {"flag": "--json", "help": "Output as JSON"},
    ],
    "milestone_report.py": [
        {"flag": "--list", "help": "List all milestone cycles"},
        {"flag": "--save", "help": "Write report to workspace/"},
        {"flag": "--json", "help": "Output raw JSON"},
        {"flag": "--cycle", "help": "Target cycle number", "placeholder": "N"},
    ],
    # Notes / Reminders / Emails
    "notes.py": [
        {
            "type": "select",
            "label": "Subcommand",
            "options": [
                ("add", "Add a new note"),
                ("list", "List notes"),
                ("get", "Get a note by ID"),
                ("search", "Search notes"),
                ("edit", "Edit a note"),
                ("delete", "Delete a note"),
                ("tags", "List all tags"),
                ("export", "Export notes"),
                ("stats", "Show statistics"),
            ],
        },
        {"flag": "--id", "help": "Note ID", "placeholder": "abc123"},
        {"flag": "--title", "help": "Note title", "placeholder": "My note"},
        {"flag": "--content", "help": "Note body", "placeholder": "text"},
        {"flag": "--tags", "help": "Comma-separated tags", "placeholder": "tag1,tag2"},
        {"flag": "--query", "help": "Search query", "placeholder": "keyword"},
        {"flag": "--format", "help": "Export format: md or json", "placeholder": "md"},
        {"flag": "--pin", "help": "Pin the note"},
        {"flag": "--unpin", "help": "Unpin the note"},
        {"flag": "--json", "help": "Output as JSON"},
    ],
    "reminder.py": [
        {
            "type": "select",
            "label": "Subcommand",
            "options": [
                ("add", "Add a reminder"),
                ("list", "List reminders"),
                ("delete", "Delete a reminder"),
                ("clear", "Remove all fired/disabled reminders"),
            ],
        },
        {"flag": "--text", "help": "Reminder message", "placeholder": "text"},
        {
            "flag": "--at",
            "help": "Fire once at this time (ISO 8601)",
            "placeholder": "2024-06-01T09:00:00",
        },
        {"flag": "--every", "help": "Fire every N minutes", "placeholder": "60"},
        {"flag": "--cron", "help": "Cron schedule pattern", "placeholder": "0 9 * * 1"},
        {"flag": "--priority", "help": "Priority 1-5 (1=highest)", "placeholder": "1"},
        {"flag": "--id", "help": "Reminder ID", "placeholder": "abc123"},
        {"flag": "--json", "help": "Output as JSON"},
    ],
    "email_imap.py": [
        {
            "type": "select",
            "label": "Subcommand",
            "options": [
                ("auth", "Verify IMAP credentials"),
                ("fetch", "Fetch emails"),
                ("search", "Search emails"),
                ("delete", "Delete emails by UID"),
            ],
        },
        {"flag": "--mailbox", "help": "IMAP mailbox", "placeholder": "INBOX"},
        {
            "flag": "--filter",
            "help": "Email filter: unseen, seen, or all",
            "placeholder": "all",
        },
        {"flag": "--max", "help": "Max emails to fetch", "placeholder": "20"},
        {"flag": "--query", "help": "Search query text", "placeholder": "keyword"},
        {
            "flag": "--field",
            "help": "Field to search: subject, from, or text",
            "placeholder": "text",
        },
        {
            "flag": "--uid",
            "help": "One or more IMAP UIDs to delete (space-separated)",
            "placeholder": "123 456",
        },
        {"flag": "--json", "help": "Output as JSON"},
    ],
}


_CSS = Style("""
#sys-root .sys-panel { margin-bottom: 1rem; }
#sys-root .sys-script-row { display:grid; grid-template-columns:minmax(0,2fr) minmax(0,5fr) minmax(0,2fr); gap:.75rem;
  align-items:baseline; padding:.3rem 0; border-bottom:1px solid var(--border); }
#sys-root .sys-script-row:last-child { border-bottom:0; }
#sys-root .sys-check { padding:.15rem 0; }
#sys-root .sys-rs-running { color:var(--muted); font-size:12.5px; }
#sys-root .sys-log pre { max-height:640px; overflow:auto; }
""")


def _esc(s) -> str:
    return ui.esc(s)


# ── System health ─────────────────────────────────────────────────────────
def _sec_health():
    info = load_system_info() or {}

    mem = info.get("memory")
    if mem:
        pct = mem.get("percent", 0)
        c1 = Div(
            ui.metric(
                "Memory", f"{mem.get('used_mb', 0)} MB / {mem.get('total_mb', 0)} MB"
            ),
            ui.progress(min(pct / 100, 1.0), text=f"{pct}% used"),
        )
    else:
        c1 = ui.caption("Memory: N/A")

    disk = info.get("disk")
    if disk:
        pct = disk.get("percent", 0)
        c2 = Div(
            ui.metric(
                "Disk", f"{disk.get('used_gb', 0)} GB / {disk.get('total_gb', 0)} GB"
            ),
            ui.progress(min(pct / 100, 1.0), text=f"{pct}% used"),
        )
    else:
        c2 = ui.caption("Disk: N/A")

    c3 = []
    load_avg = info.get("load")
    uptime = info.get("uptime")
    if load_avg:
        c3.append(ui.metric("Load Avg (1m)", load_avg.get("1m", 0)))
        c3.append(ui.caption(f"5m: {load_avg.get('5m')} | 15m: {load_avg.get('15m')}"))
    if uptime:
        c3.append(ui.metric("Uptime", uptime.get("human", "—")))
    ws_mb = info.get("workspace_mb")
    if ws_mb is not None:
        c3.append(ui.metric("Workspace", f"{ws_mb} MB"))

    return ui.columns(c1, c2, Div(*c3))


# ── Run script ────────────────────────────────────────────────────────────
def _split_args(args_def: list):
    selects = [a for a in args_def if a.get("type") == "select"]
    checks = [a for a in args_def if "flag" in a and "placeholder" not in a]
    texts = [a for a in args_def if "flag" in a and "placeholder" in a]
    return selects, checks, texts


def _run_script_args(script: str):
    scripts = load_scripts() or []
    info = next((s for s in scripts if s["name"] == script), None)
    out = []
    if info and info.get("description"):
        out.append(ui.caption(_esc(info["description"])))
    selects, checks, texts = _split_args(_SCRIPT_ARGS.get(script, []))
    for i, arg in enumerate(selects):
        opts = arg["options"]
        out.append(
            ui.selectbox(
                arg["label"],
                f"sel_{i}",
                [(v, f"{v}  \u2014  {d}") for v, d in opts],
                value=opts[0][0] if opts else None,
            )
        )
    for i in range(0, len(checks), 3):
        cells = []
        for j in range(3):
            idx = i + j
            if idx < len(checks):
                a = checks[idx]
                cells.append(ui.checkbox(_esc(a["flag"]), f"chk_{idx}", help=a["help"]))
            else:
                cells.append(Div())
        out.append(ui.columns(*cells))
    for i, a in enumerate(texts):
        out.append(
            ui.text_input(
                _esc(a["flag"]),
                f"txt_{i}",
                placeholder=a.get("placeholder", ""),
                help=a["help"],
            )
        )
    out.append(
        ui.text_input(
            "Additional arguments",
            "extra",
            placeholder="Extra arguments (space-separated)...",
        )
    )
    return Div(*out)


def _build_script_args(script: str, form) -> list[str]:
    selects, checks, texts = _split_args(_SCRIPT_ARGS.get(script, []))
    built: list[str] = []
    for i, arg in enumerate(selects):
        allowed = {v for v, _ in arg["options"]}
        sel = str(form.get(f"sel_{i}") or "")
        if sel and sel in allowed:
            built.append(sel)
    for idx, a in enumerate(checks):
        if ui.form_bool(form.get(f"chk_{idx}")):
            built.append(a["flag"])
    for i, a in enumerate(texts):
        val = str(form.get(f"txt_{i}") or "").strip()
        if val:
            built.extend([a["flag"], val])
    extra = str(form.get("extra") or "").strip()
    if extra:
        built.extend(extra.split())
    return built


def _sec_runscript():
    scripts = load_scripts() or []
    if not scripts:
        return ui.caption(f"No scripts found in {SCRIPTS_DIR}/")
    names = [s["name"] for s in scripts]
    first = names[0]
    return Div(
        Form(
            ui.selectbox(
                "Script",
                "script",
                names,
                value=first,
                hx_get="system/run-script/args",
                hx_trigger="change",
                hx_target="#sys-rs-args",
                hx_swap="innerHTML",
            ),
            Div(_run_script_args(first), id="sys-rs-args"),
            ui.toolbar(
                ui.submit("Run Script", kind="primary"),
                Span("Running…", cls="htmx-indicator sys-rs-running", id="sys-rs-ind"),
            ),
            hx_post="system/run-script",
            hx_target="#sys-rs-out",
            hx_swap="innerHTML",
            hx_disabled_elt="find button[type=submit]",
            hx_indicator="#sys-rs-ind",
            cls="ui-form",
        ),
        Div(id="sys-rs-out"),
    )


# ── Tab crash errors ──────────────────────────────────────────────────────
def _sec_errors():
    errors = load_errors() or []
    if not errors:
        return ui.success("No tab errors logged.")

    now_utc = datetime.now(timezone.utc)
    recent, older = [], []
    for err in errors:
        try:
            ts_str = err.get("timestamp", "")
            err_ts = datetime.fromisoformat(ts_str) if ts_str else None
            if err_ts and err_ts.tzinfo is None:
                err_ts = err_ts.replace(tzinfo=timezone.utc)
            if err_ts and (now_utc - err_ts) < timedelta(hours=24):
                recent.append(err)
            else:
                older.append(err)
        except Exception:
            older.append(err)

    out = []
    if recent:
        out.append(ui.error(f"{len(recent)} error(s) in the last 24 hours"))
    if older:
        out.append(ui.warning(f"{len(older)} older error(s) on record"))
    out.append(
        ui.toolbar(
            ui.download_button(
                "Download all errors (JSON)",
                "system/errors/download",
                filename="portal_errors.json",
            ),
            ui.btn(
                "Clear All Errors",
                kind="primary",
                hx_post="system/errors/clear",
                hx_target="#sys-errors",
                hx_swap="innerHTML",
                hx_confirm="Clear all tab crash errors? This cannot be undone.",
            ),
        )
    )
    for err in reversed(errors[-20:]):
        ts = str(err.get("timestamp", ""))[:19].replace("T", " ")
        # Tab crash errors have "tab"; legacy HTTP errors have "method"/"path"
        tab_name = err.get("tab")
        method = err.get("method")
        path = err.get("path")
        error_msg = str(err.get("error", ""))
        if tab_name:
            label = f"[{ts}] Tab: {tab_name} — {error_msg[:60]}"
        else:
            label = f"[{ts}] {method or '?'} {path or '?'} — {error_msg[:60]}"
        body = []
        if tab_name:
            body.append(Div(Strong("Tab: "), str(tab_name), cls="ui-caption"))
        body.append(Div(Strong("Time: "), ts, cls="ui-caption"))
        body.append(Div(Strong("Error: "), error_msg, cls="ui-caption"))
        tb = err.get("traceback", "")
        if tb:
            body.append(ui.code(tb, "python"))
        out.append(ui.expander(_esc(label), *body))
    return Div(*out)


# ── Memory validation ─────────────────────────────────────────────────────
def _sec_validation():
    out = [
        ui.btn(
            "Run Validation",
            hx_post="system/validation/run",
            hx_target="#sys-validation",
            hx_swap="innerHTML",
            hx_disabled_elt="this",
        )
    ]
    validate = load_validate() or {}
    summary = validate.get("summary", {})
    checks = validate.get("checks", [])
    healthy = validate.get("healthy", False)
    if summary:
        out.append(
            ui.kpis(
                ui.metric("OK", summary.get("ok", 0)),
                ui.metric("Warnings", summary.get("warnings", 0)),
                ui.metric("Errors", summary.get("errors", 0)),
            )
        )
        out.append(
            ui.success("All checks passed")
            if healthy
            else ui.error("Some checks failed")
        )
        for chk in checks:
            passed = chk.get("passed", False)
            sev = chk.get("severity", "ok")
            name = chk.get("name", "")
            detail = chk.get("detail", "")
            icon = "✅" if passed else ("⚠️" if sev == "warning" else "❌")
            text = f"{icon} {name}" + (f" — {detail}" if detail else "")
            out.append(Div(text, cls="sys-check"))
    return Div(*out)


# ── Memory files health ───────────────────────────────────────────────────
_HEALTH_ICONS = {"ok": "🟢", "warn": "🟡", "crit": "🔴"}


_HEALTH_TONE = {"ok": "muted", "warn": "tone-text-warning", "crit": "tone-text-danger"}

# Labels for memory files the PR-era table did not know about.
_MEMORY_FILE_LABELS = {
    **MEMORY_FILE_LABELS,
    "journal_archive.json": ("Journal (archive)", "Archived older journal entries"),
}

_METRICS_UNAVAILABLE = (
    "Metrics store unavailable — run `uv run python scripts/metrics_db.py "
    "--rebuild`, or check that the `metrics_daemon` service is running."
)


def _format_tokens(n) -> str:
    """Compact token count: 812, 44.1K, 4.63M."""
    n = n or 0
    if n < 1000:
        return str(int(n))
    if n < 1_000_000:
        return f"{n / 1000:.1f}K"
    return f"{n / 1_000_000:.2f}M"


def _format_age(age_hours) -> str:
    """Human-readable 'time since last write' for a memory file."""
    try:
        age_hours = float(age_hours)
    except (TypeError, ValueError):
        return "?"
    if age_hours < 1:
        return f"{int(age_hours * 60)}m ago"
    if age_hours < 24:
        return f"{age_hours:.1f}h ago"
    return f"{age_hours / 24:.1f}d ago"


# ── Metrics collector health ──────────────────────────────────────────────
def _sec_collector():
    """Collector freshness and per-handler state.

    Without this, a handler that fails to import, is rejected for a table
    clash, or raises is invisible: its tables are simply empty, and a panel
    renders "0" as a fact.
    """
    from app.data.metrics import built_at, load_handler_status

    stamp = built_at()
    handlers = load_handler_status()
    if not stamp and not handlers:
        return ui.warning(_METRICS_UNAVAILABLE)

    out = []
    for handler in handlers:
        if not handler.get("ok"):
            out.append(
                ui.warning(
                    f"Metrics handler `{_esc(handler.get('name'))}` failed: "
                    f"{_esc(handler.get('error'))}"
                )
            )
    if stamp:
        collected = ", ".join(
            f"{h.get('name')} ({h.get('state') or '?'})" for h in handlers
        )
        age = ""
        parsed = parse_dt(stamp)
        if parsed is not None:
            minutes = int((datetime.now(timezone.utc) - parsed).total_seconds() // 60)
            # The daemon polls every 5 minutes; well past that means it is down.
            age = f" ({minutes}m ago)" if minutes >= 0 else ""
            if minutes > 30:
                out.append(
                    ui.warning(
                        f"Metrics store last built {minutes}m ago — the "
                        "`metrics_daemon` service may not be running."
                    )
                )
        out.append(
            ui.caption(
                _esc(
                    f"Metrics collected {str(stamp)[:16].replace('T', ' ')} UTC{age}"
                    + (f" · handlers: {collected}" if collected else " · no handlers")
                )
            )
        )
    return Div(*out)


# ── Token usage ───────────────────────────────────────────────────────────
def _metric_sub(label, value, sub):
    """Metric card with a visible caption line under it."""
    return Div(ui.metric(label, value), ui.caption(ui.esc(sub)))


def _sec_usage():
    """Token usage parsed from cycle transcripts by services/metrics/usage.py."""
    from app.data.metrics import (
        load_handler_status,
        load_usage_daily,
        load_usage_totals,
    )

    out = []
    # Only this panel's handler; every other handler is covered by the
    # collector-health strip.
    for handler in load_handler_status():
        if handler.get("name") == "usage" and not handler.get("ok"):
            out.append(
                ui.warning(
                    f"Usage metrics handler failed: {_esc(handler.get('error'))}"
                )
            )

    totals = load_usage_totals()
    if not totals["available"] or not totals["transcripts"]:
        out.append(
            ui.caption(
                "No usage data yet — the `usage` handler collects it from "
                "`/agent/memory/transcripts/` on the next metrics build."
            )
        )
        return Div(*out)

    if totals.get("pending"):
        out.append(
            ui.info(
                f"Backfilling — {totals['pending']} transcript(s) still to read. "
                "The numbers below cover what has been processed so far and will "
                "fill in over the next few collector runs."
            )
        )

    models = ", ".join(str(m) for m in totals["models"])
    collected = totals.get("collected_at") or ""
    out.append(
        ui.caption(
            _esc(
                f"Deduplicated API responses across the last {totals['transcripts']} "
                f"cycle transcript(s){' · ' + models if models else ''}"
                # The handler collects on its own interval, not the daemon's.
                + (
                    f" · collected {str(collected)[:16].replace('T', ' ')} UTC"
                    if collected
                    else ""
                )
            )
        )
    )
    out.append(
        ui.kpis(
            _metric_sub(
                "Total Tokens",
                _format_tokens(totals["total_tokens"]),
                f"{totals['requests']} requests",
            ),
            ui.metric("Output", _format_tokens(totals["output_tokens"])),
            _metric_sub(
                "Cache Read",
                _format_tokens(totals["cache_read_input_tokens"]),
                "billed at a discount",
            ),
            _metric_sub(
                "Cache Write",
                _format_tokens(totals["cache_creation_input_tokens"]),
                f"input {_format_tokens(totals['input_tokens'])}",
            ),
        )
    )

    daily = load_usage_daily(limit=14)
    if daily:
        # Per-day bars, oldest first so the chart reads left-to-right in time.
        rows = list(reversed(daily))
        out.append(
            ui.bar_chart(
                [
                    {
                        "name": "Total tokens",
                        "data": [int(r.get("total_tokens") or 0) for r in rows],
                    }
                ],
                categories=[str(r.get("day") or "")[5:] for r in rows],
                colors=["--accent"],
                y_format="k",
                height=200,
            )
        )
        out.append(
            ui.mini_table(
                ["Day", "Requests", "Cycles", "Input", "Output", "Cache read", "Total"],
                [
                    [
                        str(r.get("day") or ""),
                        int(r.get("requests") or 0),
                        int(r.get("cycles") or 0),
                        _format_tokens(r.get("input_tokens")),
                        _format_tokens(r.get("output_tokens")),
                        _format_tokens(r.get("cache_read_input_tokens")),
                        _format_tokens(r.get("total_tokens")),
                    ]
                    for r in daily
                ],
                align=["l", "r", "r", "r", "r", "r", "r"],
            )
        )
        out.append(
            ui.caption(f"Total tokens per day — last {len(rows)} day(s) with activity")
        )
    return Div(*out)


# ── Memory files health ───────────────────────────────────────────────────
def _sec_memfiles():
    """Health table for all JSON files in the memory dir.

    Sizes, ages, entry counts and the ok/warn/crit grading are pre-computed by
    scripts/metrics_db.py — deriving them here meant an os.listdir + os.stat +
    full json.load of every file on every render.
    """
    from app.data.metrics import load_memory_file_health

    data = load_memory_file_health()
    rows = data["rows"]
    if not data["available"]:
        return ui.warning(
            "Metrics store unavailable — memory-file health cannot be shown. "
            "Run `uv run python scripts/metrics_db.py --rebuild`, or check that "
            "the `metrics_daemon` service is running."
        )
    if not rows:
        return ui.caption(f"No JSON files found in {MEMORY_DIR}/.")

    for r in rows:
        label, desc = _MEMORY_FILE_LABELS.get(
            r["fname"], (r["fname"].replace(".json", ""), "")
        )
        r["label"], r["desc"] = label, desc
        r["age_str"] = _format_age(r.get("age_hours"))
        count = r.get("entry_count")
        r["entry_str"] = (
            f"{count} {r.get('entry_kind') or 'entries'}"
            if count is not None
            else (r.get("entry_kind") or "?")
        )

    warn_count, crit_count, ok_count = data["warn"], data["crit"], data["ok"]
    color = "🟢" if ok_count == len(rows) else ("🔴" if crit_count else "🟡")
    issues_n = warn_count + crit_count
    out = [
        ui.kpis(
            ui.metric("Memory Files", len(rows)),
            ui.metric("Total Size", f"{data['total_kb']:.0f} KB"),
            ui.metric("Healthy", f"{color} {ok_count}/{len(rows)}"),
            ui.metric(
                "Issues",
                (
                    f"⚠️ {warn_count} warn · 🔴 {crit_count} crit"
                    if issues_n
                    else "None ✓"
                ),
            ),
        )
    ]
    # Sizes and ages are frozen at collection time — surface when that was, so
    # a stopped collector is visible rather than silently showing stale ages.
    if data.get("built_at"):
        out.append(
            ui.caption(f"Collected {str(data['built_at'])[:16].replace('T', ' ')} UTC")
        )
    table_rows = []
    for r in rows:
        table_rows.append(
            [
                _HEALTH_ICONS.get(r.get("health"), "🟢"),
                Code(r["fname"]),
                Span(r["label"], cls="muted"),
                Span(
                    f"{float(r.get('size_kb') or 0):.1f} KB",
                    cls=_HEALTH_TONE.get(r.get("size_health"), "muted"),
                ),
                Span(r["entry_str"], cls="muted"),
                Span(
                    r["age_str"],
                    cls=_HEALTH_TONE.get(r.get("age_health"), "muted"),
                ),
            ]
        )
    out.append(
        ui.mini_table(
            ["OK", "File", "Description", "Size", "Entries", "Updated"],
            table_rows,
            align=["l", "l", "l", "r", "r", "r"],
        )
    )
    for r in rows:
        if r.get("health", "ok") == "ok":
            continue
        reasons = []
        if r.get("size_health", "ok") != "ok":
            reasons.append(f"large ({float(r.get('size_kb') or 0):.0f} KB)")
        if r.get("age_health", "ok") != "ok":
            reasons.append(f"stale ({r['age_str']})")
        msg = f"{_HEALTH_ICONS.get(r.get('health'), '🟡')} **{_esc(r['fname'])}** — {', '.join(reasons)}."
        if r["desc"]:
            msg += f" {_esc(r['desc'])}."
        out.append(ui.warning(msg))
    return Div(*out)


# ── Script inventory ──────────────────────────────────────────────────────
def _sec_scripts():
    scripts = load_scripts() or []
    if not scripts:
        return ui.caption(f"No scripts found in {SCRIPTS_DIR}/")
    by_category: dict[str, list] = {}
    for s in scripts:
        by_category.setdefault(s.get("category", "Other"), []).append(s)
    out = [ui.caption(f"{len(scripts)} scripts across {len(by_category)} categories")]
    for cat in _CATEGORY_ORDER:
        cat_scripts = by_category.get(cat)
        if not cat_scripts:
            continue
        icon = _CATEGORY_ICONS.get(cat, "📦")
        items = []
        for s in cat_scripts:
            size_kb = round(s["size"] / 1024, 1)
            mod_raw = s.get("modified", "")
            mod_str = mod_raw[:10] if mod_raw else "—"
            items.append(
                Div(
                    Strong(Code(s["name"])),
                    Div(s.get("description") or "—", cls="ui-caption"),
                    Div(f"{size_kb} KB · {mod_str}", cls="ui-caption"),
                    cls="sys-script-row",
                )
            )
        out.append(ui.expander(f"{icon} {cat} ({len(cat_scripts)})", *items))
    return Div(*out)


# ── Cycle logs ────────────────────────────────────────────────────────────
def _cycle_log_view(idx: int):
    cycle_logs = load_cycle_logs() or []
    if not cycle_logs:
        return ui.caption(f"No cycle logs found in {LOGS_DIR}/")
    if idx < 0 or idx >= len(cycle_logs):
        idx = 0
    selected = cycle_logs[idx]
    content = read_cycle_log_head(selected["path"])
    cyc = selected["cycle"]
    return Div(
        ui.download_button(
            f"⬇ Download cycle-{cyc}.log",
            f"system/cycle-log/download?cycle={cyc}",
            filename=f"cycle-{cyc}.log",
        ),
        ui.code(content, "markdown"),
        cls="sys-log",
    )


def _sec_cyclelogs():
    cycle_logs = load_cycle_logs() or []
    if not cycle_logs:
        return ui.caption(f"No cycle logs found in {LOGS_DIR}/")
    total_kb = sum(c["size"] for c in cycle_logs) / 1024
    options = [
        (i, f"Cycle {c['cycle']} ({c['size'] // 1024 or 1} KB)")
        for i, c in enumerate(cycle_logs)
    ]
    return Div(
        ui.caption(f"{len(cycle_logs)} cycle logs · {total_kb:.0f} KB total"),
        ui.selectbox(
            "Select cycle to view",
            "idx",
            options,
            value=0,
            hx_get="system/cycle-log",
            hx_trigger="change",
            hx_target="#sys-cycle-log-view",
            hx_swap="innerHTML",
        ),
        Div(_cycle_log_view(0), id="sys-cycle-log-view"),
    )


# ── Layout ────────────────────────────────────────────────────────────────
_SECTIONS = {
    "health": _sec_health,
    "collector": _sec_collector,
    "usage": _sec_usage,
    "runscript": _sec_runscript,
    "errors": _sec_errors,
    "validation": _sec_validation,
    "memfiles": _sec_memfiles,
    "scripts": _sec_scripts,
    "cyclelogs": _sec_cyclelogs,
}


def _section_body(key: str):
    fn = _SECTIONS.get(key)
    if fn is None:
        return ui.error(f"Unknown section: {_esc(key)}")
    return ui.guard("System", f"Section {key}", fn)


def _lazy(key: str):
    return Div(ui.fragment(f"system/sec/{key}"), id=f"sys-{key}")


def render(req, sess):
    return Div(
        _CSS,
        ui.section("System Health", Div(_section_body("health"), id="sys-health")),
        _lazy("collector"),
        ui.section("Token Usage", _lazy("usage")),
        ui.lazy_expander("Run Script", "system/sec/runscript"),
        ui.section("Tab Crash Errors", _lazy("errors")),
        ui.section("Memory Validation", _lazy("validation")),
        ui.section(
            "Memory Files Health",
            _lazy("memfiles"),
            caption="All JSON memory files — size, entry count, and freshness at a glance.",
        ),
        ui.section("Script Inventory", _lazy("scripts")),
        ui.section(
            "Cycle Logs",
            _lazy("cyclelogs"),
            caption="Browse detailed output logs from each agent cycle.",
        ),
        id="sys-root",
    )


# ── Routes ────────────────────────────────────────────────────────────────
def register(rt):
    @rt("/system/sec/{key}")
    def sys_section(key: str):
        return _section_body(key)

    @rt("/system/run-script/args")
    def sys_run_script_args(script: str = ""):
        if script not in {s["name"] for s in (load_scripts() or [])}:
            return ui.error("Unknown script.")
        return _run_script_args(script)

    @rt("/system/run-script", methods=["post"])
    async def sys_run_script(req, sess):
        form = await req.form()
        script = str(form.get("script") or "")
        if script not in {s["name"] for s in (load_scripts() or [])}:
            return ui.error("Error: Unknown script.")
        built_args = _build_script_args(script, form)
        result = await asyncio.to_thread(run_script, script, built_args)
        if not result.get("ok"):
            return ui.error(f"Error: {_esc(result.get('error'))}")
        out = []
        exit_code = result.get("exit_code", 0)
        if exit_code == 0:
            out.append(ui.success("Script completed (exit code 0)"))
        else:
            out.append(ui.warning(f"Script exited with code {exit_code}"))
        if result.get("stdout"):
            out.append(ui.code(result["stdout"], "text"))
        if result.get("stderr"):
            out.append(ui.code(result["stderr"], "text"))
        return Div(*out)

    @rt("/system/errors/download")
    def sys_errors_download():
        errors = load_errors() or []
        return Response(
            json.dumps(errors, indent=2, default=str),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="portal_errors.json"'
            },
        )

    @rt("/system/errors/clear", methods=["post"])
    def sys_errors_clear(sess):
        clear_tab_errors()
        ui.toast(sess, "All tab crash errors cleared.", "success")
        return _section_body("errors")

    @rt("/system/validation/run", methods=["post"])
    def sys_validation_run():
        load_validate.clear()
        return _section_body("validation")

    @rt("/system/cycle-log")
    def sys_cycle_log(idx: int = 0):
        return _cycle_log_view(idx)

    @rt("/system/cycle-log/download")
    def sys_cycle_log_download(cycle: int):
        entry = next(
            (c for c in (load_cycle_logs() or []) if c["cycle"] == cycle), None
        )
        if entry is None:
            return Response("cycle log not found", status_code=404)
        return Response(
            read_cycle_log_head(entry["path"]),
            media_type="text/plain",
            headers={
                "Content-Disposition": f'attachment; filename="cycle-{int(cycle)}.log"'
            },
        )
