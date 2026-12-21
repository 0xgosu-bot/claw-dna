"""Tab: Agents — per-agent chat history, inbox, config, and operator actions.

Surfaces every entry in `/agent/memory/agents.json` (internal + external)
and lets the operator inspect or interact with one agent at a time:

* **💬 Chat** — for internal agents, the daemon's `chat_history.json`.
  The daemon writes the inbound user record as soon as a message arrives
  and appends the assistant record once the SDK turn finishes, so a
  user-only tail in the transcript is the expected mid-turn state — not
  a stuck or broken agent. The transcript re-polls every 10s (HTMX fragment).
  For external agents, a synthesized transcript of inbox traffic
  (main → agent, rendered as `user`) merged with outbox traffic
  (agent → main, rendered as `assistant`).
* **📥 Inbox** — the live `inbox.json` plus `inbox_history.json` so the
  operator can see what was sent vs. processed.
* **⚙️ Config** — responsibilities, system_prompt, routing rules /
  capabilities, and the raw `agents.json` entry.
* **🛠️ Actions** — send-message, clear-chat, clear-session. All three
  go through the same shared helpers as `scripts/interact_with_agent.py`
  so behavior matches the CLI exactly.
* **🏥 Health** — per-agent error history sourced from `server_errors.json`.
  Shows total error count, errors in the last 24h, last error timestamp, and
  an expandable log of every entry.  Service-level turn timeouts (logged by
  the internal_agent_chat daemon) appear here so recurring SDK failures are
  visible without grepping log files.  Tab label shows `(N)` when errors
  exist for the selected agent.

Routes (all namespaced under ``agents/``; client URLs are relative):
  agents/select          agent selector → re-renders #agents-root
  agents/chat            10s-polled chat transcript fragment
  agents/send            send-message form (POST)
  agents/clear           clear-chat / clear-session (POST, confirm)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fasthtml.common import A, Div, Form, Input, Strong, Style

from app import ui

# Match `app/chat.py`'s sys.path bootstrap so we share the same
# `sys.modules["shared"]` instance the daemon uses (avoids dual-cache).
_sys_path_added = str(Path(__file__).resolve().parent.parent / "services")
if _sys_path_added not in sys.path:
    sys.path.insert(0, _sys_path_added)

from shared import (  # noqa: E402
    AGENT_CONTROL_CLEAR_CHAT,
    AGENT_CONTROL_CLEAR_SESSION,
    chat_history_path,
    read_json_file,
    set_agent_control_flag,
    write_to_inbox,
)

from app.shared import (  # noqa: E402
    AGENT_DIR,
    GOALS_PATH,
    parse_dt,
)

# Status icons mirror app/commands_tab.py — kept local to avoid a circular
# import (commands_tab imports from app.shared, not from agents_tab).
_GOAL_STATUS_ICONS = {
    "completed": "✅",
    "failed": "❌",
    "in_progress": "🔄",
    "pending": "⏳",
}
# Order delegated goals by lifecycle: active first, terminal last.
_GOAL_STATUS_ORDER = {"in_progress": 0, "pending": 1, "completed": 2, "failed": 3}

_BASE = Path(AGENT_DIR)
_AGENTS_FILE = _BASE / "memory" / "agents.json"
_EXTERNAL_DIR = _BASE / "messages" / "external"
_SERVER_ERRORS_FILE = _BASE / "memory" / "server_errors.json"

_PORTAL_SOURCE = "portal"  # `from` field on send-message envelopes
_REPLY_TO = "messages/inbox.json"  # main inbox path string

# Threshold constants for agent health panel
_HEALTH_WARNING_COUNT = 3  # ≥ this many errors in 24h triggers warning

# ─── mtime-based loader caches ───────────────────────────────────────────
# Each dict maps a file path string to (result, mtime) so the 10-second
# _render_chat_fragment refresh loop reads disk only when a file changes.

_AGENTS_CACHE: dict = {}  # {str(path): (result, mtime)}
_CHAT_CACHE: dict = {}  # {str(path): (result, mtime)}

# Goal and error lists are cached by (path, mtime) so repeated calls within a
# single portal render (render() + _render_health() both call
# _load_agent_errors()) share one disk read instead of two.
# Keyed by str(path) — same pattern as _AGENTS_CACHE — so test fixtures
# that redirect the module-level path constants to a temp sandbox each get
# their own cache entry (prevents mtimes from different paths colliding).
_GOALS_CACHE: dict = {}  # {str(path): (all_goals_list, mtime)}
_ERRORS_CACHE: dict = {}  # {str(path): (all_errors_list, mtime)}
# _synthesize_external_chat reads 4 JSON files per agent on every 10s fragment
# tick.  Cache key: agent name → (result, tuple[4 mtimes]).  A cache miss
# only fires when at least one of the four files has changed since last read.
_EXTERNAL_CHAT_CACHE: dict = {}  # {name: (result, tuple[mtime, ...])}
# must be ≥ 0 (exact mtime equality — standard pattern across all loader caches)
_EXTERNAL_CHAT_CACHE_MIN_MTIME: float = 0.0


# ─── data loaders ────────────────────────────────────────────────────────


def _is_within(timestamp, now, window) -> bool:
    """True when *timestamp* is inside *window* of *now*.

    Uses app.shared.parse_dt, which assumes UTC for a timezone-naive value —
    the same normalisation scripts/metrics_db.py applies, so the "recent" flag
    on each row agrees with the pre-computed recent count above it.
    """
    parsed = parse_dt(timestamp)
    return parsed is not None and (now - parsed) < window


def _file_mtime(path: Path) -> float:
    """Return path's mtime, or 0.0 if the file doesn't exist / can't be stat'd."""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _load_agents() -> list[dict]:
    """Return every internal/external agent entry, sorted by name.

    Mtime-cached: avoids re-reading agents.json on every 10s fragment tick.
    Cache key includes the path string so tests can safely redirect _AGENTS_FILE
    to a temp directory without hitting stale results from a previous path.
    """
    path = _AGENTS_FILE
    path_str = str(path)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    cached = _AGENTS_CACHE.get(path_str)
    if cached is not None:
        result, c_mtime = cached
        if c_mtime == mtime:
            return result
    raw = read_json_file(path, default=[])
    if not isinstance(raw, list):
        result = []
    else:
        out = [
            a
            for a in raw
            if isinstance(a, dict)
            and a.get("type") in {"internal", "external"}
            and isinstance(a.get("name"), str)
            and a.get("name")
        ]
        result = sorted(out, key=lambda a: a.get("name") or "")
    _AGENTS_CACHE[path_str] = (result, mtime)
    return result


def _load_internal_chat(name: str) -> list[dict]:
    """Return chat history for *name*, mtime-cached.

    chat_history.json is read every 10s by _render_chat_fragment — mtime
    caching eliminates disk reads between daemon writes (i.e. when no new
    message has arrived or been processed since the last tick).
    """
    path = chat_history_path(name)
    path_str = str(path)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    cached = _CHAT_CACHE.get(path_str)
    if cached is not None:
        result, c_mtime = cached
        if c_mtime == mtime:
            return result
    records = read_json_file(path, default=[])
    result = records if isinstance(records, list) else []
    _CHAT_CACHE[path_str] = (result, mtime)
    return result


def _ts(item: dict) -> str:
    """Best-effort timestamp for sorting heterogeneous envelope shapes."""
    for key in ("ts", "timestamp", "received_at", "processed_at"):
        v = item.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def _synthesize_external_chat(agent: dict) -> list[dict]:
    """Build a chat-shaped transcript from an external agent's I/O files.

    Inbox = messages the *main* agent sent to the external agent → `user`.
    Outbox = messages the external agent sent back to main → `assistant`.
    Includes both the live and history files so old turns survive sweeps.

    Mtime-cached on the 4 source files: the 10-second _render_chat_fragment
    tick re-uses the cached result as long as none of the 4 files has changed.
    Cache key: agent name → (result, tuple[4 mtimes]).
    """
    name = agent.get("name") or ""
    if not name:
        return []
    base = _EXTERNAL_DIR / name
    file_specs: list[tuple[Path, str]] = [
        (base / "inbox.json", "user"),
        (base / "inbox_history.json", "user"),
        (base / "outbox.json", "assistant"),
        (base / "outbox_history.json", "assistant"),
    ]
    # Compute current mtimes for all 4 files (0.0 if missing)
    current_mtimes = tuple(_file_mtime(path) for path, _ in file_specs)
    # Cache hit: return stored result when all 4 mtimes are unchanged
    cached = _EXTERNAL_CHAT_CACHE.get(name)
    if cached is not None:
        result, cached_mtimes = cached
        if cached_mtimes == current_mtimes:
            return result
    # Cache miss: read all 4 files and compute transcript
    records: list[dict] = []
    for path, role in file_specs:
        items = read_json_file(path, default=[])
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            content = str(it.get("content") or "")
            subject = str(it.get("subject") or "")
            body = subject + "\n\n" + content if subject else content
            records.append(
                {
                    "role": role,
                    "ts": _ts(it),
                    "content": body,
                    "type": it.get("type"),
                    "id": it.get("id"),
                }
            )
    records.sort(key=lambda r: r.get("ts") or "")
    _EXTERNAL_CHAT_CACHE[name] = (records, current_mtimes)
    return records


def _load_agent_goals(name: str) -> list[dict]:
    """Return goals from goal.json delegated to *name*.

    A goal is considered delegated to this agent iff `delegated_to.name`
    matches. Non-dict `delegated_to` values are ignored.

    Uses mtime-based caching: the full goal list is cached on goal.json's mtime
    so repeated calls within one portal render (render() calls this for label
    computation) re-use the cached list instead of re-reading from disk.
    Previously read_json_file(GOALS_PATH) ran on every invocation regardless
    of whether goal.json had changed.
    """
    if not name:
        return []

    path = Path(GOALS_PATH)
    path_str = str(path)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0

    cached = _GOALS_CACHE.get(path_str)
    if cached is not None:
        all_goals, c_mtime = cached
        if c_mtime == mtime:
            raw = all_goals
        else:
            raw = None
    else:
        raw = None

    if raw is None:
        raw = read_json_file(path, default=[])
        if not isinstance(raw, list):
            raw = []
        _GOALS_CACHE[path_str] = (raw, mtime)

    out = []
    for g in raw:
        if not isinstance(g, dict):
            continue
        d = g.get("delegated_to")
        if isinstance(d, dict) and d.get("name") == name:
            out.append(g)
    # Active buckets first, then newest first within each bucket. Two-stage
    # sort exploits Python's stable sort: sort by created_at desc, then by
    # status bucket — the status sort preserves the desc-by-time order.
    out.sort(key=lambda g: g.get("created_at") or "", reverse=True)
    out.sort(key=lambda g: _GOAL_STATUS_ORDER.get(g.get("status") or "pending", 99))
    return out


def _load_agent_errors(name: str) -> list[dict]:
    """Return server_errors.json entries associated with *name*.

    Matches entries where the ``context`` field starts with ``<name>:``
    (service-level errors logged by the internal_agent_chat daemon) or
    where ``tab`` == ``name`` (direct tab rendering errors).  Returns
    entries newest-first.

    Uses mtime-based caching: the full error list is cached on
    server_errors.json's mtime.  render() calls _load_agent_errors() once
    for the tab label, then _render_health() calls it again — without
    caching that was two read_json_file calls per render.  With caching the
    second call is a single dict.get() + one os.stat(), saving a disk read.
    """
    if not name:
        return []

    path = _SERVER_ERRORS_FILE
    path_str = str(path)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0

    cached = _ERRORS_CACHE.get(path_str)
    if cached is not None:
        all_errors, c_mtime = cached
        if c_mtime == mtime:
            raw = all_errors
        else:
            raw = None
    else:
        raw = None

    if raw is None:
        raw = read_json_file(path, default=[])
        if not isinstance(raw, list):
            raw = []
        _ERRORS_CACHE[path_str] = (raw, mtime)

    prefix = f"{name}:"
    out = [
        e
        for e in raw
        if isinstance(e, dict)
        and (str(e.get("context", "")).startswith(prefix) or e.get("tab") == name)
    ]
    out.sort(key=lambda e: e.get("timestamp") or "", reverse=True)
    return out


def _agent_inbox_path(agent: dict) -> Path | None:
    inbox = agent.get("inbox")
    return Path(inbox) if isinstance(inbox, str) and inbox else None


def _agent_inbox_history_path(agent: dict) -> Path | None:
    p = _agent_inbox_path(agent)
    if p is None:
        return None
    return p.with_name("inbox_history.json")


# ─── pure render helpers (testable) ──────────────────────────────────────


_CHAT_TAIL_LIMIT = 10


def _caddy_url(abs_path: str | Path) -> str:
    """Map an absolute path under /agent to its Caddy file-browser URL.

    Paths outside ``/agent/`` are returned unchanged (passthrough). Path
    segments are percent-encoded so agent names containing parens, spaces,
    or other markdown-sensitive characters cannot break the rendered link.
    """
    p = str(abs_path)
    if p.startswith("/agent/"):
        return "/_" + urllib.parse.quote(p, safe="/")
    return p


def _from_label(env: dict) -> str | None:
    """Human-readable sender for an envelope's structured (or legacy) `from`."""
    frm = env.get("from")
    if isinstance(frm, dict):
        return (
            frm.get("handle")
            or frm.get("source")
            or frm.get("transport")
            or frm.get("raw")
        )
    return str(frm) if frm else None


_CSS = Style("""
#agents-root .ag-picker { max-width: 520px; }
#agents-root .ag-actions { display: flex; gap: 0.5rem; flex-wrap: wrap; }
#agents-root .ag-tags { display: flex; gap: 0.35rem; flex-wrap: wrap; margin: 0.25rem 0; }
#agents-root .ag-err-label { font-family: var(--mono); }
""")


def _q(name: str) -> str:
    return urllib.parse.quote(name or "", safe="")


def _md(text) -> Div:
    """Markdown block — input HTML is escaped by the ui kit."""
    return ui.md(str(text or ""))


def _chat_msg(role: str, *children):
    return Div(
        Div("🧑" if role == "user" else "🤖", cls="avatar"),
        Div(*children, cls="content"),
        cls=f"chat-msg {role}",
    )


def _ago(delta_secs: float) -> str:
    if delta_secs < 3600:
        return f"{int(delta_secs // 60)}m ago"
    if delta_secs < 86400:
        return f"{int(delta_secs // 3600)}h ago"
    return f"{int(delta_secs // 86400)}d ago"


# ─── section renderers ───────────────────────────────────────────────────


def _render_chat(history: list[dict], source_path: str | None = None):
    """Render a list of {role, content, ts} records as chat bubbles.

    Only the last ``_CHAT_TAIL_LIMIT`` records are rendered. When the history
    is longer, a header banner shows how many older messages are hidden and
    links to the full file via the Caddy file browser (if ``source_path``
    is supplied).

    The daemon writes the user record to ``chat_history.json`` as soon as
    the inbound prompt is received, then appends the assistant record once
    the SDK turn finishes — so a partial transcript (user-only) is the
    expected mid-turn state and does not need a separate live buffer.
    """
    if not history:
        return ui.caption("(empty)")
    out = []
    older = max(0, len(history) - _CHAT_TAIL_LIMIT)
    if older > 0:
        if source_path:
            out.append(
                Div(
                    f"📜 Showing last {_CHAT_TAIL_LIMIT} of {len(history)} messages — ",
                    A(
                        f"{older} older in full history",
                        href=_caddy_url(source_path),
                        target="_blank",
                    ),
                    cls="ui-caption",
                )
            )
        else:
            out.append(
                ui.caption(
                    f"📜 Showing last {_CHAT_TAIL_LIMIT} of {len(history)} messages "
                    f"({older} older hidden)"
                )
            )
    for msg in history[-_CHAT_TAIL_LIMIT:]:
        if not isinstance(msg, dict):
            continue
        role = "user" if (msg.get("role") or "assistant") == "user" else "assistant"
        parts = []
        ts = msg.get("ts") or ""
        if ts:
            parts.append(ui.caption(ui.esc(ts)))
        content = msg.get("content") or ""
        parts.append(_md(content) if content else ui.caption("(no content)"))
        thinking = msg.get("thinking")
        if thinking:
            # The daemon merges a turn's ThinkingBlocks into one string, so
            # this is one collapsed row per assistant turn.
            parts.append(ui.expander("Thinking...", _md(thinking)))
        out.append(_chat_msg(role, *parts))
    return Div(*out)


def _chat_body(name: str):
    """Chat transcript for agent *name* (re-looked-up on every poll)."""
    agent = next((a for a in _load_agents() if a.get("name") == name), None)
    if agent is None:
        return ui.caption(f"Agent {ui.esc(repr(name))} no longer registered.")
    if agent.get("type") == "internal":
        return _render_chat(
            _load_internal_chat(name), source_path=str(chat_history_path(name))
        )
    return Div(
        ui.caption(
            "External agents have no local chat_history; this is a "
            "synthesized transcript merging inbox (main → agent) and "
            "outbox (agent → main)."
        ),
        _render_chat(_synthesize_external_chat(agent)),
    )


def _render_chat_fragment(name: str):
    """Transcript that re-polls every 10s, independent of the page refresh."""
    return ui.fragment(
        f"agents/chat?name={_q(name)}",
        every=10,
        content=_chat_body(name),
    )


def _render_envelope(env):
    if not isinstance(env, dict):
        return ui.json_view(env)
    label = " · ".join(
        [
            str(env.get("type") or "?"),
            str(_from_label(env) or env.get("source") or "?"),
            _ts(env) or "?",
        ]
    )
    return ui.expander(ui.esc(label), ui.json_view(env))


def _render_inbox(agent: dict):
    inbox = _agent_inbox_path(agent)
    history = _agent_inbox_history_path(agent)
    if inbox is None:
        return ui.warning("This agent has no `inbox` field in agents.json.")
    pending = read_json_file(inbox, default=[]) if inbox.exists() else []
    archived = (
        read_json_file(history, default=[]) if (history and history.exists()) else []
    )
    pending_list = pending if isinstance(pending, list) else []
    archived_list = archived if isinstance(archived, list) else []

    out = [ui.md(f"**Pending ({len(pending_list)})** · `{inbox}`")]
    if not pending_list:
        out.append(ui.caption("(no pending envelopes)"))
    else:
        out.extend(_render_envelope(env) for env in pending_list)
    out.append(ui.divider())
    out.append(ui.md(f"**History ({len(archived_list)})**"))
    if not archived_list:
        out.append(ui.caption("(no archived envelopes)"))
    else:
        # Newest first; cap at 50 to keep the page snappy.
        out.extend(_render_envelope(env) for env in list(reversed(archived_list))[:50])
    return Div(*out)


def _render_goals(agent: dict, goals: list[dict] | None = None):
    """Goals from goal.json delegated to this agent.

    The main agent owns goal.json; entries with `delegated_to.name == agent`
    are work the main agent is polling — i.e. waiting on this delegate.
    """
    name = agent.get("name") or ""
    if goals is None:
        goals = _load_agent_goals(name)
    out = [
        ui.caption(
            "Goals from `/agent/memory/goal.json` whose `delegated_to.name` "
            f"matches `{name}`. The main agent polls these; this delegate's "
            "outbox replies (matched by `reply_to_id`) close them."
        )
    ]
    if not goals:
        out.append(ui.caption("No goals delegated to this agent."))
        return Div(*out)
    for g in goals:
        status = g.get("status") or "pending"
        goal_id = g.get("id") or "?"
        goal_text = str(g.get("goal") or g.get("content") or "")
        preview = goal_text[:100] + ("..." if len(goal_text) > 100 else "")
        icon = _GOAL_STATUS_ICONS.get(status, "•")
        d = g.get("delegated_to") or {}
        d_type = d.get("type") or "?"
        body = [
            Div(
                ui.pill(status.replace("_", " "), ui.status_tone(status)),
                ui.pill(f"🤝 → {name} ({d_type})", "info"),
                cls="ag-tags",
            )
        ]
        if goal_text:
            body.append(_md(goal_text))
        d_at = str(g.get("delegated_at") or "")[:19].replace("T", " ")
        created = str(g.get("created_at") or "")[:19].replace("T", " ")
        d_mid = str(g.get("delegated_message_id") or "")
        meta = []
        if created:
            meta.append(f"Created: {created}")
        if d_at:
            meta.append(f"Delegated at: {d_at}")
        if meta:
            body.append(ui.caption(" · ".join(meta)))
        if d_mid:
            body.append(
                ui.caption(
                    f"Reply correlation: outbox messages with "
                    f"`reply_to_id == {d_mid}` close this goal."
                )
            )
        notes = g.get("notes") or ""
        if notes:
            body.append(ui.info(Div(Strong("Notes: "), _md(notes))))
        out.append(
            ui.expander(
                ui.esc(f"{icon} 🤝 {goal_id} — {preview}"),
                *body,
                expanded=(status == "in_progress"),
            )
        )
    return Div(*out)


def _render_config(agent: dict):
    name = agent.get("name") or "?"
    model = agent.get("model")
    effort = agent.get("effort")
    out = [
        ui.stat_list(
            [
                ("Type", f"`{agent.get('type') or '?'}`"),
                ("Status", f"`{agent.get('status') or '?'}`"),
                ("Model", f"`{model}`" if model else "_(default)_"),
                ("Effort", f"`{effort}`" if effort else "_(default)_"),
            ]
        )
    ]
    resp = str(agent.get("responsibilities") or "").strip()
    if resp:
        out += [ui.md("**Responsibilities**"), _md(resp)]
    sp = str(agent.get("system_prompt") or "").strip()
    if sp:
        out += [
            ui.md("**System prompt** (appended to shared prompt)"),
            ui.code(sp, "markdown", wrap=True),
        ]
    rules = agent.get("outbox_routing_rules")
    if isinstance(rules, list) and rules:
        out += [ui.md("**Outbox routing rules**"), ui.json_view(rules)]
    caps = agent.get("capabilities")
    if isinstance(caps, list) and caps:
        out += [ui.md("**Capabilities**"), ui.json_view(caps)]
    out.append(ui.expander(f"Raw agents.json entry for `{name}`", ui.json_view(agent)))
    return Div(*out)


def _render_actions(agent: dict, form: dict | None = None):
    """Send-message form (mirrors app/commands_tab.py) + operator actions."""
    name = agent.get("name") or ""
    form = form or {}
    out = [ui.subheader("Send a message")]
    if form.get("error"):
        out.append(ui.warning(form["error"]))
    out.append(
        Form(
            Input(type="hidden", name="name", value=name),
            ui.selectbox(
                "Type", "cmd_type", ["goal", "message"], value=form.get("cmd_type")
            ),
            ui.text_input(
                "Subject (optional)",
                "subject",
                value=form.get("subject", ""),
                placeholder="Short summary",
            ),
            ui.text_area(
                "Content",
                "content",
                value=form.get("content", ""),
                placeholder="Enter your command or goal here...",
            ),
            ui.selectbox(
                "Priority",
                "priority",
                [(1, "P1 (highest)"), (2, "P2"), (3, "P3"), (4, "P4"), (5, "P5")],
                value=form.get("priority", 3),
                help="P1 = highest priority, P5 = lowest",
            ),
            ui.submit("Send"),
            hx_post="agents/send",
            hx_target="#agents-root",
            hx_swap="outerHTML",
            hx_disabled_elt="find button[type=submit]",
            cls="ui-form",
        )
    )
    out += [ui.divider(), ui.subheader("Operator actions")]
    if agent.get("type") == "internal":
        out.append(
            Div(
                ui.btn(
                    "🧹 Clear chat",
                    hx_post="agents/clear",
                    hx_vals=json.dumps({"name": name, "what": "chat"}),
                    hx_confirm=f"Clear the chat history of {name}?",
                    hx_target="#agents-root",
                    hx_swap="outerHTML",
                ),
                ui.btn(
                    "🔄 Clear session",
                    hx_post="agents/clear",
                    hx_vals=json.dumps({"name": name, "what": "session"}),
                    hx_confirm=f"Reset the SDK session of {name}?",
                    hx_target="#agents-root",
                    hx_swap="outerHTML",
                ),
                cls="ag-actions",
            )
        )
    else:
        out.append(
            ui.caption(
                "clear_chat / clear_session are internal-agent only — external "
                "agents do not run an SDK session inside this container."
            )
        )
    return Div(*out)


def _handle_send_message(
    agent: dict,
    *,
    content: str,
    subject: str = "",
    cmd_type: str = "message",
    priority: int = 3,
) -> tuple[str, str]:
    """Queue an envelope into the agent's inbox.

    Returns ``(level, message)`` — level is ``success`` | ``warning`` | ``error``.
    """
    content = (content or "").strip()
    subject = (subject or "").strip()
    if not content:
        return "warning", "Content cannot be empty."
    target = _agent_inbox_path(agent)
    if target is None:
        return "error", "Agent has no `inbox` path in agents.json — cannot deliver."
    envelope: dict = {
        "id": str(uuid.uuid4()),
        "type": cmd_type,
        "subject": subject,
        "content": content,
        # source="portal" (origin). No transport — the portal writes directly to
        # the inbox, so source already says how it arrived (no duplication).
        # Inlined to avoid a cross-root import from app/ into services/.
        "from": {"source": _PORTAL_SOURCE, "role": "owner"},
        "priority": priority,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "reply_to": _REPLY_TO,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    if write_to_inbox([envelope], inbox_file=target, dedup=False):
        return "success", f"Queued {cmd_type} command to inbox (priority {priority})."
    return "error", "write_to_inbox failed — check the daemon log."


def _handle_clear_flag(name: str, flag: str, label: str) -> tuple[str, str]:
    """Set a control flag for *name* in agents.json. Returns ``(level, message)``."""
    ok, matched = set_agent_control_flag([name], flag, agents_file=_AGENTS_FILE)
    if not ok:
        return "error", "Failed to update agents.json (lock held / write error)."
    if name in matched:
        return (
            "success",
            f"Queued clear-{label} for {name!r}; daemon applies within ~10 s.",
        )
    return "warning", f"{name!r} not found in agents.json — has it just been removed?"


def _render_health(agent: dict, errors: list[dict] | None = None):
    """Per-agent errors from server_errors.json — including service-level turn
    timeouts logged by the internal_agent_chat daemon."""
    from app.data.metrics import load_agent_error_metrics

    name = agent.get("name") or ""
    # Counts come pre-computed from the DuckDB metrics store; the error list
    # below is still read from server_errors.json, which is raw log content.
    stats = load_agent_error_metrics(name)
    if errors is None:
        errors = _load_agent_errors(name)

    now = datetime.now(timezone.utc)
    recent_hours = stats["recent_hours"]
    recent_window = timedelta(hours=recent_hours)

    # The two sources can disagree (store unavailable, or lagging a daemon poll
    # behind a just-logged error). Never claim fewer errors than are shown.
    recent_live = [
        e for e in errors if _is_within(e.get("timestamp"), now, recent_window)
    ]
    total = max(stats["total"], len(errors))
    recent_count = max(stats["recent_count"], len(recent_live))

    last_ts = stats["last_error_ts"] or (
        errors[0].get("timestamp", "") if errors else ""
    )
    last_str = "—"
    if last_ts:
        last_dt = parse_dt(last_ts)
        last_str = (
            _ago((now - last_dt).total_seconds()) if last_dt else str(last_ts)[:10]
        )
    out = [
        ui.kpis(
            ui.metric("Total errors (all time)", total),
            ui.metric(
                f"Errors (last {recent_hours}h)",
                recent_count,
                delta=("⚠ active" if recent_count >= _HEALTH_WARNING_COUNT else None),
                delta_color="normal" if recent_count == 0 else "inverse",
            ),
            ui.metric("Last error", last_str),
        )
    ]

    if not errors:
        out.append(ui.success(f"No errors logged for **{name}**."))
        return Div(*out)

    if recent_count >= _HEALTH_WARNING_COUNT:
        out.append(
            ui.warning(
                f"{recent_count} error(s) in the last {recent_hours}h — "
                "consider restarting the agent or checking the service log."
            )
        )
    elif recent_count > 0:
        out.append(
            ui.info(
                f"{recent_count} error(s) in the last {recent_hours}h "
                "(below warning threshold)."
            )
        )
    else:
        out.append(
            ui.success(f"No recent errors for **{name}** (last {recent_hours}h).")
        )

    out.append(ui.subheader("Error log"))
    out.append(
        ui.caption(
            f"Showing {len(errors)} entries from server_errors.json filtered for "
            f"`{name}`. Entries expire after the log reaches 20 items."
        )
    )
    for err in errors:
        ts = str(err.get("timestamp", "") or "")
        error_msg = str(err.get("error", "unknown"))
        error_type = err.get("error_type", "")
        context = err.get("context", "")
        source_type = err.get("source_type", "")
        err_dt = parse_dt(ts)
        age_str = _ago((now - err_dt).total_seconds()) if err_dt else ts[:10]
        is_recent = _is_within(ts, now, recent_window)
        icon = "🔴" if is_recent else "⚪"
        label = f"{icon} {ts[:16]} ({age_str}) — {error_msg}" + (
            f" [{source_type}]" if source_type else ""
        )
        body = []
        if error_type:
            body.append(ui.caption(f"Type: `{error_type}`"))
        if context:
            body.append(ui.caption(f"Context: `{context}`"))
        if err.get("traceback"):
            body.append(ui.code(err.get("traceback"), "python"))
        out.append(
            ui.expander(
                ui.esc(label),
                *(body or [ui.caption("(no details)")]),
                expanded=is_recent,
            )
        )
    return Div(*out)


# ─── top-level render ────────────────────────────────────────────────────


def _guard(label, fn, *args, **kwargs):
    return ui.guard("Agents", label, fn, *args, **kwargs)


def _selected(sess, agents: list[dict]) -> dict:
    want = ui.state(sess).get("agents_selected")
    agent = next((a for a in agents if a.get("name") == want), None)
    return agent or agents[0]


def render(req, sess, form: dict | None = None):
    out = [_CSS, ui.subheader("Agents")]
    agents = _load_agents()
    if not agents:
        out.append(
            ui.info(
                "No internal or external agents are registered. Use "
                "`scripts/register_internal_agent.py` or "
                "`scripts/register_external_agent.py` to add one."
            )
        )
        return Div(*out, id="agents-root")

    agent = _selected(sess, agents)
    name = agent.get("name") or ""
    options = [
        (
            a.get("name"),
            f"{'🤖' if a.get('type') == 'internal' else '🛰️'} {a.get('name')}  "
            f"({a.get('type')}, {a.get('status') or '?'})",
        )
        for a in agents
    ]
    out.append(
        Div(
            ui.selectbox(
                "Agent",
                "name",
                options,
                value=name,
                hx_get="agents/select",
                hx_trigger="change",
                hx_target="#agents-root",
                hx_swap="outerHTML",
            ),
            cls="ag-picker",
        )
    )

    delegated_goals = _load_agent_goals(name)
    agent_errors = _load_agent_errors(name)
    goal_label = f"🎯 Goals ({len(delegated_goals)})" if delegated_goals else "🎯 Goals"
    health_label = f"🏥 Health ({len(agent_errors)})" if agent_errors else "🏥 Health"
    items = [
        ("💬 Chat", _guard("Chat", _render_chat_fragment, name)),
        ("📥 Inbox", _guard("Inbox", _render_inbox, agent)),
        (goal_label, _guard("Goals", _render_goals, agent, delegated_goals)),
        ("⚙️ Config", _guard("Config", _render_config, agent)),
        ("🛠️ Actions", _guard("Actions", _render_actions, agent, form)),
        (health_label, _guard("Health", _render_health, agent, agent_errors)),
    ]
    # Keep the Actions sub-tab open after a send/clear action re-renders.
    active = 4 if form is not None else 0
    tabs = ui.tabs(items, key="agtabs")
    if active:
        _activate_tab(tabs, active)
    out.append(tabs)
    return Div(*out, id="agents-root")


def _activate_tab(tabs_ft, idx: int) -> None:
    """Make sub-tab *idx* the initially active one in a ``ui.tabs`` tree."""
    bar, panels = tabs_ft.children
    for group in (bar.children, panels.children):
        for i, el in enumerate(group):
            classes = [
                c for c in str(el.attrs.get("class", "")).split() if c != "active"
            ]
            if i == idx:
                classes.append("active")
            el.attrs["class"] = " ".join(classes)


def register(rt):
    @rt("/agents/select")
    def get_select(req, sess, name: str = ""):
        ui.state(sess)["agents_selected"] = name
        return render(req, sess)

    @rt("/agents/chat")
    def get_chat(req, sess, name: str = ""):
        return _guard("Chat", _chat_body, name)

    @rt("/agents/send", methods=["post"])
    def post_send(
        req,
        sess,
        name: str = "",
        cmd_type: str = "message",
        subject: str = "",
        content: str = "",
        priority: int = 3,
    ):
        if cmd_type not in ("goal", "message"):
            cmd_type = "message"
        try:
            priority = max(1, min(5, int(priority or 3)))
        except (TypeError, ValueError):
            priority = 3
        ui.state(sess)["agents_selected"] = name
        agent = next((a for a in _load_agents() if a.get("name") == name), None)
        if agent is None:
            ui.toast(sess, f"Agent {name!r} is not registered.", "error")
            return render(req, sess, form={})
        level, msg = _handle_send_message(
            agent,
            cmd_type=cmd_type,
            subject=subject,
            content=content,
            priority=priority,
        )
        if level == "success":
            ui.toast(sess, msg, "success")
            return render(req, sess, form={})
        # Keep the user's input on validation / delivery failure.
        return render(
            req,
            sess,
            form={
                "error": msg,
                "cmd_type": cmd_type,
                "subject": subject,
                "content": content,
                "priority": priority,
            },
        )

    @rt("/agents/clear", methods=["post"])
    def post_clear(req, sess, name: str = "", what: str = ""):
        flags = {
            "chat": AGENT_CONTROL_CLEAR_CHAT,
            "session": AGENT_CONTROL_CLEAR_SESSION,
        }
        ui.state(sess)["agents_selected"] = name
        agent = next((a for a in _load_agents() if a.get("name") == name), None)
        if what not in flags:
            ui.toast(sess, f"Unknown action: {what}", "error")
        elif agent is None or agent.get("type") != "internal":
            ui.toast(
                sess, "clear-chat / clear-session are internal-agent only.", "error"
            )
        else:
            level, msg = _handle_clear_flag(name, flags[what], what)
            ui.toast(sess, msg, level)
        return render(req, sess, form={})
