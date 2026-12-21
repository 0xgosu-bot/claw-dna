#!/usr/bin/env python3
"""Headless render check for the FastHTML portal (server.py → app/main.py).

Imports the portal in-process and renders it with Starlette's TestClient — the
full page plus every registered tab body — catching syntax errors, missing
imports and runtime exceptions that the /app/healthz liveness endpoint misses.
A tab, route or section that crashes is rendered by the portal's crash
isolation as an inline error box (``<div class="tab-error">``); this check
treats any such box as a failure. Lazily loaded fragments (elements with an
``hx-get`` triggered on ``load``, or lazy expanders opened on ``toggle``) found
in the full page and tab bodies are fetched too, recursively.

Exit codes:
  0 = OK (every page rendered without exceptions)
  1 = FAIL (import error, non-200 response, or a tab rendered an error box)
  2 = TIMEOUT (render did not complete in time)
  3 = Render check unavailable (FastHTML / Starlette test client not importable)
"""

import json
import os
import signal
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

AGENT_DIR = Path(os.environ.get("AGENT_DIR", "/agent"))
RESULT_PATH = AGENT_DIR / "memory" / "app_check_result.json"
RENDER_TIMEOUT_S = 30
# Opening tag of the crash box emitted by app/main.py:error_box() and
# app/ui.py:guard(). Match markup, not prose: chat, journal and goal text can
# contain any phrase (and all user text is HTML-escaped by the portal).
ERROR_MARKER = '<div class="tab-error"'
BASE_URL = "/app/"
# Lazy fragments NOT fetched: chat/* would open a real Claude session;
# email/* logs into the configured IMAP server (external network I/O).
SKIP_FRAGMENT_PREFIXES = ("chat/", "email/")


class _LazyFragmentParser(HTMLParser):
    """Collect hx-get URLs of elements that load on their own (no user input)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        url, trig = a.get("hx-get"), (a.get("hx-trigger") or "")
        if not url:
            return
        words = trig.replace(",", " ").split()
        if "load" in words or trig.startswith("toggle once"):
            self.urls.append(url)


def lazy_fragment_urls(page_html: str) -> list[str]:
    """Absolute paths of the lazily loaded fragments referenced by a page."""
    parser = _LazyFragmentParser()
    try:
        parser.feed(page_html)
    except Exception:
        return []
    out = []
    for url in parser.urls:
        rel = url.split("#", 1)[0]
        if rel.startswith("/") or "://" in rel:
            continue  # portal convention: client URLs are relative to /app/
        if rel.startswith(SKIP_FRAGMENT_PREFIXES):
            continue
        out.append(urljoin(BASE_URL, rel))
    return out


def write_result(status: str, detail: str = "", exceptions: list[str] | None = None):
    """Atomically write result JSON when --json flag is passed."""
    if "--json" not in sys.argv:
        return
    from datetime import datetime, timezone

    result = {
        "status": status,
        "detail": detail,
        "exceptions": exceptions or [],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RESULT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2))
    tmp.rename(RESULT_PATH)


class _Timeout(Exception):
    pass


def _on_alarm(signum, frame):
    raise _Timeout(f"render did not complete within {RENDER_TIMEOUT_S}s")


def report_server_errors() -> list[dict]:
    """Print the deduplicated crash records in memory/server_errors.json.

    Informational only (does not affect the exit code): the render check above
    is what decides pass/fail; this surfaces crashes real users hit since the
    last clear, which a clean headless render cannot reproduce.
    """
    path = AGENT_DIR / "memory" / "server_errors.json"
    try:
        errors = json.loads(path.read_text()) if path.exists() else []
    except Exception as e:
        print(f"[app-check] could not read {path}: {e}")
        return []
    if not isinstance(errors, list):
        return []
    unique: dict = {}
    for err in errors:
        if isinstance(err, dict):
            unique[(err.get("tab") or err.get("method"), err.get("error"))] = err
    deduped = list(unique.values())
    if deduped:
        print(f"\n[app-check] Server Errors (Deduplicated, {len(deduped)}):")
        for i, err in enumerate(deduped, 1):
            tab = err.get("tab") or err.get("method") or "Unknown"
            ts = str(err.get("timestamp", ""))[:19].replace("T", " ")
            print(f"  {i}. [{ts}] Tab: {tab} — {err.get('error', '')}")
        print()
    return deduped


def main() -> int:
    try:
        from starlette.testclient import TestClient
    except ImportError as e:
        msg = f"Render check unavailable: {e}"
        print(f"[app-check] SKIP — {msg}")
        write_result("skip", msg)
        return 3

    # Run from the portal root so server.py and the app package import
    repo_dir = Path(__file__).resolve().parent.parent
    os.chdir(str(repo_dir))
    if str(repo_dir) not in sys.path:
        sys.path.insert(0, str(repo_dir))

    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(RENDER_TIMEOUT_S)
    failures: list[str] = []
    try:
        try:
            import server
            from app import main as portal_main
        except Exception as e:
            msg = f"Portal import raised: {type(e).__name__}: {e}"
            print(f"[app-check] FAIL — {msg}")
            write_result("fail", msg, [str(e)])
            return 1

        # Modules that failed to import/register at startup
        for name, tb in sorted(portal_main._LOAD_ERRORS.items()):
            last = tb.strip().splitlines()[-1] if tb.strip() else "load error"
            failures.append(f"module app.{name}: {last}")

        client = TestClient(server.asgi)
        pages = ["/app/healthz", "/app/"] + [
            f"/app/tab/{t[4]}" for t in portal_main.TAB_REGISTRY
        ]
        seen = set(pages)
        fragments: list[str] = []
        queue = list(pages)
        while queue:
            path = queue.pop(0)
            resp = client.get(path)
            if resp.status_code != 200:
                failures.append(f"GET {path} → HTTP {resp.status_code}")
                continue
            if ERROR_MARKER in resp.text:
                failures.append(f"GET {path} → rendered an error box")
            elif path.endswith("/healthz") and resp.text.strip() != "ok":
                failures.append(f"GET {path} → {resp.text.strip()[:80]!r}")
            for frag in lazy_fragment_urls(resp.text):
                if frag not in seen:
                    seen.add(frag)
                    fragments.append(frag)
                    queue.append(frag)
        if "--verbose" in sys.argv or "-v" in sys.argv:
            print(f"[app-check] fetched {len(fragments)} lazy fragment(s):")
            for frag in fragments:
                print(f"  {frag}")
    except _Timeout as e:
        msg = f"Render timed out: {e}"
        print(f"[app-check] TIMEOUT — {msg}")
        write_result("timeout", msg)
        return 2
    except Exception as e:
        msg = f"Render raised: {type(e).__name__}: {e}"
        print(f"[app-check] FAIL — {msg}")
        write_result("fail", msg, [str(e)])
        return 1
    finally:
        signal.alarm(0)

    report_server_errors()

    if failures:
        detail = "; ".join(failures[:3])
        print(f"[app-check] FAIL — {len(failures)} problem(s): {detail}")
        write_result("fail", detail, failures)
        return 1

    print("[app-check] OK")
    write_result("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
