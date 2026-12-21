"""Workspace uploads — path confinement and file writes for the Workspace tab."""

import os
from pathlib import Path

from app.shared import AGENT_DIR

WORKSPACE_ROOT = Path(f"{AGENT_DIR}/workspace")


def safe_subdir(subdir: str) -> Path | None:
    """Resolve subdir under WORKSPACE_ROOT. Return None if path traversal detected."""
    if not subdir:
        return WORKSPACE_ROOT
    target = (WORKSPACE_ROOT / subdir).resolve()
    if not target.is_relative_to(WORKSPACE_ROOT.resolve()):
        return None
    return target


def save_upload(dest: Path, filename: str, data: bytes) -> str | None:
    """Write one uploaded file into ``dest`` (a safe_subdir result).

    Returns the path relative to the workspace root, or None when the file
    name is invalid.
    """
    safe_name = Path(filename or "").name
    if not safe_name or safe_name in (".", ".."):
        return None
    dest = Path(dest).resolve()
    os.makedirs(dest, exist_ok=True)
    filepath = dest / safe_name
    filepath.write_bytes(data)
    return str(filepath.relative_to(WORKSPACE_ROOT.resolve()))


# ── First-run migration backup (agent_full_backup_*.zip) ─────────────────────
BACKUP_DIR = Path(f"{AGENT_DIR}/backup")
BACKUP_NAME_PATTERN = "agent_full_backup_*.zip"


def save_migration_backup(filename: str, fileobj) -> str:
    """Stream an uploaded full-backup zip into BACKUP_DIR and return its path.

    Used by the first-run screen to migrate from another agent container (the
    zip is produced by the ``full-backup-and-migrate`` skill). Copies from the
    upload's file object in chunks (never loads the zip into memory), writes to
    a ``.part`` temp file, validates it is a real zip, then renames it into
    place. Raises ValueError with a user-facing message on any problem.
    """
    import fnmatch
    import shutil
    import zipfile

    safe_name = Path(filename or "").name
    if not fnmatch.fnmatch(safe_name, BACKUP_NAME_PATTERN):
        raise ValueError(
            f"Backup file must match `{BACKUP_NAME_PATTERN}` (got `{safe_name}`)."
        )
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / safe_name
    if dst.exists():
        raise ValueError(
            f"`{dst}` already exists on this container. Remove or rename it "
            "before uploading a backup with the same name."
        )
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        with open(tmp, "wb") as out:
            shutil.copyfileobj(fileobj, out, length=16 * 1024 * 1024)
        if not zipfile.is_zipfile(tmp):
            raise ValueError("Uploaded file is not a valid zip archive.")
        os.replace(tmp, dst)
    except ValueError:
        tmp.unlink(missing_ok=True)
        raise
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"Failed to save backup: {e}") from e
    return str(dst)
