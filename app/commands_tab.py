"""
Tab: Command Center — goal/message form, cycle command history, goals, inbox/outbox.

Enum Reference: See prompts/enum.md → Message Type for valid command types, Goal Status for status values.

Routes (slug "commands"):
    POST /commands/send          → queue_to_inbox
    GET  /commands/history?n=N   → command-history block only
    POST /commands/goal-status   → update_goal_status
    POST /commands/inbox-delete  → delete_inbox_item
    POST /commands/outbox-clear  → clear_outbox
Write actions re-render the tab body and refresh Quick Glance out-of-band.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fasthtml.common import (
    Button,
    Div,
    Form,
    Hidden,
    Input,
    NotStr,
    Option,
    Select,
    Span,
    Strong,
    Style,
)
from markdown_it import MarkdownIt

from app import ui
from app.shared import message_source
from app.data import (
    clear_outbox,
    delete_inbox_item,
    load_goals,
    load_inbox,
    load_inbox_history,
    load_outbox,
    load_outbox_history,
    queue_to_inbox,
    update_goal_status,
)

# ── Status / type icons ──────────────────────────────────────
# See prompts/enum.md for complete enum definitions
_STATUS_ICONS = {
    "completed": "✅",
    "failed": "❌",
    "in_progress": "🔄",
    "pending": "⏳",
}
_TYPE_ICONS = {
    # Inbox types
    "goal": "🎯",
    "message": "💬",
    "bash": "⚡",
    # Outbox types
    "response": "📤",
    "needs_human": "🆘",
    "goal_complete": "✅",
    "goal_failed": "❌",
}
_TYPE_TONES = {
    "goal": "info",
    "message": "accent",
    "bash": "warning",
    "response": "success",
    "needs_human": "danger",
    "goal_complete": "success",
    "goal_failed": "danger",
}
_STATUS_OPTIONS = ["pending", "in_progress", "completed", "failed"]
_SHOW_N = [1, 5, 25, 100]

# Message bodies are user/agent text — raw HTML is escaped.
_MD_SAFE = MarkdownIt("gfm-like", {"html": False, "linkify": False})


def _md(text) -> Div:
    return Div(NotStr(_MD_SAFE.render(str(text or ""))), cls="md")


def _as_text(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _ts(v, n: int = 19) -> str:
    return str(v or "")[:n].replace("T", " ")


_CSS = Style("""
#cmd-root .cmd-prio { display:flex; align-items:center; gap:.6rem; }
#cmd-root .cmd-prio input[type=range] { flex:1; accent-color:var(--primary); }
#cmd-root .cmd-prio output { min-width:1.5ch; font-weight:600; font-variant-numeric:tabular-nums; }
#cmd-root .hist-head { display:flex; align-items:center; justify-content:space-between; gap:1rem; }
#cmd-root .hist-head select { width:auto; min-width:5rem; }
#cmd-root .row-tags { display:flex; flex-wrap:wrap; gap:.35rem; margin-bottom:.4rem; }
#cmd-root .row-foot { max-width:260px; margin-top:.5rem; }
""")


def _chat_msg(role: str, *children):
    return Div(
        Div("🧑" if role == "user" else "🤖", cls="avatar"),
        Div(*children, cls="content"),
        cls=f"chat-msg {role}",
    )


def _tabs(items, active: int = 0, key: str = "cmdtabs"):
    """Client-side tabs (ui.tabs markup) with a selectable initially-active
    panel, so a re-render after an action keeps the user on the same sub-tab."""
    btns, panels = [], []
    for i, (label, content) in enumerate(items):
        a = "active" if i == active else ""
        btns.append(
            Button(label, cls=f"ui-tab-btn {a}", type="button", data_tab=f"{key}-{i}")
        )
        panels.append(Div(content, cls=f"ui-tab-panel {a}", data_panel=f"{key}-{i}"))
    return Div(
        Div(*btns, cls="ui-tab-bar"), Div(*panels, cls="ui-tab-panels"), cls="ui-tabs"
    )


# ── Command form ─────────────────────────────────────────────
def _command_form(error: str | None = None, cmd_type="goal", content="", priority=3):
    return Div(
        ui.subheader("Queue Command For Next Cycle"),
        ui.error(error) if error else "",
        Form(
            ui.selectbox("Type", "cmd_type", ["goal", "message"], value=cmd_type),
            ui.text_area(
                "Content",
                "content",
                value=content,
                placeholder="Enter your command or goal here...",
            ),
            ui._field(
                "Priority",
                Div(
                    Input(
                        type="range",
                        name="priority",
                        min="1",
                        max="5",
                        step="1",
                        value=str(priority),
                        oninput="this.nextElementSibling.value=this.value",
                        aria_label="Priority",
                    ),
                    NotStr(f"<output>{int(priority)}</output>"),
                    cls="cmd-prio",
                ),
                help="1 = highest priority, 5 = lowest",
            ),
            ui.submit("Send"),
            hx_post="commands/send",
            hx_target="#tab-body",
            hx_swap="innerHTML",
            hx_disabled_elt="find button[type=submit]",
            cls="ui-form",
        ),
    )


# ── Cycle command history ────────────────────────────────────
def _history_events():
    """Merge user commands and agent responses into a unified timeline.

    User side: inbox_history.json — the inbox archived by cycle_close, covering
    every source (portal, Telegram, Slack, internal/external agents).
    """
    events = []
    for cmd in load_inbox_history() or []:
        events.append(
            {
                "ts": cmd.get("timestamp", ""),
                "role": "user",
                "type": cmd.get("type", "message"),
                "source": message_source(cmd) or cmd.get("channel") or "",
                "content": _as_text(cmd.get("content", "")),
            }
        )
    for msg in load_outbox_history() or []:
        events.append(
            {
                "ts": msg.get("timestamp", ""),
                "role": "agent",
                "type": msg.get("type", "response"),
                "subject": msg.get("subject", ""),
                "content": _as_text(msg.get("content", "")),
            }
        )
    events.sort(key=lambda e: str(e.get("ts") or ""))
    return events


def _history_list(show_n: int):
    events = _history_events()
    if not events:
        return ui.caption("No command history yet.")
    out = []
    # Most recent N, most recent first
    for ev in reversed(events[-show_n:]):
        ts_str = _ts(ev.get("ts"))
        if ev["role"] == "user":
            c = ev["content"]
            out.append(
                _chat_msg(
                    "user",
                    ui.caption(
                        f"**You** [{ui.esc(ev['type'])}]"
                        + (f" via {ui.esc(ev['source'])}" if ev.get("source") else "")
                        + f"  ·  {ts_str}"
                    ),
                    _md(c[:500] + ("..." if len(c) > 500 else "")),
                )
            )
            continue
        subj = ev.get("subject", "")
        label = f"**Agent**  ·  {ts_str}" + (f"  ·  _{ui.esc(subj)}_" if subj else "")
        body = ev.get("content", "") or ""
        parts = [ui.caption(label)]
        if ev.get("type") == "needs_human":
            parts.append(
                ui.warning(_md(body if len(body) <= 800 else body[:800] + "..."))
            )
            if len(body) > 800:
                parts.append(ui.expander("Show full message", ui.warning(_md(body))))
        elif len(body) > 800:
            parts.append(ui.expander("Show full response", _md(body)))
            parts.append(_md(body[:800] + "..."))
        else:
            parts.append(_md(body))
        out.append(_chat_msg("assistant", *parts))
    return Div(*out)


def _history_block(sess):
    show_n = ui.state(sess).get("cmd_hist_limit", 1)
    sel = Select(
        *[Option(str(n), value=str(n), selected=(n == show_n)) for n in _SHOW_N],
        name="n",
        cls="ui-input",
        aria_label="Show",
        title="Show",
        hx_get="commands/history",
        hx_target="#cmd-history",
        hx_swap="outerHTML",
        hx_trigger="change",
    )
    return Div(
        Div(ui.subheader("Cycle Command History"), sel, cls="hist-head"),
        _history_list(show_n),
        id="cmd-history",
    )


# ── Goals / Inbox / Outbox ───────────────────────────────────
def _goals_panel(goals):
    if not goals:
        return ui.caption("No goals yet.")
    out = []
    for i, g in enumerate(goals):
        status = g.get("status", "pending")
        goal_id = g.get("id", f"goal-{i+1}")
        goal_text = _as_text(g.get("goal") or g.get("content") or "")
        preview = goal_text[:100] + ("..." if len(goal_text) > 100 else "")
        icon = _STATUS_ICONS.get(status, "•")
        created = (g.get("created_at") or "")[:10]

        tags = [
            ui.pill(status.replace("_", " ").replace("-", " "), ui.status_tone(status))
        ]
        source = g.get("source", "")
        if source:
            tags.append(ui.pill(f"source: {source}", "neutral"))
        body = [Div(*tags, cls="row-tags"), _md(goal_text)]
        if created:
            body.append(ui.caption(f"Created: {created}"))
        notes = g.get("notes", "")
        if notes:
            body.append(ui.info(Div(Strong("Notes: "), _md(notes))))

        # Status change control (normalize legacy "in-progress" → "in_progress")
        status_normalized = status.replace("-", "_") if status else "pending"
        if status_normalized not in _STATUS_OPTIONS:
            status_normalized = "pending"
        body.append(
            Form(
                Hidden(name="idx", value=str(i)),
                Hidden(name="goal_id", value=str(goal_id)),
                ui.selectbox(
                    "Change status",
                    "status",
                    _STATUS_OPTIONS,
                    value=status_normalized,
                    hx_post="commands/goal-status",
                    hx_trigger="change",
                    hx_target="#tab-body",
                    hx_swap="innerHTML",
                ),
                cls="row-foot",
            )
        )
        out.append(
            ui.expander(
                f"{icon} {ui.esc(goal_id)} — {ui.esc(preview)}",
                *body,
                expanded=(status == "in_progress"),
            )
        )
    return Div(*out)


def _inbox_panel(inbox):
    if not inbox:
        return ui.caption("Empty inbox.")
    out = []
    for i, item in enumerate(inbox):
        cmd_t = item.get("type", "?")
        content = _as_text(item.get("content") or "")
        preview = content[:100] + ("..." if len(content) > 100 else "")
        ts = _ts(item.get("timestamp", ""))
        out.append(
            ui.expander(
                f"{_TYPE_ICONS.get(cmd_t, '•')} [{ui.esc(cmd_t)}] {ui.esc(preview)}",
                Div(ui.pill(cmd_t, _TYPE_TONES.get(cmd_t, "neutral")), cls="row-tags"),
                _md(content),
                ui.caption(f"Queued: {ts}"),
                Form(
                    Hidden(name="idx", value=str(i)),
                    Hidden(name="ts", value=str(item.get("timestamp", ""))),
                    ui.btn("Delete", kind="danger", type="submit", cls="sm"),
                    hx_post="commands/inbox-delete",
                    hx_confirm="Delete this inbox item?",
                    hx_target="#tab-body",
                    hx_swap="innerHTML",
                ),
            )
        )
    return Div(*out)


def _outbox_panel(outbox):
    if not outbox:
        return ui.caption("Empty outbox.")
    out = [
        ui.btn(
            "Archive & Clear All",
            title="Archives messages to history before clearing",
            hx_post="commands/outbox-clear",
            hx_confirm="Archive all outbox messages to history and clear the outbox?",
            hx_target="#tab-body",
            hx_swap="innerHTML",
        )
    ]
    for item in outbox:
        item_type = item.get("type", "?")
        subject = item.get("subject", "") or ""
        content = _as_text(item.get("content") or "")
        ts = _ts(item.get("timestamp", ""))
        is_needs_human = item_type == "needs_human"
        label = subject or content[:100] or f"[{item_type}]"
        if len(label) > 100:
            label = label[:100] + "..."
        if is_needs_human:
            body = [ui.warning(Div(Strong(subject or "Action required"), _md(content)))]
        else:
            body = ([Strong(subject)] if subject else []) + [_md(content)]
        body.append(ui.caption(f"Sent: {ts}"))
        out.append(
            ui.expander(
                f"{'🔔' if is_needs_human else '📤'} {ui.esc(label)}",
                *body,
                expanded=is_needs_human,
            )
        )
    return Div(*out)


def render(req, sess, *, active_subtab: int = 0, form: dict | None = None):
    goals = load_goals() or []
    inbox = load_inbox() or []
    outbox = load_outbox() or []
    active_goals = [g for g in goals if g.get("status") in ("in_progress", "pending")]
    return Div(
        _CSS,
        _command_form(**(form or {})),
        ui.divider(),
        _history_block(sess),
        ui.divider(),
        ui.kpis(
            ui.metric(
                "Active Goals",
                len(active_goals),
                help=f"{len(goals)} total goals" if goals else None,
            ),
            ui.metric("Inbox", len(inbox)),
            ui.metric("Outbox", len(outbox)),
        ),
        _tabs(
            [
                (f"Goals ({len(goals)})", _goals_panel(goals)),
                (f"Inbox ({len(inbox)})", _inbox_panel(inbox)),
                (f"Outbox ({len(outbox)})", _outbox_panel(outbox)),
            ],
            active=active_subtab,
        ),
        id="cmd-root",
    )


def _with_glance(req, sess, body):
    """Also refresh the Quick Glance pane (out-of-band) after a write."""
    try:
        from app.glance import render as glance_render

        g = glance_render(req, sess)
        g.attrs["hx-swap-oob"] = "true"
        return body, g
    except Exception:
        return body


def register(rt):
    @rt("/commands/send", methods=["post"])
    def post_send(
        req, sess, cmd_type: str = "goal", content: str = "", priority: int = 3
    ):
        if cmd_type not in ("goal", "message"):
            cmd_type = "goal"
        priority = max(1, min(5, int(priority or 3)))
        if not content or not content.strip():
            return render(
                req,
                sess,
                form={
                    "error": "Content cannot be empty.",
                    "cmd_type": cmd_type,
                    "priority": priority,
                },
            )
        ts = datetime.now(timezone.utc).isoformat()
        queue_to_inbox(content.strip(), cmd_type, ts, priority=priority)
        ui.toast(
            sess,
            f"Queued {cmd_type} command to inbox (priority {priority}).",
            "success",
        )
        return _with_glance(req, sess, render(req, sess))

    @rt("/commands/history")
    def get_history(req, sess, n: int = 1):
        if n in _SHOW_N:
            ui.state(sess)["cmd_hist_limit"] = n
        return _history_block(sess)

    @rt("/commands/goal-status", methods=["post"])
    def post_goal_status(req, sess, idx: int = -1, goal_id: str = "", status: str = ""):
        goals = load_goals() or []
        if status not in _STATUS_OPTIONS:
            ui.toast(sess, f"Invalid status: {status}", "error")
        elif (
            not (0 <= idx < len(goals))
            or str(goals[idx].get("id", f"goal-{idx+1}")) != goal_id
        ):
            # goal.json changed under us (heartbeat / another browser) — refuse
            # to write to a now-different index.
            ui.toast(
                sess,
                "Goals changed since the page was rendered — reloaded, please retry.",
                "warning",
            )
        else:
            update_goal_status(idx, status)
            ui.toast(sess, f"{goal_id} → {status}", "success")
        return _with_glance(req, sess, render(req, sess, active_subtab=0))

    @rt("/commands/inbox-delete", methods=["post"])
    def post_inbox_delete(req, sess, idx: int = -1, ts: str = ""):
        inbox = load_inbox() or []
        if not (0 <= idx < len(inbox)) or str(inbox[idx].get("timestamp", "")) != ts:
            ui.toast(
                sess,
                "Inbox changed since the page was rendered — reloaded, please retry.",
                "warning",
            )
        else:
            delete_inbox_item(idx)
            ui.toast(sess, "Inbox item deleted.", "success")
        return _with_glance(req, sess, render(req, sess, active_subtab=1))

    @rt("/commands/outbox-clear", methods=["post"])
    def post_outbox_clear(req, sess):
        clear_outbox()
        ui.toast(sess, "Outbox archived & cleared.", "success")
        return _with_glance(req, sess, render(req, sess, active_subtab=2))
