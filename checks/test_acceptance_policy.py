import json
from types import SimpleNamespace as Stub

import pytest

from services.webui.components.feasibility_panel import editor_facts, merge_draft
from supervisor.core import acceptance as a
from supervisor.core.goal_guard import GoalGuard
from supervisor.core.loop import SupervisorLoop
from supervisor.protocols.feasibility_gate import check_feasibility, parse_gates
from supervisor.protocols.feasibility_wizard import facts_to_gate_rows


def mock_loop(tmp_path, facts):
    (tmp_path / "feasibility_facts.json").write_text(json.dumps(facts))
    proto = tmp_path / "protocol.md"
    proto.write_text("## TARGET\n1. deliver")
    loop = SupervisorLoop.__new__(SupervisorLoop)
    loop.config = Stub(workspace=tmp_path, protocol_path=proto)
    loop._goal_guard = None
    loop._last_verdict = Stub(criteria_results=[], feedback="partial")
    return loop


def test_preserve_and_draft():
    old = {"gates":[{"name":"coverage","priority":"desired","status":"blocked","check":{"kind":"metric"}}],
           "stop_limits":{"minutes":10}}
    rows = merge_draft([{"name":"coverage"},{"name":"deliver"}],facts_to_gate_rows(old))
    f = editor_facts(rows,"",a.limits_from(old),[{"gate":"coverage"}],old)
    assert f["gates"][0]["priority"] == "desired" and f["gates"][0]["check"]
    assert not f.get("pending_blocked") and f["stop_limits"]==old["stop_limits"]
    assert check_feasibility(f).required_gates==1 and check_feasibility(f).reachable
    assert check_feasibility(old).required_gates==0
    assert editor_facts([], "", {"rounds":3}, [], {}) == {"gates":[],"stop_limits":{"rounds":3}}


@pytest.mark.parametrize("level", ["required", "desired"])
def test_metric_decision(tmp_path,level):
    g = {"name":"quality","definition":"score above .9","priority":level,
         "check":{"kind":"metric","metric":"score","op":">","value":0.9,"source":"result.json:score"}}
    loop = mock_loop(tmp_path,{"gates":[g]})
    (tmp_path/"result.json").write_text('{"score":0.1}')
    loop._harvest_gates()
    harvest = json.loads((tmp_path/"gate_results_last.json").read_text())
    assert bool(loop._verify_success(loop._last_verdict,"")) == (level=="required")
    assert bool(harvest["desired"]) == (level=="desired")
    assert "FAIL" in a.summarize(loop.acceptance_rows)
    assert loop._passing_gate_count() == 0
    assert ("DONE requires every gate PASS" in loop._feasibility_section()) == (level=="required")
    guard = GoalGuard.__new__(GoalGuard)
    guard._config, guard._workspace, guard._audit = loop.config,tmp_path,lambda *a,**k: None
    assert bool(guard._rubric_exit_checks(loop._last_verdict)) == (level=="required")
    (tmp_path/"result.json").write_text('{"score":1}')
    loop._harvest_gates()
    assert loop._verify_success(loop._last_verdict,"") is None
    assert loop._passing_gate_count() == int(level=="required")


def test_manual_requires_fresh_evidence(tmp_path):
    loop = mock_loop(tmp_path,{"gates":[{"name":"deliver","status":"passing"},{"name":"extra","priority":"desired"}]})
    loop._harvest_gates()
    assert loop._verify_success(loop._last_verdict,"")
    loop._last_verdict.criteria_results = [Stub(criterion="deliver",met=True,evidence="observed")]
    loop._desired_notes=a.optional_notes(parse_gates({"gates":[{"name":"extra","priority":"desired"}]}),"期望｜extra｜未达到，样本不足")
    loop._harvest_gates()
    assert loop._verify_success(loop._last_verdict,"") is None
    assert "样本不足" in a.summarize(loop.acceptance_rows)


@pytest.mark.parametrize("key", ["minutes","requests","rounds"])
def test_stop(tmp_path,key):
    loop = mock_loop(tmp_path,{"stop_limits":{key:1}})
    def execute():
        a.before_agent(plan=True)
        a.before_agent()
        a.before_review()
        if key=="minutes":
            a.active.get().started -= 61
        a.before_agent()
        yield {"level":"success"}
    loop._execute_run=execute
    events=list(loop._run())
    assert [e["level"] for e in events]==["report","blocked"]
    assert a.FIELDS[key] in loop.limit_report
    assert "partial" in (tmp_path/"blocked_report.md").read_text(encoding="utf8")
    assert a.active.get() is None


def test_zero_and_last_round(tmp_path):
    loop = mock_loop(tmp_path,{"stop_limits":{"rounds":1,"minutes":0}})
    def execute():
        a.before_agent()
        a.before_review()
        yield {"level":"success"}
    loop._execute_run=execute
    assert list(loop._run())==[{"level":"success"}]
    assert a.active.get() is None


def test_editor_roundtrip(tmp_path, monkeypatch):
    import asyncio

    from nicegui import ui
    from nicegui.testing.user_simulation import user_simulation

    from services.webui import i18n, ui_state
    from services.webui.components.feasibility_panel import render
    monkeypatch.setattr(ui_state, "stored_expansion", lambda key: True)
    monkeypatch.setattr(i18n, "_current", "zh")
    path = tmp_path/"feasibility_facts.json"
    path.write_text('{"gates":[{"name":"deliver","check":{"kind":"metric"}}]}')
    def page():
        render(tmp_path)
    async def scenario():
        async with user_simulation(page) as user:
            await user.open("/")
            await user.should_see("添加期望项")
            user.find("添加期望项").click()
            names = [e for e in user.find(ui.input).elements if e.label == "标准名称" and not e.value]
            assert len(names) == 1
            names[0].set_value("quality")
            rounds, = [e for e in user.find(ui.number).elements if e.label == "执行轮数"]
            rounds.set_value(5)
            record = json.loads(path.read_text(encoding="utf8"))
            assert record["stop_limits"] == {"rounds":5}
            assert record["gates"][1]["priority"] == "desired"
            assert record["gates"][0]["check"]["kind"] == "metric"
    asyncio.run(scenario())


@pytest.mark.parametrize("cancellable", [False, True])
def test_review_retries_consume_limit(tmp_path,monkeypatch,cancellable):
    from threading import Event

    import httpx
    from openai import APITimeoutError

    from supervisor.core import recovery
    from supervisor.core.llm_support.chat import chat_with_retry
    loop = mock_loop(tmp_path, {"stop_limits":{"requests":1}})
    calls=[]
    def create(**kw):
        calls.append(kw)
        raise APITimeoutError(request=httpx.Request("POST","http://mock/"))
    fake=Stub(_model="fake", _model_backup="", _client=Stub(chat=Stub(completions=Stub(create=create))))
    if cancellable:
        fake._cancel_event = Event()
    def execute():
        chat_with_retry(fake, [], "judge", False)
        yield {"level":"success"}
    loop._execute_run=execute
    token=recovery.active.set(recovery.Recovery(lambda:False,lambda _:None,lambda:None))
    try:
        assert list(loop._run())[-1]["level"]=="blocked"
        assert len(calls)==1 and "评审请求" in loop.limit_reason
    finally:
        recovery.active.reset(token)
