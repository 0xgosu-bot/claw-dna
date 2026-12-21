"""Data helpers for the System tab — memory-file health, cycle-log reads, error log."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from app.data._cache import _cache, _cache_clear_all
from app.shared import ERROR_LOG_PATH, MEMORY_DIR, _write_json_atomic

MEMORY_FILE_LABELS = {
    "state.json": ("Agent State", "Core agent status, cycle number, last heartbeat"),
    "goal.json": ("Goals", "Pending / completed goals from user"),
    "journal.json": ("Journal (active)", "Recent cycle journal entries"),
    "journal-archive.json": ("Journal (archive)", "Archived older journal entries"),
    "cycles.json": ("Cycles", "Complete cycle history with durations"),
    "outbox.json": ("Outbox", "Pending messages for the user"),
    "outbox_history.json": ("Outbox History", "All past agent→user messages"),
    "server_errors.json": ("Tab Errors", "Portal tab crash errors"),
    "bootstrap.json": ("Bootstrap Config", "First-cycle initialization data (stable)"),
    "command_history.json": ("Command History", "Agent Console command history"),
    "link_cache.json": ("Link Cache", "URL health check cache (link-checker.py)"),
}

MEMORY_SIZE_WARN_KB = 500  # warn if file exceeds this
MEMORY_SIZE_CRIT_KB = 2000  # critical if file exceeds this
MEMORY_AGE_WARN_HOURS = 24  # warn if file not updated in this many hours
MEMORY_AGE_CRIT_HOURS = 72  # critical if not updated in this many hours

# Files that are intentionally infrequently updated — skip age checks for these
MEMORY_AGE_EXEMPT = {
    "bootstrap.json",
    "link_cache.json",
    "command_history.json",
    "outbox_history.json",
}

CYCLE_LOG_CAP = 20000  # bytes shown / downloaded per cycle log


def _count_json_entries(path: str) -> str:
    """Human-readable entry count for a JSON file (list len or dict key count)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        if isinstance(data, list):
            return f"{len(data)} entries"
        if isinstance(data, dict):
            return f"{len(data)} keys"
    except Exception:
        return "parse err"
    return "?"


@_cache(ttl=30)
def memory_files_health() -> dict | None:
    """Stats for every JSON file in MEMORY_DIR.

    Returns ``None`` if the directory can't be read, else
    ``{"rows": [...], "total_kb": float, "warn": int, "crit": int}``.
    """
    now_utc = datetime.now(timezone.utc)
    try:
        all_files = sorted(
            f
            for f in os.listdir(MEMORY_DIR)
            if f.endswith(".json") and not f.endswith(".backup")
        )
    except OSError:
        return None

    rows = []
    total_kb = 0.0
    warn_count = crit_count = 0
    for fname in all_files:
        fpath = os.path.join(MEMORY_DIR, fname)
        try:
            stat = os.stat(fpath)
        except OSError:
            continue
        size_kb = stat.st_size / 1024
        total_kb += size_kb
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        age_hours = (now_utc - mtime).total_seconds() / 3600
        label, desc = MEMORY_FILE_LABELS.get(fname, (fname.replace(".json", ""), ""))

        age_exempt = fname in MEMORY_AGE_EXEMPT
        size_crit = size_kb >= MEMORY_SIZE_CRIT_KB
        size_warn = size_kb >= MEMORY_SIZE_WARN_KB
        age_crit = not age_exempt and age_hours >= MEMORY_AGE_CRIT_HOURS
        age_warn = not age_exempt and age_hours >= MEMORY_AGE_WARN_HOURS
        if size_crit or age_crit:
            health = "crit"
            crit_count += 1
        elif size_warn or age_warn:
            health = "warn"
            warn_count += 1
        else:
            health = "ok"

        if age_hours < 1:
            age_str = f"{int(age_hours * 60)}m ago"
        elif age_hours < 24:
            age_str = f"{age_hours:.1f}h ago"
        else:
            age_str = f"{age_hours / 24:.1f}d ago"

        rows.append(
            {
                "fname": fname,
                "label": label,
                "desc": desc,
                "size_kb": size_kb,
                "entry_count": _count_json_entries(fpath),
                "age_str": age_str,
                "age_hours": age_hours,
                "age_exempt": age_exempt,
                "health": health,
                "size_warn": size_warn or size_crit,
                "age_warn": age_warn or age_crit,
            }
        )
    return {
        "rows": rows,
        "total_kb": total_kb,
        "warn": warn_count,
        "crit": crit_count,
    }


@_cache(ttl=30)
def read_cycle_log_head(path: str, cap: int = CYCLE_LOG_CAP) -> str:
    """First ``cap`` chars of a cycle log, with a truncation note if larger."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read(cap)
        if os.path.getsize(path) > cap:
            content += f"\n\n... (truncated — file exceeds {cap // 1000}KB)"
        return content
    except OSError as e:
        return f"(Could not read log: {e})"


def clear_tab_errors() -> None:
    """Empty memory/server_errors.json."""
    _write_json_atomic(ERROR_LOG_PATH, [])
    _cache_clear_all()
