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
