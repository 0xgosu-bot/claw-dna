"""Tab: Services — background services management and scheduled task administration.

Every action is a small HTMX form that posts to ``services/...`` and re-renders
the tab body (#tab-body). Validation errors on the create/edit forms are
retargeted to an inline message slot so the user's input is kept.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

from fasthtml.common import Div, Form, HtmxResponseHeaders, Input, Span, Style

from app import ui

_CSS = Style("""
#svc-root .svc-card > .card-head { align-items: center; }
#svc-root .svc-title { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
#svc-root .svc-actions { display: flex; gap: 0.35rem; flex-wrap: wrap; align-items: center; }
#svc-root .svc-block { margin-top: 0.5rem; }
""")


def _q(name: str) -> str:
    return quote(str(name), safe="")


def _action_btn(
    label, url, vals: dict, kind="secondary", target="#tab-body", confirm=None
):
    """One-button form posting ``vals`` to ``url`` and re-rendering the tab body."""
    attrs = {"hx_confirm": confirm} if confirm else {}
    return Form(
        *[Input(type="hidden", name=k, value=str(v)) for k, v in vals.items()],
        ui.submit(label, kind=kind, cls="sm"),
        hx_post=url,
        hx_target=target,
        hx_swap="innerHTML",
        cls="inline",
        **attrs,
    )


def _actions(*items):
    return Div(*[i for i in items if i], cls="svc-actions")


def _err(msg, target):
    """Inline error without wiping user input — retarget to a message slot."""
    return ui.error(msg), HtmxResponseHeaders(retarget=target, reswap="innerHTML")


# ── Services ──────────────────────────────────────────────────────────────
def _service_logs(name: str, logs):
    if not logs:
        return ui.caption("No log files found for this service.")
    stderr_content = logs.get("stderr", "")
    stdout_content = logs.get("stdout", "")
    out = []
    for stream, content, path, title in (
        (
            "stderr",
            stderr_content,
            logs.get("stderr_path", ""),
            "**stderr** — errors and crash output",
        ),
        ("stdout", stdout_content, logs.get("stdout_path", ""), "**stdout**"),
    ):
        if not content:
            continue
        out.append(ui.md(title))
        out.append(ui.code(content, "log"))
        if path:
            out.append(
                ui.download_button(
                    f"Download {stream} log",
                    f"services/logs/{_q(name)}/download?stream={stream}",
                    filename=f"service-{name}.{stream}.log",
                )
            )
    if not stderr_content and not stdout_content:
        out.append(ui.caption("No log output available."))
    return Div(*out)


def _service_card(name: str, svc: dict, sess):
    from app.data import load_service_logs

    s = ui.state(sess)
    del_key = f"confirm_del_svc_{name}"
    err_key = f"svc_start_error_{name}"
    alive = svc.get("alive", False)
    pid = svc.get("pid", "?")
    has_command = bool(svc.get("command"))

    actions = []
    if alive:
        s.pop(err_key, None)
        actions.append(
            _action_btn(
                "Stop",
                "services/stop",
                {"name": name},
                kind="primary",
                confirm=f"Stop service '{name}'?",
            )
        )
    elif not s.get(del_key, False):
        if has_command:
            actions.append(
                _action_btn("Start", "services/start", {"name": name}, kind="primary")
            )
        actions.append(_action_btn("Delete", "services/delete-ask", {"name": name}))

    title = Div(
        Span("🟢" if alive else "🔴"),
        Span(name, cls="strong"),
        Span(f"(PID {pid})", cls="muted"),
        ui.pill("running" if alive else "stopped", "success" if alive else "danger"),
        cls="svc-title",
    )

    body = []
    if not alive and s.get(del_key, False):
        body.append(
            ui.warning(
                f"Delete service '{ui.esc(name)}'? This will remove it from the registry."
            )
        )
        body.append(
            _actions(
                _action_btn(
                    "Confirm Delete", "services/delete", {"name": name}, kind="primary"
                ),
                _action_btn("Cancel", "services/delete-cancel", {"name": name}),
            )
        )

    if not alive and s.get(err_key):
        body.append(
            ui.error(f"Failed to start '{ui.esc(name)}':\n\n{ui.esc(s[err_key])}")
        )
        body.append(
            _actions(
                _action_btn(
                    "Ask AI for Help", "services/ask-ai", {"name": name}, kind="primary"
                ),
                _action_btn("Dismiss", "services/dismiss-error", {"name": name}),
            )
        )

    logs = load_service_logs(name)
    has_stderr = bool(logs and logs.get("stderr"))
    port = svc.get("port")
    command = svc.get("command")
    started = svc.get("started", "") or ""
    auto_start = svc.get("auto_start", False)
    details = [
        ui.stat_list(
            [
                ("Port", str(port) if port else "—"),
                ("Started", started[:19].replace("T", " ") if started else "—"),
                (
                    "Auto-start",
                    ui.pill(
                        "yes" if auto_start else "no",
                        "success" if auto_start else "neutral",
                    ),
                ),
                ("PID", str(pid)),
            ]
        )
    ]
    if command:
        details.append(ui.caption("**Command**"))
        details.append(
            ui.code(
                (
                    " ".join(str(c) for c in command)
                    if isinstance(command, list)
                    else str(command)
                ),
                "bash",
            )
        )
    details.append(ui.caption("**Logs**"))
    details.append(_service_logs(name, logs))
    # Auto-opens when the service is stopped and has stderr output.
    body.append(
        ui.expander(
            f"Details: {ui.esc(name)}",
            *details,
            expanded=(not alive and has_stderr),
            cls="svc-block",
        )
    )
    return Div(
        Div(Div(title), _actions(*actions), cls="card-head"),
        Div(*body, cls="card-body"),
        cls="card svc-card",
    )


def _services_section(sess):
    from app.data import load_services_full

    services = load_services_full() or {}
    if not services:
        return ui.section("Services", ui.caption("No services registered."))
    out = []
    for name, svc in services.items():
        try:
            out.append(_service_card(name, svc, sess))
        except Exception as exc:
            out.append(
                ui.error(f"Service '{ui.esc(name)}' failed to render: {ui.esc(exc)}")
            )
    return ui.section("Services", *out)


# ── Scheduled tasks ───────────────────────────────────────────────────────
def _sched_value_field(ttype: str, task: dict | None):
    """Interval / cron / run-at input — edit (task given) or create (task None)."""
    if task is not None:
        if ttype == "interval":
            return ui.number_input(
                "Interval (minutes)",
                "interval",
                value=task.get("interval_minutes", 60),
                min_value=1,
            )
        if ttype == "cron":
            return ui.text_input(
                "Cron schedule (UTC)", "schedule_val", value=task.get("schedule", "")
            )
        if ttype == "once":
            return ui.text_input(
                "Run at (ISO datetime)", "schedule_val", value=task.get("run_at", "")
            )
        return Div()
    if ttype == "interval":
        return ui.number_input("Interval (minutes)", "interval", value=60, min_value=1)
    if ttype == "cron":
        return ui.text_input(
            "Cron schedule in UTC (min hour dom mon dow)",
            "schedule_val",
            placeholder="0 9 * * *",
        )
    return ui.text_input(
        "Run at (ISO datetime)",
        "schedule_val",
        placeholder="2026-03-10T09:00",
        value=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"),
    )


def _task_card(idx: int, task: dict):
    tid = task.get("id", "?")
    ttype = task.get("schedule_type", "?")
    is_enabled = task.get("enabled", True)
    content = task.get("content", "") or ""
    last_run = task.get("last_run")
    if ttype == "interval":
        sched_str = f"every {task.get('interval_minutes', '?')}m"
    elif ttype == "cron":
        sched_str = str(task.get("schedule", "?")) + " (UTC)"
    elif ttype == "once":
        sched_str = str(task.get("run_at", "?"))
    else:
        sched_str = "?"
    last_str = str(last_run)[:19].replace("T", " ") if last_run else "never"

    title = Div(
        Span("🟢" if is_enabled else "⚫"),
        Span(str(tid), cls="strong"),
        ui.pill(ttype, "accent"),
        cls="svc-title",
    )
    actions = _actions(
        _action_btn(
            "Disable" if is_enabled else "Enable",
            "services/sched/toggle",
            {"tid": tid},
        ),
        _action_btn(
            "Delete",
            "services/sched/delete",
            {"tid": tid},
            confirm=f"Delete scheduled task '{tid}'?",
        ),
    )
    body = []
    if content:
        body.append(ui.caption(f"Content: {ui.esc(content[:100])}"))

    msg_id = f"sched-edit-msg-{idx}"
    edit_form = Form(
        Input(type="hidden", name="tid", value=str(tid)),
        Input(type="hidden", name="msg_id", value=msg_id),
        ui.text_area("Content", "content", value=content),
        ui.columns(
            ui.number_input(
                "Priority (1-5)",
                "priority",
                value=task.get("priority", 3),
                min_value=1,
                max_value=5,
            ),
            _sched_value_field(ttype, task),
        ),
        Div(id=msg_id),
        ui.submit("Save Changes", kind="primary"),
        hx_post="services/sched/save",
        hx_target="#tab-body",
        hx_swap="innerHTML",
    )
    body.append(ui.expander(f"Edit {ui.esc(tid)}", edit_form))
    return Div(
        Div(
            Div(
                title,
                Div(f"Schedule: {sched_str} | Last: {last_str}", cls="card-subtitle"),
            ),
            actions,
            cls="card-head",
        ),
        Div(*body, cls="card-body"),
        cls="card svc-card",
    )


def _create_form():
    return ui.expander(
        "Create New Scheduled Task",
        Form(
            ui.text_input("Task ID", "new_id", placeholder="e.g. daily-check"),
            ui.selectbox(
                "Schedule Type",
                "sched_type",
                ["interval", "cron", "once"],
                value="interval",
                hx_get="services/sched/new-field",
                hx_target="#sched-new-field",
                hx_swap="innerHTML",
                hx_trigger="change",
            ),
            ui.selectbox("Inbox Type", "inbox_type", ["goal", "message"], value="goal"),
            ui.text_area("Content", "content", placeholder="What the agent should do"),
            ui.columns(
                ui.number_input(
                    "Priority (1-5)", "priority", value=3, min_value=1, max_value=5
                ),
                Div(_sched_value_field("interval", None), id="sched-new-field"),
            ),
            Div(id="sched-create-msg"),
            ui.submit("Create Task", kind="primary"),
            hx_post="services/sched/create",
            hx_target="#tab-body",
            hx_swap="innerHTML",
        ),
    )


def _sched_section():
    from app.data import load_scheduled_tasks

    out = []
    tasks = load_scheduled_tasks() or []
    if not tasks:
        out.append(ui.caption("No scheduled tasks configured."))
    else:
        enabled = [t for t in tasks if t.get("enabled", True)]
        out.append(
            ui.kpis(
                ui.metric("Total", len(tasks)),
                ui.metric("Enabled", len(enabled)),
                ui.metric("Disabled", len(tasks) - len(enabled)),
            )
        )
        for idx, task in enumerate(tasks):
            try:
                out.append(_task_card(idx, task))
            except Exception as exc:
                out.append(ui.error(f"Task #{idx} failed to render: {ui.esc(exc)}"))
    out.append(_create_form())
    return ui.section("Scheduled Tasks", *out)


# ── Page ──────────────────────────────────────────────────────────────────
def render(req, sess):
    parts = [_CSS]
    for label, fn in (
        ("Services", lambda: _services_section(sess)),
        ("Scheduled Tasks", _sched_section),
    ):
        try:
            parts.append(fn())
        except Exception as exc:
            parts.append(ui.error(f"**{label}** failed to render: {ui.esc(exc)}"))
    return Div(*parts, id="svc-root")


def _parse_int(v, lo=None, hi=None):
    try:
        n = int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None
    if lo is not None and n < lo:
        return None
    if hi is not None and n > hi:
        return None
    return n


def register(rt):
    @rt("/services/logs/{name}/download")
    def svc_log_download(name: str, stream: str = "stderr"):
        from starlette.responses import FileResponse, Response

        from app.data.services_data import service_log_file

        res = service_log_file(name, stream)
        if res is None:
            return Response("Log not found", status_code=404)
        fname, path = res
        return FileResponse(path, media_type="text/plain", filename=fname)

    @rt("/services/stop", methods=["post"])
    def svc_stop(req, sess, name: str = ""):
        from app.data import stop_service

        result = stop_service(name)
        if result.get("ok"):
            ui.toast(sess, f"Stopped '{name}'", "success")
            return render(req, sess)
        return ui.error(ui.esc(result.get("error"))), render(req, sess)

    @rt("/services/start", methods=["post"])
    def svc_start(req, sess, name: str = ""):
        from app.data import start_service

        result = start_service(name)
        if result.get("ok"):
            ui.toast(sess, f"Started '{name}'", "success")
        else:
            ui.state(sess)[f"svc_start_error_{name}"] = result.get(
                "error", "Unknown error"
            )
        return render(req, sess)

    @rt("/services/delete-ask", methods=["post"])
    def svc_delete_ask(req, sess, name: str = ""):
        ui.state(sess)[f"confirm_del_svc_{name}"] = True
        return render(req, sess)

    @rt("/services/delete-cancel", methods=["post"])
    def svc_delete_cancel(req, sess, name: str = ""):
        ui.state(sess).pop(f"confirm_del_svc_{name}", None)
        return render(req, sess)

    @rt("/services/delete", methods=["post"])
    def svc_delete(req, sess, name: str = ""):
        from app.data import remove_service

        result = remove_service(name)
        if result.get("ok"):
            ui.state(sess).pop(f"confirm_del_svc_{name}", None)
            ui.toast(sess, f"Deleted '{name}'", "success")
            return render(req, sess)
        return ui.error(ui.esc(result.get("error"))), render(req, sess)

    @rt("/services/ask-ai", methods=["post"])
    def svc_ask_ai(req, sess, name: str = ""):
        from app.data import load_service_logs

        s = ui.state(sess)
        err_key = f"svc_start_error_{name}"
        error_msg = s.get(err_key)
        if not error_msg:
            return render(req, sess)
        logs = load_service_logs(name)
        stderr_tail = logs["stderr"][-2000:] if logs and logs.get("stderr") else ""
        prompt = (
            f"The service '{name}' failed to start with the following error:\n\n"
            f"{error_msg}\n\n"
        )
        if stderr_tail:
            prompt += f"Service stderr log (last 2 KB):\n\n{stderr_tail}\n\n"
        prompt += "Please help me resolve this issue."
        # Chat hand-off contract: queue the prompt in per-browser state and fire
        # the ``chatPending`` event — the Chat drawer re-renders and sends it.
        s["chat_pending_prompt"] = prompt
        s.pop(err_key, None)
        ui.toast(sess, "Sent to Chat.", "info")
        return render(req, sess), HtmxResponseHeaders(trigger="chatPending")

    @rt("/services/dismiss-error", methods=["post"])
    def svc_dismiss(req, sess, name: str = ""):
        ui.state(sess).pop(f"svc_start_error_{name}", None)
        return render(req, sess)

    @rt("/services/sched/toggle", methods=["post"])
    def sched_toggle(req, sess, tid: str = ""):
        from app.data import load_scheduled_tasks, update_scheduled_task

        task = next(
            (t for t in (load_scheduled_tasks() or []) if t.get("id") == tid), None
        )
        if task is None:
            ui.toast(sess, f"Task '{tid}' not found", "error")
            return render(req, sess)
        is_enabled = task.get("enabled", True)
        result = update_scheduled_task(tid, {"enabled": not is_enabled})
        if result.get("ok"):
            ui.toast(
                sess, f"{'Disabled' if is_enabled else 'Enabled'} '{tid}'", "success"
            )
            return render(req, sess)
        return ui.error(ui.esc(result.get("error"))), render(req, sess)

    @rt("/services/sched/delete", methods=["post"])
    def sched_delete(req, sess, tid: str = ""):
        from app.data import delete_scheduled_task

        result = delete_scheduled_task(tid)
        if result.get("ok"):
            ui.toast(sess, f"Deleted '{tid}'", "success")
            return render(req, sess)
        return ui.error(ui.esc(result.get("error"))), render(req, sess)

    @rt("/services/sched/save", methods=["post"])
    def sched_save(
        req,
        sess,
        tid: str = "",
        msg_id: str = "",
        content: str = "",
        priority: str = "3",
        interval: str = "",
        schedule_val: str = "",
    ):
        from app.data import load_scheduled_tasks, update_scheduled_task

        target = f"#{msg_id}" if msg_id.startswith("sched-edit-msg-") else "#tab-body"
        task = next(
            (t for t in (load_scheduled_tasks() or []) if t.get("id") == tid), None
        )
        if task is None:
            return _err(f"Task '{ui.esc(tid)}' not found", target)
        pri = _parse_int(priority, 1, 5)
        if pri is None:
            return _err("Priority must be an integer between 1 and 5.", target)
        updates = {"content": content, "priority": pri}
        ttype = task.get("schedule_type")
        if ttype == "interval":
            iv = _parse_int(interval, 1)
            if iv is None:
                return _err("Interval must be a positive integer.", target)
            updates["interval_minutes"] = iv
        elif ttype == "cron":
            updates["schedule"] = schedule_val
        elif ttype == "once":
            updates["run_at"] = schedule_val
        result = update_scheduled_task(tid, updates)
        if result.get("ok"):
            ui.toast(sess, f"Updated '{tid}'", "success")
            return render(req, sess)
        return _err(ui.esc(result.get("error")), target)

    @rt("/services/sched/new-field")
    def sched_new_field(sched_type: str = "interval"):
        if sched_type not in ("interval", "cron", "once"):
            sched_type = "interval"
        return _sched_value_field(sched_type, None)

    @rt("/services/sched/create", methods=["post"])
    def sched_create(
        req,
        sess,
        new_id: str = "",
        sched_type: str = "interval",
        inbox_type: str = "goal",
        content: str = "",
        priority: str = "3",
        interval: str = "",
        schedule_val: str = "",
    ):
        from app.data import create_scheduled_task

        target = "#sched-create-msg"
        if not new_id or not content:
            return _err("Task ID and Content are required.", target)
        if sched_type not in ("interval", "cron", "once"):
            return _err("Invalid schedule type.", target)
        if inbox_type not in ("goal", "message"):
            return _err("Invalid inbox type.", target)
        pri = _parse_int(priority, 1, 5)
        if pri is None:
            return _err("Priority must be an integer between 1 and 5.", target)
        task_data = {
            "id": new_id.strip(),
            "schedule_type": sched_type,
            "type": inbox_type,
            "content": content,
            "enabled": True,
            "last_run": None,
            "priority": pri,
        }
        if sched_type == "interval":
            iv = _parse_int(interval, 1)
            if iv is None:
                return _err("Interval must be a positive integer.", target)
            task_data["interval_minutes"] = iv
        elif sched_type == "cron":
            task_data["schedule"] = schedule_val
        else:
            task_data["run_at"] = schedule_val
        result = create_scheduled_task(task_data)
        if result.get("ok"):
            ui.toast(sess, f"Created '{new_id}'", "success")
            return render(req, sess)
        return _err(ui.esc(result.get("error")), target)
