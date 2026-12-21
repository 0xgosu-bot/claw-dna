"""Tab: Memory — consolidated Journal + Logs + Goals + Memory Files with top-level search.

Regions re-render independently through HTMX so the client-side sub-tab
selection survives actions:
  memory/search        search box → swaps #mem-body (results, or the sub-tabs)
  memory/journal       journal page (offset) → #mem-journal
  memory/log/toggle    bash-log Details toggle → that log row
  memory/log/refresh   re-read a log's stdout/stderr → that log row
  memory/goals         status filter → #mem-goals
  memory/file          file selector → #mem-file-view
  memory/file/raw      raw bytes for image memory files
"""

from __future__ import annotations

import mimetypes
import re
from urllib.parse import quote

from fasthtml.common import Div, Form, Img, Style
from markdown_it import MarkdownIt

from app import ui
from app.shared import MEMORY_DIR

PAGE_SIZE = 20
_STATUS_ICONS = {
    "completed": "✅",
    "failed": "❌",
    "in_progress": "🔄",
    "pending": "⏳",
}

# Agent/file content is rendered as markdown with raw HTML disabled.
_SAFE_MD = MarkdownIt("gfm-like", {"html": False, "linkify": True})

_CSS = Style("""
#mem-root .mem-log-row { border-bottom: 1px solid var(--border); padding: 4px 0; }
#mem-root .mem-log-head { display: flex; align-items: center; gap: 0.5rem; }
#mem-root .mem-log-detail { margin: 0.4rem 0 0.6rem; }
#mem-root .mem-pager { display: grid; grid-template-columns: 1fr 2fr 1fr; align-items: center; gap: 1rem; margin-top: 0.75rem; }
#mem-root .mem-pager > :last-child { justify-self: end; }
#mem-root .mem-timeline { display: grid; grid-template-columns: repeat(auto-fit, minmax(80px, 1fr)); gap: 0.5rem; }
#mem-root .mem-hist-item { padding: 3px 0; }
#mem-root .mem-image { max-width: 100%; border-radius: var(--radius-sm); }
""")


def _cstatus(c: dict, default: str = "") -> str:
    """Cycle status (newer cycle entries store it as ``cycle_status``)."""
    return c.get("status") or c.get("cycle_status") or default


def _safe_md(text):
    return ui.html(_SAFE_MD.render(str(text or "")), cls="md")


def _ts(v) -> str:
    return str(v or "")[:19].replace("T", " ")


# ── Search ────────────────────────────────────────────────────────────────
def _search_results(query: str):
    from app.data import search as do_search

    results = do_search(query) or {}
    out = [
        ui.subheader(
            f"Search results for '{ui.esc(query)}' ({results.get('count', 0)} found)"
        )
    ]
    if not results.get("results"):
        out.append(ui.info("No results found."))
        return Div(*out)
    icons = {"journal": "📓", "goal": "🎯", "cycle": "🔄", "history": "📜"}
    for r in results["results"]:
        source = r.get("source", "")
        meta = []
        if r.get("cycle"):
            meta.append(f"Cycle: {r['cycle']}")
        if r.get("status"):
            meta.append(f"Status: {r['status']}")
        if r.get("timestamp"):
            meta.append(f"Time: {str(r['timestamp'])[:19]}")
        out.append(
            ui.expander(
                f"{icons.get(source, '•')} [{ui.esc(source)}] "
                f"{ui.esc(str(r.get('title', ''))[:80])}",
                _safe_md(r.get("snippet", "")),
                ui.caption(ui.esc(" | ".join(meta))) if meta else "",
            )
        )
    return Div(*out)


# ── Journal ───────────────────────────────────────────────────────────────
def _journal(sess):
    from app.data import load_journal

    offset = int(ui.state(sess).get("journal_offset", 0) or 0)
    result = load_journal(limit=PAGE_SIZE, offset=offset)
    entries = result.get("entries", [])
    total = result.get("total", 0)
    has_more = result.get("has_more", False)

    out = [ui.subheader(f"Journal ({total} entries)")]
    if not entries:
        out.append(
            ui.info("No journal entries yet. The agent writes here after each cycle.")
        )
    for entry in entries:
        cycle = entry.get("cycle", "?")
        goal = str(entry.get("goal", "Unknown") or "Unknown")
        status = entry.get("status", "completed")
        icon = {"completed": "✅", "failed": "❌", "in_progress": "🔄"}.get(
            status, "⏳"
        )
        entry_type = entry.get("type", "")
        category = entry.get("category", "")
        actions = entry.get("actions", []) or []
        summary = entry.get("summary") or entry.get("outcome", "")
        body = []
        if entry_type:
            body.append(
                ui.caption(
                    ui.esc(
                        f"Type: {entry_type}"
                        + (f" · Category: {category}" if category else "")
                    )
                )
            )
        body.append(_safe_md(f"**Goal:** {goal}"))
        if actions:
            body.append(ui.md("**Actions:**"))
            body.append(_safe_md("\n".join(f"- {str(a).strip()}" for a in actions)))
        if summary:
            body.append(_safe_md(f"**Summary:** {summary}"))
        if not actions and not summary:
            body.append(ui.caption("(No details)"))
        out.append(
            ui.expander(
                f"{icon} Cycle {ui.esc(cycle)} — {ui.esc(goal[:60])} "
                f"`{_ts(entry.get('timestamp'))}`",
                *body,
            )
        )

    page_num = offset // PAGE_SIZE + 1
    total_pages = (total + PAGE_SIZE - 1) // PAGE_SIZE if total > 0 else 1

    def _nav(label, new_offset):
        return ui.btn(
            label,
            hx_get=f"memory/journal?offset={new_offset}",
            hx_target="#mem-journal",
            hx_swap="innerHTML",
        )

    out.append(
        Div(
            _nav("← Previous", max(0, offset - PAGE_SIZE)) if offset > 0 else Div(),
            ui.caption(f"Page {page_num} of {total_pages} ({total} total)"),
            _nav("Next →", offset + PAGE_SIZE) if has_more else Div(),
            cls="mem-pager",
        )
    )
    return Div(*out)


# ── Logs ──────────────────────────────────────────────────────────────────
def _log_dom_id(num) -> str:
    return "mem-log-" + re.sub(r"[^A-Za-z0-9_-]", "_", str(num))


def _log_row(sess, log: dict):
    from app.data import load_log_detail

    num = log.get("command_num", "?")
    cmd = (log.get("command") or "")[:60]
    status = log.get("status", "unknown")
    duration = log.get("duration_seconds")
    dur_str = f" ({duration}s)" if duration is not None else ""
    badge = {"completed": "✅", "failed": "❌", "running": "⏳", "exited": "⚠️"}.get(
        status, "•"
    )
    dom_id = _log_dom_id(num)
    shown = bool(ui.state(sess).get("mem_log_open", {}).get(str(num)))

    head = Div(
        Div(
            ui.md(
                f"{badge} **#{ui.esc(num)}** `{ui.esc(cmd)}` — "
                f"{_ts(log.get('started_at'))}{dur_str}"
            ),
            cls="grow",
        ),
        ui.btn(
            "Details",
            cls="sm",
            hx_post=f"memory/log/toggle?num={quote(str(num))}",
            hx_target=f"#{dom_id}",
            hx_swap="outerHTML",
        ),
        cls="mem-log-head",
    )
    detail = ""
    if shown:
        d = load_log_detail(num)
        if d:
            stdout = d.get("stdout", "")
            stderr = d.get("stderr", "")
            detail = Div(
                ui.caption(
                    f"PID: {ui.esc(d.get('pid'))} | Exit code: "
                    f"{ui.esc(d.get('exit_code', 'N/A'))}"
                ),
                ui.tabs(
                    [
                        ("stdout", ui.code(stdout or "(empty)", "text")),
                        ("stderr", ui.code(stderr or "(empty)", "text")),
                    ]
                ),
                ui.btn(
                    "Refresh",
                    cls="sm",
                    hx_post=f"memory/log/refresh?num={quote(str(num))}",
                    hx_target=f"#{dom_id}",
                    hx_swap="outerHTML",
                ),
                cls="mem-log-detail",
            )
        else:
            detail = ui.warning(f"Log #{ui.esc(num)} not found.")
    return Div(head, detail, id=dom_id, cls="mem-log-row")


def _find_log(num: str):
    from app.data import load_logs

    for log in load_logs() or []:
        if str(log.get("command_num", "?")) == str(num):
            return log
    return None


def _logs(sess):
    from app.data import load_cycles, load_history, load_logs

    out = [ui.subheader("Bash Logs")]
    logs = load_logs() or []
    if not logs:
        out.append(ui.caption("No bash logs yet."))
    else:
        out.append(Div(*[_log_row(sess, log) for log in reversed(logs)]))
    out.append(ui.divider())

    out.append(ui.subheader("Command History"))
    history = load_history() or []
    if not history:
        out.append(ui.caption("No command history yet."))
    else:
        type_icons = {"goal": "🎯", "message": "💬", "bash": "💻"}
        for cmd in reversed(history[-30:]):
            cmd_type = cmd.get("type", "?")
            content = (cmd.get("content") or "")[:80]
            out.append(
                Div(
                    ui.md(
                        f"{type_icons.get(cmd_type, '•')} **[{ui.esc(cmd_type)}]** "
                        f"{ui.esc(content)}"
                    ),
                    ui.caption(
                        ui.esc(f"{cmd.get('result', '')} | {_ts(cmd.get('timestamp'))}")
                    ),
                    cls="mem-hist-item",
                )
            )
    out.append(ui.divider())

    out.append(ui.subheader("Cycle Timeline"))
    cycles = load_cycles() or []
    if not cycles:
        out.append(ui.caption("No cycles recorded yet."))
    else:
        cells = []
        for cycle in cycles[-10:]:
            c_icon = {"completed": "✅", "failed": "❌", "in_progress": "🔄"}.get(
                _cstatus(cycle, "unknown"), "⏳"
            )
            cycle_type = cycle.get("type", "")
            dur = cycle.get("duration_seconds")
            cells.append(
                Div(
                    ui.md(f"{c_icon} **#{ui.esc(cycle.get('cycle', '?'))}**"),
                    ui.caption(ui.esc(cycle_type[:12])) if cycle_type else "",
                    ui.caption(f"{dur}s") if dur is not None else "",
                )
            )
        out.append(Div(*cells, cls="mem-timeline"))
        rows = [
            {
                "Cycle": c.get("cycle", ""),
                "Type": c.get("type", ""),
                "Status": _cstatus(c),
                "Duration (s)": c.get("duration_seconds"),
                "Goal": (c.get("goal") or "")[:60],
                "Start": _ts(c.get("start")),
            }
            for c in reversed(cycles)
        ]
        out.append(ui.expander(f"All {len(cycles)} cycles", ui.dataframe(rows)))
    return Div(*out)


# ── Goals ─────────────────────────────────────────────────────────────────
def _goals_list(goals: list, selected: str):
    filtered = (
        goals
        if selected == "all"
        else [g for g in goals if g.get("status") == selected]
    )
    total = len(goals)

    def _count(s):
        return sum(1 for g in goals if g.get("status") == s)

    out = [
        ui.kpis(
            ui.metric("Total", total),
            ui.metric("Completed", _count("completed")),
            ui.metric("Failed", _count("failed")),
            ui.metric("In Progress", _count("in_progress")),
            ui.metric("Pending", _count("pending")),
            min_width=110,
        ),
        ui.caption(f"Showing {len(filtered)} of {total} goals"),
    ]
    for g in reversed(filtered):
        g_status = g.get("status", "unknown")
        content = str(g.get("content") or g.get("goal") or "")
        created = _ts(g.get("created_at") or g.get("source_timestamp"))
        out.append(
            ui.expander(
                f"{_STATUS_ICONS.get(g_status, '•')} {ui.esc(content[:80])} "
                f"`{ui.esc(g_status)}`",
                _safe_md(f"**Goal:** {content}"),
                ui.caption(ui.esc(f"Status: {g_status} | Created: {created}")),
                ui.caption(ui.esc(f"ID: {g['id']}")) if g.get("id") else "",
            )
        )
    return Div(*out)


def _goals(sess):
    from app.data import load_goals

    goals = load_goals() or []
    out = [ui.subheader("Goals")]
    if not goals:
        out.append(ui.info("No goals yet."))
        return Div(*out)
    statuses = ["all"] + sorted(set(str(g.get("status", "unknown")) for g in goals))
    selected = ui.state(sess).get("mem_goal_status_filter", "all")
    if selected not in statuses:
        selected = "all"
    out.append(
        Form(
            ui.selectbox("Filter by status", "status", statuses, value=selected),
            hx_get="memory/goals",
            hx_trigger="change",
            hx_target="#mem-goals",
            hx_swap="innerHTML",
        )
    )
    out.append(Div(_goals_list(goals, selected), id="mem-goals"))
    return Div(*out)


# ── Memory files ──────────────────────────────────────────────────────────
def _file_view(name: str):
    from app.data import read_memory_file

    if not name:
        return Div()
    content = read_memory_file(name)
    if content is None:
        return ui.error(f"Could not read: {ui.esc(name)}")
    if isinstance(content, dict) and content.get("__type__") == "image":
        return Div(
            Img(
                src=f"memory/file/raw?name={quote(name)}",
                alt=name,
                cls="mem-image",
            ),
            ui.caption(ui.esc(name)),
        )
    if name.endswith(".json"):
        body = ui.code(content, "json")
    elif name.endswith(".md"):
        body = _safe_md(content)
    else:
        body = ui.code(content, "text")
    return Div(body, ui.caption(f"Size: {len(content)} chars"))


def _memfiles(sess):
    from app.data import load_memory_files

    out = [ui.subheader("Memory Files")]
    files = load_memory_files() or []
    if not files:
        out.append(ui.caption(f"No memory files found in {MEMORY_DIR}/"))
        return Div(*out)
    selected = ui.state(sess).get("mem_file_select")
    if selected not in files:
        selected = files[0]
    out.append(
        Form(
            ui.selectbox("Select file", "name", files, value=selected),
            hx_get="memory/file",
            hx_trigger="change",
            hx_target="#mem-file-view",
            hx_swap="innerHTML",
        )
    )
    out.append(Div(_file_view(selected), id="mem-file-view"))
    return Div(*out)


# ── Page ──────────────────────────────────────────────────────────────────
def _guard(label, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        return ui.error(f"**{label}** failed to render: {ui.esc(exc)}")


def _body(sess):
    query = (ui.state(sess).get("mem_search") or "").strip()
    if len(query) >= 2:
        return _guard("Search", _search_results, query)
    return Div(
        ui.divider(),
        ui.tabs(
            [
                (
                    "📓 Journal",
                    Div(_guard("Journal", _journal, sess), id="mem-journal"),
                ),
                ("📋 Logs", _guard("Logs", _logs, sess)),
                ("🎯 Goals", _guard("Goals", _goals, sess)),
                ("🗂 Memory Files", _guard("Memory Files", _memfiles, sess)),
            ],
            key="mem",
        ),
    )


def render(req, sess):
    query = ui.state(sess).get("mem_search") or ""
    search_box = Form(
        ui.text_input(
            "Search journal, goals, cycles, history",
            "q",
            value=query,
            placeholder="min 2 characters...",
            autocomplete="off",
        ),
        hx_get="memory/search",
        hx_trigger="input changed delay:400ms from:find input, submit",
        hx_target="#mem-body",
        hx_swap="innerHTML",
        hx_indicator="#mem-body",
    )
    return Div(_CSS, search_box, Div(_body(sess), id="mem-body"), id="mem-root")


def register(rt):
    @rt("/memory/search")
    def get_search(req, sess, q: str = ""):
        ui.state(sess)["mem_search"] = q
        return _body(sess)

    @rt("/memory/journal")
    def get_journal(req, sess, offset: int = 0):
        ui.state(sess)["journal_offset"] = max(0, int(offset))
        return _journal(sess)

    def _log_action(sess, num: str, refresh: bool):
        from app.data import load_log_detail

        st_ = ui.state(sess)
        opened = st_.setdefault("mem_log_open", {})
        if refresh:
            load_log_detail.clear()
            opened[str(num)] = True
        else:
            opened[str(num)] = not opened.get(str(num), False)
        log = _find_log(num)
        if log is None:
            return Div(
                ui.warning(f"Log #{ui.esc(num)} not found."), id=_log_dom_id(num)
            )
        return _log_row(sess, log)

    @rt("/memory/log/toggle", methods=["post"])
    def post_log_toggle(req, sess, num: str = ""):
        return _log_action(sess, num, refresh=False)

    @rt("/memory/log/refresh", methods=["post"])
    def post_log_refresh(req, sess, num: str = ""):
        return _log_action(sess, num, refresh=True)

    @rt("/memory/goals")
    def get_goals(req, sess, status: str = "all"):
        from app.data import load_goals

        ui.state(sess)["mem_goal_status_filter"] = status
        return _goals_list(load_goals() or [], status)

    @rt("/memory/file")
    def get_file(req, sess, name: str = ""):
        ui.state(sess)["mem_file_select"] = name
        return _file_view(name)

    @rt("/memory/file/raw")
    def get_file_raw(name: str = ""):
        from starlette.responses import FileResponse, Response

        from app.data import read_memory_file

        content = read_memory_file(name)  # validates the name (no paths/dotfiles)
        if not (isinstance(content, dict) and content.get("__type__") == "image"):
            return Response("Not found", status_code=404)
        mime = mimetypes.guess_type(content["path"])[0] or "application/octet-stream"
        return FileResponse(content["path"], media_type=mime)
