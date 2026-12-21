"""scripts/app_check.py: headless render check used by heartbeat.sh."""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_CHECK = REPO_ROOT / "scripts" / "app_check.py"


def _run(sandbox, *args):
    env = dict(os.environ, AGENT_DIR=str(sandbox))
    return subprocess.run(
        [sys.executable, str(APP_CHECK), *args],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        cwd=str(REPO_ROOT),
    )


def test_app_check_passes_and_writes_result(sandbox):
    r = _run(sandbox, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "[app-check] OK" in r.stdout
    result = json.loads((sandbox / "memory" / "app_check_result.json").read_text())
    assert result["status"] == "ok"


def test_error_phrase_in_page_content_is_not_a_failure(sandbox):
    """Prose like 'encountered an error' in agent data must not trigger heal:app_error."""
    phrase = "The service encountered an error while starting."
    journal = sandbox / "memory" / "journal.json"
    original = journal.read_text() if journal.exists() else None
    history = sandbox / "memory" / "chat_history.json"
    original_history = history.read_text() if history.exists() else None
    try:
        journal.write_text(
            json.dumps(
                [
                    {
                        "cycle_number": 6,
                        "timestamp": "2026-01-01T00:00:00+00:00",
                        "summary": phrase,
                        "actions": [phrase],
                    }
                ]
            )
        )
        history.write_text(json.dumps([{"role": "assistant", "content": phrase}]))
        r = _run(sandbox)
        assert r.returncode == 0, r.stdout + r.stderr
    finally:
        for path, data in ((journal, original), (history, original_history)):
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(data)
