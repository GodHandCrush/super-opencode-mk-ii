"""Per-run acceptance and safe-boundary budgets. No mutable state shared across jobs."""
from __future__ import annotations

import time
from contextvars import ContextVar
from pathlib import Path

from supervisor.protocols.feasibility_gate import (
    default_facts_path,
    load_feasibility_facts,
)

FIELDS = {"rounds": "执行轮数", "minutes": "运行分钟数", "requests": "评审请求次数"}


def facts_path(config):
    override = getattr(config, "feasibility_facts_path", "")
    return Path(override) if override else default_facts_path(config.workspace)


def limits_from(facts):
    limits = (facts or {}).get("stop_limits") or {}
    return {k: v for k, v in limits.items() if k in FIELDS and type(v) is int and v > 0} if isinstance(limits, dict) else {}


def policy_text(gates, limits):
    lines = []
    if limits:
        lines.append("停止上限（先到为准）：" + "，".join(f"{FIELDS[k]} {v}" for k,v in limits.items()))
    optional = [g for g in gates if g.priority == "desired"]
    if any(g.priority == "required" and not g.check for g in gates):
        lines.append("必须完成的人工评审项：在 CRITERIA 中使用完全一致的标准名称，逐项提供本轮证据。")
    if optional:
        lines.append("以下仅为期望，不属于必达清单。不要写入 CRITERIA，不得据此否决 DONE、要求重试或停止。"
                     "在正文中每项单列一行「期望｜名称｜结果和未达原因」，没有证据就写未验证。")
        lines.extend(f"- {g.name}：{g.definition}" for g in optional)
    return "\n".join(lines)


def optional_notes(gates, text):
    names = {g.name for g in gates if g.priority == "desired"}
    notes = {}
    for line in (text or "").splitlines():
        parts = line.strip(" -*").replace("｜", "|").split("|", 2)
        if len(parts) == 3 and parts[0].strip() == "期望" and parts[1].strip() in names:
            notes[parts[1].strip()] = parts[2].strip()[:500]
    return notes


def manual_results(gates, verdict):
    results = {}
    for item in getattr(verdict, "criteria_results", ()) or ():
        name = str(item.criterion).strip()
        for gate in gates:
            if not gate.check and gate.priority == "required" and name == gate.name:
                evidence = str(getattr(item, "evidence", "") or "").strip()
                met = bool(item.met and evidence and not evidence.lower().startswith("unknown"))
                if gate.name not in results or not met:
                    results[gate.name] = (met, evidence)
    return results


def acceptance_rows(gates, evaluations, manual, notes):
    rows = []
    for g in gates:
        desired = g.priority == "desired"
        if g.name in evaluations:
            result = evaluations[g.name]
            outcome, fact = result.outcome, result.fact
        elif desired:
            outcome, fact = "NOTE", notes.get(g.name) or "未验证，评审未提供结果或原因"
        else:
            met, fact = manual.get(g.name, (False, "未按名称提供本轮证据"))
            outcome = "PASS" if met else "UNMET"
        rows.append({"gate": g.name, "priority": g.priority, "conclusion": outcome,
                     "fact": str(fact or "缺少证据")[:500]})
    return rows


def summarize(rows):
    lines = []
    for priority, label in (("required","必须完成"), ("desired","期望达到（不影响验收）")):
        items = [r for r in rows if r["priority"] == priority]
        if items:
            lines.append("### " + label)
            lines.extend(f"- {r['gate']} · {r['conclusion']}　{r['fact']}" for r in items)
    return "\n".join(lines)


class LimitReached(Exception):
    pass


active: ContextVar[Budget | None] = ContextVar("acceptance_budget", default=None)


class Budget:
    def __init__(self, config):
        self.limits = limits_from(load_feasibility_facts(facts_path(config)))
        self.started = time.monotonic()
        self.rounds = self.requests = 0

    def check(self, key):
        limit = self.limits.get(key)
        if limit and getattr(self, key) >= limit:
            raise LimitReached(f"{FIELDS[key]}已达到上限 {limit}")

    @property
    def minutes(self):
        return (time.monotonic() - self.started) / 60

    def before_agent(self, *, plan=False):
        self.check("minutes")
        self.check("requests")
        if not plan:
            self.check("rounds")
            self.rounds += 1

    def before_review(self):
        self.check("minutes")
        self.check("requests")
        self.requests += 1

    def report(self, reason, rows, verdict):
        detail = getattr(verdict, "feedback", "") or "尚无完整评审，请查看执行日志。"
        return (f"## 按停止条件结束\n\n{reason}。本次没有判定为成功。\n\n"
                f"已启动 {self.rounds} 轮执行，发起 {self.requests} 次评审请求，耗时 {self.minutes:.1f} 分钟。\n\n"
                f"{summarize(rows)}\n\n### 最近一次评审\n{detail[:4000]}")


def before_agent(*, plan=False):
    budget = active.get()
    if budget:
        budget.before_agent(plan=plan)


def before_review():
    budget = active.get()
    if budget:
        budget.before_review()
