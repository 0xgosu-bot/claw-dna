"""Quick Glance — drawer pane (``#section-glance``).

Compact Goals / Inbox / Outbox summary plus the next upcoming scheduled tasks.
The pane outlives tab navigation, so it polls every 60s (skipped while the user
is hovering / reading an expanded row); Command Center write actions also
refresh it out-of-band.

Routes:
    GET /glance?filter=X  → re-rendered section (filter switch / poll)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fasthtml.common import A, Code, Details, Div, NotStr, Span, Strong, Style, Summary
from markdown_it import MarkdownIt

from app import ui
from app.data import load_goals, load_inbox, load_outbox, load_scheduled_tasks
from app.shared import parse_dt

FILTERS = ["All", "Goals", "Inbox", "Outbox", "Upcoming"]
MAX_ITEMS = 10
CONTAINER_HEIGHT = 320
MAX_UPCOMING = 5

# Message bodies are user/agent text — raw HTML is escaped.
_MD_SAFE = MarkdownIt("gfm-like", {"html": False, "linkify": False})

_INBOX_TONES = {"goal": "info", "message": "accent", "bash": "warning"}


def _md(text) -> Div:
    return Div(NotStr(_MD_SAFE.render(str(text or ""))), cls="md")


def _time_ago(ts_str):
    """Convert ISO timestamp to relative time string."""
    if not ts_str:
        return ""
    dt = parse_dt(ts_str)
    if dt is None:
        return str(ts_str)[:10]
    delta = (datetime.now(timezone.utc) - dt).total_seconds()
    if delta < 0:
        return "just now"
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


def _extract_ts(item):
    """Extract the best timestamp string for sorting."""
    return (
        item.get("updated_at") or item.get("created_at") or item.get("timestamp") or ""
    )


def _build_items(goals, inbox, outbox, filter_cat):
    """Build a unified list of compact display items, newest-first."""
    items = []

    if filter_cat in ("All", "Goals"):
        # "All" shows only active goals to save space; "Goals" shows everything
        _active_statuses = ("in_progress", "pending")
        goal_list = (
            goals
            if filter_cat == "Goals"
            else [g for g in goals if g.get("status") in _active_statuses]
        )
        for g in goal_list:
            status = g.get("status", "pending")
            items.append(
                {
                    "cat": "goal",
                    "icon": "🎯",
                    "badge_text": status.replace("_", " ").replace("-", " "),
                    "tone": ui.status_tone(status),
                    "text": g.get("goal") or g.get("content") or "",
                    "ts": _extract_ts(g),
                    "pinned": False,
                    "raw": g,
                }
            )

    if filter_cat in ("All", "Inbox"):
        for item in inbox:
            cmd_t = item.get("type", "?")
            items.append(
                {
                    "cat": "inbox",
                    "icon": "📥",
                    "badge_text": cmd_t,
                    "tone": _INBOX_TONES.get(cmd_t, "neutral"),
                    "text": item.get("content") or "",
                    "ts": item.get("timestamp") or "",
                    "pinned": False,
                    "raw": item,
                }
            )

    if filter_cat in ("All", "Outbox"):
        for item in outbox:
            is_human = item.get("type") == "needs_human"
            items.append(
                {
                    "cat": "outbox",
                    "icon": "🔔" if is_human else "📤",
                    "badge_text": (
                        "needs human" if is_human else (item.get("type") or "response")
                    ),
                    "tone": "danger" if is_human else "success",
                    "text": item.get("subject") or item.get("content") or "",
                    "ts": item.get("timestamp") or "",
                    "pinned": is_human,
                    "raw": item,
                }
            )

    # Sort: pinned items first, then newest-first by timestamp
    items.sort(key=lambda x: (x["pinned"], x["ts"] != "", str(x["ts"])), reverse=True)
    return items


def _fmt_in(delta: float) -> str:
    if delta < 60:
        return f"in {int(delta)}s"
    if delta < 3600:
        return f"in {int(delta // 60)}m"
    if delta < 86400:
        return f"in {delta / 3600:.1f}h"
    return f"in {delta / 86400:.1f}d"


def _next_trigger(task, now):
    """Return (next_dt or None, display_str) for a scheduled task."""
    if not task.get("enabled", True):
        return None, "disabled"

    ttype = task.get("schedule_type", "")
    last_run = parse_dt(task.get("last_run"))

    if ttype == "interval":
        interval_min = task.get("interval_minutes", 0)
        if interval_min <= 0:
            return None, "invalid"
        if last_run is None:
            return now, "due now"
        nxt = last_run + timedelta(minutes=interval_min)
        delta = (nxt - now).total_seconds()
        if delta <= 0:
            return nxt, "overdue"
        return nxt, _fmt_in(delta)

    if ttype == "once":
        if last_run is not None:
            return None, "already ran"
        run_at = parse_dt(task.get("run_at"))
        if not run_at:
            return None, "no run_at"
        delta = (run_at - now).total_seconds()
        if delta <= 0:
            return run_at, "overdue"
        return run_at, _fmt_in(delta)

    if ttype == "cron":
        return None, f"cron {task.get('schedule', '?')}"

    return None, "?"


# ── Rendering ────────────────────────────────────────────────────────────
_CSS = Style("""
#glance-root .gl-head { display:flex; flex-wrap:wrap; align-items:center; gap:.5rem; margin:0 0 .5rem; }
#glance-root .gl-counts { display:flex; flex-wrap:wrap; gap:.6rem; font-size:13px; color:var(--text-2); font-variant-numeric:tabular-nums; }
#glance-root .gl-counts .alert-count { color:var(--danger); font-weight:600; }
#glance-root .gl-filter { display:flex; flex-wrap:wrap; gap:2px; background:var(--surface); border:1px solid var(--border); border-radius:var(--radius-sm); padding:3px; margin:0 0 .7rem; }
#glance-root .gl-filter a { flex:1 1 auto; text-align:center; padding:.22rem .55rem; border-radius:5px; color:var(--muted); font-size:12.5px; font-weight:500; cursor:pointer; white-space:nowrap; }
#glance-root .gl-filter a:hover { color:var(--text); text-decoration:none; background:var(--surface-2); }
#glance-root .gl-filter a.active { background:var(--surface-3); color:var(--text); }
#glance-root .gl-list { border:1px solid var(--border); border-radius:var(--radius); background:var(--surface); overflow-y:auto; }
#glance-root .gl-item { border-bottom:1px solid var(--border); }
#glance-root .gl-item:last-of-type { border-bottom:0; }
#glance-root .gl-item.pinned { box-shadow:inset 3px 0 0 var(--danger); }
#glance-root .gl-item > summary { list-style:none; cursor:pointer; display:grid; grid-template-columns:auto auto minmax(0,1fr) auto; align-items:center; gap:.45rem; padding:.45rem .7rem; font-size:13px; }
#glance-root .gl-item > summary::-webkit-details-marker { display:none; }
#glance-root .gl-item > summary:hover, #glance-root .gl-item[open] > summary { background:var(--surface-2); }
#glance-root .gl-text { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; color:var(--text); }
#glance-root .gl-age { color:var(--faint); font-size:11.5px; white-space:nowrap; }
#glance-root .gl-detail { padding:.5rem .8rem .7rem; background:var(--bg-elev); border-top:1px solid var(--border); font-size:13px; }
#glance-root .gl-tags { display:flex; flex-wrap:wrap; gap:.3rem; margin-bottom:.35rem; }
#glance-root .gl-more { padding:.45rem .7rem; text-align:center; }
#glance-root .gl-due { color:var(--danger); }
""")


def _filter(sess) -> str:
    f = ui.state(sess).get("glance_filter", "All")
    return f if f in FILTERS else "All"


def _filter_bar(active: str):
    return Div(
        *[
            A(
                f,
                cls="active" if f == active else "",
                hx_get=f"glance?filter={f}",
                hx_target="#glance-root",
                hx_swap="outerHTML",
                role="tab",
                aria_selected="true" if f == active else "false",
            )
            for f in FILTERS
        ],
        cls="gl-filter",
        role="tablist",
        aria_label="Filter",
    )


def _ts_short(v) -> str:
    return str(v or "")[:19].replace("T", " ")


def _detail(item):
    """Full detail content of an expanded row."""
    raw = item["raw"]
    cat = item["cat"]
    badge = ui.pill(item["badge_text"], item["tone"])
    out = []
    if cat == "goal":
        tags = [badge]
        if raw.get("source"):
            tags.append(ui.pill(f"source: {raw.get('source')}", "neutral"))
        out.append(Div(*tags, cls="gl-tags"))
        out.append(_md(raw.get("goal") or raw.get("content") or ""))
        if raw.get("notes"):
            out.append(ui.info(Div(Strong("Notes: "), _md(raw.get("notes")))))
        created_raw = raw.get("created_at", "")
        updated_raw = raw.get("updated_at", "")
        if created_raw:
            out.append(ui.caption(f"Created: {_ts_short(created_raw)}"))
        if updated_raw and updated_raw != created_raw:
            out.append(ui.caption(f"Updated: {_ts_short(updated_raw)}"))
    elif cat == "inbox":
        out.append(Div(badge, cls="gl-tags"))
        out.append(_md(raw.get("content") or ""))
        if raw.get("timestamp"):
            out.append(ui.caption(f"Queued: {_ts_short(raw.get('timestamp'))}"))
        if raw.get("priority") is not None:
            out.append(ui.caption(f"Priority: {raw.get('priority')}"))
    elif cat == "outbox":
        subject = raw.get("subject", "")
        content = raw.get("content") or ""
        if raw.get("type") == "needs_human":
            out.append(
                ui.warning(Div(Strong(subject or "Action required"), _md(content)))
            )
        else:
            out.append(Div(badge, cls="gl-tags"))
            if subject:
                out.append(Strong(subject))
            out.append(_md(content))
        if raw.get("timestamp"):
            out.append(ui.caption(f"Sent: {_ts_short(raw.get('timestamp'))}"))
    return out


def _row(item):
    text = item["text"] if isinstance(item["text"], str) else str(item["text"])
    preview = text[:80] + ("..." if len(text) > 80 else "")
    attrs = {"open": True} if item["pinned"] else {}
    return Details(
        Summary(
            Span(("🔴 " if item["pinned"] else "") + item["icon"]),
            ui.pill(item["badge_text"], item["tone"]),
            Span(preview or "—", cls="gl-text", title=text[:300]),
            Span(_time_ago(item["ts"]), cls="gl-age"),
        ),
        Div(*_detail(item), cls="gl-detail"),
        cls=f"gl-item {'pinned' if item['pinned'] else ''}".strip(),
        **attrs,
    )


def _upcoming_tasks():
    """Up to 5 upcoming scheduled tasks sorted by next trigger time."""
    tasks = load_scheduled_tasks() or []
    now = datetime.now(timezone.utc)
    upcoming = []
    for t in tasks:
        if not t.get("enabled", True):
            continue
        nxt_dt, nxt_str = _next_trigger(t, now)
        upcoming.append((nxt_dt, nxt_str, t))
    # Tasks with a concrete next_dt first (by time), then cron (no dt) last
    upcoming.sort(key=lambda x: (x[0] is None, x[0] or now))
    upcoming = upcoming[:MAX_UPCOMING]
    if not upcoming:
        return ui.empty("No upcoming scheduled tasks.", icon="⏱")
    rows = []
    for _nxt_dt, nxt_str, t in upcoming:
        due = "overdue" in nxt_str or "due now" in nxt_str
        rows.append(
            [
                Code(str(t.get("id", "?"))),
                Span((t.get("content") or "")[:60], cls="muted small"),
                Span(str(t.get("schedule_type", "?")), cls="faint small"),
                Span(nxt_str, cls=f"nowrap small {'gl-due' if due else 'faint'}"),
            ]
        )
    return Div(
        Div(Strong("Upcoming Tasks"), f"  ⏱ {len(upcoming)}", cls="mb-1"),
        ui.mini_table(
            ["ID", "Content", "Schedule", "Next"], rows, align=["l", "l", "l", "r"]
        ),
    )


def _body(filter_cat: str, goals, inbox, outbox):
    if filter_cat == "Upcoming":
        return _upcoming_tasks()
    items = _build_items(goals, inbox, outbox, filter_cat)
    if not items:
        return ui.caption("Nothing to show.")
    overflow = len(items) - MAX_ITEMS
    return Div(
        *[_row(it) for it in items[:MAX_ITEMS]],
        (
            ui.caption(
                f"... and {overflow} more — see Command Center for full details",
                cls="ui-caption gl-more",
            )
            if overflow > 0
            else ""
        ),
        cls="gl-list",
        style=f"max-height:{CONTAINER_HEIGHT}px",
    )


def render(req, sess):
    filter_cat = _filter(sess)
    goals = load_goals() or []
    inbox = load_inbox() or []
    outbox = load_outbox() or []
    active_goals = [g for g in goals if g.get("status") in ("in_progress", "pending")]
    needs_human = [o for o in outbox if o.get("type") == "needs_human"]
    counts = [
        Span(f"🎯 {len(active_goals)}", title="Active goals"),
        Span(f"📥 {len(inbox)}", title="Inbox"),
        Span(f"📤 {len(outbox)}", title="Outbox"),
    ]
    if needs_human:
        counts.append(
            Span(f"🔔 {len(needs_human)}", title="Needs human", cls="alert-count")
        )
    return Div(
        _CSS,
        Div(
            Div("Quick Glance", cls="section-title"),
            Div(*counts, cls="gl-counts"),
            cls="gl-head",
        ),
        _filter_bar(filter_cat),
        _body(filter_cat, goals, inbox, outbox),
        id="glance-root",
        hx_get="glance",
        hx_trigger=(
            "every 60s [!this.matches(':hover') && !this.matches(':focus-within')"
            " && !this.querySelector('details.gl-item:not(.pinned)[open]')]"
        ),
        hx_swap="outerHTML",
    )


def register(rt):
    @rt("/glance")
    def get_glance(req, sess, filter: str = ""):
        if filter in FILTERS:
            ui.state(sess)["glance_filter"] = filter
        return render(req, sess)
