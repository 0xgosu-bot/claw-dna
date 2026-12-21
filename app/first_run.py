"""First-run setup screen — shown instead of the portal while state.cycle_number == 0.

The user enters a first goal and a working timezone (and/or uploads an
``agent_full_backup_*.zip`` to migrate from another agent container); submitting
writes the goal, saves the timezone (and the backup path) to portal config and
triggers the bootstrap heartbeat. Once
the goal exists the screen switches to a "bootstrapping" notice that polls until
the agent has completed its first cycle, then reloads into the full portal.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import available_timezones

from fasthtml.common import Div, Form, Input, Label, P

from app import ui
from app.data.portal_config import load_portal_config
from app.data.workspace_data import BACKUP_NAME_PATTERN, save_migration_backup
from app.data import (
    load_goals,
    load_state,
    save_portal_config,
    trigger_bootstrap_heartbeat,
    write_first_goal,
)


def _goal_text(goals: list) -> str:
    if not goals:
        return ""
    g = goals[0]
    return g.get("goal") or g.get("content", "") or ""


def _bootstrapping(goal_text: str):
    # An in-flight migration gets its own framing (the goal is then just
    # "migrate from <zip>" or a post-migration instruction).
    migration_path = str(load_portal_config().get("bootstrap_backup_path") or "")
    if migration_path:
        head = (
            ui.success("Backup uploaded. The agent is migrating…"),
            ui.write(f"**Restoring from:** `{migration_path}`"),
            ui.info(
                "The agent is unpacking and applying the backup. "
                "This page will update automatically when migration completes."
            ),
        )
    else:
        head = (
            ui.success("Goal saved. The agent is bootstrapping..."),
            ui.write(f"**Your goal:** {goal_text}") if goal_text else "",
            ui.info(
                "The agent is reading your goal and initialising. "
                "This page will update automatically when it is ready."
            ),
        )
    return Div(
        *head,
        P("To start the automatic heartbeat, run from your terminal:"),
        ui.code("./orchestrator.sh", "bash"),
        ui.caption("Auto-refresh every 60 seconds."),
        # Poll; once the first cycle has run, first-run/poll returns HX-Refresh.
        Div(hx_get="first-run/poll", hx_trigger="every 60s", hx_swap="none"),
        id="first-run",
    )


def _form(error: str | None = None, goal: str = "", tz: str = "UTC"):
    tz_list = sorted(available_timezones())
    return Div(
        P(
            "Tell the agent what you would like it to work on. It will bootstrap "
            "itself with your goal in mind and may customise its interface accordingly."
        ),
        ui.caption(
            "Migrating from another agent container? Skip the goal and upload your "
            "`agent_full_backup_*.zip` instead — the agent will restore from it on "
            "its first cycle."
        ),
        ui.error(error) if error else "",
        Form(
            ui.text_area(
                "Your first goal (optional if uploading a backup)",
                "first_goal",
                value=goal,
                placeholder="e.g. Monitor my stock portfolio, Help me learn Python, Build a web scraper…",
                height=150,
            ),
            ui.selectbox(
                "Your working timezone",
                "tz",
                tz_list,
                value=tz if tz in tz_list else "UTC",
                help="The agent will use this to show dates/times in your local timezone.",
            ),
            Div(
                Label("Migrate from an existing agent backup (optional)"),
                Input(type="file", name="backup", accept=".zip"),
                ui.caption(
                    f"An `{BACKUP_NAME_PATTERN}` produced by the "
                    "`full-backup-and-migrate` skill on another container. When "
                    "provided, the agent restores from this backup instead of "
                    "bootstrapping toward a new goal."
                ),
            ),
            ui.submit("Start Agent", kind="primary"),
            hx_post="first-run/start",
            hx_encoding="multipart/form-data",
            hx_target="#first-run",
            hx_swap="outerHTML",
            hx_disabled_elt="find button",
            cls="ui-form",
        ),
        id="first-run",
    )


def render(req, sess):
    goals = load_goals() or []
    st_ = ui.state(sess)
    if st_.get("bootstrap_triggered") or goals:
        body = _bootstrapping(_goal_text(goals) or st_.get("first_goal", ""))
    else:
        body = _form()
    return ui.section("Welcome — First Run Setup", body)


def register(rt):
    @rt("/first-run/start", methods=["post"])
    async def post_start(req, sess):
        form = await req.form()
        tz = str(form.get("tz") or "") or "UTC"
        goal = str(form.get("first_goal") or "").strip()
        backup = form.get("backup")
        has_backup = bool(getattr(backup, "filename", None))
        if not goal and not has_backup:
            return _form(
                "Please enter a goal, or upload a backup zip to migrate from "
                "another container.",
                tz=tz,
            )
        backup_path = None
        if has_backup:
            try:
                backup_path = save_migration_backup(backup.filename, backup.file)
            except ValueError as e:
                return _form(str(e), goal, tz)
            if not goal:
                goal = f"Migrate agent state from uploaded backup: {backup.filename}"
        write_first_goal(goal, datetime.now(timezone.utc).isoformat())
        save_portal_config("timezone", tz)
        if backup_path:
            save_portal_config("bootstrap_backup_path", backup_path)
        result = trigger_bootstrap_heartbeat()
        if not result.get("ok"):
            return _form(f"Failed to start agent: {result.get('error')}", goal, tz)
        st_ = ui.state(sess)
        st_["bootstrap_triggered"] = True
        st_["first_goal"] = goal
        return _bootstrapping(goal)

    @rt("/first-run/poll")
    def get_poll():
        from starlette.responses import Response

        state = load_state() or {}
        if (state.get("cycle_number", 0) or 0) > 0:
            return Response("", headers={"HX-Refresh": "true"})
        return Response("")
