"""Tab: Overview — suggestions, goal performance, evolution balance, health.

Sections: live health strip · Today at a Glance · Suggestions | Evolution
Balance · Goal Performance · Cycle Velocity · Recent Improvements (with an
HTMX "show last N" selector at ``overview/improvements``).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fasthtml.common import Div, Form, NotStr, Span, Style
from markdown_it import MarkdownIt

from app import ui
from app.shared import heartbeat_freshness
from app.shared import parse_dt as _safe_fromisoformat

# Category → semantic tone (colour comes from the design-system CSS vars)
_CATEGORY_TONES = {
    "capability": "info",
    "observability": "accent",
    "reliability": "success",
    "efficiency": "warning",
    "prompt_evolution": "danger",
}
_CATEGORY_ICONS = {
    "capability": "⚡",
    "observability": "👁️",
    "reliability": "🛡️",
    "efficiency": "⏩",
    "prompt_evolution": "✏️",
}
# Cycle type → chart colour token
_TYPE_COLORS = {
    "evolve": "--success",
    "goal": "--info",
    "bootstrap": "--warning",
    "self-heal": "--danger",
}
_STATUS_ICONS = {
    "idle": "🟡",
    "running": "🟢",
    "healing": "🔴",
    "bootstrapping": "🔵",
    "awaiting_first_heartbeat": "⚪",
}
_IMPROVEMENT_OPTIONS = [5, 10, 20, 50]

# Agent-written text is rendered as markdown with raw HTML disabled.
_SAFE_MD = MarkdownIt("gfm-like", {"html": False, "linkify": True})

_CSS = Style("""
#ov-root .ov-today-list { max-height: 280px; overflow-y: auto; border: 1px solid var(--border);
  border-radius: var(--radius-sm); padding: 6px 10px; font-family: var(--mono); }
#ov-root .ov-today-row { display: flex; align-items: flex-start; gap: 6px; padding: 5px 0;
  border-bottom: 1px solid var(--border); }
#ov-root .ov-today-row:last-child { border-bottom: none; }
#ov-root .ov-time { color: var(--faint); font-size: 11px; min-width: 36px; padding-top: 2px; }
#ov-root .ov-icons { font-size: 14px; }
#ov-root .ov-title { font-size: 12px; font-weight: 600; margin-right: 4px; }
#ov-root .ov-dur { color: var(--muted); font-size: 11px; margin-left: 4px; }
#ov-root .ov-summary { color: var(--text-2); font-size: 11px; margin-top: 1px; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; }
#ov-root .ov-chips { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 4px; }
#ov-root .ov-imp-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 4px; }
#ov-root .ov-imp-meta { color: var(--muted); font-size: 12px; margin-left: auto; }
""")


def _cstatus(c: dict, default: str = "") -> str:
    """Cycle status (newer cycle entries store it as ``cycle_status``)."""
    return c.get("cycle_status") or c.get("status") or default


def _cfield(e: dict, key: str, default=None):
    """Journal/cycle field under its current name (``cycle_number``,
    ``cycle_type``, ``cycle_category``, ``cycle_goal``) with a fallback to the
    pre-rename key (``cycle``, ``type``, ``category``, ``goal``)."""
    new = "cycle_number" if key == "cycle" else f"cycle_{key}"
    val = e.get(new)
    if val is None or val == "":
        val = e.get(key)
    return default if val is None or val == "" else val


def _safe_md(text):
    return ui.html(_SAFE_MD.render(str(text or "")), cls="md")


def _status_icon(status):
    return _STATUS_ICONS.get(status, "⚪")


def _cat_label(cat: str) -> str:
    return cat.replace("_", " ")


def _cat_pill(cat: str, count=None):
    text = f"{_CATEGORY_ICONS.get(cat, '•')} {_cat_label(cat)}"
    if count is not None:
        text += f" {count}"
    return ui.pill(text, _CATEGORY_TONES.get(cat, "neutral"))


def _int_or(v, default=-1):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _journal_by_cycle(limit: int) -> dict[int, dict]:
    from app.data import load_journal

    data = load_journal(limit=limit, offset=0)
    entries = data.get("entries", []) if isinstance(data, dict) else []
    out: dict[int, dict] = {}
    for je in entries:
        cn = _int_or(_cfield(je, "cycle"), None)
        if cn is not None:
            out[cn] = je
    return out


def _short_dur(dur) -> str:
    if not dur:
        return ""
    d = int(dur)
    return f"{d}s" if d < 60 else f"{d // 60}m{d % 60:02d}s"


# ── Health strip ──────────────────────────────────────────────────────────
def _health_strip(now_utc):
    from app.data import load_errors, load_goals, load_inbox, load_state

    state = load_state() or {}
    goals = load_goals() or []
    inbox = load_inbox() or []
    errors = load_errors() or []

    recent_errors = []
    for e in errors:
        ts = _safe_fromisoformat(e.get("timestamp", ""))
        if ts and (now_utc - ts) < timedelta(hours=24):
            recent_errors.append(e)

    active_goals = [g for g in goals if g.get("status") in ("in_progress", "pending")]
    hb_age, hb_icon = heartbeat_freshness(state.get("last_heartbeat", "—"))
    status = state.get("agent_status") or state.get("status", "unknown")

    out = [
        ui.kpis(
            ui.metric("Agent Status", f"{_status_icon(status)} {ui.esc(status)}"),
            ui.metric("Heartbeat", f"{hb_icon} {hb_age}"),
            ui.metric("Cycle #", state.get("cycle_number", 0)),
            ui.metric("Active Goals", len(active_goals)),
            ui.metric(
                "Tab Errors (24h)",
                f"🔴 {len(recent_errors)}" if recent_errors else "🟢 0",
            ),
        )
    ]
    if recent_errors:
        affected = sorted(set(str(e.get("tab", "?")) for e in recent_errors))
        out.append(
            ui.warning(
                f"**{len(recent_errors)} tab error(s)** in last 24h — affected: "
                f"{ui.esc(', '.join(affected))}. See ⚙️ System tab."
            )
        )
    if inbox:
        out.append(
            ui.info(
                f"**{len(inbox)} message(s)** in inbox — agent will process on next heartbeat."
            )
        )
    return Div(*out)


# ── Today at a Glance ─────────────────────────────────────────────────────
def _today_glance(now_utc):
    from app.data import load_cycles

    today_str = now_utc.strftime("%Y-%m-%d")
    yesterday_str = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    all_cycles = load_cycles() or []

    today_cycles = [c for c in all_cycles if str(c.get("start", ""))[:10] == today_str]
    yesterday_cycles = [
        c for c in all_cycles if str(c.get("start", ""))[:10] == yesterday_str
    ]
    today_secs = sum(c.get("duration_seconds") or 0 for c in today_cycles)
    today_completed = sum(1 for c in today_cycles if _cstatus(c) == "completed")
    yesterday_completed = sum(1 for c in yesterday_cycles if _cstatus(c) == "completed")

    today_cats: dict[str, int] = {}
    today_types: dict[str, int] = {}
    for c in today_cycles:
        cat = _cfield(c, "category", "")
        if cat:
            today_cats[cat] = today_cats.get(cat, 0) + 1
        ctype = _cfield(c, "type", "unknown")
        today_types[ctype] = today_types.get(ctype, 0) + 1

    delta_str = (
        f"{today_completed - yesterday_completed:+d} vs yesterday"
        if yesterday_completed
        else None
    )
    hrs = int(today_secs // 3600)
    mins = int((today_secs % 3600) // 60)
    secs = int(today_secs % 60)
    if hrs:
        time_str = f"{hrs}h {mins}m"
    elif mins:
        time_str = f"{mins}m {secs}s"
    else:
        time_str = f"{int(today_secs)}s"
    evolve_today = today_types.get("evolve", 0)
    cat_list = ", ".join(
        f"{_CATEGORY_ICONS.get(c, '•')} {_cat_label(c)}"
        for c in sorted(today_cats, key=lambda k: -today_cats[k])
    )

    body = [
        ui.kpis(
            ui.metric("Cycles Today", today_completed, delta=delta_str),
            ui.metric("Time Active Today", time_str),
            ui.metric(
                "Goals Run",
                today_types.get("goal", 0),
                delta=f"{evolve_today} evolve" if evolve_today else None,
            ),
            ui.metric(
                "Categories",
                len(today_cats),
                help=cat_list if cat_list else "No categories today",
            ),
        )
    ]

    if not today_cycles:
        body.append(ui.info("No cycles yet today — agent starts fresh each heartbeat."))
        return ui.section(
            "Today at a Glance",
            *body,
            caption=f"Activity summary for {today_str} (UTC)",
        )

    journal_by_cycle = _journal_by_cycle(100)
    rows = []
    for c in sorted(today_cycles, key=lambda c: c.get("start", "")):
        cn = _cfield(c, "cycle", "?")
        ctype = _cfield(c, "type", "?")
        cat = _cfield(c, "category", "")
        status = _cstatus(c)
        je = journal_by_cycle.get(_int_or(cn), {})
        summary = (je.get("summary") or je.get("outcome") or c.get("summary") or "")[
            :90
        ]
        type_icon = {
            "bootstrap": "🌱",
            "evolve": "🧬",
            "goal": "🎯",
            "self-heal": "🔧",
        }.get(ctype, "•")
        status_icon = {"completed": "✅", "failed": "❌", "in_progress": "🔄"}.get(
            status, "⏳"
        )
        rows.append(
            Div(
                Span(str(c.get("start", ""))[11:16], cls="ov-time"),
                Span(f"{status_icon}{type_icon}", cls="ov-icons"),
                Div(
                    Span(f"#{cn} {ctype}", cls="ov-title"),
                    _cat_pill(cat) if cat else "",
                    Span(_short_dur(c.get("duration_seconds")), cls="ov-dur"),
                    Div(str(summary), cls="ov-summary", title=str(summary)),
                    cls="grow",
                ),
                cls="ov-today-row",
            )
        )
    body.append(Div(*rows, cls="ov-today-list"))

    if today_cats:
        body.append(
            Div(
                *[
                    _cat_pill(cat, count)
                    for cat, count in sorted(today_cats.items(), key=lambda x: -x[1])
                ],
                cls="ov-chips",
            )
        )
    return ui.section(
        "Today at a Glance", *body, caption=f"Activity summary for {today_str} (UTC)"
    )


# ── Suggestions / Evolution balance ───────────────────────────────────────
def _suggestions():
    from app.data import load_suggest

    suggestions = load_suggest() or []
    out = []
    if not suggestions:
        out.append(ui.success("No suggestions — agent is on track!"))
    for s in suggestions:
        priority = s.get("priority", "low")
        icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(priority, "⚪")
        out.append(
            ui.expander(
                f"{icon} {ui.esc(str(s.get('action', ''))[:70])}",
                ui.caption(
                    f"**Priority:** {ui.esc(priority)} | **Category:** "
                    f"{ui.esc(s.get('category', ''))}"
                ),
                _safe_md(s.get("reason", "")),
            )
        )
    return ui.section("Suggestions", *out)


def _evolution_balance():
    from app.data import load_balance

    balance = load_balance() or {}
    all_cats = balance.get("all_cats", [])
    all_time = balance.get("all_time", {})
    total = balance.get("total_evolve_cycles", 0)
    suggestion_cat = balance.get("suggestion")
    weights = balance.get("weights", {})
    goal_signals = balance.get("goal_signals", [])

    out = []
    if total == 0 and not weights:
        out.append(ui.caption("No evolve cycles yet."))
    elif weights:
        raw_max = max((w.get("score", 0) for w in weights.values()), default=1)
        max_score = max(raw_max, 1)
        for cat in all_cats:
            w = weights.get(cat, {})
            score = w.get("score", 0)
            label = cat.replace("_", " ").title()
            suffix = " ★" if suggestion_cat and cat == suggestion_cat else ""
            count = all_time.get(cat, 0)
            pct = max(0.0, min(1.0, score / max_score)) if max_score > 0 else 0
            out.append(
                ui.progress(
                    pct,
                    text=f"{_CATEGORY_ICONS.get(cat, '')} {label}{suffix}: "
                    f"score {score} ({count} cycles)",
                )
            )
            parts = []
            if w.get("base_need", 0) > 0:
                parts.append(f"need={w['base_need']}")
            if w.get("recency_boost", 0) > 0:
                parts.append(f"recency={w['recency_boost']}")
            if w.get("goal_alignment", 0) > 0:
                parts.append(f"goals={w['goal_alignment']}")
            if w.get("roi_bonus", 0) > 0:
                parts.append(f"roi={w['roi_bonus']}")
            if w.get("maturity_penalty", 0) > 0:
                parts.append(f"maturity=-{w['maturity_penalty']}")
            if parts:
                out.append(ui.caption("  ".join(parts)))
        if suggestion_cat:
            out.append(
                ui.info(f"Next focus: **{suggestion_cat.replace('_', ' ').title()}**")
            )
        for gs in goal_signals[:3]:
            aligned = ", ".join(gs.get("aligned_categories", []))
            out.append(
                ui.caption(
                    f"🎯 \"{ui.esc(str(gs.get('goal', ''))[:60])}\" → {ui.esc(aligned)}"
                )
            )
    else:
        for cat in all_cats:
            count = all_time.get(cat, 0)
            pct = count / total if total > 0 else 0
            label = cat.replace("_", " ").title()
            suffix = " 💡" if suggestion_cat and cat == suggestion_cat else ""
            out.append(ui.progress(pct, text=f"{label}{suffix}: {count}/{total}"))
        if suggestion_cat:
            out.append(ui.info(f"Next focus: **{suggestion_cat.replace('_', ' ')}**"))
    return ui.section("Evolution Balance", *out)


# ── Goal performance ──────────────────────────────────────────────────────
def _goal_performance():
    from app.data import load_goal_stats

    gs = load_goal_stats() or {}
    total = gs.get("total", 0)
    completed = gs.get("completed", 0)
    rate = gs.get("completion_rate", 0.0) or 0.0
    out = [
        ui.kpis(
            ui.metric("Total Goals", total),
            ui.metric("Completed", completed),
            ui.metric("Failed", gs.get("failed", 0)),
            ui.metric("Completion Rate", f"{round(rate * 100)}%"),
        )
    ]
    if total > 0:
        out.append(ui.progress(rate, text=f"{completed} of {total} goals completed"))

    avg_dur = gs.get("avg_goal_duration_seconds")
    if avg_dur is not None:
        mins, secs = int(avg_dur // 60), int(avg_dur % 60)
        out.append(
            ui.caption(
                f"Avg goal cycle duration: **{f'{mins}m {secs}s' if mins else f'{secs}s'}**"
            )
        )

    durations = gs.get("goal_cycle_durations", [])
    if len(durations) >= 2:
        out.append(
            ui.bar_chart(
                [
                    {
                        "name": "Duration",
                        "data": [round(float(d or 0)) for _, d in durations],
                    }
                ],
                categories=[str(cn) for cn, _ in durations],
                colors=["--info"],
                y_format="secs",
                height=200,
                legend=False,
            )
        )
        out.append(ui.caption("Goal cycle durations (seconds) by cycle number"))

    recent = gs.get("recent_goals", [])
    if recent:
        icons = {
            "completed": "✅",
            "failed": "❌",
            "in_progress": "🔄",
            "pending": "⏳",
        }
        items = []
        for g in recent:
            gstatus = g.get("status", "")
            content = g.get("content") or g.get("goal") or ""
            created = (g.get("created_at") or "")[:10]
            items.append(
                ui.md(
                    f"{icons.get(gstatus, '•')} **{ui.esc(content[:80])}** "
                    f"`{gstatus}` — {ui.esc(created)}"
                )
            )
        out.append(ui.expander("Recent Goals", *items))
    return ui.section("Goal Performance", *out)


# ── Cycle velocity ────────────────────────────────────────────────────────
def _cycle_velocity():
    from app.data import load_cycles

    cycles = load_cycles() or []
    completed = [
        c
        for c in cycles
        if _cstatus(c) == "completed" and c.get("start") and c.get("duration_seconds")
    ]
    if len(completed) < 3:
        return ui.section(
            "Cycle Velocity", ui.caption("Need 3+ completed cycles for velocity chart.")
        )

    recent = sorted(completed, key=lambda c: c.get("start", ""), reverse=True)[:20]
    recent.reverse()  # chronological
    durs = [c["duration_seconds"] for c in recent]
    cats = [str(_cfield(c, "cycle", "?")) for c in recent]

    # One stacked series per cycle type → each bar is coloured by its type
    # and the chart legend doubles as the type legend.
    types = list(_TYPE_COLORS)
    if any(_cfield(c, "type") not in _TYPE_COLORS for c in recent):
        types.append("other")
    series, colors = [], []
    for t in types:
        data = []
        for c in recent:
            ct = _cfield(c, "type") if _cfield(c, "type") in _TYPE_COLORS else "other"
            data.append(round(float(c["duration_seconds"])) if ct == t else None)
        series.append({"name": t, "data": data})
        colors.append(_TYPE_COLORS.get(t, "--muted"))

    evolve = [c["duration_seconds"] for c in recent if _cfield(c, "type") == "evolve"]
    goal = [c["duration_seconds"] for c in recent if _cfield(c, "type") == "goal"]
    stats = [ui.metric("Avg Duration (all)", f"{round(sum(durs) / len(durs))}s")]
    stats.append(
        ui.metric("Avg Evolve", f"{round(sum(evolve) / len(evolve))}s")
        if evolve
        else Div()
    )
    stats.append(
        ui.metric("Avg Goal", f"{round(sum(goal) / len(goal))}s") if goal else Div()
    )
    return ui.section(
        "Cycle Velocity",
        ui.bar_chart(
            series,
            categories=cats,
            colors=colors,
            stacked=True,
            y_format="secs",
            height=240,
            legend=True,
        ),
        ui.caption(
            f"Cycle duration (seconds) by cycle number — last {len(recent)} completed cycles"
        ),
        ui.columns(*stats),
    )


# ── Recent improvements ───────────────────────────────────────────────────
def _improvements_list(show_n: int):
    from app.data import load_cycles

    journal_by_cycle = _journal_by_cycle(50)
    cycles = [
        c
        for c in (load_cycles() or [])
        if _cstatus(c) == "completed" and _cfield(c, "type") in ("evolve", "goal")
    ]
    cycles.sort(key=lambda c: c.get("start", ""), reverse=True)
    cycles = cycles[:show_n]
    if not cycles:
        return ui.info("No completed evolve or goal cycles yet.")

    out = []
    for c in cycles:
        cycle_num = _cfield(c, "cycle", "?")
        ctype = _cfield(c, "type", "evolve")
        category = _cfield(c, "category", "")
        start = str(c.get("start", ""))[:16].replace("T", " ")
        dur = c.get("duration_seconds")
        je = journal_by_cycle.get(_int_or(cycle_num), {})
        summary = je.get("summary") or je.get("outcome") or c.get("summary") or ""
        actions = je.get("actions") or c.get("actions") or []

        type_icon = "🎯" if ctype == "goal" else "🧬"
        cat_icon = _CATEGORY_ICONS.get(category, "•")
        dur_str = f"⏱ {_short_dur(dur)}  " if dur else ""

        head = Div(
            Span(f"#{cycle_num}", cls="strong"),
            ui.pill(f"{type_icon} {ctype}", "info" if ctype == "goal" else "accent"),
            _cat_pill(category) if category else "",
            Span(f"{dur_str}{start}", cls="ov-imp-meta"),
            cls="ov-imp-head",
        )
        body = [head, ui.caption(f"Started: {start}")]
        if summary:
            body.append(_safe_md(summary))
        if actions:
            body.append(ui.md("**Actions taken:**"))
            body.append(
                _safe_md("\n".join(f"- {str(a).strip()}" for a in actions[:10]))
            )
        if not summary and not actions:
            body.append(ui.caption("(No detailed summary recorded)"))

        short = str(summary or "No summary available")[:80]
        label = f"#{cycle_num} · {type_icon} {ctype}"
        if category:
            label += f" · {cat_icon} {_cat_label(category)}"
        label += f"  — {ui.esc(short)}"
        out.append(ui.expander(label, *body))
    return Div(*out)


def _improvements(sess):
    show_n = ui.state(sess).get("ov_improvements_n", 10)
    selector = Form(
        Div(
            Span("Show last N improvements", cls="ui-label"),
            ui.radio_pills("n", _IMPROVEMENT_OPTIONS, value=show_n),
            cls="ui-field",
        ),
        hx_get="overview/improvements",
        hx_trigger="change",
        hx_target="#ov-improvements",
        hx_swap="innerHTML",
    )
    return ui.section(
        "Recent Improvements",
        selector,
        Div(_improvements_list(show_n), id="ov-improvements"),
        caption="What the agent has built and improved — latest first.",
    )


# ── Page ──────────────────────────────────────────────────────────────────
def _guard(label, fn, *args):
    return ui.guard("Overview", label, fn, *args)


def render(req, sess):
    now_utc = datetime.now(timezone.utc)
    return Div(
        _CSS,
        ui.header("Overview"),
        ui.caption(
            "Suggestions, goal performance, evolution balance, and health — all in one place."
        ),
        _guard("Health", _health_strip, now_utc),
        _guard("Today at a Glance", _today_glance, now_utc),
        ui.columns(
            _guard("Suggestions", _suggestions),
            _guard("Evolution Balance", _evolution_balance),
        ),
        _guard("Goal Performance", _goal_performance),
        _guard("Cycle Velocity", _cycle_velocity),
        _guard("Recent Improvements", _improvements, sess),
        id="ov-root",
    )


def register(rt):
    @rt("/overview/improvements")
    def get_improvements(req, sess, n: int = 10):
        if n not in _IMPROVEMENT_OPTIONS:
            n = 10
        ui.state(sess)["ov_improvements_n"] = n
        return _improvements_list(n)
