"""Tab: Workspace — file upload + iframe to the Caddy file browser.

Path confinement and file writes live in ``app.data.workspace_data``.

Routes:
    POST /workspace/upload  → save uploaded files (multipart), return result alerts
"""

from __future__ import annotations

from fasthtml.common import Div, Form, Iframe, Input, Style

from app import ui
from app.data.workspace_data import safe_subdir, save_upload

# Caddy's file browser lives outside the /app/ mount, so this URL is absolute
# on purpose (a relative URL would resolve under /app/).
FILE_BROWSER_URL = "/_/agent/workspace/"

_CSS = Style(
    "#workspace-root .ws-iframe { width:100%; height:1000px; border:1px solid var(--border);"
    " border-radius:var(--radius); background:var(--surface); }"
)


def _upload_expander():
    return ui.expander(
        "⬆ Upload files",
        Form(
            ui.text_input(
                "Subdirectory (optional)",
                "subdir",
                placeholder="e.g. data/input",
                help="Leave empty to upload to the workspace root.",
            ),
            Div(
                Input(
                    type="file",
                    name="files",
                    multiple=True,
                    cls="ui-input",
                    aria_label="Choose files",
                    onchange="document.getElementById('ws-upload-btn').disabled=!this.files.length;",
                ),
                cls="ui-field",
            ),
            ui.submit("Upload", kind="primary", id="ws-upload-btn", disabled=True),
            hx_post="workspace/upload",
            hx_encoding="multipart/form-data",
            hx_target="#ws-upload-msg",
            hx_swap="innerHTML",
            hx_disabled_elt="#ws-upload-btn",
        ),
        Div(id="ws-upload-msg"),
        id="ws-upload-exp",
    )


def render(req, sess):
    return Div(
        _CSS,
        ui.subheader("Workspace"),
        ui.caption(
            "Browse and manage files in /agent/workspace/ via the Caddy file browser."
        ),
        _upload_expander(),
        Iframe(src=FILE_BROWSER_URL, cls="ws-iframe", scrolling="yes"),
        ui.link_button("Open in new tab", FILE_BROWSER_URL),
        id="workspace-root",
    )


def register(rt):
    @rt("/workspace/upload", methods=["post"])
    async def post_upload(req, sess):
        form = await req.form()
        subdir = str(form.get("subdir") or "")
        uploaded = [f for f in form.getlist("files") if getattr(f, "filename", None)]
        if not uploaded:
            return ui.warning("No files selected.")
        dest = safe_subdir(subdir.strip())
        if dest is None:
            return ui.error("Invalid subdirectory path.")
        saved, out = [], []
        for f in uploaded:
            rel = save_upload(dest, f.filename, await f.read())
            if rel is None:
                out.append(
                    ui.warning(f"Skipping file with invalid name: {ui.esc(f.filename)}")
                )
                continue
            saved.append(rel)
        if saved:
            out.append(
                ui.success(f"Uploaded {len(saved)} file(s): {ui.esc(', '.join(saved))}")
            )
        return Div(*out)
