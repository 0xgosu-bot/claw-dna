"""
claw-dex/claw-dna - v1/base - Portal entry point (FastHTML).

Run by bootstrap.sh:
    uv run uvicorn server:asgi --host 0.0.0.0 --port 8081 --reload --reload-dir /agent/app

The portal shell (tab registry, layout, crash isolation, /app mount) lives in
app/main.py and the tabs in app/<module>.py — edit those; uvicorn hot-reloads
on any .py change under app/. To force a reload: scripts/server_restart.sh.

Enum Reference: See prompts/enum.md for all valid status values and other enums.
"""

from app.main import asgi, portal  # noqa: F401  (asgi = ASGI app served by uvicorn)
