"""Services tab helpers — resolve service log files for the download buttons."""

import os

from app.data.state import load_service_logs


def service_log_file(name: str, stream: str):
    """Return (download filename, absolute path) of a service's stdout/stderr log, or None.

    The path comes from the service's own services.json entry (via the cached
    ``load_service_logs``), never from the request, so this cannot be used to
    read arbitrary files. Returning a path (not the content) lets the route
    stream multi-hundred-MB logs instead of loading them into memory.
    """
    if stream not in ("stdout", "stderr"):
        return None
    logs = load_service_logs(name)
    if not logs:
        return None
    path = logs.get(f"{stream}_path") or ""
    if not path or not os.path.isfile(path):
        return None
    return f"service-{name}.{stream}.log", path
