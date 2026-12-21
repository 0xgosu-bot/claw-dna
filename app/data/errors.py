"""Portal crash log — append tab/route/section render failures to memory/server_errors.json.

The agent's self-heal reads this file (and the Portal Health KPI counts it), so
every crash the portal shows to the user must also be recorded here.
"""

import json
import os
import threading
from datetime import datetime, timezone

from app.shared import ERROR_LOG_PATH, _write_json_atomic

_LOCK = threading.Lock()


def log_tab_error(tab_name: str, exc: BaseException, tb: str) -> None:
    """Append one crash record (keeps the last 20). Never raises."""
    try:
        with _LOCK:
            errors = []
            if os.path.exists(ERROR_LOG_PATH):
                try:
                    with open(ERROR_LOG_PATH) as f:
                        errors = json.load(f)
                except (json.JSONDecodeError, OSError):
                    errors = []
            if not isinstance(errors, list):
                errors = []
            errors.append(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "tab": tab_name,
                    "error": str(exc),
                    "traceback": tb,
                }
            )
            # Keep last 20 errors only
            _write_json_atomic(ERROR_LOG_PATH, errors[-20:], indent=2)
    except Exception:
        pass  # never let error-logging crash the portal
