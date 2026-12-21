"""Tab: Email — IMAP integration via KeePass credentials.

Flow: check KeePass for the "Email IMAP" entry (cached 60 s) → no entry: setup
form; entry present: verify IMAP auth (cached 600 s), connection status +
Remove Credentials, and when authenticated an Inbox (Status filter, Gmail
"Hide archived", Refresh, newest-first table of the last 20 messages, and a
"Read email" picker that loads a message body, cached per uid).

All keepass.py / email_imap.py calls go through ``app.data.email_data``. The
per-browser caches live in ``ui.state(sess)``; only the entry's username/url
are kept — the password printed by ``keepass.py get`` is dropped.

The body loads as a fragment after page paint (IMAP verification can be slow).

Routes (slug "email"):
    GET  /email/main           → setup form, or auth status + inbox
    POST /email/save-cred      → keepass.py store
    POST /email/remove-cred    → keepass.py delete (hx-confirm)
    POST /email/inbox          → inbox region (status / archived / refresh)
    GET  /email/read?idx=      → message detail for the selected email
"""

from __future__ import annotations

import time

from fasthtml.common import Div, Form, Hidden, Span, Strong, Style

from app import ui
from app.data import email_data as em
from app.data.email_data import DEFAULT_IMAP_HOST, KEEPASS_ENTRY_TITLE

_FILTER_MAP = {"Unread": "unseen", "Read": "seen", "All": "all"}

_CSS = Style("""
#email-root .em-conn { display:flex; flex-wrap:wrap; align-items:center; gap:.6rem; }
#email-root .em-conn .grow { flex:1; }
#email-root .em-conn .acct { font-weight:600; }
#email-root .em-setup { max-width:520px; }
#email-root .em-bar { display:flex; flex-wrap:wrap; align-items:flex-end; gap:.75rem; margin:.25rem 0 .75rem; }
#email-root .em-bar .ui-field { margin:0; min-width:140px; }
#email-root .em-detail pre.ui-code { max-height:520px; overflow:auto; }
""")


def _pop_prefix(ss: dict, *prefixes):
    for k in list(ss.keys()):
        if k.startswith(prefixes):
            ss.pop(k, None)


def _clear_cred_caches(ss: dict):
    for k in ("imap_auth", "imap_auth_ts", "imap_cred_data", "imap_cred_check_ts"):
        ss.pop(k, None)


def _cred_data(ss: dict):
    if time.time() - ss.get("imap_cred_check_ts", 0) > 60 or "imap_cred_data" not in ss:
        ss["imap_cred_data"] = em.get_credential_info()
        ss["imap_cred_check_ts"] = time.time()
    return ss.get("imap_cred_data")


def _mailbox(ss: dict) -> str:
    cred = ss.get("imap_cred_data") or {}
    is_gmail = "gmail" in (cred.get("url", "") or "").lower()
    hide_archived = ss.get("imap_gmail_hide_archived", True) if is_gmail else True
    return "INBOX" if hide_archived else "[Gmail]/All Mail"


# ── Setup form ────────────────────────────────────────────────────────────
def _setup_form(notice=None):
    return ui.card(
        notice if notice is not None else "",
        Form(
            ui.text_input("IMAP server", "server", placeholder=DEFAULT_IMAP_HOST),
            ui.text_input("Email address", "email", placeholder="you@example.com"),
            ui.text_input("Password", "password", type="password", autocomplete="off"),
            ui.submit("Save Credentials", kind="primary"),
            hx_post="email/save-cred",
            hx_target="#email-main",
            hx_swap="innerHTML",
            hx_disabled_elt="find button",
            cls="ui-form",
        ),
        subtitle=(
            "Enter your email credentials to enable IMAP access. "
            "For Gmail, use an App Password (https://myaccount.google.com/apppasswords)."
        ),
        title="Connect a mailbox",
        cls="em-setup",
    )


# ── Main (auth + inbox) ───────────────────────────────────────────────────
def _main(sess, notice=None):
    ss = ui.state(sess)
    cred = _cred_data(ss)
    if cred is None:
        return _setup_form(notice)

    user_email = cred.get("username", "")
    now = time.time()
    if now - ss.get("imap_auth_ts", 0) > 600:
        ss["imap_auth"] = em.verify_auth()
        ss["imap_auth_ts"] = now

    auth_info = ss.get("imap_auth")
    token_valid = False
    if isinstance(auth_info, dict) and auth_info.get("status") == "ok":
        token_valid = True
        status = ui.success(f"Connected — {ui.esc(auth_info.get('email', user_email))}")
    elif isinstance(auth_info, dict) and auth_info.get("error"):
        status = ui.warning(f"Authentication failed: {ui.esc(auth_info['error'])}")
    else:
        status = ui.info("Credentials present. Could not verify connection.")

    out = [notice] if notice is not None else []
    out.append(
        ui.card(
            status,
            Div(
                ui.pill(cred.get("url", "") or "—", "neutral", title="IMAP server"),
                Span(user_email or "—", cls="acct"),
                Span(cls="grow"),
                ui.btn(
                    "Remove Credentials",
                    kind="danger",
                    cls="sm",
                    hx_post="email/remove-cred",
                    hx_target="#email-main",
                    hx_swap="innerHTML",
                    hx_confirm=f"Remove the '{KEEPASS_ENTRY_TITLE}' credentials from KeePass?",
                ),
                cls="em-conn",
            ),
        )
    )
    if token_valid:
        out.append(ui.section("Inbox", Div(_inbox(sess), id="email-inbox")))
    return Div(*out)


# ── Inbox ─────────────────────────────────────────────────────────────────
def _fetch(ss: dict, mailbox: str, imap_filter: str) -> dict:
    cache_key = f"imap_gmail_cache_{mailbox}_{imap_filter}"
    ts_key = f"{cache_key}_ts"
    now = time.time()
    if now - ss.get(ts_key, 0) > 60:
        ss[cache_key] = em.fetch_messages(mailbox, imap_filter, 20)
        ss[ts_key] = now
    return ss.get(cache_key, {}) or {}


def _inbox(sess):
    ss = ui.state(sess)
    cred = ss.get("imap_cred_data") or {}
    is_gmail = "gmail" in (cred.get("url", "") or "").lower()
    status = ss.get("imap_gmail_status", "Unread")
    hide_archived = ss.get("imap_gmail_hide_archived", True) if is_gmail else True
    mailbox = _mailbox(ss)
    imap_filter = _FILTER_MAP.get(status, "unseen")

    trig = dict(
        hx_post="email/inbox",
        hx_trigger="change",
        hx_target="#email-inbox",
        hx_include="#email-ctl",
    )
    controls = Form(
        Hidden(name="ctl", value="1"),
        ui.selectbox("Status", "status", list(_FILTER_MAP), value=status, **trig),
        (
            ui.checkbox("Hide archived", "hide_archived", checked=hide_archived, **trig)
            if is_gmail
            else ""
        ),
        ui.btn(
            "Refresh",
            hx_post="email/inbox",
            hx_target="#email-inbox",
            hx_include="#email-ctl",
            hx_vals='{"refresh": "1"}',
            hx_disabled_elt="this",
        ),
        id="email-ctl",
        cls="em-bar",
        onsubmit="return false",
    )

    data = _fetch(ss, mailbox, imap_filter)
    out = [controls]
    if "error" in data:
        out.append(ui.error(f"Email fetch failed: {ui.esc(data['error'])}"))
        return Div(*out)
    messages = data.get("messages", []) or []
    if not messages:
        out.append(ui.caption("No emails found."))
        return Div(*out)

    sorted_messages = em.sort_messages(messages)
    ss["imap_listed"] = {
        "mailbox": mailbox,
        "uids": [str(m.get("uid", "")) for m in sorted_messages if m.get("uid")],
    }
    out.append(ui.caption(f"Showing {len(sorted_messages)} emails"))
    out.append(
        ui.dataframe(
            [
                {
                    "Subject": m.get("subject", "(no subject)"),
                    "From": m.get("from", "unknown"),
                    "Date": m.get("date", ""),
                }
                for m in sorted_messages
            ],
            height=min(400, 35 * (len(sorted_messages) + 1)),
        )
    )
    readable = [m for m in sorted_messages if m.get("uid")]
    options = [("", "Choose an email…")] + [
        (
            i,
            f"{(m.get('subject', '(no subject)') or '')[:60]}  —  {m.get('from', '')}",
        )
        for i, m in enumerate(readable)
    ]
    out.append(
        ui.selectbox(
            "Read email",
            "idx",
            options,
            value="",
            hx_get="email/read",
            hx_trigger="change",
            hx_target="#email-detail",
            hx_swap="innerHTML",
        )
    )
    out.append(Div(id="email-detail", cls="em-detail"))
    return Div(*out)


def _detail(sess, idx: str):
    ss = ui.state(sess)
    listed = ss.get("imap_listed") or {}
    uids = listed.get("uids") or []
    if not idx.isdigit() or int(idx) >= len(uids):
        return ""
    uid = uids[int(idx)]
    rkey = f"imap_read_cache_{uid}"
    if rkey not in ss:
        ss[rkey] = em.read_message(listed.get("mailbox", "INBOX"), uid)
    email = ss.get(rkey, {}) or {}
    if "error" in email:
        return ui.error(f"Could not load email: {ui.esc(email['error'])}")
    return Div(
        ui.divider(),
        Div(Strong("Subject: "), str(email.get("subject", ""))),
        Div(Strong("From: "), str(email.get("from", ""))),
        Div(Strong("Date: "), str(email.get("date", ""))),
        ui.code(email.get("body_text", "") or "(no content)", wrap=True),
    )


# ── Render ────────────────────────────────────────────────────────────────
def render(req, sess):
    return Div(
        _CSS,
        ui.section(
            "Email (IMAP)",
            ui.fragment(
                "email/main",
                content=ui.caption("Verifying IMAP connection..."),
                id="email-main",
            ),
        ),
        id="email-root",
    )


def register(rt):
    @rt("/email/main")
    def email_main(req, sess):
        return _main(sess)

    @rt("/email/save-cred", methods=["post"])
    def email_save_cred(
        req, sess, server: str = "", email: str = "", password: str = ""
    ):
        if not email or not password or not server:
            return _setup_form(
                ui.error("IMAP server, email, and password are all required.")
            )
        ok, err = em.store_credential(server, email, password)
        if not ok:
            return _setup_form(ui.error(f"Failed to save: {ui.esc(err)}"))
        _clear_cred_caches(ui.state(sess))
        ui.toast(sess, "Credentials saved to KeePass.", "success")
        return _main(sess)

    @rt("/email/remove-cred", methods=["post"])
    def email_remove_cred(req, sess):
        ok, err = em.delete_credential()
        ss = ui.state(sess)
        if not ok:
            return _main(sess, ui.error(f"Failed to remove: {ui.esc(err)}"))
        _clear_cred_caches(ss)
        _pop_prefix(ss, "imap_gmail_cache")
        ui.toast(sess, "Credentials removed.", "success")
        return _main(sess)

    @rt("/email/inbox", methods=["post"])
    def email_inbox(
        req,
        sess,
        ctl: str = "",
        status: str = "",
        hide_archived: str = "",
        refresh: str = "",
    ):
        ss = ui.state(sess)
        if ctl:
            if status in _FILTER_MAP:
                ss["imap_gmail_status"] = status
            ss["imap_gmail_hide_archived"] = ui.form_bool(hide_archived)
        if refresh:
            _pop_prefix(ss, "imap_gmail_cache", "imap_read_cache_")
        return _inbox(sess)

    @rt("/email/read")
    def email_read(req, sess, idx: str = ""):
        return _detail(sess, idx)
