"""Data helpers for the Credentials tab — KeePass CRUD, SSH key, .kdbx replace.

The KeePass database has no master password (the container is the security
boundary). Every call opens the database fresh so external writers (the
``keepass.py`` CLI, other portal sessions) are always reflected. Entries are
returned as plain dicts WITHOUT the password; passwords are only returned by
``get_password`` for explicit user actions.

NOTE: pykeepass is imported lazily so a missing dependency can't break the
portal at import time.
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from app.data._cache import _cache_clear_all, _register_cache

KEEPASS_DIR = Path("/home/agent/.keepass")
DB_PATH = KEEPASS_DIR / "credentials.kdbx"
SSH_DIR = Path("/home/agent/.ssh")
SSH_KEY_PATH = SSH_DIR / "id_ed25519"

NONE_GROUP = "(none)"
NEW_GROUP = "+ New group"

_WRITE_LOCK = threading.Lock()
_SNAPSHOT_CACHE = _register_cache()


# ── Database open / init ─────────────────────────────────────────────────
def db_exists() -> bool:
    return DB_PATH.exists()


def _open():
    from pykeepass import PyKeePass

    return PyKeePass(str(DB_PATH), password="")


def init_db() -> tuple[str, str]:
    """Create an empty database. Returns (status, detail): ok | exists | error."""
    from pykeepass import create_database

    with _WRITE_LOCK:
        if DB_PATH.exists():
            return "exists", ""
        try:
            KEEPASS_DIR.mkdir(parents=True, exist_ok=True)
            kp = create_database(str(DB_PATH), password="")
            kp.save()
            _cache_clear_all()
            return "ok", str(DB_PATH)
        except Exception as exc:
            return "error", str(exc)


# ── Read ─────────────────────────────────────────────────────────────────
def _group_path(group) -> str:
    try:
        return "/".join(group.path) if group is not None and group.path else ""
    except Exception:
        return ""


def _entry_dict(e) -> dict:
    return {
        "uuid": str(e.uuid),
        "title": e.title or "",
        "username": e.username or "",
        "url": e.url or "",
        "notes": e.notes or "",
        "group": _group_path(e.group),
    }


def _db_key():
    try:
        stat = DB_PATH.stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def _snapshot() -> dict:
    """Password-free view of the database, cached until the .kdbx file changes."""
    key = _db_key()
    cached = _SNAPSHOT_CACHE.get("data")
    if cached is not None and cached[1] == key:
        return cached[0]
    kp = _open()
    entries = list(kp.entries) if kp.entries else []
    groups = [g for g in kp.groups if not g.is_root_group]
    snap = {
        "entries": [_entry_dict(e) for e in entries],
        "n_groups": len(groups),
        "group_names": sorted({"/".join(g.path) for g in groups if g.path}),
    }
    _SNAPSHOT_CACHE["data"] = (snap, key)
    return snap


def counts() -> tuple[int, int]:
    """(entries, non-root groups)."""
    snap = _snapshot()
    return len(snap["entries"]), snap["n_groups"]


def group_options() -> list[str]:
    return [NONE_GROUP] + _snapshot()["group_names"] + [NEW_GROUP]


def search_entries(search: str = "") -> list[dict]:
    """All entries, filtered by title/username/url when ``search`` has ≥2 chars."""
    entries = _snapshot()["entries"]
    if search and len(search) >= 2:
        q = search.lower()
        entries = [
            e
            for e in entries
            if q in e["title"].lower()
            or q in e["username"].lower()
            or q in e["url"].lower()
        ]
    return entries


def get_entry(uid: str) -> dict | None:
    return next((e for e in _snapshot()["entries"] if e["uuid"] == uid), None)


def _find(kp, uid: str):
    for e in kp.entries or []:
        if str(e.uuid) == uid:
            return e
    return None


def get_password(uid: str) -> str | None:
    """Password for entry ``uid`` — only call on an explicit user action."""
    e = _find(_open(), uid)
    if e is None:
        return None
    return e.password or ""


# ── Write ────────────────────────────────────────────────────────────────
def _resolve_group(kp, grp_sel: str, new_grp_name: str):
    """Resolve a group selection to a pykeepass group, creating if needed."""
    if grp_sel == NEW_GROUP:
        grp_path = new_grp_name
    else:
        grp_path = grp_sel if grp_sel != NONE_GROUP else ""
    if not grp_path:
        return kp.root_group
    parts = [p.strip() for p in grp_path.split("/") if p.strip()]
    cur = kp.root_group
    for part in parts:
        found = kp.find_groups(name=part, group=cur, recursive=False, first=True)
        cur = found if found else kp.add_group(cur, part)
    return cur


def add_entry(title, username, password, url, notes, group, new_group):
    """Returns (status, detail): ok | dup | error."""
    with _WRITE_LOCK:
        try:
            kp = _open()
            dest = _resolve_group(kp, group, new_group)
            if kp.find_entries(title=title, group=dest, recursive=False, first=True):
                return "dup", ""
            kp.add_entry(
                dest,
                title=title,
                username=username,
                password=password,
                url=url or "",
                notes=notes or "",
            )
            kp.save()
            _cache_clear_all()
            return "ok", ""
        except Exception as exc:
            return "error", str(exc)


def update_entry(uid, title, username, password, url, notes, group, new_group):
    """Returns (status, detail): ok | missing | dup | error."""
    with _WRITE_LOCK:
        try:
            kp = _open()
            entry = _find(kp, uid)
            if entry is None:
                return "missing", ""
            dest = _resolve_group(kp, group, new_group)
            dup = kp.find_entries(title=title, group=dest, recursive=False, first=True)
            if dup and dup.uuid != entry.uuid:
                return "dup", ""
            entry.title = title
            entry.username = username
            entry.password = password
            entry.url = url or ""
            entry.notes = notes or ""
            if entry.group != dest:
                kp.move_entry(entry, dest)
            kp.save()
            _cache_clear_all()
            return "ok", ""
        except Exception as exc:
            return "error", str(exc)


def delete_entry(uid: str):
    """Returns (status, detail): ok (detail=title) | missing | error."""
    with _WRITE_LOCK:
        try:
            kp = _open()
            entry = _find(kp, uid)
            if entry is None:
                return "missing", ""
            title = entry.title or ""
            kp.delete_entry(entry)
            kp.save()
            _cache_clear_all()
            return "ok", title
        except Exception as exc:
            return "error", str(exc)


# ── SSH key ──────────────────────────────────────────────────────────────
def ssh_key_installed() -> bool:
    return SSH_KEY_PATH.exists()


def write_ssh_key(key: str) -> tuple[bool, str]:
    """Write ~/.ssh/id_ed25519 (mode 0400). Returns (ok, error)."""
    try:
        SSH_DIR.mkdir(parents=True, exist_ok=True)
        if SSH_KEY_PATH.exists():
            # Existing key is 0400 — make it writable before replacing.
            SSH_KEY_PATH.chmod(0o600)
        SSH_KEY_PATH.write_text(key.strip() + "\n")
        SSH_KEY_PATH.chmod(0o400)
        return True, ""
    except Exception as exc:
        return False, str(exc)


# ── Replace database ─────────────────────────────────────────────────────
def validate_kdbx(data: bytes) -> bool:
    """True if ``data`` is a .kdbx that opens without a password/keyfile."""
    from pykeepass import PyKeePass

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".kdbx", delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        PyKeePass(tmp_path, password="")
        return True
    except Exception:
        return False
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)


def replace_kdbx(data: bytes) -> tuple[bool, str]:
    """Back up the current DB to credentials.kdbx.bak, then write ``data``."""
    with _WRITE_LOCK:
        try:
            if DB_PATH.exists():
                DB_PATH.with_suffix(".kdbx.bak").write_bytes(DB_PATH.read_bytes())
            KEEPASS_DIR.mkdir(parents=True, exist_ok=True)
            DB_PATH.write_bytes(data)
            _cache_clear_all()
            return True, ""
        except Exception as exc:
            return False, str(exc)
