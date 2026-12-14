"""Feasibility gate panel - draft, review, and auto-save acceptance gates.

Gates sit with protocol generation in the wizard: every edit, add, remove,
or generated draft writes ``feasibility_facts.json`` immediately (no Save
button), exactly like the protocol draft auto-saves. The Live Run page is
reserved for run parameters.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from nicegui import run as nicegui_run
from nicegui import ui

from services.webui import i18n, icons, theme
from services.webui.components.busy import CancellableCall, busy_buttons
from services.webui.launch import save_and_apply_settings
from services.webui.state import app_state
from supervisor.core.acceptance import FIELDS, limits_from
from supervisor.utils.llm_stream import GenerationCancelled

# One in-flight draft; the Cancel button aborts it.
_draft_call = CancellableCall()

_STATUS_LABELS = {
    "open": "open — untested",
    "passing": "passing — passed before",
    "blocked": "blocked — never passed",
}


def _read_facts(workspace: Path) -> dict:
    from supervisor.protocols.feasibility_gate import default_facts_path

    path = default_facts_path(workspace)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return {}


def draft(
    workspace: Path, protocol_text: str, on_progress=None, stop_event=None,
) -> dict:
    """LLM draft of feasibility facts (runs in the io thread pool)."""
    from supervisor.protocols.feasibility_wizard import (
        FeasibilityWizard,
        collect_evidence,
    )

    wizard = FeasibilityWizard(
        model=app_state.get("supervisor_model") or "",
        api_key=app_state.get("openai_key"),
        base_url=app_state.get("base_url") or None,
    )
    return wizard.draft(
        protocol_text,
        collect_evidence(workspace),
        on_progress=on_progress,
        stop_event=stop_event,
    )


def merge_draft(drafted, old):
    # User choices, historic evidence and local checks survive redrafting.
    by_name = {r["name"].strip().casefold(): r for r in old}
    result = []
    for item in drafted:
        key = item["name"].strip().casefold()
        previous = by_name.pop(key, None)
        if previous is not None:
            result.append(previous)
        else:
            result.append({**item, "priority": "required"})
    return result + list(by_name.values())


def editor_facts(rows, notes, limits, pending, current):
    from supervisor.protocols.feasibility_gate import gates_to_facts
    facts = gates_to_facts(rows, notes) or {}
    previous = {item.get("name"): item for item in current.get("gates", []) if isinstance(item, dict)}
    for item in facts.get("gates", []):
        old = previous.get(item["name"], {})
        if old.get("definition") == item["definition"] and "fail_streak" in old:
            item["fail_streak"] = old["fail_streak"]
    if limits:
        facts["stop_limits"] = dict(limits)
        facts.setdefault("gates", [])
    hard = {g["name"] for g in facts.get("gates", []) if g.get("priority") != "desired"}
    kept = [item for item in pending if isinstance(item, dict) and item.get("gate") in hard]
    if kept:
        facts["pending_blocked"] = kept
    return facts or None


def draft_and_save(workspace: Path, protocol_text: str) -> int:
    """Draft gates and write the facts file; returns the gate count.

    ``pending_blocked`` proposals from run-end harvests are preserved: they
    are operator decisions, not transcription output.
    """
    from supervisor.protocols.feasibility_gate import (
        default_facts_path,
        write_feasibility_facts,
    )
    from supervisor.protocols.feasibility_wizard import facts_to_gate_rows

    rows = facts_to_gate_rows(draft(workspace, protocol_text))
    if not rows:
        return 0
    current = _read_facts(workspace)
    rows = merge_draft(rows, facts_to_gate_rows(current))
    facts = editor_facts(rows, current.get("notes", ""), limits_from(current),
                         current.get("pending_blocked") or [], current)
    write_feasibility_facts(facts, default_facts_path(workspace))
    return len(rows)


def render(workspace: Path, protocol_text: str | Callable[[], str] = "") -> None:
    """Gate editor bound to *workspace*; every change auto-saves.

    ``protocol_text`` may be a callable so the draft button always derives
    from the live protocol editor, not a stale render-time capture.
    """
    from supervisor.protocols.feasibility_gate import (
        check_feasibility,
        default_facts_path,
        gates_to_facts,
        parse_gates,
        write_feasibility_facts,
    )
    from supervisor.protocols.feasibility_wizard import (
        count_target_gates,
        facts_to_gate_rows,
        legacy_facts_to_gate_rows,
        workspace_sources,
    )
    from supervisor.protocols.gate_rubric import validate_refs

    def _current_text() -> str:
        if callable(protocol_text):
            return str(protocol_text() or "").strip()
        return str(protocol_text or "").strip()

    current = _read_facts(workspace)
    limits = limits_from(current)
    zh = i18n.current() == "zh"
    legacy_file = bool(current) and "gates" not in current and not limits
    rows: list[dict] = (
        legacy_facts_to_gate_rows(current)
        if legacy_file
        else facts_to_gate_rows(current)
    )
    pending: list[dict] = [
        item for item in (current.get("pending_blocked") or [])
        if isinstance(item, dict) and item.get("gate")
    ]

    sources = workspace_sources(workspace)
    draft_text = _current_text()
    target_gates = count_target_gates(draft_text) if draft_text else sources["target_gates"]

    from services.webui.ui_state import state_expansion

    gate_exp = state_expansion(
        "feasibility.gates",
        i18n.t("Feasibility gates"),
        icon=icons.SECTION_GATES,
        # Proposals need attention: open on the first render that has them.
        # Afterwards the operator's toggle wins (the panel is inside a
        # @ui.refreshable section, so a rebuild must not fold it).
        default=bool(pending),
    ).classes("sop-fold").props('id="acceptance"')
    with gate_exp:
        ui.label("修改自动保存。必须完成的项目需要本轮证据。期望达到的项目只记录结果与差距，不影响通过。" if zh else
                 "Required items need current evidence. Desired items only inform the report.").classes("sop-hint")
        ui.label("例如，把「交付测试报告」列为必须完成，把「覆盖率达到 90%」列为期望。请勿同时把期望写成任务说明里的硬性目标。" if zh else
                 "Keep optional targets out of mandatory protocol requirements.").classes("sop-hint")

        if draft_text:
            gate_note = (
                i18n.tr(
                    "protocol draft — {n} numbered TARGET item(s)",
                    n=target_gates,
                )
                if target_gates
                else i18n.t("protocol draft (no numbered TARGET items detected)")
            )
        elif sources["protocol_found"]:
            gate_note = (
                i18n.tr(
                    "protocol.md — {n} numbered TARGET item(s)", n=target_gates,
                )
                if target_gates
                else i18n.t("protocol.md (no numbered TARGET items detected)")
            )
        else:
            gate_note = i18n.t("no protocol.md in this workspace yet")
        artifact_note = (
            ", ".join(sources["artifacts"])
            if sources["artifacts"]
            else i18n.t("no prior-attempt artifacts")
        )
        ui.label(
            i18n.tr(
                "In {workspace}: {gate}; prior-attempt evidence: {artifacts}.",
                workspace=workspace.name, gate=gate_note,
                artifacts=artifact_note,
            ),
        ).classes("sop-hint mono")

        drift = validate_refs(
            parse_gates(gates_to_facts(rows) or {}) or (),
            target_gates,
        )
        if drift:
            ui.label(
                i18n.tr(
                    "Protocol changed since these gates were saved: "
                    "{drift} — regenerate or fix the refs.",
                    drift="; ".join(drift),
                ),
            ).classes("sop-hint sop-tone-warn")

        pending_container = ui.column().classes("w-full gap-1")

        def _rebuild_pending() -> None:
            pending_container.clear()
            with pending_container:
                for entry in list(pending):
                    name = str(entry.get("gate", ""))
                    streak = entry.get("streak", "?")
                    with ui.row().classes("w-full items-center gap-2 flex-nowrap"):
                        ui.label(
                            i18n.tr(
                                "{name} failed {n} consecutive run(s) — "
                                "mark it blocked?",
                                name=name, n=streak,
                            ),
                        ).classes("sop-meta grow sop-tone-warn")

                        def _accept(_e, e_entry=entry, e_name=name) -> None:
                            for row in rows:
                                if row.get("name") == e_name:
                                    row["status"] = "blocked"
                                    row["evidence"] = str(
                                        e_entry.get("evidence", ""),
                                    ) or row.get("evidence", "")
                            pending.remove(e_entry)
                            _rebuild_pending()
                            _rebuild_rows()
                            _refresh_verdict()
                            _persist()

                        def _dismiss(_e, e_entry=entry) -> None:
                            pending.remove(e_entry)
                            _rebuild_pending()
                            _persist()

                        ui.button(
                            i18n.t("Mark blocked"), on_click=_accept,
                        ).props(
                            "dense outline color=warning",
                        )
                        ui.button(
                            i18n.t("Dismiss"), on_click=_dismiss,
                        ).props(
                            "flat dense",
                        )

        saved_label = ui.label("").classes("sop-hint")

        def _persist() -> None:
            names = [str(r.get("name", "")).strip().casefold() for r in rows]
            if any(not n for n in names) or len(names) != len(set(names)):
                saved_label.set_text("请填写不重复的名称，当前修改尚未保存。" if zh else "Unsaved: enter distinct nonempty names.")
                return
            facts = editor_facts(rows, notes.value, limits, pending, current)
            write_feasibility_facts(facts, default_facts_path(workspace))
            stamp = time.strftime("%H:%M:%S")
            saved_label.set_text(
                i18n.t("auto-saved (no gates — file cleared)")
                if facts is None
                else i18n.tr(
                    "auto-saved · {n} gate(s) · {time}",
                    n=len(facts["gates"]), time=stamp,
                ),
            )

        def _refresh_verdict() -> None:
            assessment = check_feasibility(gates_to_facts(rows, notes.value))
            hard = assessment.required_gates or 0
            soft = sum(1 for r in rows if r.get("priority") == "desired" and r.get("name"))
            n = len(assessment.blocked_gates)
            title = f"验收标准　必须 {hard} · 期望 {soft} · 停止条件 {len(limits)}" if zh else f"Acceptance criteria · {hard} required · {soft} desired · {len(limits)} limits"
            gate_exp.set_text(title)
            verdict_label.set_text(("受阻的必达项：" if zh else "Blocked: ") + "、".join(assessment.blocked_gates)
                                   if n else ("历史状态只供参考，本轮会重新验收。" if zh else "Prior results are not proof of current success."))
            verdict_label.style("color:var(--sop-warn)" if n else "color:var(--sop-text-3)")

        def _edit(row: dict, key: str):
            def _handle(e) -> None:
                row[key] = e.value
                if key == "priority" and e.value == "desired":
                    pending[:] = [v for v in pending if v.get("gate") != row.get("name")]
                    _rebuild_pending()
                _refresh_verdict()
                _persist()

            return _handle

        def _rebuild_rows() -> None:
            rows_container.clear()
            with rows_container:
                if not rows:
                    ui.label(
                        i18n.t(
                            "No gates yet — add one manually or draft them "
                            "from the protocol.",
                        ),
                    ).classes("sop-hint")
                for index, row in enumerate(rows):
                    with ui.row().classes(
                        "w-full gap-2 items-center flex-wrap "
                        "py-1 border-b border-[var(--sop-line)]",
                    ):
                        ui.select({"required": "必须完成" if zh else "Required",
                                   "desired": "期望达到" if zh else "Desired"},
                                  value=row.get("priority", "required"),
                                  on_change=_edit(row, "priority")).classes("w-32").props("dense")
                        ui.input(
                            i18n.t("gate name"),
                            value=row.get("name", ""),
                            on_change=_edit(row, "name"),
                        ).classes("w-44 mono shrink-0").props("dense")
                        ui.textarea(
                            i18n.t("pass condition"),
                            value=row.get("definition", ""),
                            on_change=_edit(row, "definition"),
                        ).classes("grow min-w-40").props(
                            "dense autogrow",
                        ).style("min-height: 2.3rem")
                        ui.select(
                            {key: i18n.t(label) for key, label in _STATUS_LABELS.items()},
                            value=row.get("status", "open"),
                            on_change=_edit(row, "status"),
                        ).classes("w-56 shrink-0").props("dense")
                        check = row.get("check")
                        if isinstance(check, dict) and check.get("kind"):
                            ui.chip(
                                str(check.get("kind")),
                            ).props("dense square outline").tooltip(
                                i18n.tr(
                                    "Machine-checked gate (deterministic; the "
                                    "judge is never asked): {check}",
                                    check=json.dumps(check, ensure_ascii=False),
                                ),
                            )

                        def _remove(_e, r_index=index) -> None:
                            rows.pop(r_index)
                            _rebuild_rows()
                            _refresh_verdict()
                            _persist()

                        theme.icon_button(
                            icons.DELETE,
                            "Remove this gate",
                            on_click=_remove,
                        )

        rows_container = ui.column().classes("w-full gap-2")
        _rebuild_rows()
        _rebuild_pending()

        def _add_row(priority="required") -> None:
            rows.append(
                {"name": "", "definition": "", "status": "open", "evidence": "", "priority": priority},
            )
            _rebuild_rows()
            _refresh_verdict()
            _persist()

        with ui.row().classes("gap-3"):
            ui.button("添加必达项" if zh else "Add required", on_click=lambda: _add_row("required")).props("dense outline")
            ui.button("添加期望项" if zh else "Add desired", on_click=lambda: _add_row("desired")).props("dense outline")

        verdict_label = ui.label("").classes("sop-meta mono")
        notes = ui.input(
            i18n.t("Overall notes (optional)"), value=str(current.get("notes", "")),
        ).classes("w-full")

        def _notes_changed(e) -> None:
            _refresh_verdict()
            _persist()

        def set_limit(key, value):
            amount = int(value or 0)
            if amount > 0:
                limits[key] = amount
            else:
                limits.pop(key, None)
            _persist()
            _refresh_verdict()

        ui.label("停止条件" if zh else "Stop conditions").classes("sop-h2")
        ui.label("0 表示不限。每个任务独立计数，先到上限就不再开始下一步，保留已有结果并生成总结。正在进行的调用不会被强制中断。" if zh else
                 "Zero means unlimited. Stop at the next safe boundary when any limit is reached.").classes("sop-hint")
        with ui.row().classes("w-full gap-4 flex-wrap"):
            for key, label in FIELDS.items():
                ui.number(label if zh else key.title(), value=limits.get(key, 0), min=0, step=1, precision=0,
                          on_change=lambda e, k=key: set_limit(k, e.value)).classes("w-44")
        ui.label("执行轮数含重启和重试，不含计划轮。评审请求含计划评审、格式修复和重试，不含执行模型内部调用。修改从下次启动生效。" if zh else
                 "Build turns include restarts. Review calls include planning and retries, not agent internals. Applies on next launch.").classes("sop-hint")
        notes.on_value_change(_notes_changed)
        _refresh_verdict()

        gen_status = ui.label("").classes("sop-hint")

        def _cancel_draft() -> None:
            _draft_call.cancel(
                gen_status, message=i18n.t("Cancelling draft…"),
            )

        async def _generate() -> None:
            text = _current_text()
            if not text:
                from supervisor.protocols.protocol import (
                    read_protocol_text,
                    resolve_protocol_path,
                )

                text = read_protocol_text(resolve_protocol_path(workspace))
            if not text.strip():
                gen_status.set_text(
                    i18n.t(
                        "No protocol yet — refine one above; nothing to derive "
                        "gates from.",
                    ),
                )
                return
            save_and_apply_settings()
            started = time.monotonic()

            def _on_progress(content_chars: int, reasoning_chars: int, _chunks: int) -> None:
                elapsed = time.monotonic() - started
                if reasoning_chars and not content_chars:
                    gen_status.set_text(
                        i18n.tr(
                            "Thinking… {n} reasoning chars ({elapsed}s) — "
                            "Cancel if this drags",
                            n=f"{reasoning_chars:,}", elapsed=f"{elapsed:.0f}",
                        ),
                    )
                elif content_chars:
                    gen_status.set_text(
                        i18n.tr(
                            "Writing… {n} chars ({elapsed}s)",
                            n=f"{content_chars:,}", elapsed=f"{elapsed:.0f}",
                        ),
                    )

            gen_status.set_text(
                i18n.t("Drafting gates from the protocol (LLM)…"),
            )
            stop_event = _draft_call.begin()
            cancel_button.set_visibility(True)
            try:
                async with busy_buttons(gen_button):
                    try:
                        facts = await nicegui_run.io_bound(
                            draft,
                            workspace,
                            text,
                            on_progress=_on_progress,
                            stop_event=stop_event,
                        )
                    except GenerationCancelled:
                        gen_status.set_text(i18n.t("Draft cancelled."))
                        return
                    except Exception as exc:  # noqa: BLE001 — surface, keep rows
                        gen_status.set_text(
                            i18n.tr("Draft failed: {error}", error=str(exc)[:200]),
                        )
                        return
                    drafted = facts_to_gate_rows(facts)
                    if not drafted:
                        gen_status.set_text(
                            i18n.t("Draft contained no gates — nothing filled."),
                        )
                        return
                    rows[:] = merge_draft(drafted, rows)
                    _rebuild_rows()
                    _refresh_verdict()
                    _persist()
                    blocked = sum(1 for row in rows if row["status"] == "blocked")
                    gen_status.set_text(
                        i18n.tr(
                            "Drafted {n} gate(s) ({blocked} blocked) — "
                            "auto-saved; edit freely.",
                            n=len(rows), blocked=blocked,
                        ),
                    )
            # ``_persist`` writes the facts file; an OSError there (read-only
            # dir, locked file) used to escape into NiceGUI's async task, which
            # only logs to stderr — the operator saw a button that did nothing
            # after the rows were already redrawn.
            except Exception as exc:  # noqa: BLE001 — must never be silent
                gen_status.set_text(
                    i18n.tr(
                        "Draft failed: {error}",
                        error=f"{type(exc).__name__}: {str(exc)[:200]}",
                    ),
                )
            finally:
                _draft_call.end()
                cancel_button.set_visibility(False)

        with ui.row().classes("gap-3"):
            gen_button = ui.button(
                i18n.t("Draft gates from protocol (LLM)"), on_click=_generate,
            ).props("dense outline").tooltip(
                i18n.t(
                    "The supervisor model transcribes one gate per TARGET "
                    "item, with statuses only where prior-attempt artifacts "
                    "evidence them; it never invents results.",
                ),
            )
            cancel_button = ui.button(
                i18n.t("Cancel"), on_click=_cancel_draft,
            ).props("dense outline color=red")
            cancel_button.set_visibility(False)
