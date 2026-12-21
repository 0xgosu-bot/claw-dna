"""Data helpers for the Email tab — wraps keepass.py / email_imap.py via run_script.

Only non-secret credential fields (username, url) are ever returned; the
password printed by ``keepass.py --json get`` is dropped immediately.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from app.data.write import run_script

KEEPASS_ENTRY_TITLE = "Email IMAP"
KEEPASS_GROUP = "Email"
DEFAULT_IMAP_HOST = "imap.gmail.com"


def _ok(res: dict) -> bool:
    return bool(res.get("ok")) and res.get("exit_code") == 0


def get_credential_info() -> dict | None:
    """``{"username", "url"}`` of the KeePass IMAP entry, or None if absent."""
    res = run_script("keepass.py", ["--json", "get", KEEPASS_ENTRY_TITLE])
    if not _ok(res):
        return None
    try:
        raw = json.loads(res.get("stdout", "{}"))
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    return {"username": raw.get("username", "") or "", "url": raw.get("url", "") or ""}


def store_credential(server: str, email: str, password: str) -> tuple[bool, str]:
    res = run_script(
        "keepass.py",
        [
            "--json",
            "store",
            "--title",
            KEEPASS_ENTRY_TITLE,
            "--username",
            email.strip(),
            "--password",
            password.strip(),
            "--url",
            server.strip(),
            "--group",
            KEEPASS_GROUP,
        ],
    )
    if _ok(res):
        return True, ""
    return False, str(res.get("stderr") or res.get("error") or "Unknown error")


def delete_credential() -> tuple[bool, str]:
    res = run_script("keepass.py", ["--json", "delete", KEEPASS_ENTRY_TITLE])
    if _ok(res):
        return True, ""
    return False, str(res.get("stderr") or res.get("error") or "Unknown error")


def verify_auth() -> dict | None:
    """Run ``email_imap.py auth``; parsed JSON dict, or None on failure."""
    res = run_script("email_imap.py", ["auth"])
    if not _ok(res):
        return None
    try:
        data = json.loads(res.get("stdout", "{}"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def fetch_messages(mailbox: str, imap_filter: str, max_n: int = 20) -> dict:
    """``{"messages": [...]}`` or ``{"error": str}``."""
    res = run_script(
        "email_imap.py",
        ["fetch", "--mailbox", mailbox, "--filter", imap_filter, "--max", str(max_n)],
    )
    if _ok(res):
        stdout = (res.get("stdout") or "").strip()
        if not stdout:
            return {"messages": []}
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return {"messages": []}
        return data if isinstance(data, dict) else {"messages": []}
    stderr = (res.get("stderr") or res.get("error") or "").strip()
    try:
        err = json.loads(res.get("stdout", "{}") or "{}")
        return {"error": err.get("error", stderr or "Fetch failed")}
    except (json.JSONDecodeError, AttributeError):
        return {"error": stderr or "Fetch failed"}


def read_message(mailbox: str, uid: str) -> dict:
    res = run_script("email_imap.py", ["read", "--mailbox", mailbox, "--uid", uid])
    if _ok(res):
        try:
            data = json.loads(res.get("stdout", "{}"))
            return data if isinstance(data, dict) else {"error": "Invalid response"}
        except json.JSONDecodeError:
            return {"error": "Invalid response"}
    return {"error": res.get("stderr") or res.get("error") or "Read failed"}


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def _parse_date(s: str):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.fromisoformat(s)
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def sort_messages(messages: list[dict]) -> list[dict]:
    """Messages newest first; unparseable dates sort last."""
    dated = [(m, _parse_date(str(m.get("date", "") or ""))) for m in messages]
    with_d = sorted((x for x in dated if x[1]), key=lambda x: x[1], reverse=True)
    without = [x for x in dated if not x[1]]
    return [m for m, _ in with_d + without]
