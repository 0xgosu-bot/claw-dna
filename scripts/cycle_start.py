#!/usr/bin/env python3
"""
cycle_start.py — Single-command cycle startup briefing.

Combines in one Python process (one `uv run` invocation):
  1. Memory repair scan (detect + fix corrupted JSON)
  2. State / goals / cycles / failures summary
  3. Last 5 journal entries (so agent knows recent activity)
  4. Inbox peek (any pending messages?)
  5. Evolve category recommendation

Usage:
    uv run python scripts/cycle_start.py                    # full briefing
    uv run python scripts/cycle_start.py --short            # one-liner summary
    uv run python scripts/cycle_start.py --json             # machine-readable JSON
    uv run python scripts/cycle_start.py --no-repair        # skip memory repair step
    uv run python scripts/cycle_start.py --mode evolve      # include evolve recommendation section
    uv run python scripts/cycle_start.py --clear-old-errors # force-purge resolved tab errors

Exit codes: 0 = healthy, 1 = memory issues found (check output).

Enum Reference: See prompts/enum.md for agent status values and other enums.
"""

import json
import os
import sys
import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from collections import Counter

MEMORY = Path("/agent/memory")
MESSAGES = Path("/agent/messages")
LONG_TERM_MEMORY_DB_PATH = MEMORY / "long_term_memory.lancedb"
SCRIPTS = Path("/agent/scripts")
DREAM_DIR = MEMORY / "dream"

from scripts.repair_memory_files import (
    run_repair as _run_repair_memory_files,
)  # noqa: E402

# ── Flags ───────────────────────────────────────────────────────────────────────
args = sys.argv[1:]
SHORT = "--short" in args
JSON_MODE = "--json" in args
NO_REPAIR = "--no-repair" in args
CLEAR_OLD_ERRORS = "--clear-old-errors" in args
CLEAR_ALL_ERRORS = (
    "--clear-all-errors" in args
)  # purge ALL errors (use when fix is confirmed)


def _arg_value(name: str):
    """Return the value following a `--name` flag, or None if absent."""
    if name in args:
        idx = args.index(name)
        if idx + 1 < len(args):
            return args[idx + 1]
    return None


# `--mode` accepts: goal | evolve | self-heal | dream. Used both to drive the
# evolve recommendation section and to seed `cycle_type` on the in-progress
# cycle record so anything reading c.get("cycle_type") mid-cycle gets a real value.
MODE = _arg_value("--mode")
EVOLVE_MODE = MODE == "evolve"

GOAL = _arg_value("--goal")

# ── Helpers ─────────────────────────────────────────────────────────────────────


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def ago(ts_str: str) -> str:
    try:
        ts = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        delta = datetime.datetime.now(datetime.timezone.utc) - ts
        s = int(delta.total_seconds())
        if s < 60:
            return f"{s}s ago"
        if s < 3600:
            return f"{s//60}m ago"
        if s < 86400:
            return f"{s//3600}h ago"
        return f"{s//86400}d ago"
    except Exception:
        return ts_str


def fmt_dur(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s//60}m {s%60}s"
    return f"{s//3600}h {(s%3600)//60}m"


def portal_health() -> str:
    try:
        import urllib.request

        with urllib.request.urlopen(
            "http://localhost:8081/app/healthz", timeout=3
        ) as resp:
            body = resp.read().decode()
        return "ok" if "ok" in body.lower() else f"UNHEALTHY: {body[:60]}"
    except Exception as e:
        return f"ERROR: {e}"


def _write_safe(path: Path, data) -> bool:
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2))
        tmp.rename(path)
        return True
    except Exception:
        tmp.unlink(missing_ok=True)
        return False


def _auto_archive_journal_inlined(
    journal: list,
    min_keep: int = 100,
    max_age_hours: float = 24.0,
    min_cycle_age: int = 100,
) -> tuple:
    """Archive old journal entries in-process (no subprocess).

    Archives only entries that satisfy BOTH conditions:
      - older than max_age_hours (default 24h), AND
      - cycle number is more than min_cycle_age cycles in the past
        (relative to the newest cycle in the journal).
    Always keeps at least min_keep entries in the active journal.

    Returns (journal_reloaded, n_archived, archived_total) tuple.
    """
    JOURNAL_PATH = MEMORY / "journal.json"
    ARCHIVE_PATH = MEMORY / "journal_archive.json"
    LEGACY_ARCHIVE_PATH = MEMORY / "journal-archive.json"
    if LEGACY_ARCHIVE_PATH.exists() and not ARCHIVE_PATH.exists():
        try:
            LEGACY_ARCHIVE_PATH.rename(ARCHIVE_PATH)
        except OSError:
            pass
    entries = sorted(journal, key=lambda e: e.get("cycle_number", 0))
    total = len(entries)
    if total <= min_keep:
        existing = load_json(ARCHIVE_PATH)
        existing_list = existing if isinstance(existing, list) else []
        return journal, 0, len(existing_list)

    current_cycle = max((e.get("cycle_number", 0) or 0) for e in entries)
    cutoff_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        hours=max_age_hours
    )

    def _is_archivable(e: dict) -> bool:
        cyc = e.get("cycle_number", 0) or 0
        if current_cycle - cyc <= min_cycle_age:
            return False
        ts_str = e.get("timestamp", "")
        if not ts_str:
            return False
        try:
            ts = datetime.datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        except Exception:
            return False
        return ts < cutoff_dt

    # Walk oldest-first, archiving while we'd still leave at least min_keep behind.
    archivable_limit = total - min_keep
    archive_cycles = set()
    for i, e in enumerate(entries):
        if i >= archivable_limit:
            break
        if _is_archivable(e):
            archive_cycles.add(e.get("cycle_number"))

    if not archive_cycles:
        existing = load_json(ARCHIVE_PATH)
        existing_list = existing if isinstance(existing, list) else []
        return journal, 0, len(existing_list)

    to_archive = [e for e in entries if e.get("cycle_number") in archive_cycles]
    to_keep = [e for e in entries if e.get("cycle_number") not in archive_cycles]
    # Merge with existing archive (deduplicate by cycle number). Migrate the
    # archive in place so the legacy "cycle" key is rewritten to "cycle_number".
    from scripts.repair_memory_files import migrate_journal_list

    existing = load_json(ARCHIVE_PATH)
    existing_list = existing if isinstance(existing, list) else []
    migrate_journal_list(existing_list)
    existing_cycles = {e.get("cycle_number") for e in existing_list}
    new_entries = [
        e for e in to_archive if e.get("cycle_number") not in existing_cycles
    ]
    merged = sorted(existing_list + new_entries, key=lambda e: e.get("cycle_number", 0))
    # Write atomically
    ok_archive = _write_safe(ARCHIVE_PATH, merged)
    ok_journal = _write_safe(JOURNAL_PATH, to_keep)
    if ok_archive and ok_journal:
        return to_keep, len(new_entries), len(merged)
    return journal, 0, len(existing_list)  # rollback on failure


def _auto_archive_cycles_inlined(
    cycles: list,
    min_keep: int = 100,
    min_cycle_age: int = 100,
) -> tuple:
    """Archive old cycle records in-process (no subprocess).

    Archives only entries that satisfy BOTH conditions:
      - cycle_number is more than min_cycle_age cycles in the past
        (relative to the newest cycle), AND
      - cycle_status != "in_progress" (never orphan a live cycle).
    Always keeps at least min_keep entries in the active cycles list.

    Returns (cycles_reloaded, n_archived, archived_total) tuple.
    """
    CYCLES_PATH = MEMORY / "cycles.json"
    ARCHIVE_PATH = MEMORY / "cycles_archive.json"
    entries = sorted(cycles, key=lambda e: e.get("cycle_number", 0))
    total = len(entries)
    if total <= min_keep:
        existing = load_json(ARCHIVE_PATH)
        existing_list = existing if isinstance(existing, list) else []
        return cycles, 0, len(existing_list)

    current_cycle = max((e.get("cycle_number", 0) or 0) for e in entries)

    def _is_archivable(e: dict) -> bool:
        if e.get("cycle_status") == "in_progress":
            return False
        cyc = e.get("cycle_number", 0) or 0
        return current_cycle - cyc > min_cycle_age

    # Walk oldest-first, archiving while we'd still leave at least min_keep behind.
    archivable_limit = total - min_keep
    archive_cycles = set()
    for i, e in enumerate(entries):
        if i >= archivable_limit:
            break
        if _is_archivable(e):
            archive_cycles.add(e.get("cycle_number"))

    if not archive_cycles:
        existing = load_json(ARCHIVE_PATH)
        existing_list = existing if isinstance(existing, list) else []
        return cycles, 0, len(existing_list)

    to_archive = [e for e in entries if e.get("cycle_number") in archive_cycles]
    to_keep = [e for e in entries if e.get("cycle_number") not in archive_cycles]
    # Merge with existing archive (deduplicate by cycle number).
    from scripts.repair_memory_files import migrate_cycles_list

    existing = load_json(ARCHIVE_PATH)
    existing_list = existing if isinstance(existing, list) else []
    migrate_cycles_list(existing_list)
    existing_cycles = {e.get("cycle_number") for e in existing_list}
    new_entries = [
        e for e in to_archive if e.get("cycle_number") not in existing_cycles
    ]
    merged = sorted(existing_list + new_entries, key=lambda e: e.get("cycle_number", 0))
    ok_archive = _write_safe(ARCHIVE_PATH, merged)
    ok_cycles = _write_safe(CYCLES_PATH, to_keep)
    if ok_archive and ok_cycles:
        return to_keep, len(new_entries), len(merged)
    return cycles, 0, len(existing_list)  # rollback on failure


# ── Orphaned Cycle Recovery ─────────────────────────────────────────────────────


def check_orphaned_cycles(cycles: list, max_age_minutes: int = 30) -> tuple:
    """Detect in-progress cycles older than max_age_minutes and mark as interrupted.

    Returns (updated_cycles, interrupted_count). Writes back to disk if any found.
    Prevents stale in-progress entries from accumulating after crashes/OOM kills.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    interrupted = 0
    for c in cycles:
        if c.get("cycle_status") != "in_progress":
            continue
        start_str = c.get("start", "")
        if not start_str:
            continue
        try:
            start = datetime.datetime.fromisoformat(start_str.replace("Z", "+00:00"))
            age_min = (now - start).total_seconds() / 60
            if age_min > max_age_minutes:
                c["cycle_status"] = "interrupted"
                c["interrupted_at"] = now.isoformat()
                interrupted += 1
        except Exception:
            pass
    if interrupted > 0:
        _write_safe(MEMORY / "cycles.json", cycles)
    return cycles, interrupted


# ── Data Loading & Summarization ────────────────────────────────────────────────


def load_all():
    from scripts.repair_memory_files import (
        migrate_cycles_list,
        migrate_journal_list,
        migrate_state_dict,
    )

    state = load_json(MEMORY / "state.json") or {}
    migrate_state_dict(state)
    goals_raw = load_json(MEMORY / "goal.json")
    goals = (
        goals_raw
        if isinstance(goals_raw, list)
        else (goals_raw.get("goals", []) if isinstance(goals_raw, dict) else [])
    )
    cycles = load_json(MEMORY / "cycles.json") or []
    migrate_cycles_list(cycles)
    journal = load_json(MEMORY / "journal.json") or []
    migrate_journal_list(journal)
    inbox = load_json(MESSAGES / "inbox.json")
    server_errors_raw = load_json(MEMORY / "server_errors.json")
    server_errors = server_errors_raw if isinstance(server_errors_raw, list) else []

    # Compute failures from journal entries with cycle_status=failed (replaces failures.json)
    failures = [e for e in journal if e.get("cycle_status") == "failed"]

    # Load capabilities from memory file
    capabilities_raw = load_json(MEMORY / "capabilities.json")
    capabilities_list = capabilities_raw if isinstance(capabilities_raw, list) else []
    capabilities = {
        "capabilities": capabilities_list,
        "total": len(capabilities_list),
        "by_category": dict(
            Counter(c.get("category", "unknown") for c in capabilities_list)
        ),
        "portal_modules": sum(
            1 for c in capabilities_list if c.get("category") == "portal"
        ),
    }

    return state, goals, cycles, failures, journal, capabilities, inbox, server_errors


def _error_age_hours(error: dict) -> float:
    """Return how many hours ago an error occurred (float). Returns 9999 on parse failure."""
    ts = error.get("timestamp", "")
    if not ts:
        return 9999.0
    try:
        # Handle both Z and +00:00 suffixes
        ts_clean = ts.replace("Z", "+00:00")
        t = datetime.datetime.fromisoformat(ts_clean)
        now = datetime.datetime.now(datetime.timezone.utc)
        return (now - t).total_seconds() / 3600
    except Exception:
        return 9999.0


def auto_archive_old_errors(
    server_errors: list, max_age_hours: float = 48.0
) -> tuple[list, int]:
    """Remove errors older than max_age_hours from server_errors list.
    Returns (kept_errors, removed_count). Writes back to disk if any removed.
    """
    if not server_errors:
        return server_errors, 0
    kept = [e for e in server_errors if _error_age_hours(e) < max_age_hours]
    removed = len(server_errors) - len(kept)
    if removed > 0:
        errors_path = MEMORY / "server_errors.json"
        try:
            import tempfile

            tmp_fd, tmp_path = tempfile.mkstemp(dir=str(MEMORY), suffix=".tmp")
            try:
                with os.fdopen(tmp_fd, "w") as f:
                    json.dump(kept, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, str(errors_path))
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except Exception:
            pass  # Non-fatal: briefing continues with original list
    return kept, removed


def summarize_cycles(cycles):
    by_type = Counter(c.get("cycle_type", "unknown") for c in cycles)
    evolve = [c for c in cycles if c.get("cycle_type") == "evolve"]
    by_cat = Counter(c.get("cycle_category", "unknown") for c in evolve)
    completed = [
        c
        for c in cycles
        if c.get("cycle_status") == "completed" and "duration_seconds" in c
    ]
    avg_dur = (
        sum(c["duration_seconds"] for c in completed) / len(completed)
        if completed
        else 0
    )
    return {
        "total": len(cycles),
        "by_type": dict(by_type),
        "by_cat": dict(by_cat),
        "avg_dur": avg_dur,
    }


ALL_CATS = [
    "capability",
    "observability",
    "reliability",
    "efficiency",
    "prompt_evolution",
]

GOAL_CATEGORY_KEYWORDS = {
    "reliability": [
        "fix",
        "error",
        "crash",
        "broken",
        "bug",
        "fail",
        "repair",
        "restore",
    ],
    "observability": [
        "portal",
        "dashboard",
        "tab",
        "ui",
        "display",
        "monitor",
        "metric",
        "view",
    ],
    "capability": [
        "build",
        "create",
        "add",
        "implement",
        "integrate",
        "script",
        "tool",
        "support",
        "skill",
    ],
    "efficiency": [
        "speed",
        "fast",
        "optimize",
        "reduce",
        "cache",
        "slow",
        "performance",
    ],
    "prompt_evolution": [
        "prompt",
        "instruction",
        "wording",
        "template",
        "guide",
        "md",
        "markdown",
    ],
}


def _compute_base_need(cat: str, by_cat: dict, total_evolve: int) -> int:
    """0-30: how underserved is this category vs ideal 20% share."""
    if total_evolve == 0:
        return 30
    actual_pct = by_cat.get(cat, 0) / total_evolve
    gap = max(0, 0.20 - actual_pct)
    return min(30, int(gap * 150))


def _compute_recency_boost(cat: str, cycles: list) -> int:
    """0-25: how many evolve cycles since this category was last picked."""
    if not cycles:
        return 25
    evolve_cycles = [
        c for c in cycles if c.get("cycle_type") == "evolve" and c.get("cycle_category")
    ]
    # Walk backwards to find last occurrence
    for i, c in enumerate(reversed(evolve_cycles)):
        if c.get("cycle_category") == cat:
            return min(25, i * 5)
    return 25  # never done


def _compute_goal_alignment(cat: str, goals: list) -> int:
    """0-25: do unfinished goals need this category."""
    unfinished = [g for g in goals if g.get("status") in ("pending", "in_progress")]
    if not unfinished:
        return 0
    keywords = GOAL_CATEGORY_KEYWORDS.get(cat, [])
    count = 0
    for g in unfinished:
        text = (g.get("content") or g.get("goal") or "").lower()
        if any(kw in text for kw in keywords):
            count += 1
    return min(25, count * 12)


def _compute_roi_bonus(cat: str, cycles: list) -> int:
    """0-10: historical success rate for this category."""
    cat_cycles = [
        c
        for c in cycles
        if c.get("cycle_type") == "evolve" and c.get("cycle_category") == cat
    ]
    completed = sum(1 for c in cat_cycles if c.get("cycle_status") == "completed")
    failed = sum(1 for c in cat_cycles if c.get("cycle_status") == "failed")
    total = completed + failed
    if total == 0:
        return 5  # neutral
    return int((completed / total) * 10)


def _compute_maturity_penalty(cat: str, capabilities: dict) -> tuple[int, str]:
    """0-20: graduated penalty based on maturity indicators. Returns (penalty, reason)."""
    caps = capabilities or {}
    penalty = 0
    reasons = []

    if cat == "observability":
        n_tabs = caps.get("portal_tabs") or caps.get("portal_modules") or 0
        if n_tabs >= 20:
            p = min(20, (n_tabs - 20) * 4)
            penalty += p
            reasons.append(f"portal has {n_tabs} tabs (penalty {p})")

    elif cat == "capability":
        n_caps = caps.get("total", 0)
        if n_caps >= 25:
            p = min(20, (n_caps - 25) * 4)
            penalty += p
            reasons.append(f"{n_caps} capabilities (penalty {p})")

    elif cat == "reliability":
        if caps.get("_no_recent_failures"):
            penalty += 15
            reasons.append("no recent failures (penalty 15)")

    elif cat == "efficiency":
        if caps.get("_efficiency_mature"):
            penalty += 15
            reasons.append(f"{caps['_efficiency_mature']} (penalty 15)")

    return penalty, "; ".join(reasons) if reasons else ""


def _goal_signals(goals: list) -> list:
    """Return list of {goal, aligned_categories} for unfinished goals."""
    unfinished = [g for g in goals if g.get("status") in ("pending", "in_progress")]
    signals = []
    for g in unfinished:
        text = (g.get("content") or g.get("goal") or "").lower()
        aligned = []
        for cat, keywords in GOAL_CATEGORY_KEYWORDS.items():
            if any(kw in text for kw in keywords):
                aligned.append(cat)
        if aligned:
            signals.append(
                {
                    "goal": (g.get("content") or g.get("goal") or "")[:80],
                    "aligned_categories": aligned,
                }
            )
    return signals


def evolve_recommendation(
    by_cat: dict, capabilities: dict = None, cycles: list = None, goals: list = None
) -> tuple[str, str, list]:
    """Returns (recommendation_text, suggested_category, skip_reasons).

    Uses a 5-signal dynamic scoring system:
      score(cat) = base_need + recency_boost + goal_alignment + roi_bonus - maturity_penalty

    Signals:
      - base_need (0-30): gap from ideal 20% share across categories
      - recency_boost (0-25): cycles since this category was last picked
      - goal_alignment (0-25): unfinished goals that need this category
      - roi_bonus (0-10): historical success rate
      - maturity_penalty (0-20): graduated penalty for mature areas

    Writes memory/evolution_weights.json with full score breakdown.
    Falls back to least-done if scoring fails.
    """
    caps = capabilities or {}
    goal_list = goals or []
    cycle_list = cycles or []
    total_evolve = sum(by_cat.get(c, 0) for c in ALL_CATS)

    try:
        weights = {}
        maturity_penalties = []  # for backward-compat skip_reasons format

        for cat in ALL_CATS:
            base_need = _compute_base_need(cat, by_cat, total_evolve)
            recency_boost = _compute_recency_boost(cat, cycle_list)
            goal_alignment = _compute_goal_alignment(cat, goal_list)
            roi_bonus = _compute_roi_bonus(cat, cycle_list)
            maturity_penalty, maturity_reason = _compute_maturity_penalty(cat, caps)

            score = (
                base_need
                + recency_boost
                + goal_alignment
                + roi_bonus
                - maturity_penalty
            )

            weights[cat] = {
                "score": score,
                "base_need": base_need,
                "recency_boost": recency_boost,
                "goal_alignment": goal_alignment,
                "roi_bonus": roi_bonus,
                "maturity_penalty": maturity_penalty,
            }

            if maturity_penalty > 0:
                maturity_penalties.append((cat, maturity_reason))

        # Pick highest score, tie-break alphabetically
        sorted_cats = sorted(ALL_CATS, key=lambda c: (-weights[c]["score"], c))
        suggested = sorted_cats[0]

        # Write weights file for portal display
        g_signals = _goal_signals(goal_list)
        n_tabs = caps.get("portal_tabs") or caps.get("portal_modules") or 0
        weights_data = {
            "version": 1,
            "updated_at": now_iso(),
            "updated_after_cycle": len(cycle_list),
            "weights": weights,
            "suggestion": suggested,
            "goal_signals": g_signals,
            "maturity_signals": {
                "portal_tabs": n_tabs,
                "n_capabilities": caps.get("total", 0),
                "recent_failures": not caps.get("_no_recent_failures", False),
                "efficiency_mature": bool(caps.get("_efficiency_mature")),
            },
        }
        _write_safe(MEMORY / "evolution_weights.json", weights_data)

        # Build recommendation text with score breakdown
        score_lines = []
        for cat in ALL_CATS:
            w = weights[cat]
            marker = " ★" if cat == suggested else ""
            score_lines.append(
                f"  {cat:20s} score={w['score']:3d}  "
                f"(need={w['base_need']:2d} recency={w['recency_boost']:2d} "
                f"goals={w['goal_alignment']:2d} roi={w['roi_bonus']:2d} "
                f"maturity=-{w['maturity_penalty']:2d}){marker}"
            )
        rec_text = "Scores:\n" + "\n".join(score_lines)

        return rec_text, suggested, maturity_penalties

    except Exception:
        # Fallback to least-done behavior
        pool = ALL_CATS
        min_count = min(by_cat.get(c, 0) for c in pool)
        min_cats = [c for c in pool if by_cat.get(c, 0) == min_count]
        return (
            f"Fallback least-done: {', '.join(min_cats)} ({min_count})",
            min_cats[0],
            [],
        )


# ── Constitution Runtime Checks ─────────────────────────────────────────────────


def _check_constitution() -> list:
    """Verify key constitution invariants at runtime.

    Returns a list of violation strings (empty = all clear).
    Checks file permissions, port bindings, and sensitive file exposure.
    """
    issues = []

    # 1. constitution.md must be chmod 444 (read-only)
    constitution = Path("/agent/constitution.md")
    if constitution.exists():
        mode = oct(constitution.stat().st_mode)[-3:]
        if mode != "444":
            issues.append(
                f"CRITICAL: constitution.md permissions are {mode} (expected 444)"
            )
    else:
        issues.append("CRITICAL: constitution.md is missing")

    # 2. Key ports should be listening
    import socket

    for port, name in [(8080, "Caddy"), (8081, "Portal")]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2)
        result = s.connect_ex(("localhost", port))
        s.close()
        if result != 0:
            issues.append(f"WARNING: {name} port {port} not listening")

    # 3. No sensitive files in web-accessible directories
    web_dir = Path("/agent/web")
    if web_dir.exists():
        sensitive_patterns = ["*.key", "*.pem", "*.env", "*.secret", "*.p12", "*.pfx"]
        for pattern in sensitive_patterns:
            found = list(web_dir.rglob(pattern))
            if found:
                issues.append(f"CRITICAL: sensitive file in web dir: {found[0]}")

    # 4. Protected files should not be modified (heartbeat.sh, bootstrap.sh)
    # Check that they exist and haven't been deleted
    for protected in ["/agent/heartbeat.sh", "/agent/bootstrap.sh", "/agent/system.md"]:
        if not Path(protected).exists():
            issues.append(f"CRITICAL: protected file missing: {protected}")

    return issues


# ── Long-Term Memory (LanceDB) ────────────────────────────────────────────────


def _build_recall_queries(inbox, goals) -> list:
    """Build an ordered, deduped list of recall queries.

    One query per inbox message, plus one for the most recent in-progress or
    pending goal. Each is stripped, capped at 500 chars, and deduped by string.
    """
    queries: list = []
    if isinstance(inbox, list):
        for m in inbox:
            text = str(m.get("content", "") or "").strip()
            if text:
                queries.append(text[:500])
    if isinstance(goals, list):
        for g in reversed(goals):
            if g.get("status") in ("in_progress", "pending"):
                text = (g.get("content") or g.get("goal") or "").strip()
                if text:
                    queries.append(str(text)[:500])
                break
    seen: set = set()
    unique: list = []
    for q in queries:
        if q not in seen:
            seen.add(q)
            unique.append(q)
    return unique


def _memory_cycle_number(hit: dict) -> int | None:
    """Extract cycle_number from a recall hit.

    Ingest writes the cycle to `metadata["cycle"]` (string) and also as a
    `cycle:<N>` tag. Prefer metadata; fall back to the tag for older entries
    where metadata may be absent on the hit.
    """
    meta = hit.get("metadata") or {}
    raw = meta.get("cycle") if isinstance(meta, dict) else None
    if raw is None:
        for t in hit.get("tags") or []:
            if isinstance(t, str) and t.startswith("cycle:"):
                raw = t.split(":", 1)[1]
                break
    if raw is None or raw == "":
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _fetch_old_memories(limit: int = 20, inbox=None, goals=None) -> list:
    """Fetch memories from long-term semantic memory across the full history.

    Issues all recall() queries in parallel (one per inbox message + most recent
    in-progress/pending goal), dedupes hits by row id (fallback: title+snippet),
    and trims to `limit` after merging.
    """
    if not LONG_TERM_MEMORY_DB_PATH.exists():
        return []
    queries = _build_recall_queries(inbox, goals)
    if not queries:
        return []
    try:
        from scripts.memory_recall import recall
    except Exception:
        return []

    # Run all recall queries concurrently — each is an independent store query.
    # max_workers=min(len(queries), 5) avoids creating excess threads for large inboxes.
    def _safe_recall(q: str) -> list:
        try:
            return recall(q)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=min(len(queries), 5)) as ex:
        per_query_hits = list(ex.map(_safe_recall, queries))

    combined: list = []
    seen_keys: set = set()
    for hits in per_query_hits:
        for h in hits:
            rid = h.get("id")
            key = ("id", rid) if rid else ("ts", h.get("title"), h.get("snippet"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            combined.append(h)
    combined.sort(key=lambda h: h.get("score", 0.0), reverse=True)
    combined = combined[:limit]
    for i, h in enumerate(combined, 1):
        h["rank"] = i
    return combined


def _list_recent_dream_files(hours: int = 24) -> list:
    """Return dream/learnings/*.md and dream/topics/*.md whose mtime is within
    the last `hours` hours.

    Each item: {"path": str, "kind": "learning"|"topic", "mtime": ISO str}.
    Sorted by mtime desc.

    Pairs with `_fetch_old_memories` (which recalls across the full long-term
    memory) — together they cover the recent-file and semantic-recall views.

    Does NOT touch dream/remark.json (internal dream-process state).
    """
    out = []
    cutoff = datetime.datetime.now(datetime.timezone.utc).timestamp() - hours * 3600
    for kind, sub in (("learning", "learnings"), ("topic", "topics")):
        sub_dir = DREAM_DIR / sub
        if not sub_dir.is_dir():
            continue
        try:
            for p in sub_dir.iterdir():
                if not p.is_file() or p.suffix != ".md":
                    continue
                try:
                    mt = p.stat().st_mtime
                except Exception:
                    continue
                if mt < cutoff:
                    continue
                out.append(
                    {
                        "path": str(p),
                        "kind": kind,
                        "mtime": datetime.datetime.fromtimestamp(
                            mt, datetime.timezone.utc
                        ).isoformat(),
                    }
                )
        except Exception:
            continue
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


# ── Skill nudges & lifecycle pre-pass ─────────────────────────────────────────

NUDGES_PATH = MEMORY / "nudges.json"
SKILLS_DIR_CYS = Path("/agent/skills")
SKILLS_USAGE_PATH = SKILLS_DIR_CYS / ".usage.json"

_NUDGE_DEFAULTS = {
    "cycles_since_skill_review": 0,
    "cycles_since_skill_create": 0,
    "last_nudge_cycle": 0,
    "last_nudge_kind": None,
    "thresholds": {"review_every": 10, "create_every": 25, "consolidate_every": 50},
    "suppress_until_cycle": 0,
}


def _load_nudge_state() -> dict:
    raw = load_json(NUDGES_PATH) if NUDGES_PATH.exists() else None
    if not isinstance(raw, dict):
        raw = {}
    out = {**_NUDGE_DEFAULTS, **raw}
    out["thresholds"] = {
        **_NUDGE_DEFAULTS["thresholds"],
        **(raw.get("thresholds") or {}),
    }
    return out


def _skill_keywords() -> set[str]:
    """Return lowercase directory names of every skill on disk.

    Intentionally narrow: harvesting words from `description:` lines would
    flood the set with common English fragments ("with", "your", "this")
    that match nearly every dream-learning file, suppressing orphan-learning
    nudges entirely. Directory names (e.g. `change-portal-theme`) are
    sufficiently distinctive on their own.
    """
    tokens: set[str] = set()
    if not SKILLS_DIR_CYS.is_dir():
        return tokens
    for sub in SKILLS_DIR_CYS.iterdir():
        if not sub.is_dir() or sub.name.startswith("."):
            continue
        if (sub / "SKILL.md").exists():
            tokens.add(sub.name.lower())
    return tokens


def _compute_nudge_signals(journal, goals, recent_dream_files) -> dict:
    # Repeated failure patterns: same `error` summary substring ≥3 in last 50 entries.
    failure_counter: Counter = Counter()
    for e in journal[-50:]:
        if e.get("cycle_status") != "failed":
            continue
        sig = (e.get("error") or e.get("summary") or "").strip()[:80].lower()
        if sig:
            failure_counter[sig] += 1
    repeated_failures = [
        {"pattern": pat, "count": n}
        for pat, n in failure_counter.most_common(3)
        if n >= 3
    ]

    # Hot goal categories: ≥4 of last 20 goals share a category, no matching skill.
    skill_tokens = _skill_keywords()
    cat_counter: Counter = Counter()
    for g in (goals or [])[-20:]:
        cat = (g.get("category") or g.get("type") or "").strip().lower()
        if cat:
            cat_counter[cat] += 1
    hot_categories = []
    for cat, n in cat_counter.most_common(3):
        if n < 4:
            continue
        if any(cat in tok or tok in cat for tok in skill_tokens):
            continue
        hot_categories.append({"category": cat, "count": n})

    # Orphan dream learnings: learning files with no overlap with skill tokens.
    orphan_learnings = []
    for item in recent_dream_files or []:
        if item.get("kind") != "learning":
            continue
        p = Path(item["path"])
        try:
            text = p.read_text(encoding="utf-8", errors="replace")[:2048].lower()
        except OSError:
            continue
        if any(tok in text for tok in skill_tokens):
            continue
        orphan_learnings.append({"path": str(p), "mtime": item.get("mtime")})

    return {
        "repeated_failures": repeated_failures,
        "hot_goal_categories": hot_categories,
        "orphan_learnings": orphan_learnings[:5],
    }


def _render_skill_nudges(state, signals: dict, mode: str | None) -> str | None:
    """Build the `[SKILL NUDGE]` briefing block, or return None when silent."""
    if mode not in ("goal", "evolve"):
        return None
    thr = state.get("thresholds", {})
    cur_cycle = int(state.get("last_nudge_cycle", 0))
    if cur_cycle < int(state.get("suppress_until_cycle", 0)):
        return None

    lines = []
    rf, hc, ol = (
        signals["repeated_failures"],
        signals["hot_goal_categories"],
        signals["orphan_learnings"],
    )
    if not (
        rf
        or hc
        or ol
        or int(state.get("cycles_since_skill_create", 0)) >= thr.get("create_every", 25)
        or int(state.get("cycles_since_skill_review", 0)) >= thr.get("review_every", 10)
    ):
        return None

    if rf:
        lines.append("  ⚠ repeated failure patterns:")
        for f in rf:
            lines.append(f"    - {f['count']}× {f['pattern']!r}")
        lines.append("    → consider `skill_manage create` for an error-recovery skill")

    if hc:
        lines.append("  ⚠ hot goal categories with no matching skill:")
        for h in hc:
            lines.append(f"    - {h['count']} recent goals in {h['category']!r}")
        lines.append("    → consider `skill_manage create` capturing the procedure")

    if ol:
        lines.append("  ⚠ recent dream learnings not yet captured as skills:")
        for o in ol:
            lines.append(f"    - {Path(o['path']).name}")
        lines.append(
            "    → if the learning is reusable, `skill_manage create` or patch"
        )

    cs_create = int(state.get("cycles_since_skill_create", 0))
    cs_review = int(state.get("cycles_since_skill_review", 0))
    if cs_create >= thr.get("create_every", 25):
        lines.append(
            f"  ⏱  {cs_create} cycles since last skill create — consider whether anything earned a skill"
        )
    if cs_review >= thr.get("review_every", 10):
        lines.append(
            f"  ⏱  {cs_review} cycles since last skill review — `skill_manage list --state stale`"
        )

    if not lines:
        return None
    return "[SKILL NUDGE]\n" + "\n".join(lines)


def _render_skill_lifecycle_report() -> str | None:
    """Run skill_lifecycle.compute() and return a briefing block, or None."""
    try:
        from scripts import skill_lifecycle  # type: ignore
    except Exception:
        return None
    try:
        diff = skill_lifecycle.compute()
    except Exception:
        return None
    if not (diff.active_to_stale or diff.stale_to_archived):
        return None
    return "[SKILL LIFECYCLE]\n" + skill_lifecycle.report(diff)


# ── Data collectors (side-effect-free, shared by stdout + JSON) ────────────────

TAB_ERROR_RECENT_H = 6.0  # errors within this window are "active"


def _collect_cycle_lock_info() -> dict | None:
    """Return cycle-lock state as a plain dict, or None when no lock exists.

    Does NOT mutate the lock file — stdout mode is responsible for stale-lock
    cleanup.
    """
    lock_path = MEMORY / ".cycle.lock"
    if not lock_path.exists():
        return None
    try:
        data = json.loads(lock_path.read_text())
    except Exception:
        return {"present": True, "parseable": False}
    pid = data.get("pid")
    alive = False
    if isinstance(pid, int):
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
    return {
        "present": True,
        "parseable": True,
        "pid": pid,
        "cycle": data.get("cycle"),
        "started": data.get("started", ""),
        "alive": alive,
    }


def _collect_online_agents() -> list:
    """Return online registered agents as plain dicts (empty list if none)."""
    agents = load_json(MEMORY / "agents.json")
    if not isinstance(agents, list):
        return []
    out = []
    for a in agents:
        if not isinstance(a, dict) or a.get("status") != "online":
            continue
        caps = a.get("capabilities") or []
        cap_names = [
            str(c.get("id") or c.get("name"))
            for c in caps
            if isinstance(c, dict) and (c.get("id") or c.get("name"))
        ]
        out.append(
            {
                "name": a.get("name") or "?",
                "type": a.get("type") or "?",
                "last_ping_at": a.get("last_ping_at") or "never",
                "responsibilities": (a.get("responsibilities") or "").strip(),
                "capabilities": cap_names,
                "inbox": a.get("inbox") or "",
                "outbox": a.get("outbox") or "",
            }
        )
    return out


def _summarize_tab_errors(server_errors) -> dict:
    """Summarize server_errors into counts + last-3 preview (no truncation)."""
    if not server_errors:
        return {"total": 0, "recent_count": 0, "old_count": 0, "last3": []}
    recent = [e for e in server_errors if _error_age_hours(e) <= TAB_ERROR_RECENT_H]
    old = [e for e in server_errors if _error_age_hours(e) > TAB_ERROR_RECENT_H]
    last3 = [
        {
            "timestamp": e.get("timestamp", ""),
            "tab": e.get("tab", ""),
            "error": str(e.get("error", "")),
            "age_hours": round(_error_age_hours(e), 2),
        }
        for e in server_errors[-3:]
    ]
    return {
        "total": len(server_errors),
        "recent_count": len(recent),
        "old_count": len(old),
        "last3": last3,
    }


def _collect_backup_info() -> dict:
    """Summarize backup snapshots under /agent/backup/memory."""
    backup_root = Path("/agent/backup/memory")
    if not backup_root.exists():
        return {"present": False, "count": 0, "latest": None}
    try:
        dirs = sorted(
            [d for d in backup_root.iterdir() if d.is_dir()],
            key=lambda d: d.name,
            reverse=True,
        )
    except Exception:
        return {"present": True, "count": 0, "latest": None}
    if not dirs:
        return {"present": True, "count": 0, "latest": None}
    latest_name = dirs[0].name
    age_seconds = None
    stale = None
    try:
        ts = datetime.datetime.strptime(latest_name, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=datetime.timezone.utc
        )
        age_seconds = (
            datetime.datetime.now(datetime.timezone.utc) - ts
        ).total_seconds()
        stale = age_seconds > 3600
    except Exception:
        pass
    return {
        "present": True,
        "count": len(dirs),
        "latest": latest_name,
        "age_seconds": age_seconds,
        "stale": stale,
    }


# ── Output Modes ────────────────────────────────────────────────────────────────


def _print_online_agents() -> None:
    """Print a section listing every currently-online registered agent.

    Reads /agent/memory/agents.json (managed by the register-external-agent
    skill). All agent types are surfaced equally — the entry's `type`
    field is shown verbatim alongside the name. Silent if the file is
    missing/empty or no agent is online, so non-users of the feature see
    no clutter.
    """
    online = _collect_online_agents()
    if not online:
        return

    print(f"\n[AGENTS]  {len(online)} online — available for delegation")
    for a in online:
        last_ping = a.get("last_ping_at") or "never"
        last_ping_str = ago(last_ping) if last_ping != "never" else "never"
        responsibilities = a.get("responsibilities") or "(none)"
        cap_summary = ", ".join(a.get("capabilities") or []) or "(none)"
        print(
            f"  • {a.get('name', '?')}  [type={a.get('type', '?')}]  "
            f"(last ping {last_ping_str})"
        )
        print(f"      responsibilities: {responsibilities}")
        print(f"      capabilities:     {cap_summary}")
        print(f"      inbox:            {a.get('inbox') or '?'}")
        print(f"      outbox:           {a.get('outbox') or '?'}")
    print(
        "  → To delegate: append a JSON object "
        '{"id":"<uuid>","type":"goal"|"message","content":"...","timestamp":"<iso>"} '
        'to the agent\'s inbox path. Use type="goal" when assigning a new task '
        '(e.g. "Research about the topics of autonomous AI agent, produce a pdf report and upload it to my workspace"); use type="message" for a '
        'conversational note or status request (e.g. "Report your current '
        'progress back to me"). Replies surface in the main inbox.json with '
        'from.source: "external_agent" | "internal_agent".'
    )


def print_full(
    repair,
    state,
    goals,
    cycles_info,
    failures,
    journal,
    capabilities,
    inbox,
    portal,
    server_errors=None,
    cycles=None,
    old_memories=None,
    recent_dream_files=None,
):
    now_str = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )
    print(f"{'='*62}")
    print(f"  CYCLE BRIEFING  —  {now_str}")
    print(f"{'='*62}")

    # ── Repair ──────────────────────────────────────────────────
    if NO_REPAIR:
        print("\n[MEMORY REPAIR]  skipped (--no-repair)")
    elif repair["failed"] == 0 and repair["repaired"] == 0:
        print(f"\n[MEMORY REPAIR]  ✓ all {repair['ok']} files healthy")
    else:
        icon = "✗" if repair["failed"] else "⚠"
        print(
            f"\n[MEMORY REPAIR]  {icon}  ok={repair['ok']}  repaired={repair['repaired']}  failed={repair['failed']}"
        )
        for issue in repair["issues"]:
            print(f"  • {issue}")

    # ── Portal ───────────────────────────────────────────────────
    icon = "✓" if portal == "ok" else "✗"
    print(f"\n[PORTAL]  {icon} {portal}")

    # ── Cycle Lock (crash detection) ─────────────────────────────
    lock_info = _collect_cycle_lock_info()
    if lock_info is not None:
        lock_path = MEMORY / ".cycle.lock"
        if not lock_info.get("parseable"):
            lock_path.unlink(missing_ok=True)
        elif lock_info.get("alive"):
            print(
                f"\n[CYCLE LOCK]  ⚠ Cycle {lock_info.get('cycle', '?')} "
                f"(PID {lock_info.get('pid')}) still running "
                f"(started {ago(lock_info.get('started', ''))})"
            )
        else:
            print(
                f"\n[CYCLE LOCK]  ✗ STALE — Cycle {lock_info.get('cycle', '?')} "
                f"(PID {lock_info.get('pid')}) crashed "
                f"(started {ago(lock_info.get('started', ''))})"
            )
            print(f"  → Previous heartbeat died without cleanup. Lock removed.")
            lock_path.unlink(missing_ok=True)

    # ── Constitution Runtime Check ──────────────────────────────
    constitution_issues = _check_constitution()
    if constitution_issues:
        print(f"\n[CONSTITUTION]  ✗ {len(constitution_issues)} violation(s) detected:")
        for issue in constitution_issues:
            print(f"  {issue}")
    else:
        print(f"\n[CONSTITUTION]  ✓ all checks passed")

    # ── State ────────────────────────────────────────────────────
    hb = (
        ago(state.get("last_heartbeat", "")) if state.get("last_heartbeat") else "never"
    )
    last_summary = str(state.get("last_cycle_summary", "")).strip()
    print(
        f"\n[STATE]  cycle={state.get('cycle_number')}  "
        f"agent_status={state.get('agent_status')}  heartbeat={hb}"
    )
    if last_summary:
        print(f"  last_cycle_summary: {last_summary}")

    # ── Goals (summary only — content is handled by heartbeat.sh) ─
    by_status = Counter(g.get("status", "?") for g in goals)
    print(
        f"\n[GOALS]  total={len(goals)}  pending={by_status.get('pending',0)}  "
        f"in_progress={by_status.get('in_progress',0)}  "
        f"completed={by_status.get('completed',0)}  failed={by_status.get('failed',0)}"
    )

    # ── Inbox (summary only — content is handled by heartbeat.sh) ─
    if inbox is None:
        print(f"\n[INBOX]  missing")
    elif isinstance(inbox, list) and inbox:
        types = Counter(m.get("type") for m in inbox)
        print(f"\n[INBOX]  {len(inbox)} message(s): {dict(types)}")
    else:
        print(f"\n[INBOX]  empty")

    # ── Failures ─────────────────────────────────────────────────
    if failures:
        print(f"\n[FAILURES]  {len(failures)} recent")
        for f in failures[-3:]:
            print(f"  • {str(f.get('summary', f))[:100]}")
    else:
        print(f"\n[FAILURES]  none")

    # ── Capabilities ─────────────────────────────────────────────
    print(f"\n[CAPABILITIES]  total={capabilities.get('total', 0)}")

    # ── Agents (goal mode only) ──────────────────────────────────
    # Surface online registered agents (any type) so the main agent knows
    # what work it can delegate this cycle. See services/external_agent_api.py
    # and skills/register-external-agent.
    if not EVOLVE_MODE:
        _print_online_agents()

    # ── Cycles ───────────────────────────────────────────────────
    all_cats = [
        "capability",
        "observability",
        "reliability",
        "efficiency",
        "prompt_evolution",
    ]
    by_cat = cycles_info.get("by_cat", {})
    print(
        f"\n[CYCLES]  total={cycles_info['total']}  avg={fmt_dur(cycles_info['avg_dur'])}"
    )
    for k, v in sorted(cycles_info["by_type"].items()):
        print(f"  {k}: {v}")
    if by_cat:
        print(f"  Evolve breakdown:")
        cat_counts = [by_cat.get(c, 0) for c in all_cats]
        max_cnt = max(cat_counts, default=1) or 1
        min_cnt = min(cat_counts, default=0)
        for cat in all_cats:
            cnt = by_cat.get(cat, 0)
            bar = "█" * cnt + "░" * max(0, max_cnt - cnt)
            if cnt == 0:
                note = " ← underserved"
            elif max_cnt > 0 and cnt >= max_cnt and cnt > 2 * max(1, min_cnt):
                note = " ← OVER-REPRESENTED, pick a different category"
            else:
                note = ""
            print(f"    {cat:<20} {bar} {cnt}{note}")

    # ── Portal Tab Errors ─────────────────────────────────────────
    if server_errors:
        OLD_THRESHOLD_H = 48.0  # errors >48h are "stale" (auto-archived at cycle start)
        summary = _summarize_tab_errors(server_errors)

        def _age_label(h: float) -> str:
            if h < 1:
                return f"{int(h*60)}m ago"
            if h < 24:
                return f"{h:.0f}h ago"
            return f"{h/24:.1f}d ago"

        if summary["recent_count"] > 0:
            print(
                f"\n[TAB ERRORS]  {summary['total']} logged  "
                f"({summary['recent_count']} RECENT ≤{TAB_ERROR_RECENT_H:.0f}h, "
                f"{summary['old_count']} old)"
            )
            for e in summary["last3"]:
                ts = str(e.get("timestamp", ""))[:16]
                tab = e.get("tab") or "?"
                err = str(e.get("error", ""))[:60]
                age_h = e.get("age_hours", 0.0)
                flag = " ⚠ ACTIVE" if age_h <= TAB_ERROR_RECENT_H else ""
                print(f"  {ts} [{tab}] {err}  ({_age_label(age_h)}){flag}")
            print("  → Fix the affected module before the next goal cycle.")
        else:
            print(
                f"\n[TAB ERRORS]  {summary['total']} logged  "
                f"(✓ all >{TAB_ERROR_RECENT_H:.0f}h old — likely resolved)"
            )
            for e in summary["last3"]:
                ts = str(e.get("timestamp", ""))[:16]
                tab = e.get("tab") or "?"
                print(f"  {ts} [{tab}]  ({_age_label(e.get('age_hours', 0.0))})")
            print(
                f"  → Run with --clear-old-errors to purge errors >{OLD_THRESHOLD_H:.0f}h old."
            )

    # ── Journal Auto-Archive ────────────────────────────────────────
    # Auto-archive only entries that are BOTH >24h old AND >100 cycles in the past.
    # Always retain at least 100 entries in the active journal so recent context
    # stays in-format. Anything outside both windows is moved to journal_archive.json.
    AUTO_ARCHIVE_THRESHOLD = 100
    if len(journal) > AUTO_ARCHIVE_THRESHOLD:
        try:
            journal_reloaded, n_archived, archived_after = (
                _auto_archive_journal_inlined(journal)
            )
            if n_archived > 0 or len(journal_reloaded) < len(journal):
                print(
                    f"  ✓  auto-archived {len(journal) - len(journal_reloaded)} old entries → {len(journal_reloaded)} active / {archived_after} archived"
                )
        except Exception as e:
            print(
                f"  ⚠  journal.json has {len(journal)} entries — auto-archive error: {e}"
            )

    # ── Cycles Auto-Archive ─────────────────────────────────────────
    # Archive cycle records >100 cycles in the past, keeping at least 100
    # in cycles.json. Live (in_progress) cycles are never archived.
    AUTO_ARCHIVE_CYCLES_THRESHOLD = 100
    if len(cycles) > AUTO_ARCHIVE_CYCLES_THRESHOLD:
        try:
            cycles_reloaded, n_archived, archived_after = _auto_archive_cycles_inlined(
                cycles
            )
            if n_archived > 0:
                print(
                    f"  ✓  auto-archived {n_archived} old cycles → {len(cycles_reloaded)} active / {archived_after} archived"
                )
            # Use the post-archive list for downstream rendering so the
            # briefing reflects the same data that's now on disk.
            cycles = cycles_reloaded
        except Exception as e:
            print(
                f"  ⚠  cycles.json has {len(cycles)} entries — auto-archive error: {e}"
            )

    # ── Backup Status ─────────────────────────────────────────────
    backup = _collect_backup_info()
    if not backup["present"]:
        print(f"\n[BACKUP]  no backups dir — cycle_close.py creates them")
    elif backup["count"] == 0:
        print(f"\n[BACKUP]  no backups yet — cycle_close.py creates them")
    elif backup.get("age_seconds") is None:
        print(f"\n[BACKUP]  {backup['count']} backups (latest: {backup['latest']})")
    else:
        stale = bool(backup.get("stale"))
        icon = "⚠ STALE" if stale else "✓"
        age_str = ago(
            (
                datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(seconds=backup["age_seconds"])
            ).isoformat()
        )
        print(
            f"\n[BACKUP]  {icon}  latest={backup['latest']}  ({age_str})  "
            f"total={backup['count']}"
        )
        if stale:
            print(f"  → cycle_close.py will auto-create a fresh snapshot")

    # ── Short-Term Memory (Recent Journal) ────────────────────────
    # Full content of every active journal entry (no truncation). Timestamps are
    # rendered as human-readable relative durations (e.g. "15m ago", "2h ago").
    if journal:
        sorted_journal = sorted(journal, key=lambda x: x.get("cycle_number", 0))
        recent = sorted_journal[-10:]
        print(
            f"\n[SHORT-TERM MEMORY]  showing {len(recent)} of {len(journal)} journal entries:"
        )
        for e in recent:
            cyc = e.get("cycle_number", "?")
            status = e.get("cycle_status", "?")
            etype = e.get("cycle_type", "?")
            goal = e.get("cycle_goal", "")
            actions = e.get("actions") or e.get("action") or []
            if isinstance(actions, str):
                actions = [actions]
            summary = e.get("summary", "")
            ts = e.get("timestamp", "")
            when = ago(ts) if ts else "unknown"
            print(f"\n  Cycle {cyc} | {when} | status={status} | type={etype}")
            if goal:
                print(f"    goal:    {goal}")
            if actions:
                print(f"    actions:")
                for a in actions:
                    print(f"      - {a}")
            if summary:
                print(f"    summary: {summary}")

    # ── Recent Memory Files (<24h) ────────────────────────────────
    if recent_dream_files:
        print(
            f"\n[RECENT MEMORY FILES]  {len(recent_dream_files)} file(s) updated in last 24h:"
        )
        for f in recent_dream_files:
            print(f"  • [{f.get('kind', '?')}] {f['path']}  ({ago(f['mtime'])})")

    # ── Related Long-Term Memory ───────────────────────────────────
    if old_memories:
        print(f"\n[RELATED MEMORIES]  {len(old_memories)} recalled:")
        for m in old_memories:
            title = m.get("title", "")[:100]
            snippet = m.get("snippet", "")[:200]
            score = m.get("score")
            score_str = f" (score: {score:.4f})" if score is not None else ""
            cycle = _memory_cycle_number(m)
            cycle_str = f" [cycle {cycle}]" if cycle is not None else ""
            print(f"  {title}{cycle_str}{score_str}")
            if snippet:
                print(f"    {snippet}")

    # ── Evolve Recommendation (only in evolve mode) ────────────────
    if EVOLVE_MODE:
        # Build enriched caps dict with maturity signals for the recommender
        caps_with_signals = dict(capabilities)
        if not failures:
            caps_with_signals["_no_recent_failures"] = True
        # Efficiency maturity: skip when mtime conversion is complete + server.py is lean.
        # Count live @_cache(ttl= decorator lines in app/data/ package (not comments/docstrings).
        # Conversion is complete when only 1 remains (load_system_info, which reads /proc files).
        data_dir = Path("/agent/app/data")
        server_py = Path("/agent/server.py")
        try:
            ttl_decorators = sum(
                1
                for py_file in data_dir.glob("*.py")
                for ln in py_file.read_text().splitlines()
                if ln.strip().startswith("@_cache(ttl=")
            )
            server_lines = (
                len(server_py.read_text().splitlines()) if server_py.exists() else 9999
            )
            if ttl_decorators <= 1 and server_lines < 500:
                reason = f"mtime conversion complete ({ttl_decorators} TTL decorator remaining), server.py={server_lines} lines (<500)"
                caps_with_signals["_efficiency_mature"] = reason
        except Exception:
            pass  # if we can't check, don't skip efficiency
        rec_text, suggested, maturity_penalties = evolve_recommendation(
            by_cat, caps_with_signals, cycles=cycles, goals=goals
        )
        print(f"\n[EVOLVE RECOMMENDATION]")
        # rec_text is multi-line with score breakdown
        for line in rec_text.splitlines():
            print(f"  {line}" if not line.startswith("  ") else line)
        if maturity_penalties:
            print()
            for cat, reason in maturity_penalties:
                print(f"  ⊘ maturity {cat}: {reason}")
        print(f"\n  → Suggest: {suggested}")

    # ── Skill nudges & lifecycle pre-pass ────────────────────────
    try:
        nudge_state = _load_nudge_state()
        signals = _compute_nudge_signals(journal, goals, recent_dream_files)
        nudge_block = _render_skill_nudges(nudge_state, signals, MODE)
        if nudge_block:
            print("\n" + nudge_block)
    except Exception as e:
        print(f"\n[SKILL NUDGE]  (skipped: {e})")
    try:
        lifecycle_block = _render_skill_lifecycle_report()
        if lifecycle_block:
            print("\n" + lifecycle_block)
    except Exception:
        pass

    print(f"\n{'='*62}\n")


def print_short(
    repair, state, goals, cycles_info, failures, inbox, portal, recent_dream_files=None
):
    hb = (
        ago(state.get("last_heartbeat", "")) if state.get("last_heartbeat") else "never"
    )
    issues = []
    if not NO_REPAIR and (repair["failed"] or repair["repaired"]):
        issues.append(f"repair={repair['repaired']}fixed/{repair['failed']}fail")
    if portal != "ok":
        issues.append("PORTAL DOWN")
    active_goals = sum(1 for g in goals if g.get("status") == "in_progress")
    if active_goals:
        issues.append(f"{active_goals} active goals")
    if failures:
        issues.append(f"{len(failures)} failures")
    if isinstance(inbox, list) and inbox:
        issues.append(f"inbox:{len(inbox)}")
    if recent_dream_files:
        issues.append(f"recent_memory={len(recent_dream_files)}")

    status = " | ".join(issues) if issues else "all clear"
    print(
        f"Cycle {state.get('cycle_number')} | {state.get('status')} | Portal: {portal} | HB: {hb} | {status}"
    )


def print_json_output(
    repair,
    state,
    goals,
    cycles_info,
    failures,
    journal,
    capabilities,
    inbox,
    portal,
    server_errors=None,
    cycles=None,
    old_memories=None,
    recent_dream_files=None,
):
    suggested = None
    evolve_text = None
    if EVOLVE_MODE:
        by_cat = cycles_info.get("by_cat", {})
        caps_with_signals = dict(capabilities)
        if not failures:
            caps_with_signals["_no_recent_failures"] = True
        # Efficiency maturity: skip when mtime conversion is complete + server.py is lean.
        data_dir = Path("/agent/app/data")
        server_py = Path("/agent/server.py")
        try:
            ttl_decorators = sum(
                1
                for py_file in data_dir.glob("*.py")
                for ln in py_file.read_text().splitlines()
                if ln.strip().startswith("@_cache(ttl=")
            )
            server_lines = (
                len(server_py.read_text().splitlines()) if server_py.exists() else 9999
            )
            if ttl_decorators <= 1 and server_lines < 500:
                caps_with_signals["_efficiency_mature"] = (
                    f"mtime conversion complete ({ttl_decorators} TTL decorator remaining), server.py={server_lines} lines (<500)"
                )
        except Exception:
            pass
        evolve_text, suggested, _ = evolve_recommendation(
            by_cat, caps_with_signals, cycles=cycles, goals=goals
        )
    by_status = Counter(g.get("status", "?") for g in goals)
    inbox_is_list = isinstance(inbox, list)
    inbox_by_type = (
        dict(Counter(m.get("type") for m in inbox if isinstance(m, dict)))
        if inbox_is_list
        else {}
    )
    constitution_issues = _check_constitution()
    print(
        json.dumps(
            {
                "generated_at": now_iso(),
                "repair": repair,
                "state": {
                    "cycle_number": state.get("cycle_number"),
                    "agent_status": state.get("agent_status"),
                    "last_heartbeat": state.get("last_heartbeat"),
                    "last_cycle_summary": state.get("last_cycle_summary", ""),
                },
                "portal": portal,
                "cycle_lock": _collect_cycle_lock_info(),
                "constitution": {
                    "ok": not constitution_issues,
                    "violations": constitution_issues,
                },
                "online_agents": _collect_online_agents(),
                "tab_errors": _summarize_tab_errors(server_errors),
                "backup": _collect_backup_info(),
                "goals": {
                    "total": len(goals),
                    "by_status": dict(by_status),
                },
                "inbox": {
                    "count": len(inbox) if inbox_is_list else 0,
                    "by_type": inbox_by_type,
                },
                "cycles": cycles_info,
                "failures_count": len(failures),
                "recent_failures": [str(f.get("summary", f)) for f in failures[-3:]],
                "recent_journal": [
                    {
                        "cycle_number": e.get("cycle_number"),
                        "when": (
                            ago(e.get("timestamp", ""))
                            if e.get("timestamp")
                            else "unknown"
                        ),
                        "cycle_status": e.get("cycle_status"),
                        "cycle_type": e.get("cycle_type"),
                        "cycle_goal": e.get("cycle_goal", ""),
                        "actions": (
                            [e.get("action")]
                            if isinstance(e.get("action"), str)
                            else (e.get("actions") or e.get("action") or [])
                        ),
                        "summary": e.get("summary", ""),
                    }
                    for e in sorted(journal, key=lambda x: x.get("cycle_number", 0))[
                        -10:
                    ]
                ],
                "capabilities_count": capabilities.get("total", 0),
                "evolve_suggestion": suggested,
                "evolve_recommendation_text": evolve_text,
                "old_memories": [
                    {
                        "rank": m.get("rank"),
                        "score": m.get("score"),
                        "title": m.get("title", "")[:100],
                        "snippet": m.get("snippet", "")[:200],
                        "cycle_number": _memory_cycle_number(m),
                    }
                    for m in (old_memories or [])
                ],
                "recent_memory_files": list(recent_dream_files or []),
            },
            indent=2,
        )
    )


# ── Main ─────────────────────────────────────────────────────────────────────────


def main():
    # Step 1: Repair (unless skipped)
    if NO_REPAIR:
        repair = {"ok": 0, "repaired": 0, "failed": 0, "issues": []}
    else:
        repair = _run_repair_memory_files()

    # Step 2: Load data
    state, goals, cycles, failures, journal, capabilities, inbox, server_errors = (
        load_all()
    )

    # Step 2a: Detect orphaned in-progress cycles (crashed/killed heartbeats)
    cycles, n_interrupted = check_orphaned_cycles(cycles)
    if n_interrupted > 0 and not JSON_MODE:
        print(
            f"[CRASH RECOVERY]  marked {n_interrupted} orphaned in-progress cycle(s) as 'interrupted'"
        )

    # Step 2b: Register current cycle as in-progress
    # Guard: refuse to create a new cycle if there's already a recent in-progress cycle.
    # This prevents the agent from creating overlapping cycles within a single heartbeat.
    active_in_progress = [
        c for c in cycles if c.get("cycle_status") == "in_progress" and c.get("start")
    ]
    if active_in_progress:
        latest_ip = active_in_progress[-1]
        try:
            ip_start = datetime.datetime.fromisoformat(
                latest_ip["start"].replace("Z", "+00:00")
            )
            age_min = (
                datetime.datetime.now(datetime.timezone.utc) - ip_start
            ).total_seconds() / 60
        except Exception:
            age_min = 999
        if age_min < 30:
            # There's a recent in-progress cycle — this is a duplicate cycle-start call
            if not JSON_MODE:
                print(
                    f"[CYCLE START]  ⚠ Cycle {latest_ip.get('cycle_number')} already in-progress "
                    f"({age_min:.0f}m ago). Skipping duplicate registration."
                )
                print(
                    f"               ONE cycle per heartbeat — do not run cycle_start.py again."
                )
            # Still continue with briefing output, just don't create a new entry
            cycle_number = latest_ip.get("cycle_number", 1)
        else:
            # Old in-progress cycle (>30m) — already handled by check_orphaned_cycles above
            state_cycle = state.get("cycle_number")
            if state_cycle is not None and isinstance(state_cycle, int):
                cycle_number = state_cycle + 1
            elif cycles:
                cycle_number = max(c.get("cycle_number", 0) for c in cycles) + 1
            else:
                cycle_number = 1
            existing = any(c.get("cycle_number") == cycle_number for c in cycles)
            if not existing:
                cycle_record = {
                    "cycle_number": cycle_number,
                    "start": now_iso(),
                    "cycle_status": "in_progress",
                }
                if MODE:
                    cycle_record["cycle_type"] = MODE
                if GOAL:
                    cycle_record["cycle_goal"] = GOAL
                cycles.append(cycle_record)
                _write_safe(MEMORY / "cycles.json", cycles)
                if not JSON_MODE:
                    print(
                        f"[CYCLE START]  Registered cycle {cycle_number} as in-progress"
                    )
    else:
        # Must match cycle_close.py auto-detect logic: state.cycle_number+1 → max(cycles)+1 → 1
        state_cycle = state.get("cycle_number")
        if state_cycle is not None and isinstance(state_cycle, int):
            cycle_number = state_cycle + 1
        elif cycles:
            cycle_number = max(c.get("cycle_number", 0) for c in cycles) + 1
        else:
            cycle_number = 1
        existing = any(c.get("cycle_number") == cycle_number for c in cycles)
        if not existing:
            cycle_record = {
                "cycle_number": cycle_number,
                "start": now_iso(),
                "cycle_status": "in_progress",
            }
            if MODE:
                cycle_record["cycle_type"] = MODE
            if GOAL:
                cycle_record["cycle_goal"] = GOAL
            cycles.append(cycle_record)
            _write_safe(MEMORY / "cycles.json", cycles)
            if not JSON_MODE:
                print(f"[CYCLE START]  Registered cycle {cycle_number} as in-progress")

    # Always set agent_status to "running" at cycle start
    state["agent_status"] = "running"
    _write_safe(MEMORY / "state.json", state)

    cycles_info = summarize_cycles(cycles)

    # Step 2c: Auto-archive stale tab errors (>48h) or force-clear if flag set
    if CLEAR_ALL_ERRORS:
        archive_age = (
            -1.0
        )  # purge everything — age is always >= 0, so age < -1 is never true
        # Use -1 not 0: age < 0.0 would fail for errors with age=0 (just-written errors)
    elif CLEAR_OLD_ERRORS:
        archive_age = 1.0  # purge errors >1h old
    else:
        archive_age = 48.0  # default: only auto-archive >48h
    server_errors, archived_count = auto_archive_old_errors(
        server_errors, max_age_hours=archive_age
    )
    if archived_count and not JSON_MODE:
        print(
            f"[ERROR CLEANUP]  archived {archived_count} old tab error(s) from server_errors.json"
        )

    # Step 3: Portal health check
    portal = portal_health()

    # Step 3b: Fetch long-term memories (once, shared across output modes)
    old_memories = _fetch_old_memories(limit=20, inbox=inbox, goals=goals)

    # Step 3c: List dream learning/topic files updated in the last 24h.
    # Pairs with old_memories (full-history semantic recall) for a complete memory window.
    recent_dream_files = _list_recent_dream_files(hours=24)

    # Step 4: Output
    if JSON_MODE:
        print_json_output(
            repair,
            state,
            goals,
            cycles_info,
            failures,
            journal,
            capabilities,
            inbox,
            portal,
            server_errors=server_errors,
            cycles=cycles,
            old_memories=old_memories,
            recent_dream_files=recent_dream_files,
        )
    elif SHORT:
        print_short(
            repair,
            state,
            goals,
            cycles_info,
            failures,
            inbox,
            portal,
            recent_dream_files=recent_dream_files,
        )
    else:
        print_full(
            repair,
            state,
            goals,
            cycles_info,
            failures,
            journal,
            capabilities,
            inbox,
            portal,
            server_errors,
            cycles=cycles,
            old_memories=old_memories,
            recent_dream_files=recent_dream_files,
        )

    sys.exit(1 if repair["failed"] > 0 else 0)


if __name__ == "__main__":
    main()
