"""Live Run page: protocol readiness, launch form, board, live job screen."""

from __future__ import annotations

from pathlib import Path

from nicegui import run as nicegui_run
from nicegui import ui

from services.webui import i18n, icons, theme
from services.webui.batch_launch import batch_launch_failure_message
from services.webui.components.board import JobBoard
from services.webui.components.busy import busy_buttons
from services.webui.components.hownow import HowNowPanel
from services.webui.jobs import get_job_manager, sync_max_parallel_jobs
from services.webui.launch import (
    launch_job,
    render_live_screen,
    require_workspace,
    save_and_apply_settings,
)
from services.webui.layout import active_jobs
from services.webui.preflight import hard_blockers
from services.webui.state import app_state


def _has_protocol(workspace: Path) -> bool:
    """True when a protocol file actually resolves in this workspace."""
    from supervisor.protocols.protocol import resolve_protocol_path

    return resolve_protocol_path(workspace).is_file()


def _render_readiness(workspace: Path, *, ready: bool | None = None) -> bool:
    """Protocol readiness strip; returns True when a protocol file exists.

    ``ready`` is passed in when the caller already resolved it, so the page
    and the launch gate can never disagree about the same filesystem fact.

    The strip says nothing when the protocol is there: the launch panel's own
    subtitle already names it, and a permanent green banner on a healthy page
    is noise. It exists to explain a blocker.
    """
    from supervisor.protocols.protocol import resolve_protocol_path

    if ready is None:
        ready = _has_protocol(workspace)
    if ready:
        return True

    proto_path = resolve_protocol_path(workspace)

    def _go() -> None:
        theme.outline_button(
            "Open Protocol Wizard",
            on_click=lambda: ui.navigate.to("/wizard#protocol"),
        )

    theme.notice(
        "bad",
        i18n.tr(
            "No {name} in {workspace} — Live Run would have nothing to execute.",
            name=proto_path.name,
            workspace=workspace.name,
        ),
        action=_go,
    )
    return False


def _launch_run(
    workspace: Path, plan_rounds: int, occam: bool, skills: bool,
) -> str:
    from supervisor.protocols.protocol import resolve_protocol_path

    return launch_job(
        "run",
        workspace,
        protocol_name=resolve_protocol_path(workspace).name,
        plan_mode_rounds=plan_rounds,
        enable_occam_razor=occam,
        enable_supervisor_skills=skills,
    )


def _render_launch_form(
    workspace: Path,
    *,
    locked: bool = False,
    missing: list[str] | None = None,
) -> None:
    """Launch controls: parameters left, the single action right."""
    missing = list(missing or [])
    with theme.panel(
        "Start a task",
        icon=icons.SECTION_START,
        subtitle=i18n.tr(
            "Protocol: {name} · one job per launch", name=workspace.name,
        ),
    ):
        if locked:
            # The lock covers LAUNCHING only. The rest of the page (board,
            # history, live screens) stays usable: a locked user still needs
            # to reopen yesterday's run and read what happened.
            #
            # No CTA here on purpose: the readiness strip above already owns
            # the one "Open Protocol Wizard" button. Two identical CTAs for two
            # different causes was the thing that made this screen unreadable.
            theme.notice(
                "warn",
                i18n.tr(
                    "Launch is locked: {missing}. Browsing and opening "
                    "finished tasks below is unaffected.",
                    missing=" and ".join(
                        missing or [i18n.t("requirements are not met")],
                    ),
                ),
            )
        with ui.expansion("计划、评审和并行设置" if i18n.current() == "zh" else "Run options").classes("w-full"):
            with ui.row().classes("sop-row"):
                plan_rounds = ui.number(
                    i18n.t("Plan mode rounds"),
                    value=int(app_state.get("plan_mode_rounds", 1)),
                    min=0,
                    max=10,
                    on_change=lambda _e: _update_summary(),
                ).classes("w-44")
                occam = ui.switch(
                    i18n.t("Occam Razor"),
                    value=bool(app_state.get("enable_occam_razor")),
                    on_change=lambda _e: _update_summary(),
                )
                skills = ui.switch(
                    i18n.t("Supervisor skills"),
                    value=bool(app_state.get("enable_supervisor_skills")),
                    on_change=lambda _e: _update_summary(),
                ).tooltip(
                    "Show the supervisor a skill catalog it may load on demand "
                    "(LOAD_SKILL); judge-context only.",
                )
            with ui.row().classes("sop-row"):
                replicas = ui.number(
                    i18n.t("Parallel instances"),
                    value=1,
                    min=1,
                    max=16,
                    on_change=lambda _e: _update_summary(),
                ).classes("w-44").tooltip(
                    ">1 clones this workspace N times (one isolated study per "
                    "copy) and launches them as one batch.",
                )
                init_mode = ui.select(
                    {"copy": i18n.t("Copy workspace (artifacts excluded)"),
                     "protocol": i18n.t("protocol.md only")},
                    value="copy",
                    label=i18n.t("Replica init"),
                    on_change=lambda _e: _update_summary(),
                ).tooltip(
                    i18n.t("How each parallel instance's workspace is seeded."),
                ).classes("w-72")

        def _update_summary() -> None:
            count = int(replicas.value or 1)
            bits = [
                i18n.tr("{n} instance(s)", n=count),
                i18n.tr("plan rounds {n}", n=int(plan_rounds.value or 0)),
                i18n.tr("occam {state}", state=i18n.t(
                    "on" if occam.value else "off",
                )),
                i18n.tr("skills {state}", state=i18n.t(
                    "on" if skills.value else "off",
                )),
            ]
            if count > 1:
                bits.append(i18n.tr("init: {mode}", mode=init_mode.value))
            summary.set_text(" · ".join(bits))

        async def _launch() -> None:
            # Disabling is brief here — the enqueue is fast — but it stops a
            # rapid double click from launching the same task twice before
            # the browser leaves the page.
            async with busy_buttons(launch_button):
                count = int(replicas.value or 1)
                try:
                    if count > 1:
                        from services.webui.batch_launch import launch_study_batch

                        save_and_apply_settings()
                        sync_max_parallel_jobs()
                        _batch_id, job_ids, _cfgs = launch_study_batch(
                            app_state.as_mapping(),
                            get_job_manager(),
                            workspace,
                            count,
                            init_mode=str(init_mode.value or "copy"),
                            plan_mode_rounds=int(plan_rounds.value or 0),
                            enable_occam_razor=bool(occam.value),
                            enable_supervisor_skills=bool(skills.value),
                        )
                        ui.notify(
                            i18n.tr(
                                "Batch launched: {n} instance(s)",
                                n=len(job_ids),
                            ),
                        )
                        target = f"/run/{job_ids[0]}"
                    else:
                        job_id = _launch_run(
                            workspace,
                            int(plan_rounds.value or 0),
                            bool(occam.value),
                            bool(skills.value),
                        )
                        target = f"/run/{job_id}"
                # BOTH branches need this, not just the batch one. Every way a
                # launch fails is a filesystem/settings failure (``shutil.Error``
                # on a file a running tool holds open, ``OSError`` writing the
                # job store, ``KeyError`` on a missing setting), never a
                # ValueError. Uncaught, they vanish into NiceGUI's async task
                # (its default handler only writes stderr, which the browser
                # never sees) while busy_buttons' finally re-enables the button -
                # the operator sees a Launch click that "does nothing".
                except Exception as exc:  # noqa: BLE001 - must never be silent
                    ui.notify(
                        batch_launch_failure_message(exc),
                        type="negative",
                    )
                    return
                ui.navigate.to(target)

        with ui.row().classes("w-full items-end gap-4 flex-wrap"):
            summary = ui.label("").classes("sop-meta mono grow")
            with ui.column().classes("items-end gap-1"):
                launch_button = ui.button(
                    i18n.t("Launch"), on_click=_launch,
                ).props(
                    "color=primary",
                ).classes("px-6")
                if locked:
                    launch_button.set_enabled(False)
                    ui.link(i18n.t("Open Protocol Wizard"), "/wizard#connectivity" if not app_state.tests_ok() else "/wizard")
        _update_summary()


def _has_running_job() -> bool:
    """Any live work in the store: running or queued for a slot."""
    return bool(active_jobs(get_job_manager()))


async def render(job_id: str = "") -> None:
    manager = get_job_manager()
    if job_id:
        # Viewing an existing job must never depend on the CURRENT workspace
        # resolving: history is history. (The live screen reads the folder
        # from the job record, not from the settings.)
        render_live_screen(
            manager,
            job_id,
            job_type="run",
            base_path="/run",
            not_found_label=i18n.tr("Run job {id} not found.", id=job_id),
        )
        return

    workspace = require_workspace()
    if workspace is None:
        # No workspace means no launch — but the board is still the record of
        # what already ran, so it stays on the page instead of a dead end.
        theme.section_head("Task Board", icon=icons.SECTION_BOARD)
        JobBoard(manager, "run")
        return

    # The lock gates LAUNCHING, never VIEWING: the board and every live screen
    # stay reachable so a half-configured machine can still read its own
    # history.
    #
    # One source of truth (preflight) instead of a hand-rolled flag: the old
    # `locked = not tests_ok()` ignored a missing protocol entirely, so the
    # button stayed bright and the job failed on the worker side.
    has_running = await nicegui_run.io_bound(_has_running_job)
    proto_ok = _has_protocol(workspace)
    blocked = hard_blockers(workspace, forgive_probes=has_running)
    from supervisor.core.workspace_preflight import inspect_workspace
    from supervisor.protocols.protocol import resolve_protocol_path

    check = inspect_workspace(workspace, resolve_protocol_path(workspace),
                        app_state.get("feasibility_facts_path", ""))
    missing = [blocker.label for blocker in blocked] + check.errors
    locked = bool(missing)

    theme.page_header("Live Run")
    from services.webui.pages.home import closed_workspace
    if closed_workspace(workspace):
        ui.label("此工作区已结项，仅供复核。新任务请先切换工作区。" if i18n.current()=="zh"
                 else "Review only. Switch workspace for new research.").classes("desk-warn closed-note")
    from supervisor.core.acceptance import FIELDS, limits_from
    from supervisor.protocols.feasibility_gate import (
        default_facts_path,
        load_feasibility_facts,
        parse_gates,
    )
    custom_path = app_state.get("feasibility_facts_path")
    facts = load_feasibility_facts(Path(custom_path) if custom_path else default_facts_path(workspace)) or {}
    gates = parse_gates(facts)
    limits = limits_from(facts)
    if (gates or limits) and i18n.current() == "zh":
        required = sum(g.priority == "required" for g in gates)
        caps = "、".join(f"{FIELDS[k]} {v}" for k, v in limits.items()) or "未设额外上限"
        with ui.row().classes("items-center gap-3"):
            ui.link("验收标准", "/wizard#acceptance")
            ui.label(f"必须完成 {required} 项 · 期望达到 {len(gates)-required} 项 · {caps}")
    if not proto_ok:
        _render_readiness(workspace, ready=False)
    with ui.expansion("环境检查和重试规则" if i18n.current()=="zh" else "Preflight and retry policy",
                      value=bool(check.errors)).classes("w-full desk-help"):
        ui.label("评审超时、断线、限流或服务端故障时自动重试 6 次，等待期间可取消。")
        for key, role in (("supervisor_model", "监管"), ("opencode_model", "执行")):
            model = app_state.get(key)
            if model and model == app_state.get(key + "_backup"):
                ui.label(f"{role}主备模型同名，请核对是否共用同一服务。").classes("text-amber-400")
        if check.notes:
            ui.label("多个副本可能共享外部目录。请避免同时修改同一文件。").classes("text-amber-400")
        for note in check.notes:
            ui.label(note).classes("text-sm")
        for error in check.errors:
            ui.label(error).classes("text-red-400")
    # Launch parameters first, then the on-demand sweep, then the board.
    _render_launch_form(workspace, locked=locked, missing=missing)
    with ui.expansion("手动巡检和上次巡检结果" if i18n.current()=="zh" else "Session inspection").classes("w-full desk-help"):
        HowNowPanel()

    # The board's "Auto-refresh" switch owns the cadence; this states it, and
    # it is the only place on the page that does.
    theme.section_head(
        "Task Board",
        icon=icons.SECTION_BOARD,
        hint="live · 1.5 s refresh",
    )
    JobBoard(manager, "run")
