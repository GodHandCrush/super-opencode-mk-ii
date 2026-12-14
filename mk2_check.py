"""Read-only operator check. No task launch, network probe or credential output."""
import argparse
import json
from collections import Counter
from pathlib import Path

from services.config.settings import load_settings
from supervisor.core.workspace_preflight import inspect_workspace
from supervisor.protocols.protocol import resolve_protocol_path


def main():
    parser = argparse.ArgumentParser(description="监管者 MK-II · 离线体检")
    settings = load_settings()
    parser.add_argument("workspace", nargs="?", default=settings.get("workspace"))
    args = parser.parse_args()
    if not args.workspace or not Path(args.workspace).is_dir():
        parser.error("请指定可访问的工作区目录")
    ws = Path(args.workspace)
    print("监管者 MK-II  |  离线体检\n工作区", ws)
    print("执行器", settings.get("engine", "opencode"), "  监管模型", settings.get("supervisor_model", "未设置"))
    for key, role in (("supervisor_model", "监管"), ("opencode_model", "执行")):
        if settings.get(key) and settings[key] == settings.get(key + "_backup"):
            print("提醒", role + "主备模型同名")
    proto = resolve_protocol_path(ws)
    check = inspect_workspace(ws, proto, settings.get("feasibility_facts_path", ""))
    if not proto.is_file():
        check.errors.append("缺少任务协议")
    for note in check.notes:
        print("·", note)
    for issue in check.errors:
        print("阻塞", issue)
    store = Path(__file__).parent / ".job_store"
    counts = Counter()
    for path in store.glob("run_*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
            counts[str(record.get("state", "未知"))] += 1
        except (OSError, ValueError, AttributeError):
            counts["不可读"] += 1
    print("所有工作区的运行记录", dict(counts))
    print("检查结束。未连接模型，未执行 MATLAB 或测试写入。")
    return int(bool(check.errors))


if __name__ == "__main__":
    raise SystemExit(main())
