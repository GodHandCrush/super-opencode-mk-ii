"""Bounded recovery for a single judge request, scoped to one worker job."""
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from time import sleep

from supervisor.core.failure_class import classify_failure, is_retryable

DELAYS = (10, 30, 60, 120, 180, 300)


@dataclass(frozen=True)
class Recovery:
    stopped: Callable[[], bool]
    log: Callable[[str], None]
    heartbeat: Callable[[], None]

    def pause(self, exc: Exception, index: int) -> None:
        kind = classify_failure(exc)
        if self.stopped() or not is_retryable(kind) or index >= len(DELAYS):
            raise exc
        delay = DELAYS[index]
        self.log(f"MK-II · 评审服务暂不可用 ({kind})，{delay} 秒后重试 "
                 f"{index+1}/{len(DELAYS)}。保留当前结果，不重跑执行器。")
        for second in range(delay):
            if self.stopped():
                raise exc
            if second % 5 == 0:
                self.heartbeat()
            sleep(1)
        if self.stopped():
            raise exc


active: ContextVar[Recovery | None] = ContextVar("mk2_recovery", default=None)
