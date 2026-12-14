"""Read-only checks for managed workspace commands. Never run protocol commands."""
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Inspection:
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def inspect_workspace(workspace, protocol, facts_path="") -> Inspection:
    result = Inspection()
    ws = Path(workspace)
    try:
        raw = Path(protocol).read_text(encoding="utf-8-sig").lower()
    except (OSError, UnicodeError):
        return result  # normal protocol validation handles this
    if "gate_child.py" not in raw:
        return result
    managed = "gate_child.py" in raw
    if managed and not (ws / "tools" / "gate_child.py").is_file():
        result.errors.append("协议依赖 tools/gate_child.py，请使用完整工作区副本。")
    from supervisor.protocols.feasibility_gate import default_facts_path
    facts = Path(facts_path) if facts_path else default_facts_path(ws)
    if not facts_path and not facts.exists():
        result.notes.append("没有验收清单，无法核对 MATLAB 命令。")
        return result
    try:
        gates = json.loads(facts.read_text(encoding="utf-8-sig"))["gates"]
        if not isinstance(gates, list):
            raise TypeError
        commands = [str((g.get("check") or {}).get("cmd", "")) for g in gates if g.get("priority") != "desired"]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        result.errors.append("无法读取 验收清单，请检查路径和 gates 格式。")
        return result
    matlab = [c for c in commands if re.search(r"\bmatlab\b", c, re.IGNORECASE)]
    if matlab:
        result.notes.append(f"发现 {len(matlab)} 条 MATLAB 验收命令。")
        if not shutil.which("matlab"):
            result.notes.append("当前 PATH 找不到 MATLAB，请核对启动器指定的路径。")
    for cmd in matlab:
        if re.search(r"tools[\\/]gate_child\.py\b", cmd, re.IGNORECASE):
            if not (ws / "tools" / "gate_child.py").is_file():
                result.errors.append("验收命令引用了缺失的 tools/gate_child.py。")
        elif re.search(r"\bmatlab(?:\.exe)?[\"']?\s+-batch\b", cmd, re.IGNORECASE):
            messages = result.errors if managed else result.notes
            messages.append("检测到直接调用 MATLAB -batch。请核对计分卡与受管验收脚本是否一致。")
    result.errors = list(dict.fromkeys(result.errors))
    return result


def validate_run(config):
    check = inspect_workspace(config.workspace, config.protocol_path,
                        getattr(config, "feasibility_facts_path", ""))
    if check.errors:
        raise ValueError("MK-II 预检阻塞 · " + " ".join(check.errors))
