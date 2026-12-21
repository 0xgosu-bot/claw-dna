"""
claw-dex/claw-dna - v1/base - FastHTML Portal shell.

Served via the /agent/server.py entry point:
    uv run uvicorn server:asgi --host 0.0.0.0 --port 8081 --reload --reload-dir /agent/app
The shell lives here (inside app/) so uvicorn's --reload-dir /agent/app
hot-reloads it together with the tab modules.

Enum Reference: See prompts/enum.md for all valid status values and other enums.

Layout:  sidebar (brand, grouped nav, live status)  |  topbar + KPI strip
(refresh 60s) + tab content  |  drawer (Chat / Quick Glance, always mounted so
any tab can address #section-chat / #section-glance). The first-run screen
replaces everything while state.cycle_number == 0.

The portal is mounted at /app/ (``asgi`` below), so Caddy's existing
``/app/*  →  localhost:8081`` route works without prefix stripping, and the page
sets <base href="/app/">. All client-side URLs in tab modules are RELATIVE.

Tab modules live in app/<module>.py and expose:
    render(req, sess) -> FT           # tab body (required)
    register(rt) -> None              # optional: add action/fragment routes
Routes registered by a module are namespaced by its slug (/memory/…, /chat/…).
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

AGENT_DIR = Path(__file__).resolve().parent.parent
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))
os.chdir(AGENT_DIR)  # data-layer helpers assume cwd=/agent

from fasthtml.common import (  # noqa: E402
    H1,
    A,
    Aside,
    Base,
    Button,
    Div,
    FastHTML,
    Link,
    Meta,
    Nav,
    RedirectResponse,
    Script,
    Span,
    Title,
)
from fasthtml.toaster import setup_toasts  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402

from app import ui  # noqa: E402
from app.data import (  # noqa: E402
    load_cycle_velocity,
    load_errors,
    load_services,
    load_state,
)
from app.data.errors import log_tab_error  # noqa: E402,F401  (re-exported)
from app.data.portal_config import public_hostname  # noqa: E402
from app.shared import _startup_check, heartbeat_freshness  # noqa: E402

BASE_PATH = "/app/"
PORTAL_TITLE = "Autonomous AI Agent"
# Brand emoji: browser-tab favicon + sidebar logo. Bootstrap picks one that fits the agent.
PORTAL_ICON = "🚀"
PORTAL_SUBTITLE = "Autonomous AI agent — self-improving, self-healing, self-evolving."

# ── Tab registry — add/remove tabs by editing this list only ─────────────────
# (label, module name under app/, display name, group, slug)
TAB_REGISTRY = [
    # Agent Console — operational tools
    (
        "🎛️ Command Center",
        "commands_tab",
        "Command Center",
        "Agent Console",
        "commands",
    ),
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
# Always-mounted drawer panes (module, display name)
TOP_SECTIONS = [("glance", "Quick Glance"), ("chat", "Chat")]

_TABS_BY_SLUG = {t[4]: t for t in TAB_REGISTRY}


def _groups():
    groups: dict[str, list] = {}
    for t in TAB_REGISTRY:
        groups.setdefault(t[3], []).append(t)
    return list(groups.items())


def _session_secret() -> str:
    """Stable cookie-signing key so hot reloads don't invalidate browser sessions.

    Order: $PORTAL_SESSION_SECRET → KeePass entry PORTAL_SESSION_SECRET → an
    ephemeral random key (sessions then reset on every server reload).
    """
    env = os.environ.get("PORTAL_SESSION_SECRET")
    if env:
        return env
    try:
        from scripts.keepass import get_credential

        val = get_credential("PORTAL_SESSION_SECRET")
        if val:
            return val
    except Exception as exc:
        print(f"[portal] session secret lookup failed: {exc}", flush=True)
    return secrets.token_hex(32)


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _csrf_guard(req):
    """Block cross-site state-changing requests (CSRF).

    Browsers always send ``Origin`` on cross-origin POSTs (and ``Referer``
    unless suppressed); a write whose Origin — or, lacking one, Referer — host
    differs from the request ``Host`` is rejected. Requests with neither
    header come from non-browser clients and are allowed. Caddy preserves
    ``Host``, so the portal's own HTMX requests always match; if a proxy in
    front of Caddy rewrites ``Host``, ``X-Forwarded-Host`` or the configured
    ``public_url`` (memory/portal_config.json) is accepted instead. None of
    these can be set by a cross-site HTML form. Runs as the FastHTML
    ``before=`` hook, so it covers every route incl. tab modules'.
    """
    if req.method.upper() in _SAFE_METHODS:
        return None
    host = (req.headers.get("host") or "").lower()
    source = req.headers.get("origin") or req.headers.get("referer")
    if not source:
        return None
    netloc = urlsplit(source).netloc.lower() if source != "null" else ""
    if not netloc:
        return PlainTextResponse("Cross-site request blocked", status_code=403)
    allowed = {host}
    fwd = (req.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
    if fwd:
        allowed.add(fwd)
    try:
        public = public_hostname()
    except Exception:
        public = ""
    if public:
        allowed.add(public)
    if netloc not in allowed:
        return PlainTextResponse("Cross-site request blocked", status_code=403)
    return None


# ── App ───────────────────────────────────────────────────────────────────
hdrs = (
    Meta(name="viewport", content="width=device-width, initial-scale=1"),
    Base(href=BASE_PATH),
    Link(rel="preconnect", href="https://fonts.googleapis.com"),
    Link(
        rel="stylesheet",
        href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap",
    ),
    Link(rel="stylesheet", href="static/style.css"),
    Link(
        rel="icon",
        href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>"
        + PORTAL_ICON
        + "</text></svg>",
    ),
    Script(src="static/apexcharts.min.js", defer=True),
    Script(src="static/app.js", defer=True),
    # Apply persisted drawer/pane state before first paint (no layout flash).
    Script(
        "var d=document.documentElement;"
        "d.dataset.drawer=localStorage.getItem('portal.drawer')||(innerWidth>1280?'open':'closed');"
        "d.dataset.pane=localStorage.getItem('portal.pane')||'chat';"
    ),
)

portal = FastHTML(
    hdrs=hdrs,
    pico=False,
    htmx4=False,  # HTMX 2 semantics (hx-target inheritance, hx-swap-oob)
    canonical=False,
    surreal=False,
    secret_key=_session_secret(),
    session_cookie="portal_session",
    sess_path="/",
    title=PORTAL_TITLE,
    before=_csrf_guard,
)
rt = portal.route
portal.static_route_exts(
    prefix="/static/", static_path=str(AGENT_DIR / "app" / "static")
)
setup_toasts(portal, duration=4000)


# ── Module loading & crash isolation ──────────────────────────────────────
_MODULES: dict[str, object] = {}
_LOAD_ERRORS: dict[str, str] = {}


def _load_module(name: str):
    if name in _MODULES:
        return _MODULES[name]
    try:
        mod = importlib.import_module(f"app.{name}")
    except Exception:
        _LOAD_ERRORS[name] = traceback.format_exc()
        return None
    _MODULES[name] = mod
    if hasattr(mod, "register"):
        try:
            mod.register(rt)
        except Exception:
            _LOAD_ERRORS[name] = traceback.format_exc()
    return mod


def error_box(tab_name: str, tb: str):
    return Div(
        ui.error(f"**{tab_name} encountered an error.**"),
        ui.expander("Error details (for debugging)", ui.code(tb, "python")),
        ui.warning(
            "The rest of the portal is unaffected. "
            "The agent will automatically attempt to fix this on the next cycle."
        ),
        cls="tab-error",
    )


def safe_render(module_name: str, display: str, req, sess):
    """Render one module so a single broken tab cannot crash the whole portal."""
    mod = _load_module(module_name)
    if mod is None:
        err = _LOAD_ERRORS.get(module_name, "")
        log_tab_error(display, ImportError(module_name), err)
        return error_box(display, err)
    try:
        return mod.render(req, sess)
    except Exception as exc:
        tb = traceback.format_exc()
        log_tab_error(display, exc, tb)
        return error_box(display, tb)


def _route_display(path: str) -> str:
    slug = path.strip("/").split("/", 1)[0]
    if slug in _TABS_BY_SLUG:
        return _TABS_BY_SLUG[slug][2]
    return dict(TOP_SECTIONS + [("first-run", "First Run")]).get(slug, path or "/")


async def _route_error(req, exc):
    """Crash isolation for action/fragment routes: log to server_errors.json and
    render the inline error box into the HTMX target instead of a bare 500."""
    from fasthtml.common import to_xml
    from starlette.responses import HTMLResponse

    display = _route_display(req.url.path)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log_tab_error(f"{display} ({req.method} {req.url.path})", exc, tb)
    return HTMLResponse(
        to_xml(error_box(display, tb)), headers={"HX-Reswap": "innerHTML"}
    )


portal.add_exception_handler(Exception, _route_error)

# Import every module at startup so their register() routes exist before the
# first request (routes registered lazily would 404 on direct hits).
for _name, _ in TOP_SECTIONS:
    _load_module(_name)
for _t in TAB_REGISTRY:
    _load_module(_t[1])
_load_module("first_run")


# ── Live status (header KPIs + sidebar status card) ───────────────────────
# Status pill colours (see prompts/enum.md → Agent Status for all valid values)
_STATUS_ICONS = {
    "idle": "🟡",
    "running": "🟢",
    "healing": "🔴",
    "bootstrapping": "🔵",
    "awaiting_first_heartbeat": "⚪",
    "waiting_for_human": "🟠",  # Agent waiting for user input/escalation
}


def _recent_error_count() -> int | None:
    try:
        errs = load_errors() or []
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        return len([e for e in errs if e.get("timestamp", "") >= cutoff])
    except Exception:
        return None


def _live_status() -> dict:
    state = load_state() or {}
    services = load_services() or {}
    alive = sum(1 for s in services.values() if s.get("alive"))
    hb_display, hb_icon = heartbeat_freshness(state.get("last_heartbeat", "—"))
    return {
        "status": state.get("agent_status") or state.get("status", "unknown"),
        "cycle": state.get("cycle_number", 0) or 0,
        "goal": state.get("current_goal", "") or "",
        "hb": hb_display,
        "hb_icon": hb_icon,
        "velocity": load_cycle_velocity(),
        "alive": alive,
        "services": len(services),
        "errors": _recent_error_count(),
    }


def render_header_strip():
    s = _live_status()
    svc_icon = (
        "🟢"
        if s["alive"] == s["services"] and s["alive"] > 0
        else ("🟡" if s["alive"] > 0 else "⚪")
    )
    goal = s["goal"]
    goal_disp = (goal or "—")[:80] + ("…" if len(goal) > 80 else "")
    err = s["errors"]
    if err is None:
        health = "⚪ —"
    else:
        health = f"{'🟢' if err == 0 else ('🟡' if err < 5 else '🔴')} {err} err"
    return Div(
        ui.metric("Status", f"{_STATUS_ICONS.get(s['status'], '⚪')} {s['status']}"),
        ui.metric("Cycle", f"#{s['cycle']}"),
        ui.metric("Heartbeat", f"{s['hb_icon']} {s['hb']}"),
        ui.metric(
            "Velocity",
            f"{s['velocity']}/hr" if s["velocity"] is not None else "—",
            help="Cycles per hour (rolling last 10 completed cycles)",
        ),
        ui.metric(
            "Services",
            f"{svc_icon} {s['alive']}/{s['services']}",
            help="Running / total registered services",
        ),
        ui.metric(
            "Portal Health",
            health,
            help="Tab crashes in the last 24h — see System → Tab Crash Errors",
        ),
        ui.metric("Current Goal", ui.esc(goal_disp), help=goal or None, cls="goal"),
        cls="header-strip",
    )


def render_status_card():
    s = _live_status()

    def row(k, v):
        return Div(Span(k, cls="k"), Span(v, cls="v"), cls="row")

    return Div(
        row("Status", f"{_STATUS_ICONS.get(s['status'], '⚪')} {s['status']}"),
        row("Cycle", f"#{s['cycle']}"),
        row("Heartbeat", f"{s['hb_icon']} {s['hb']}"),
        cls="status-card",
    )


@rt("/header")
def get_header():
    return render_header_strip()


@rt("/status-card")
def get_status_card():
    return render_status_card()


# ── Navigation ────────────────────────────────────────────────────────────
def _split_label(label: str) -> tuple[str, str]:
    icon, _, text = label.partition(" ")
    return icon, text


def render_sidebar(active_slug: str):
    items = []
    for group, tabs in _groups():
        items.append(Div(group, cls="nav-group"))
        for label, _m, _d, _g, slug in tabs:
            icon, text = _split_label(label)
            items.append(
                A(
                    Span(icon, cls="nav-icon"),
                    Span(text),
                    href=f"?tab={slug}",
                    cls=f"nav-item {'active' if slug == active_slug else ''}",
                    hx_get=f"nav?tab={slug}",
                    hx_target="#main-area",
                    hx_swap="outerHTML",
                    hx_push_url=f"?tab={slug}",
                    data_slug=slug,
                )
            )
    return Aside(
        Div(
            Div(PORTAL_ICON, cls="brand-logo"),
            Div(
                Div(PORTAL_TITLE, cls="brand-name"),
                Div(PORTAL_SUBTITLE, cls="brand-sub"),
            ),
            cls="brand",
        ),
        Nav(*items),
        Div(
            Div(
                render_status_card(),
                hx_get="status-card",
                hx_trigger="every 60s",
                hx_swap="innerHTML",
            ),
            cls="sidebar-foot",
        ),
        cls="sidebar",
        id="sidebar",
    )


def render_main_area(slug: str | None, req, sess):
    if slug not in _TABS_BY_SLUG:
        slug = TAB_REGISTRY[0][4]
    label, mod, display, _group, slug = _TABS_BY_SLUG[slug]
    return Div(
        Div(
            Button("☰", cls="icon-btn menu-btn", type="button", data_action="nav"),
            H1(label, cls="topbar-title"),
            Div(cls="topbar-spacer"),
            Button(
                "💬 Chat",
                cls="icon-btn",
                type="button",
                data_action="drawer",
                data_pane="chat",
                title="Toggle Chat / Quick Glance panel",
            ),
            Button(
                "⚡ Glance",
                cls="icon-btn",
                type="button",
                data_action="drawer",
                data_pane="glance",
            ),
            cls="topbar",
        ),
        Div(
            Div(
                render_header_strip(),
                hx_get="header",
                hx_trigger="every 60s",
                hx_swap="innerHTML",
            ),
            Div(safe_render(mod, display, req, sess), id="tab-body", data_tab=slug),
            cls="content",
        ),
        id="main-area",
        cls="main",
        data_active=slug,
    )


@rt("/nav")
def get_nav(req, sess, tab: str = ""):
    return render_main_area(tab, req, sess)


@rt("/tab/{slug}")
def get_tab(req, sess, slug: str):
    """Tab body only — target for actions that want a full tab re-render."""
    if slug not in _TABS_BY_SLUG:
        return ui.error(f"Unknown tab: {ui.esc(slug)}")
    _l, mod, display, _g, _s = _TABS_BY_SLUG[slug]
    return safe_render(mod, display, req, sess)


def render_drawer(req, sess):
    panes = []
    tabs = []
    for name, display in reversed(TOP_SECTIONS):  # Chat first
        icon = "💬" if name == "chat" else "⚡"
        tabs.append(
            Button(
                f"{icon} {display}",
                cls="drawer-tab",
                type="button",
                data_action="drawer-pane",
                data_pane=name,
            )
        )
        panes.append(
            Div(
                Div(safe_render(name, display, req, sess), id=f"section-{name}"),
                cls="drawer-pane",
                data_pane=name,
            )
        )
    return Aside(
        Div(
            Div(*tabs, cls="drawer-tabs"),
            Div(cls="topbar-spacer"),
            Button(
                "✕",
                cls="icon-btn",
                type="button",
                data_action="drawer-close",
                title="Close panel",
            ),
            cls="drawer-head",
        ),
        Div(*panes, cls="drawer-body"),
        cls="drawer",
        id="drawer",
    )


# ── Pages ─────────────────────────────────────────────────────────────────
@rt("/")
def index(req, sess, tab: str = ""):
    state = load_state() or {}
    if (state.get("cycle_number", 0) or 0) == 0:
        return Title(f"{PORTAL_TITLE} — Setup"), Div(
            Div(
                Div(
                    render_header_strip(),
                    hx_get="header",
                    hx_trigger="every 60s",
                    hx_swap="innerHTML",
                ),
                cls="content",
            ),
            Div(safe_render("first_run", "First Run", req, sess), cls="content"),
            cls="first-run-page",
        )
    slug = tab if tab in _TABS_BY_SLUG else TAB_REGISTRY[0][4]
    return Title(PORTAL_TITLE), Div(
        render_sidebar(slug),
        render_main_area(slug, req, sess),
        render_drawer(req, sess),
        cls="shell",
        id="shell",
    )


@rt("/healthz")
def healthz():
    """Liveness probe used by heartbeat.sh, health_check.sh and self_test.py."""
    return "ok"


# ── ASGI entry point ──────────────────────────────────────────────────────
# Serve the portal under /app so URLs match the Caddy route (/app/* → :8081).
def _to_app_root(request):
    return RedirectResponse(BASE_PATH, status_code=307)


@asynccontextmanager
async def _lifespan(_app):
    """Startup repair + graceful module shutdown.

    Lives on the OUTER app: Starlette does not forward lifespan events to
    apps under ``Mount``, so hooks registered on ``portal`` would never run.
    """
    try:
        _startup_check()
    except Exception as exc:  # pragma: no cover
        print(f"[portal] startup check failed: {exc}", flush=True)
    yield
    for name, mod in list(_MODULES.items()):
        fn = getattr(mod, "shutdown", None)
        if not callable(fn):
            continue
        try:
            res = fn()
            if hasattr(res, "__await__"):
                await res
        except Exception as exc:  # pragma: no cover
            print(f"[portal] {name}.shutdown() failed: {exc}", flush=True)


asgi = Starlette(
    routes=[
        Route("/", _to_app_root),
        Route("/app", _to_app_root),
        Mount("/app", app=portal),
    ],
    lifespan=_lifespan,  # Mount does not forward lifespan to sub-apps
)
