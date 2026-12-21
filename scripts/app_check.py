#!/usr/bin/env python3
"""Headless render check for the FastHTML portal (server.py → app/main.py).

Imports the portal in-process and renders it with Starlette's TestClient — the
full page plus every registered tab body — catching syntax errors, missing
imports and runtime exceptions that the /app/healthz liveness endpoint misses.
A tab that crashes is rendered by the portal's crash isolation as an inline
error box; this check treats any such box as a failure.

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
from pathlib import Path

AGENT_DIR = Path(os.environ.get("AGENT_DIR", "/agent"))
RESULT_PATH = AGENT_DIR / "memory" / "app_check_result.json"
RENDER_TIMEOUT_S = 30
# Marker emitted by app/main.py:error_box() when a module fails to render.
ERROR_MARKER = "encountered an error"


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
        for path in pages:
            resp = client.get(path)
            if resp.status_code != 200:
                failures.append(f"GET {path} → HTTP {resp.status_code}")
            elif ERROR_MARKER in resp.text:
                failures.append(f"GET {path} → rendered an error box")
            elif path.endswith("/healthz") and resp.text.strip() != "ok":
                failures.append(f"GET {path} → {resp.text.strip()[:80]!r}")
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
