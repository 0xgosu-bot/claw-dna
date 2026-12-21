"""UI kit for the FastHTML portal.

Small FastHTML (FT) building blocks — text, alerts, layout, inputs, tables,
metrics, charts and design-system components — shared by every tab module in
``app/``. Every helper returns an FT component (or NotStr raw HTML).

URL CONVENTION — the portal is mounted at /app/ (see server.py) and the page
sets <base href="/app/">. Therefore every client-side URL
(hx-get/hx-post/href/src) MUST be relative — no leading slash — e.g.
``hx_get="tab/memory"``, never ``"/tab/memory"``. Server-side route
definitions use normal absolute paths (``@rt("/tab/memory")``); the mount
adds the /app prefix.
"""

from __future__ import annotations

import html as _html
import json
import re
import threading
import uuid
from typing import Any, Iterable

from fasthtml.common import (
    A,
    Button,
    Code,
    Details,
    Div,
    Form,
    H1,
    H2,
    H3,
    H4,
    Hr,
    Input,
    Label,
    NotStr,
    Option,
    P,
    Pre,
    Select,
    Small,
    Span,
    Summary,
    Table,
    Tbody,
    Td,
    Textarea,
    Th,
    Thead,
    Tr,
)
from markdown_it import MarkdownIt

# ── Markdown ──────────────────────────────────────────────────────────────
# Raw HTML is DISABLED: every markdown helper escapes its input, so data from
# memory/, messages/, URLs or forms can never inject markup. Pass deliberately
# built HTML through ``html()`` or FT components instead.
_MD = MarkdownIt("gfm-like", {"html": False, "linkify": True, "breaks": False})
_MD_INLINE = MarkdownIt("gfm-like", {"html": False, "linkify": True})

_ST_COLORS = {
    "red": "#bf616a",
    "green": "#a3be8c",
    "blue": "#81a1c1",
    "orange": "#d08770",
    "violet": "#b48ead",
    "gray": "#8f9bb3",
    "grey": "#8f9bb3",
    "yellow": "#ebcb8b",
    "primary": "#88c0d0",
    "rainbow": "#88c0d0",
}
# Colour markup  :green[text]  — applied to the RENDERED (escaped) HTML, text
# nodes only, so it can never produce markup from user input.
_COLOR_OPEN_RE = re.compile(
    r":(red|green|blue|orange|violet|gray|grey|yellow|primary|rainbow)\["
)
# Material icon markup  :material/upload:  (stripped — plain text, safe before render)
_MATERIAL_RE = re.compile(r":material/[a-z_]+:")
# Tags in markdown-it output: attribute values are escaped, so no raw '>' inside.
_TAG_RE = re.compile(r"(<[^>]*>)")


def _apply_color_markup(rendered: str) -> str:
    """Turn ``:color[text]`` into coloured spans in already-rendered HTML.

    Only text between tags is scanned (never attribute values). Like the
    original markup, the bracket content may not contain another ``[`` or
    ``]``, but it may span inline markup (``:red[**bold**]``).
    """
    if "[" not in rendered:
        return rendered
    parts = _TAG_RE.split(rendered)  # odd indexes are tags
    pairs: list[tuple[tuple[int, int, int, str], tuple[int, int]]] = []
    pending = None  # (part_idx, start, end, colour)
    for i in range(0, len(parts), 2):
        seg = parts[i]
        pos = 0
        while True:
            j = min(
                (k for k in (seg.find("[", pos), seg.find("]", pos)) if k >= 0),
                default=-1,
            )
            if j < 0:
                break
            if seg[j] == "[":
                pending = None
                m = None
                colon = seg.rfind(":", 0, j)
                if colon >= 0:
                    m = _COLOR_OPEN_RE.match(seg, colon)
                    if m and m.end() != j + 1:
                        m = None
                if m:
                    pending = (i, m.start(), m.end(), m.group(1))
            elif pending is not None:
                pairs.append((pending, (i, j)))
                pending = None
            pos = j + 1
    if not pairs:
        return rendered
    # Apply edits back-to-front per segment so indexes stay valid.
    edits: dict[int, list[tuple[int, int, str]]] = {}
    for (oi, os_, oe, colour), (ci, cj) in pairs:
        edits.setdefault(oi, []).append(
            (os_, oe, f'<span style="color:{_ST_COLORS[colour]}">')
        )
        edits.setdefault(ci, []).append((cj, cj + 1, "</span>"))
    for i, lst in edits.items():
        seg = parts[i]
        for a, b, rep in sorted(lst, reverse=True):
            seg = seg[:a] + rep + seg[b:]
        parts[i] = seg
    return "".join(parts)


def md_html(text: Any) -> str:
    """Render markdown (+ colour/icon markup) to HTML. Input HTML is escaped."""
    if text is None:
        return ""
    return _apply_color_markup(_MD.render(_MATERIAL_RE.sub("", str(text))))


def md_inline_html(text: Any) -> str:
    """Inline markdown (no wrapping <p>) — for labels, summaries, metric values."""
    if text is None:
        return ""
    return _apply_color_markup(_MD_INLINE.renderInline(_MATERIAL_RE.sub("", str(text))))


def md(text: Any, cls: str = "", **kw):
    """Markdown block (input HTML is escaped — use ``html()`` for raw markup)."""
    return Div(NotStr(md_html(text)), cls=f"md {cls}".strip(), **kw)


def html(raw: str, **kw):
    """Raw pre-built HTML (no escaping)."""
    if kw:
        return Div(NotStr(raw or ""), **kw)
    return NotStr(raw or "")


def esc(s: Any) -> str:
    return _html.escape("" if s is None else str(s))


# ── Text primitives ───────────────────────────────────────────────────────
def title(text):
    return H1(NotStr(md_inline_html(text)), cls="ui-title")


def header(text):
    return H2(NotStr(md_inline_html(text)), cls="ui-header")


def subheader(text, help: str | None = None):
    return H3(NotStr(md_inline_html(text)), help_icon(help), cls="ui-subheader")


def h4(text):
    return H4(NotStr(md_inline_html(text)))


def caption(text, **kw):
    extra = kw.pop("cls", "")
    cls = f"ui-caption {extra}".strip() if "ui-caption" not in extra else extra
    return Div(NotStr(md_inline_html(text)), cls=cls, **kw)


def text(t):
    return Div("" if t is None else str(t), cls="ui-text")


def write(*items):
    """Generic write — strings render as markdown, dict/list as JSON, FT passthrough."""
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(md(it))
        elif isinstance(it, (dict, list)):
            out.append(json_view(it))
        else:
            out.append(it)
    return Div(*out) if len(out) != 1 else out[0]


def divider():
    return Hr(cls="ui-divider")


def help_icon(help: str | None):
    if not help:
        return ""
    return Span("ⓘ", cls="help-icon", title=str(help))


# ── Alerts ────────────────────────────────────────────────────────────────
_ALERT_ICONS = {"info": "ℹ️", "success": "✅", "warning": "⚠️", "error": "🚨"}


def alert(kind: str, body: Any, icon: str | None = None):
    content = md(body) if isinstance(body, str) else body
    ic = icon if icon is not None else ""
    return Div(
        Span(ic, cls="alert-icon") if ic else "",
        Div(content, cls="alert-body"),
        cls=f"alert alert-{kind}",
        role="alert",
    )


def info(body, icon=None):
    return alert("info", body, icon)


def success(body, icon=None):
    return alert("success", body, icon)


def warning(body, icon=None):
    return alert("warning", body, icon)


def error(body, icon=None):
    return alert("error", body, icon)


def guard(tab: str, label: str, fn, *args, **kwargs):
    """Render one section; on a crash, log it and show an inline error box.

    The crash is appended to memory/server_errors.json (self-heal + Portal
    Health) and the box carries ``cls="tab-error"`` — the marker
    scripts/app_check.py looks for — so a broken section is never silent.
    """
    import traceback

    from app.data.errors import log_tab_error

    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        tb = traceback.format_exc()
        log_tab_error(f"{tab} / {label}", exc, tb)
        return Div(
            error(f"**{label}** failed to render: {exc}"),
            expander("Error details", code(tb, "python")),
            cls="tab-error",
        )


# ── Layout ────────────────────────────────────────────────────────────────
def columns(
    *children,
    spec: Iterable[float] | int | None = None,
    gap: str = "1rem",
    cls: str = "",
    align: str = "start",
):
    """Column layout — pass the children directly. ``spec`` = relative widths."""
    n = len(children)
    if spec is None or isinstance(spec, int):
        tmpl = f"repeat({n}, minmax(0, 1fr))"
    else:
        tmpl = " ".join(f"minmax(0, {float(w)}fr)" for w in spec)
    return Div(
        *[Div(c, cls="ui-col") for c in children],
        cls=f"ui-columns {cls}".strip(),
        style=f"grid-template-columns:{tmpl};gap:{gap};align-items:{align}",
    )


def container(
    *children, height: int | None = None, border: bool = False, cls: str = "", **kw
):
    style = f"max-height:{height}px;overflow-y:auto;" if height else ""
    c = f"ui-container {'bordered' if border else ''} {cls}".strip()
    return Div(*children, cls=c, style=style, **kw)


def expander(label, *children, expanded: bool = False, cls: str = "", **kw):
    """Collapsible panel — native <details>. Label supports inline markdown."""
    attrs = {"open": True} if expanded else {}
    return Details(
        Summary(NotStr(md_inline_html(label))),
        Div(*children, cls="expander-body"),
        cls=f"ui-expander {cls}".strip(),
        **attrs,
        **kw,
    )


def lazy_expander(label, url: str, expanded: bool = False, cls: str = ""):
    """Expander whose body is fetched (hx-get ``url``) the first time it opens."""
    attrs = {"open": True} if expanded else {}
    body = Div(
        Div("Loading…", cls="ui-caption"),
        hx_get=url,
        hx_trigger="load" if expanded else "toggle once from:closest details",
        hx_swap="innerHTML",
        cls="expander-body",
    )
    return Details(
        Summary(NotStr(md_inline_html(label))),
        body,
        cls=f"ui-expander {cls}".strip(),
        **attrs,
    )


_TAB_SEQ = [0]
_TAB_LOCK = threading.Lock()


def tabs(items: list[tuple[str, Any]], key: str | None = None):
    """Client-side tabs. ``items`` = [(label, content), ...]."""
    if key is None:
        with _TAB_LOCK:
            _TAB_SEQ[0] += 1
            key = f"t{_TAB_SEQ[0]}"
    btns, panels = [], []
    for i, (label, content) in enumerate(items):
        active = "active" if i == 0 else ""
        btns.append(
            Button(
                NotStr(md_inline_html(label)),
                cls=f"ui-tab-btn {active}",
                type="button",
                data_tab=f"{key}-{i}",
            )
        )
        panels.append(
            Div(content, cls=f"ui-tab-panel {active}", data_panel=f"{key}-{i}")
        )
    return Div(
        Div(*btns, cls="ui-tab-bar"), Div(*panels, cls="ui-tab-panels"), cls="ui-tabs"
    )


def fragment(
    url: str,
    every: int | float | None = None,
    content: Any = None,
    id: str | None = None,
    cls: str = "",
):
    """Self-refreshing / lazily loaded region (HTMX).

    Renders ``content`` immediately (or a loading stub) and re-fetches ``url``
    every ``every`` seconds, swapping its own innerHTML. The route at ``url``
    should return only the inner content.
    """
    trig = f"every {every}s" if every else "load"
    if content is None and every:
        trig = f"load, every {every}s"
    return Div(
        content if content is not None else Div("Loading…", cls="ui-caption"),
        hx_get=url,
        hx_trigger=trig,
        hx_swap="innerHTML",
        id=id or f"frag-{uuid.uuid4().hex[:8]}",
        cls=f"ui-fragment {cls}".strip(),
    )


# ── Data display ──────────────────────────────────────────────────────────
def metric(
    label,
    value,
    delta=None,
    help: str | None = None,
    delta_color: str = "normal",
    cls: str = "",
):
    """Metric card (label, value, optional delta/help)."""
    delta_el = ""
    if delta not in (None, ""):
        ds = str(delta)
        neg = ds.strip().startswith("-") or ds.strip().startswith("−")
        if delta_color == "off":
            dc = "delta-off"
        elif delta_color == "inverse":
            dc = "delta-up" if neg else "delta-down"
        else:
            dc = "delta-down" if neg else "delta-up"
        arrow = "↓" if neg else "↑"
        delta_el = Div(
            f"{arrow} {ds.lstrip('-−').strip() if neg else ds}",
            cls=f"metric-delta {dc}",
        )
    return Div(
        Div(NotStr(md_inline_html(label)), help_icon(help), cls="metric-label"),
        Div(
            NotStr(md_inline_html(value)),
            cls="metric-value",
            title=str(help) if help else None,
        ),
        delta_el,
        cls=f"ui-metric {cls}".strip(),
    )


def code(text: Any, language: str | None = None, wrap: bool = False):
    c = f"ui-code lang-{language}" if language else "ui-code"
    if wrap:
        c += " wrap"
    return Pre(Code("" if text is None else str(text)), cls=c)


def json_view(obj: Any, expanded: bool = True):
    try:
        s = json.dumps(obj, indent=2, ensure_ascii=False, default=str)
    except Exception:
        s = str(obj)
    body = Pre(Code(s), cls="ui-code ui-json")
    if expanded:
        return body
    return Details(Summary("JSON"), body, cls="ui-expander")


def progress(value: float, text: str | None = None):
    """Progress bar — value in [0,1] (ints 0-100 are treated as percentages)."""
    try:
        v = float(value)
    except Exception:
        v = 0.0
    if v > 1:
        v = v / 100.0
    v = max(0.0, min(1.0, v))
    return Div(
        Div(NotStr(md_inline_html(text)), cls="ui-caption") if text else "",
        Div(
            Div(cls="ui-progress-fill", style=f"width:{v * 100:.1f}%"),
            cls="ui-progress",
        ),
        cls="ui-progress-wrap",
    )


def _cell(v):
    if v is None:
        return ""
    try:
        import math

        if isinstance(v, float) and math.isnan(v):
            return ""
    except Exception:
        pass
    if isinstance(v, bool):
        return "✔" if v else "✘"
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1e15 else str(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)[:300]
    return str(v)


def dataframe(
    data,
    height: int | None = 400,
    hide_index: bool = True,
    columns: list[str] | None = None,
    column_labels: dict | None = None,
    link_columns: Iterable[str] = (),
):
    """Data table — accepts list[dict], dict-of-lists, or a pandas DataFrame."""
    rows: list[dict] = []
    if data is None:
        rows = []
    elif hasattr(data, "to_dict") and hasattr(data, "columns"):  # pandas
        df = data
        if not hide_index:
            df = df.reset_index()
        rows = df.to_dict("records")
        columns = columns or [str(c) for c in df.columns]
    elif isinstance(data, dict):
        keys = list(data.keys())
        n = max((len(v) for v in data.values()), default=0)
        rows = [
            {k: (data[k][i] if i < len(data[k]) else None) for k in keys}
            for i in range(n)
        ]
    else:
        rows = list(data)
    if not rows:
        return Div("No data", cls="ui-caption")
    if columns is None:
        columns = []
        for r in rows:
            for k in r.keys():
                if k not in columns:
                    columns.append(k)
    labels = column_labels or {}
    link_columns = set(link_columns)
    head = Thead(Tr(*[Th(labels.get(c, c)) for c in columns]))

    def _td(c, r):
        v = r.get(c)
        if c in link_columns and v:
            return Td(A(str(v), href=str(v), target="_blank"))
        return Td(_cell(v))

    body = Tbody(*[Tr(*[_td(c, r) for c in columns]) for r in rows])
    style = f"max-height:{height}px" if height else ""
    return Div(Table(head, body, cls="ui-table"), cls="ui-dataframe", style=style)


table = dataframe


def badge(text, color):
    return NotStr(
        f'<span class="badge" style="background:{esc(color)}">{esc(text)}</span>'
    )


# ── Inputs (plain HTML; wrap in Form for hx-post) ─────────────────────────
def btn(label, kind: str = "secondary", type: str = "button", cls: str = "", **kw):
    """Button — kind: primary | secondary | danger | tertiary."""
    return Button(
        NotStr(md_inline_html(label)),
        cls=f"ui-btn ui-btn-{kind} {cls}".strip(),
        type=type,
        **kw,
    )


def submit(label, kind: str = "primary", **kw):
    return btn(label, kind=kind, type="submit", **kw)


def link_button(label, url, **kw):
    return A(
        NotStr(md_inline_html(label)),
        href=url,
        target="_blank",
        cls=f"ui-btn ui-btn-secondary {kw.pop('cls', '')}".strip(),
        **kw,
    )


def download_button(label, url, filename: str | None = None, **kw):
    return A(
        NotStr(md_inline_html(label)),
        href=url,
        download=filename or True,
        cls=f"ui-btn ui-btn-secondary {kw.pop('cls', '')}".strip(),
        **kw,
    )


def _field(label, control, help=None, cls=""):
    if label in (None, ""):
        return Div(control, cls=f"ui-field {cls}".strip())
    return Div(
        Label(NotStr(md_inline_html(label)), help_icon(help), cls="ui-label"),
        control,
        cls=f"ui-field {cls}".strip(),
    )


def text_input(
    label,
    name,
    value: Any = "",
    placeholder: str = "",
    type: str = "text",
    help=None,
    **kw,
):
    return _field(
        label,
        Input(
            name=name,
            value="" if value is None else str(value),
            placeholder=placeholder,
            type=type,
            cls="ui-input",
            **kw,
        ),
        help,
    )


def number_input(
    label, name, value=0, min_value=None, max_value=None, step=1, help=None, **kw
):
    return _field(
        label,
        Input(
            name=name,
            type="number",
            value=str(value),
            min=min_value,
            max=max_value,
            step=step,
            cls="ui-input",
            **kw,
        ),
        help,
    )


def text_area(
    label,
    name,
    value: Any = "",
    placeholder: str = "",
    height: int = 120,
    help=None,
    **kw,
):
    return _field(
        label,
        Textarea(
            "" if value is None else str(value),
            name=name,
            placeholder=placeholder,
            cls="ui-input",
            style=f"height:{height}px",
            **kw,
        ),
        help,
    )


def selectbox(
    label, name, options: list, value=None, format_func=None, help=None, **kw
):
    """options may be values or (value, label) tuples."""
    opts = []
    for o in options:
        if isinstance(o, tuple):
            v, lab = o
        else:
            v, lab = o, (format_func(o) if format_func else o)
        opts.append(
            Option(
                str(lab),
                value=str(v),
                selected=(value is not None and str(v) == str(value)),
            )
        )
    return _field(label, Select(*opts, name=name, cls="ui-input", **kw), help)


def checkbox(label, name, checked: bool = False, help=None, **kw):
    return Div(
        Label(
            Input(type="checkbox", name=name, checked=checked, value="1", **kw),
            " ",
            NotStr(md_inline_html(label)),
            help_icon(help),
            cls="ui-checkbox",
        ),
        cls="ui-field",
    )


def radio_pills(name, options: list, value=None, **kw):
    """Segmented control / horizontal radio — options are values or (value,label)."""
    items = []
    for o in options:
        v, lab = o if isinstance(o, tuple) else (o, o)
        items.append(
            Label(
                Input(
                    type="radio", name=name, value=str(v), checked=str(v) == str(value)
                ),
                Span(str(lab)),
                cls="pill",
            )
        )
    return Div(*items, cls="ui-pills", **kw)


# ── Per-browser server-side state ─────────────────────────────────────────
_STATE: dict[str, dict] = {}
_STATE_LOCK = threading.Lock()


def state(sess) -> dict:
    """Return a mutable server-side dict scoped to this browser session.

    The signed session cookie only stores an id, so arbitrarily large
    objects can live here. Lost on server restart.
    """
    sid = sess.get("sid") if sess is not None else None
    if not sid:
        sid = uuid.uuid4().hex
        if sess is not None:
            sess["sid"] = sid
    with _STATE_LOCK:
        return _STATE.setdefault(sid, {})


def toast(sess, message: str, typ: str = "info"):
    """Toast notification — queued in the session and injected into the next response."""
    from fasthtml.toaster import add_toast

    typ = typ if typ in ("info", "success", "warning", "error") else "info"
    add_toast(sess, message, typ)


def form_bool(v) -> bool:
    """Interpret a checkbox / string form value as bool."""
    return str(v).lower() in ("1", "true", "on", "yes")


# ── Design-system components ──────────────────────────────────────────────
# Prefer these over ad-hoc inline styles in tab modules. Tones map to CSS
# classes in static/style.css: neutral | info | success | warning | danger | accent.
TONES = ("neutral", "info", "success", "warning", "danger", "accent")


def card(*children, title=None, subtitle=None, actions=None, cls: str = "", **kw):
    """A surface card. ``actions`` (FT) render top-right of the header."""
    head = ""
    if title or actions:
        head = Div(
            Div(
                Div(NotStr(md_inline_html(title)), cls="card-title") if title else "",
                (
                    Div(NotStr(md_inline_html(subtitle)), cls="card-subtitle")
                    if subtitle
                    else ""
                ),
            ),
            Div(actions, cls="card-actions") if actions else "",
            cls="card-head",
        )
    return Div(head, Div(*children, cls="card-body"), cls=f"card {cls}".strip(), **kw)


def section(
    title, *children, caption=None, actions=None, id: str | None = None, cls: str = ""
):
    """A titled page section (heading + content, visually separated)."""
    return Div(
        Div(
            Div(
                H3(NotStr(md_inline_html(title)), cls="section-title"),
                (
                    Div(NotStr(md_inline_html(caption)), cls="section-caption")
                    if caption
                    else ""
                ),
            ),
            Div(actions, cls="section-actions") if actions else "",
            cls="section-head",
        ),
        Div(*children, cls="section-body"),
        cls=f"section {cls}".strip(),
        id=id,
    )


def kpis(*metrics, min_width: int = 150):
    """Responsive row of metric cards (auto-fit grid)."""
    return Div(
        *metrics,
        cls="kpi-grid",
        style=f"grid-template-columns:repeat(auto-fit,minmax({min_width}px,1fr))",
    )


def pill(text, tone: str = "neutral", title: str | None = None):
    """Small rounded status label using a semantic tone."""
    tone = tone if tone in TONES else "neutral"
    return Span(str(text), cls=f"pill-tag tone-{tone}", title=title)


def status_tone(status: str | None) -> str:
    """Map common status enums (goals, services, verdicts) to a tone."""
    s = (status or "").lower()
    if s in (
        "completed",
        "success",
        "ok",
        "running",
        "alive",
        "approved",
        "pass",
        "passed",
        "healthy",
        "enabled",
        "done",
    ):
        return "success"
    if s in (
        "failed",
        "error",
        "dead",
        "critical",
        "request_changes",
        "fail",
        "unhealthy",
        "crashed",
    ):
        return "danger"
    if s in (
        "pending",
        "warning",
        "waiting_for_human",
        "needs_human",
        "stale",
        "degraded",
        "idle",
        "paused",
    ):
        return "warning"
    if s in (
        "in_progress",
        "in-progress",
        "bootstrapping",
        "info",
        "queued",
        "delegated",
    ):
        return "info"
    return "neutral"


def empty(text: str = "No data yet.", icon: str = "∅"):
    """Explicit empty state (constitution: never fabricate data)."""
    return Div(Span(icon, cls="empty-icon"), Span(text), cls="empty-state")


def toolbar(*children, cls: str = ""):
    """Horizontal row of controls (filters, buttons) that wraps on small screens."""
    return Div(*children, cls=f"toolbar {cls}".strip())


def stat_list(items: list[tuple[str, Any]]):
    """Compact key/value list: [(label, value), ...] — for config/details panels."""
    from fasthtml.common import Dd, Dl, Dt

    rows = []
    for k, v in items:
        rows += [
            Dt(str(k)),
            Dd(v if not isinstance(v, str) else NotStr(md_inline_html(v))),
        ]
    return Dl(*rows, cls="stat-list")


# ── Charts (ApexCharts, self-hosted at static/apexcharts.min.js) ──────────
# A chart is a plain JSON-able ApexCharts options dict — no geometry, no SVG
# strings. Rendering, dark theme, fonts, grid and palette defaults live in
# static/app.js (window.Apex), so per-chart options stay tiny.
#
# Two string conventions are resolved client-side anywhere in the options:
#   "--token"   → value of that CSS custom property (e.g. "--success", "--primary")
#   "fmt:name"  → a JS formatter: int | num1 | pct | pct0 | k | bytes | ms |
#                 secs (duration from seconds) | mins (duration from minutes) |
#                 hours | date | datetime | usd | point (a data point's
#                 "label" field + value, e.g. calendar dates)
# Charts render lazily when scrolled into view (works inside closed expanders
# and hidden tabs) and are destroyed when HTMX swaps them out.

CHART_PALETTE = [
    "--primary",
    "--info",
    "--success",
    "--warning",
    "--accent",
    "--danger",
    "--muted",
]
TONE_COLORS = {
    t: f"--{t}" for t in ("info", "success", "warning", "danger", "accent")
} | {
    "neutral": "--muted",
    "primary": "--primary",
}


def color_token(color, default: str = "--muted") -> str:
    """Normalise a colour for charts: "var(--x)" → "--x"; "--x"/hex pass through."""
    if not color:
        return default
    c = str(color).strip()
    if c.startswith("var(") and c.endswith(")"):
        c = c[4:-1].split(",")[0].strip()
    return c


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def chart(
    type: str,
    series: list,
    *,
    categories: list | None = None,
    height: int = 260,
    colors: list[str] | None = None,
    stacked: bool = False,
    horizontal: bool = False,
    x_type: str | None = None,
    y_format: str | None = None,
    x_title: str | None = None,
    y_title: str | None = None,
    legend: bool | None = None,
    totals: bool = False,
    options: dict | None = None,
    empty_text: str = "No data yet.",
    cls: str = "",
):
    """Generic ApexCharts chart.

    type      : line | area | bar | heatmap | donut | pie | radialBar | scatter | rangeBar | treemap
    series    : ApexCharts series ([{"name":…, "data":[…]}], or a flat list for donut/pie/radialBar)
    categories: x-axis categories (or labels for donut/pie/radialBar)
    colors    : list of CSS tokens ("--success") or hex
    y_format  : formatter name for the VALUE axis + tooltips (see module comment);
                with horizontal=True it is applied to the x-axis automatically
    totals    : show a total label on top of each stacked bar
    options   : any extra ApexCharts options, deep-merged last (escape hatch)
    """
    flat = type in ("donut", "pie", "radialBar", "polarArea")
    has_data = bool(series) and (
        flat or any((s.get("data") if isinstance(s, dict) else s) for s in series)
    )
    if not has_data:
        return empty(empty_text)
    opts: dict = {
        "chart": {"type": type, "height": height, "stacked": stacked},
        "series": series,
    }
    if colors:
        opts["colors"] = [color_token(c) for c in colors]
    if flat:
        if categories is not None:
            opts["labels"] = [str(c) for c in categories]
    else:
        x: dict = {}
        if categories is not None:
            x["categories"] = categories
        if x_type:
            x["type"] = x_type
        if x_title:
            x["title"] = {"text": x_title}
        if x:
            opts["xaxis"] = x
        y: dict = {}
        if y_format:
            # the value axis is x on horizontal bars (y then holds the categories)
            if horizontal:
                x.setdefault("labels", {})["formatter"] = f"fmt:{y_format}"
                x.setdefault("tickAmount", 4)
                opts["xaxis"] = x
            else:
                y["labels"] = {"formatter": f"fmt:{y_format}"}
            opts["tooltip"] = {"y": {"formatter": f"fmt:{y_format}"}}
        if y_title:
            y["title"] = {"text": y_title}
        if y:
            opts["yaxis"] = y
    if horizontal or totals:
        bar: dict = {"horizontal": bool(horizontal)}
        if totals:
            bar["dataLabels"] = {
                "total": {
                    "enabled": True,
                    "style": {
                        "color": "--text-2",
                        "fontSize": "11px",
                        "fontWeight": 600,
                    },
                }
            }
        opts["plotOptions"] = {"bar": bar}
    if legend is not None:
        opts["legend"] = {"show": legend}
    if options:
        opts = _deep_merge(opts, options)
    return Div(
        cls=f"apex-chart {cls}".strip(),
        data_opts=json.dumps(opts, default=str, separators=(",", ":")),
        style=f"min-height:{height}px",
    )


def line_chart(series, categories=None, **kw):
    return chart("line", series, categories=categories, **kw)


def area_chart(series, categories=None, **kw):
    return chart("area", series, categories=categories, **kw)


def bar_chart(series, categories=None, **kw):
    return chart("bar", series, categories=categories, **kw)


def heatmap_chart(series, colors=None, ranges: list[dict] | None = None, **kw):
    """series: [{"name": row_label, "data": [{"x": col_label, "y": value}, …]}, …].

    ``ranges`` → colour scale buckets [{"from":0,"to":0,"color":"--surface-3","name":"none"}, …].
    """
    opts = {
        "plotOptions": {"heatmap": {"radius": 2, "enableShades": ranges is None}},
        "stroke": {"width": 2, "colors": ["--bg-elev"]},
    }
    if ranges:
        opts["plotOptions"]["heatmap"]["colorScale"] = {"ranges": ranges}
    kw["options"] = _deep_merge(opts, kw.get("options") or {})
    return chart("heatmap", series, colors=colors or ["--primary"], **kw)


def donut_chart(values: list, labels: list, **kw):
    kw.setdefault("height", 240)
    return chart("donut", list(values), categories=labels, **kw)


def radial_chart(value_pct: float, label: str = "", color: str = "--primary", **kw):
    kw.setdefault("height", 200)
    return chart(
        "radialBar",
        [round(float(value_pct or 0), 1)],
        categories=[label],
        colors=[color],
        **kw,
    )


def sparkline(
    data: list,
    type: str = "area",
    color: str = "--primary",
    height: int = 40,
    y_format: str | None = None,
    width: int | None = None,
):
    """Tiny inline trend chart (no axes/grid). ``data`` = list of numbers."""
    if not data:
        return Span("—", cls="muted")
    opts = {"chart": {"sparkline": {"enabled": True}}, "stroke": {"width": 1.6}}
    if width:
        opts["chart"]["width"] = width
    return chart(
        type,
        [{"name": "", "data": list(data)}],
        height=height,
        colors=[color],
        y_format=y_format,
        options=opts,
        cls="apex-spark",
    )


# ── Compact tables (replaces hand-rolled <table style=…> markup) ──────────
def mini_table(
    headers: list, rows: list[list], align: list[str] | None = None, cls: str = ""
):
    """Small dense table for panels. ``align`` per column: "l" | "r" | "c".

    Cells may be strings, numbers or FT components.
    """
    align = align or ["l"] * len(headers)
    a = {"l": "", "r": "num", "c": "center"}

    def _c(i):
        return a.get(align[i] if i < len(align) else "l", "")

    head = Thead(Tr(*[Th(h, cls=_c(i)) for i, h in enumerate(headers)]))
    body = Tbody(
        *[
            Tr(*[Td(v if v is not None else "", cls=_c(i)) for i, v in enumerate(r)])
            for r in rows
        ]
    )
    return Div(Table(head, body, cls="mini-table"), cls=f"scroll-x {cls}".strip())


def bar_list(
    items: list[tuple[str, float]],
    *,
    color: str = "--primary",
    value_format=None,
    max_value: float | None = None,
):
    """Horizontal labelled bars (label · bar · value) — for ranked lists in panels.

    For anything bigger than a short ranked list prefer bar_chart(horizontal=True).
    """
    if not items:
        return empty()
    mx = max_value or max((float(v or 0) for _, v in items), default=0) or 1
    fmt = value_format or (
        lambda v: f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"
    )
    rows = []
    for label, v in items:
        pct = max(0.0, min(100.0, float(v or 0) / mx * 100))
        rows.append(
            Div(
                Span(str(label), cls="bl-label", title=str(label)),
                Span(
                    Span(
                        cls="bl-fill", style=f"width:{pct:.1f}%;background:var({color})"
                    ),
                    cls="bl-track",
                ),
                Span(fmt(v), cls="bl-value"),
                cls="bl-row",
            )
        )
    return Div(*rows, cls="bar-list")
