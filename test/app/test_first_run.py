"""First-run screen: migration-backup upload (agent_full_backup_*.zip)."""

import io
import json
import zipfile

import pytest

import app.first_run as first_run


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("memory.zip", b"x")
    return buf.getvalue()


@pytest.fixture
def no_bootstrap(monkeypatch, sandbox):
    """Don't really trigger a heartbeat; keep goal/portal-config writes in the sandbox."""
    calls = []
    monkeypatch.setattr(
        first_run,
        "trigger_bootstrap_heartbeat",
        lambda: calls.append(1) or {"ok": True},
    )
    goals = sandbox / "memory" / "goal.json"
    cfg = sandbox / "memory" / "portal_config.json"
    backups = sandbox / "backup"
    saved = {p: p.read_bytes() if p.exists() else None for p in (goals, cfg)}
    yield calls
    for p, data in saved.items():
        if data is None:
            p.unlink(missing_ok=True)
        else:
            p.write_bytes(data)
    for f in backups.glob("*") if backups.exists() else []:
        f.unlink()


def test_requires_goal_or_backup(client, no_bootstrap):
    r = client.post("/app/first-run/start", data={"first_goal": "", "tz": "UTC"})
    assert r.status_code == 200
    assert "upload a backup zip" in r.text
    assert not no_bootstrap


def test_backup_upload_starts_migration(client, sandbox, no_bootstrap):
    r = client.post(
        "/app/first-run/start",
        data={"first_goal": "", "tz": "UTC"},
        files={
            "backup": (
                "agent_full_backup_20261222.zip",
                _zip_bytes(),
                "application/zip",
            )
        },
    )
    assert r.status_code == 200
    saved = sandbox / "backup" / "agent_full_backup_20261222.zip"
    assert saved.exists() and zipfile.is_zipfile(saved)
    assert not saved.with_suffix(".zip.part").exists()
    cfg = json.loads((sandbox / "memory" / "portal_config.json").read_text())
    assert cfg["bootstrap_backup_path"] == str(saved)
    assert "The agent is migrating" in r.text
    assert no_bootstrap == [1]


@pytest.mark.parametrize(
    "name,payload,msg",
    [
        ("backup.zip", None, "must match"),
        ("agent_full_backup_bad.zip", b"not a zip", "not a valid zip"),
    ],
)
def test_backup_upload_rejects_bad_files(
    client, sandbox, no_bootstrap, name, payload, msg
):
    r = client.post(
        "/app/first-run/start",
        data={"first_goal": "", "tz": "UTC"},
        files={"backup": (name, payload or _zip_bytes(), "application/zip")},
    )
    assert msg in r.text
    assert not no_bootstrap
    assert (
        not list((sandbox / "backup").glob("*"))
        if (sandbox / "backup").exists()
        else True
    )
