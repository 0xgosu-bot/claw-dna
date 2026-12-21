"""Portal configuration (memory/portal_config.json) — read side.

Writes go through ``save_portal_config`` in ``app/data/write.py``.
"""

from urllib.parse import urlsplit

from app.data._cache import _mfile_cache
from app.shared import PORTAL_CONFIG_PATH


@_mfile_cache(lambda: PORTAL_CONFIG_PATH, lambda: {})
def load_portal_config(data):
    """Load portal_config.json (timezone, public_url, …) — mtime-cached."""
    return data if isinstance(data, dict) else {}


def public_hostname() -> str:
    """Lower-cased host[:port] of the configured public URL, or "" if unset."""
    url = str(load_portal_config().get("public_url") or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = f"https://{url}"
    return urlsplit(url).netloc.lower()
