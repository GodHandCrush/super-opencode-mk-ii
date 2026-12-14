"""Landing page for everyday use. No writes or model requests."""
from datetime import datetime
from pathlib import Path

from nicegui import run as nicegui_run
from nicegui import ui

from services.webui import i18n, layout
from services.webui.state import app_state
from supervisor.protocols.protocol import resolve_protocol_path


def closed_workspace(ws):
    if not ws:
        return False
    try:
        with (Path(ws) / "AGENTS.md").open(encoding="utf-8-sig") as f:
            return "任务已结项：只读" in f.read(600)
    except (OSError, UnicodeError):
        return False


def render(manager):
    # Old bookmarks and preflight links used root-level fragments.
    ui.run_javascript("""
        if (/^#(configuration|connectivity|protocol|access|handoff)$/.test(location.hash))
            location.replace('/wizard' + location.hash)
    """)
    zh = i18n.current() == "zh"
    def t(cn, en):
        return cn if zh else en

    raw = app_state.get("workspace")
    ws = Path(raw) if raw and Path(raw).is_dir() else None
    closed = closed_workspace(ws)
    ready = ws and resolve_protocol_path(ws).is_file()
    steps = [
        (not ws or closed, "configuration", t("选择工作区", "Choose workspace")),
        (not ready, "protocol", t("写任务说明", "Write brief")),
        (not app_state.tests_ok(), "connectivity", t("检查模型连接", "Test connections")),
    ]
    target, label = next((("/wizard#" + key, title) for needed, key, title in steps if needed),
                         ("/run", t("查看启动选项", "Review launch")))
    with ui.column().classes("desk"):
        with ui.row().classes("items-center w-full gap-4"):
            ui.html('<h1 class="sop-h1">' + t("我的任务", "Tasks") + '</h1>')
            ui.space()
            ui.link(label, target).classes("desk-action")
        with ui.column().classes("desk-sheet"):
            ui.label(str(ws) if ws else t("尚未选择工作区", "No workspace")).classes("desk-path")
            if closed:
                ui.label(t("这个项目已结项，只允许复核。开始新任务时，请切换到另一个已有的工作目录。",
                           "Review only. Select a different folder for new research.")).classes("desk-warn")
            elif not ready:
                ui.label(t("先选一个已有目录，再写明参考资料、预期成果和禁止改动的内容。",
                           "Choose an existing folder, then describe sources, goals and restrictions."))
            else:
                ui.label(t("启动时会读取已保存的任务说明。请先确认任务目标和文件权限。",
                           "Review the saved brief and file permissions before launch."))
            with ui.row().classes("desk-links"):
                for key, title in [("protocol", t("任务说明", "Brief")),
                                   ("acceptance", t("验收标准", "Acceptance")),
                                   ("access", t("文件权限", "Permissions")),
                                   ("connectivity", t("模型测试", "Connections"))]:
                    ui.link(title, "/wizard#" + key)
        with ui.column().classes("desk-sheet"):
            with ui.row().classes("items-center w-full"):
                ui.label(t("最近任务", "Recent runs")).classes("desk-title")
                ui.space()
                ui.link(t("全部记录", "All runs"), "/run")
            states = {"RUNNING":"运行中", "PENDING":"排队中", "SUCCESS":"已完成", "BLOCKED":"受阻",
                      "STOPPING":"停止中", "FAILED":"出错", "CANCELLED":"已取消", "ABANDONED":"已中断"}
            @ui.refreshable
            def recent(snapshot):
                rows = [(jid, row) for jid, row in snapshot.items()
                        if row.get("type") == "run"]
                rows.sort(key=lambda pair: (pair[1].get("state") in ("RUNNING","STOPPING","PENDING"),
                                             pair[1].get("updated_at") or 0), reverse=True)
                if not rows:
                    ui.label(t("还没有运行记录。", "No runs yet."))
                for jid, row in rows[:5]:
                    state = row.get("state") or "?"
                    path = (row.get("config") or {}).get("workspace") or ""
                    date = datetime.fromtimestamp(row.get("updated_at") or 0).strftime("%m/%d  %H:%M")
                    with ui.link(target=f"/run/{jid}").classes("desk-row"):
                        ui.label(Path(path).name or jid).classes("truncate").tooltip(path)
                        ui.label(jid.removeprefix("run_")).classes("desk-id")
                        ui.label(date).classes("desk-date")
                        ui.label(("已到限" if zh else "Limit") if row.get("limit_reason") else (states.get(state,state) if zh else state)).classes("desk-state st-"+state)
            with ui.column().classes("w-full gap-0"):
                recent(layout._store_snapshot(manager))

                async def refresh_recent():
                    snapshot = await nicegui_run.io_bound(layout._store_snapshot, manager)
                    if snapshot is not None:
                        recent.refresh(snapshot)
                ui.timer(10, refresh_recent)
            ui.label(t("点任务名查看报告和日志。受阻时先看缺少的条件，出错时查看最后一条错误。",
                       "Open a run to read its report and logs.")).classes("sop-hint")
        with ui.expansion(t("第一次使用", "Getting started")).classes("w-full desk-help"):
            for line in ([ "1　任务设置　选择工作目录，点击「运行测试」检查执行和评审模型。",
                           "2　任务说明　填写背景、目标和限制，保存后核对文件权限。外部白名单目录只读。",
                           "3　运行记录　确认工作区，再点「启动」。单次任务保留 1 个实例即可。",
                           "4　整理结果　选中多次任务，汇总报告和文件。只看一次结果可直接点任务名。" ]
                         if zh else ["Set a workspace, test models, save the brief and check access.",
                                     "Launch from Runs. Open a run for logs or collect several reports in Results."]):
                ui.label(line)
