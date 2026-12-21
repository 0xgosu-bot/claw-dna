"""Tab: Credentials — KeePass credential manager + SSH key + database replace.

Panels: metrics (entries / groups), search, per-entry expanders (username,
URL, group, notes, masked password with Show/Hide, Edit, Delete with
confirmation), SSH key install/replace, Replace Database (.kdbx upload →
validate → type "confirm"), Add Credential.

All KeePass / ~/.ssh / .kdbx I/O lives in ``app.data.credentials_data``.

SECURITY
* Passwords are never part of the tab body. They are only sent by the
  explicit-action routes ``credentials/reveal`` (Show) and
  ``credentials/edit-form`` (Edit pre-fills a password input). Both are POST
  and carry ``Cache-Control: no-store``.

Routes (slug "credentials"):
    GET  /credentials/list?search=   → filtered credential list
    POST /credentials/init           → create empty database
    POST /credentials/reveal|hide    → password region (no-store)
    POST /credentials/edit-form      → edit form (no-store)
    POST /credentials/save           → save edited entry
    POST /credentials/actions        → reset per-entry action region (Cancel)
    POST /credentials/delete-ask     → delete confirmation
    POST /credentials/delete         → delete entry
    POST /credentials/add            → add entry
    POST /credentials/ssh-show       → show SSH replace form
    POST /credentials/ssh-save       → write ~/.ssh/id_ed25519 (0400)
    POST /credentials/kdbx-validate  → validate uploaded .kdbx
    POST /credentials/kdbx-replace   → replace database (backup → .kdbx.bak)
"""

from __future__ import annotations

import json

from fasthtml.common import (
    Code,
    Details,
    Div,
    Form,
    FtResponse,
    Hidden,
    HtmxResponseHeaders,
    Input,
    Span,
    Style,
    Summary,
)

from app import ui
from app.data import credentials_data as creds
from app.data.credentials_data import DB_PATH, NEW_GROUP, NONE_GROUP, SSH_KEY_PATH

_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}
_SSH_PLACEHOLDER = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n...\n-----END OPENSSH PRIVATE KEY-----"
)
# Toggle the "New group name" input when "+ New group" is chosen.
_GROUP_JS = (
    "this.closest('form').querySelector('.cred-newgrp').style.display="
    f"this.value==={json.dumps(NEW_GROUP)}?'':'none'"
)

_CSS = Style("""
#cred-root .cred-list { border:1px solid var(--border); border-radius:var(--radius); overflow:hidden; background:var(--surface); }
#cred-root details.cred-item { border-bottom:1px solid var(--border); }
#cred-root details.cred-item:last-child { border-bottom:0; }
#cred-root details.cred-item > summary { list-style:none; cursor:pointer; display:grid;
  grid-template-columns:1.4rem minmax(0,1fr) minmax(0,16rem) 10rem; gap:.6rem; align-items:center; padding:.5rem .9rem; }
#cred-root details.cred-item > summary::-webkit-details-marker { display:none; }
#cred-root details.cred-item > summary:hover, #cred-root details.cred-item[open] > summary { background:var(--surface-2); }
#cred-root details.cred-item > summary > .pill-tag { justify-self:end; }
#cred-root .cred-title { font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
#cred-root .cred-user { color:var(--muted); font-size:12.5px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
#cred-root .cred-body { padding:.7rem 1rem .8rem; background:var(--bg-elev); border-top:1px solid var(--border); }
#cred-root .cred-notes { white-space:pre-wrap; }
#cred-root .pw-row { display:flex; align-items:center; gap:.6rem; flex-wrap:wrap; }
#cred-root .pw-plain { user-select:all; overflow-wrap:anywhere; }
#cred-root .pw-val { font-family:var(--mono); letter-spacing:.1em; color:var(--muted); }
#cred-root .cred-edit { margin-top:.5rem; border-top:1px solid var(--border); padding-top:.4rem; }
#cred-root .cred-grid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:1rem; align-items:start; }
#cred-root .cred-grid > .cred-add-card { grid-row:span 2; }
#cred-root .cred-grid .card { margin:0; }
@media (max-width: 1100px) { #cred-root .cred-grid { grid-template-columns:minmax(0,1fr); } #cred-root .cred-grid > .cred-add-card { grid-row:auto; } }
#cred-root .cred-status { display:flex; align-items:center; gap:.5rem; flex-wrap:wrap; margin-bottom:.4rem; }
#cred-root input[type=search].ui-input { max-width:520px; }
""")


# ── Helpers ──────────────────────────────────────────────────────────────
def _retarget_tab(content):
    """Return a full tab body, swapping #tab-body regardless of hx-target."""
    return content, HtmxResponseHeaders(retarget="#tab-body", reswap="innerHTML")


def _no_store(content):
    return FtResponse(content, headers=_NO_STORE)


def _post(url, target, **kw):
    return dict(hx_post=url, hx_target=target, hx_swap="innerHTML", **kw)


def _v(**kw) -> str:
    return json.dumps(kw)


# ── Credential list ──────────────────────────────────────────────────────
def _pw_masked(uid):
    return Div(
        Span("••••••••••••", cls="pw-val"),
        ui.btn(
            "Show",
            cls="sm",
            **_post("credentials/reveal", f"#pw-{uid}", hx_vals=_v(uid=uid)),
        ),
        cls="pw-row",
    )


def _actions(uid):
    return ui.toolbar(
        ui.btn(
            "Edit",
            cls="sm",
            **_post("credentials/edit-form", f"#act-{uid}", hx_vals=_v(uid=uid)),
        ),
        ui.btn(
            "Delete",
            kind="danger",
            cls="sm",
            **_post("credentials/delete-ask", f"#act-{uid}", hx_vals=_v(uid=uid)),
        ),
    )


def _group_fields(options, current, new_label="New group name"):
    return Div(
        ui.selectbox("Group", "group", options, value=current, onchange=_GROUP_JS),
        Div(
            ui.text_input(new_label, "new_group"),
            cls="cred-newgrp",
            style="" if current == NEW_GROUP else "display:none",
        ),
    )


def _edit_form_for(uid, error=None):
    """Re-read entry ``uid`` and render its edit form (``None`` if gone)."""
    entry = creds.get_entry(uid)
    if entry is None:
        return None
    password = creds.get_password(uid)
    options = creds.group_options()
    cur_group = entry["group"] or NONE_GROUP
    if cur_group not in options:
        cur_group = NONE_GROUP
    return Div(
        ui.error(ui.esc(error)) if error else "",
        Form(
            Hidden(name="uid", value=uid),
            ui.text_input("Title", "title", value=entry["title"]),
            ui.text_input("Username", "username", value=entry["username"]),
            ui.text_input(
                "Password",
                "password",
                value=password or "",
                type="password",
                autocomplete="off",
            ),
            ui.text_input("URL", "url", value=entry["url"]),
            ui.text_area("Notes", "notes", value=entry["notes"], height=68),
            _group_fields(options, cur_group),
            ui.toolbar(
                ui.submit("Save", kind="primary"),
                ui.btn(
                    "Cancel",
                    **_post("credentials/actions", f"#act-{uid}", hx_vals=_v(uid=uid)),
                ),
            ),
            **_post("credentials/save", f"#act-{uid}"),
            cls="ui-form",
        ),
        cls="cred-edit",
    )


def _entry_expander(entry):
    uid = entry["uuid"]
    gp = entry["group"]
    details = [("Username", Code(entry["username"]) if entry["username"] else "—")]
    if entry["url"]:
        details.append(("URL", Span(entry["url"])))
    if gp:
        details.append(("Group", Span(gp)))
    if entry["notes"]:
        details.append(("Notes", Span(entry["notes"], cls="cred-notes")))
    details.append(("Password", Div(_pw_masked(uid), id=f"pw-{uid}")))
    return Details(
        Summary(
            Span("🔑"),
            Span(entry["title"] or "(untitled)", cls="cred-title"),
            Span(entry["username"], cls="cred-user"),
            ui.pill(gp, "neutral") if gp else Span(),
        ),
        Div(
            ui.stat_list(details),
            Div(_actions(uid), id=f"act-{uid}"),
            cls="cred-body",
        ),
        cls="cred-item",
        id=f"cred-{uid}",
    )


def _cred_list(search: str):
    entries = creds.search_entries(search)
    if not entries:
        return ui.empty(
            (
                "No credentials found."
                if search
                else "No credentials stored yet. Add one below."
            ),
            icon="🔑",
        )
    return Div(*[_entry_expander(e) for e in entries], cls="cred-list")


# ── SSH key ───────────────────────────────────────────────────────────────
def _ssh_form(label, mode):
    return Form(
        Hidden(name="mode", value=mode),
        ui.text_area(
            label, "key", height=150, placeholder=_SSH_PLACEHOLDER, autocomplete="off"
        ),
        ui.submit("Save Key", kind="primary"),
        **_post("credentials/ssh-save", "#cred-ssh"),
        cls="ui-form",
    )


def _ssh_section(sess, notice=None):
    out = []
    if creds.ssh_key_installed():
        out.append(ui.success("SSH private key is installed."))
        out.append(
            ui.btn(
                "Replace SSH Key",
                cls="sm",
                **_post("credentials/ssh-show", "#cred-ssh"),
            )
        )
        if ui.state(sess).get("cred_ssh_replace"):
            out.append(_ssh_form("Paste new id_ed25519 private key", "replace"))
    else:
        out.append(
            ui.caption(
                "No SSH key installed. Paste your `id_ed25519` private key below."
            )
        )
        out.append(_ssh_form("Paste id_ed25519 private key", "add"))
    if notice is not None:
        out.append(notice)
    return ui.card(*out, title="🗝 SSH Key", subtitle=f"`{SSH_KEY_PATH}` (mode 0400)")


# ── Replace database ──────────────────────────────────────────────────────
def _kdbx_upload_form(notice=None):
    return Div(
        Form(
            ui._field(
                "Upload .kdbx file",
                Input(type="file", name="kdbx", accept=".kdbx", cls="ui-input"),
            ),
            ui.submit("Upload & validate", kind="secondary"),
            hx_post="credentials/kdbx-validate",
            hx_encoding="multipart/form-data",
            hx_target="#cred-kdbx",
            hx_swap="innerHTML",
            cls="ui-form",
        ),
        notice if notice is not None else "",
    )


def _kdbx_confirm_form(error=None):
    return Div(
        ui.error(error) if error else "",
        ui.success("File is valid and can be opened without a password."),
        Form(
            ui.text_input(
                'Type "confirm" to replace the existing database', "confirm_text"
            ),
            ui.toolbar(
                ui.submit("Replace Database", kind="danger"),
                ui.btn("Cancel", **_post("credentials/kdbx-cancel", "#cred-kdbx")),
            ),
            **_post("credentials/kdbx-replace", "#cred-kdbx"),
            hx_confirm=(
                "Replace the credential database? The current one is backed up "
                "to credentials.kdbx.bak."
            ),
            cls="ui-form",
        ),
    )


# ── Add credential ────────────────────────────────────────────────────────
def _add_form(notice=None):
    return Div(
        notice if notice is not None else "",
        Form(
            ui.text_input("Title *", "title"),
            ui.text_input("Username *", "username"),
            ui.text_input(
                "Password *", "password", type="password", autocomplete="off"
            ),
            ui.text_input("URL", "url"),
            ui.text_area("Notes", "notes", height=68),
            _group_fields(
                creds.group_options(),
                NONE_GROUP,
                new_label="New group name (use / for nesting, e.g. Services/AWS)",
            ),
            ui.submit("Save", kind="primary"),
            **_post("credentials/add", "#cred-add"),
            cls="ui-form",
        ),
    )


# ── Render ────────────────────────────────────────────────────────────────
def render(req, sess):
    if not creds.db_exists():
        return Div(
            ui.info("No credential database found. Initialize one to get started."),
            ui.btn(
                "Initialize Database",
                kind="primary",
                **_post("credentials/init", "#tab-body"),
            ),
            id="cred-root",
        )
    try:
        n_entries, n_groups = creds.counts()
    except Exception as exc:
        return ui.error(f"Failed to open credential database: {ui.esc(exc)}")

    search = ui.state(sess).get("cred_search", "")
    cards = []
    for label, fn in (
        (
            "Add Credential",
            lambda: ui.card(
                Div(_add_form(), id="cred-add"),
                title="➕ Add Credential",
                cls="cred-add-card",
            ),
        ),
        ("SSH Keys", lambda: Div(_ssh_section(sess), id="cred-ssh")),
        (
            "Replace Database",
            lambda: ui.card(
                Div(_kdbx_upload_form(), id="cred-kdbx"),
                title="🗄 Replace Database",
                subtitle=(
                    "Upload a `.kdbx` file to replace the current credential database. "
                    "The file must be openable without a password or keyfile."
                ),
            ),
        ),
    ):
        # one failing card must not kill the tab
        cards.append(ui.guard("Credentials", label, fn))

    return Div(
        _CSS,
        ui.kpis(ui.metric("Entries", n_entries), ui.metric("Groups", n_groups)),
        ui.section(
            "Credentials",
            ui.text_input(
                "",
                "search",
                value=search,
                placeholder="Search credentials — filter by title or username...",
                hx_get="credentials/list",
                hx_trigger="input changed delay:400ms, search",
                hx_sync="this:replace",
                hx_target="#cred-list",
                hx_swap="innerHTML",
                autocomplete="off",
                type="search",
                aria_label="Search credentials",
            ),
            Div(_cred_list(search), id="cred-list"),
            caption=f"KeePass database `{DB_PATH}`",
        ),
        ui.section("Manage", Div(*cards, cls="cred-grid")),
        id="cred-root",
    )


# ── Routes ────────────────────────────────────────────────────────────────
def register(rt):
    @rt("/credentials/list")
    def cred_list(req, sess, search: str = ""):
        ui.state(sess)["cred_search"] = search
        return _cred_list(search)

    @rt("/credentials/init", methods=["post"])
    def cred_init(req, sess):
        status, detail = creds.init_db()
        if status == "error":
            return Div(
                render(req, sess),
                ui.error(f"Failed to create database: {ui.esc(detail)}"),
            )
        if status == "ok":
            ui.toast(sess, f"Database created at {DB_PATH}", "success")
        return render(req, sess)

    @rt("/credentials/reveal", methods=["post"])
    def cred_reveal(req, sess, uid: str = ""):
        password = creds.get_password(uid)
        if password is None:
            return _no_store(ui.warning("Entry not found — reload the tab."))
        return _no_store(
            Div(
                Code(password, cls="pw-plain"),
                ui.btn(
                    "Hide",
                    cls="sm",
                    **_post("credentials/hide", f"#pw-{uid}", hx_vals=_v(uid=uid)),
                ),
                cls="pw-row",
            )
        )

    @rt("/credentials/hide", methods=["post"])
    def cred_hide(req, sess, uid: str = ""):
        return _no_store(_pw_masked(uid))

    @rt("/credentials/edit-form", methods=["post"])
    def cred_edit_form(req, sess, uid: str = ""):
        form = _edit_form_for(uid)
        if form is None:
            return ui.warning("Entry not found — reload the tab.")
        return _no_store(form)

    @rt("/credentials/actions", methods=["post"])
    def cred_actions(req, sess, uid: str = ""):
        return _actions(uid)

    @rt("/credentials/save", methods=["post"])
    def cred_save(
        req,
        sess,
        uid: str = "",
        title: str = "",
        username: str = "",
        password: str = "",
        url: str = "",
        notes: str = "",
        group: str = NONE_GROUP,
        new_group: str = "",
    ):
        if creds.get_entry(uid) is None:
            return ui.warning("Entry not found — reload the tab.")
        if not title:
            return _no_store(_edit_form_for(uid, error="Title cannot be empty."))
        status, detail = creds.update_entry(
            uid, title, username, password, url, notes, group, new_group
        )
        if status == "missing":
            return ui.warning("Entry not found — reload the tab.")
        if status == "dup":
            return _no_store(
                _edit_form_for(
                    uid,
                    error=f"An entry titled '{title}' already exists in this group.",
                )
            )
        if status == "error":
            return _no_store(_edit_form_for(uid, error=f"Failed to save: {detail}"))
        ui.toast(sess, f"Saved '{title}'", "success")
        return _retarget_tab(render(req, sess))

    @rt("/credentials/delete-ask", methods=["post"])
    def cred_delete_ask(req, sess, uid: str = ""):
        entry = creds.get_entry(uid)
        if entry is None:
            return ui.warning("Entry not found — reload the tab.")
        return Div(
            ui.warning(ui.esc(f"Delete '{entry['title']}'? This cannot be undone.")),
            ui.toolbar(
                ui.btn(
                    "Confirm Delete",
                    kind="danger",
                    **_post("credentials/delete", "#tab-body", hx_vals=_v(uid=uid)),
                    hx_confirm=f"Permanently delete '{entry['title']}'?",
                ),
                ui.btn(
                    "Cancel",
                    **_post("credentials/actions", f"#act-{uid}", hx_vals=_v(uid=uid)),
                ),
            ),
        )

    @rt("/credentials/delete", methods=["post"])
    def cred_delete(req, sess, uid: str = ""):
        status, detail = creds.delete_entry(uid)
        if status == "missing":
            ui.toast(sess, "Entry not found — already deleted?", "warning")
        elif status == "ok":
            ui.toast(sess, f"Deleted '{detail}'", "success")
        else:
            ui.toast(sess, f"Delete failed: {detail}", "error")
        return render(req, sess)

    @rt("/credentials/add", methods=["post"])
    def cred_add(
        req,
        sess,
        title: str = "",
        username: str = "",
        password: str = "",
        url: str = "",
        notes: str = "",
        group: str = NONE_GROUP,
        new_group: str = "",
    ):
        if not title or not username or not password:
            return _add_form(ui.error("Title, Username, and Password are required."))
        status, detail = creds.add_entry(
            title, username, password, url, notes, group, new_group
        )
        if status == "dup":
            return _add_form(
                ui.error(
                    ui.esc(
                        f"An entry titled '{title}' already exists in this group. "
                        "Use a different title."
                    )
                )
            )
        if status == "error":
            return _add_form(ui.error(f"Failed to save: {ui.esc(detail)}"))
        ui.toast(sess, f"Saved '{title}'", "success")
        return _retarget_tab(render(req, sess))

    @rt("/credentials/ssh-show", methods=["post"])
    def cred_ssh_show(req, sess):
        ui.state(sess)["cred_ssh_replace"] = True
        return _ssh_section(sess)

    @rt("/credentials/ssh-save", methods=["post"])
    def cred_ssh_save(req, sess, key: str = "", mode: str = "add"):
        if not key or not key.strip():
            return _ssh_section(sess, ui.error("Private key cannot be empty."))
        ok, err = creds.write_ssh_key(key)
        if not ok:
            return _ssh_section(
                sess, ui.error(f"Failed to save SSH key: {ui.esc(err)}")
            )
        ui.state(sess).pop("cred_ssh_replace", None)
        msg = "SSH key replaced." if mode == "replace" else "SSH key saved."
        ui.toast(sess, msg, "success")
        return _ssh_section(sess)

    @rt("/credentials/kdbx-validate", methods=["post"])
    async def cred_kdbx_validate(req, sess):
        form = await req.form()
        f = form.get("kdbx")
        ss = ui.state(sess)
        ss.pop("cred_kdbx_upload", None)
        if f is None or not getattr(f, "filename", None):
            return _kdbx_upload_form(ui.warning("No file selected."))
        if not f.filename.lower().endswith(".kdbx"):
            return _kdbx_upload_form(ui.error("Only `.kdbx` files are accepted."))
        data = await f.read()
        if not creds.validate_kdbx(data):
            return _kdbx_upload_form(
                ui.error(
                    "Invalid `.kdbx` file. The file is either corrupted or requires "
                    "a password/keyfile to open."
                )
            )
        ss["cred_kdbx_upload"] = data
        return _kdbx_confirm_form()

    @rt("/credentials/kdbx-cancel", methods=["post"])
    def cred_kdbx_cancel(req, sess):
        ui.state(sess).pop("cred_kdbx_upload", None)
        return _kdbx_upload_form()

    @rt("/credentials/kdbx-replace", methods=["post"])
    def cred_kdbx_replace(req, sess, confirm_text: str = ""):
        ss = ui.state(sess)
        data = ss.get("cred_kdbx_upload")
        if not data:
            return _kdbx_upload_form(ui.warning("Upload a `.kdbx` file first."))
        if confirm_text.strip().lower() != "confirm":
            return _kdbx_confirm_form(error='You must type "confirm" to proceed.')
        ok, err = creds.replace_kdbx(data)
        if not ok:
            return _kdbx_upload_form(
                ui.error(f"Failed to replace database: {ui.esc(err)}")
            )
        ss.pop("cred_kdbx_upload", None)
        ui.toast(sess, "Database replaced successfully.", "success")
        return _retarget_tab(render(req, sess))
