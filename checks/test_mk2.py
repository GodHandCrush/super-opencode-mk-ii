import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APITimeoutError, InternalServerError, RateLimitError

from supervisor.core import recovery
from supervisor.core.llm_support.chat import chat_with_retry
from supervisor.core.workspace_preflight import inspect_workspace, validate_run


@pytest.mark.parametrize("status", [502, 429, 0])
def test_recovers_same_request(monkeypatch, status):
    request = httpx.Request("POST", "http://fake/")
    exc = APITimeoutError(request=request)
    if status:
        cls = InternalServerError if status == 502 else RateLimitError
        exc = cls("down", response=httpx.Response(status, request=request), body=None)
    messages, logs, beats = [], [], []

    def create(**kwargs):
        messages.append(kwargs["messages"])
        if len(messages) < 3:
            raise exc
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="DONE: no\nfeedback: ok"))])

    supervisor = SimpleNamespace(
        _model="mock", _model_backup="mock", _history=[], _max_history_turns=10,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        _extract_and_store_opencode_output=lambda *args: None,
    )
    monkeypatch.setattr(recovery, "sleep", lambda _: None)
    token = recovery.active.set(recovery.Recovery(lambda: False, logs.append, lambda: beats.append(1)))
    try:
        chat_with_retry(supervisor, [{"role": "user", "content": "work"}], "work", True)
    finally:
        recovery.active.reset(token)
    assert len(messages) == 3 and messages[0] == messages[1] == messages[2]
    assert len(beats) == 8 and len(supervisor._history) == 2
    assert "已恢复" in logs[-1]


def test_cancel_and_limit(monkeypatch):
    ticks = []
    monkeypatch.setattr(recovery, "sleep", ticks.append)
    policy = recovery.Recovery(lambda: len(ticks) >= 2, lambda msg: None, lambda: None)
    exc = APITimeoutError(request=httpx.Request("POST", "http://fake/"))
    with pytest.raises(APITimeoutError):
        policy.pause(exc, 0)
    assert len(ticks) == 2
    ticks.clear()
    with pytest.raises(APITimeoutError):
        policy.pause(exc, len(recovery.DELAYS))
    assert not ticks


def test_workspace_checks(tmp_path):
    proto = tmp_path / "protocol.md"
    proto.write_text("Requires tools/gate_child.py")
    config = SimpleNamespace(workspace=tmp_path, protocol_path=proto)
    with pytest.raises(ValueError, match="gate_child"):
        validate_run(config)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/gate_child.py").touch()
    facts = tmp_path / "feasibility_facts.json"
    for cmd, blocked in [("matlab -batch test", True), ("python tools/gate_child.py matlab", False)]:
        facts.write_text(json.dumps({"gates": [{"check": {"cmd": cmd}}]}))
        assert bool(inspect_workspace(tmp_path, proto).errors) == blocked
    proto.write_text("ordinary standalone task")
    facts.write_text("invalid")
    validate_run(config)


def test_worker_scope(tmp_path, monkeypatch):
    import threading

    from services.jobs import job_manager
    from supervisor.utils.config import SupervisorConfig

    config = SupervisorConfig(workspace=tmp_path, protocol_path=tmp_path / "protocol.md")
    manager = job_manager.JobManager(str(tmp_path / ".job_store"))
    visits = []

    class Loop:
        def __init__(self, config):
            self.runner = None

        def run_streaming(self):
            visits.append(1)
            policy = recovery.active.get()
            policy.pause(APITimeoutError(request=httpx.Request("POST", "http://fake")), 0)
            yield {"level": "success", "msg": "done"}

    monkeypatch.setattr(job_manager, "SupervisorLoop", Loop)
    monkeypatch.setattr(recovery, "sleep", lambda _: None)
    manager._worker("run_mock", "run", config, threading.Event())
    assert recovery.active.get() is None
    assert manager.store.get_job_state("run_mock")["state"] == "SUCCESS"
    assert any("MK-II" in e["msg"] for e in manager.store.get_logs("run_mock"))
    config.protocol_path.write_text(r"requires tools/gate_child.py")
    manager._worker("run_block", "run", config, threading.Event())
    assert manager.store.get_job_state("run_block")["state"] == "BLOCKED"
    assert visits == [1]
