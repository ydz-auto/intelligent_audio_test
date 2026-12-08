# -*- coding: utf-8 -*-
"""Realtime 轮次执行计划与执行事实值对象。

执行器只消费本对象，不再直接解释 ``is_reject`` / ``timing`` /
``play_during_reply`` 等用例字段。一期仅做数据承载，执行行为保持不变。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class InterruptSpec:
    """厂商无关的打断参数。"""

    mode: str = "default"
    delay_ms: int = 0
    window_ms: int = 5000
    vendor_options: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RoundExecutionPlan:
    """一轮交互的执行计划。

    - ``mode`` 是计划意图，实际传输模式仍由传输对象按厂商方言归一化；
    - ``expect_reply`` 只决定是否等待模型回复，不表示业务成败；
    - ``on_ai_not_started`` / ``ai_start_timeout_s`` 在一期仅记录策略，
      二期再由驱动消费。
    """

    timing: str = ""
    is_reject: bool = False
    play_during_reply: bool = False
    wait_prev_reply: bool = True
    expect_reply: bool = True
    mode: str = "normal"
    ai_start_timeout_s: Optional[float] = None
    on_ai_not_started: str = "fail"
    observe_window_s: Optional[float] = None
    interrupt: Optional[InterruptSpec] = None

    def to_legacy_dict(self) -> Dict[str, Any]:
        """兼容现有执行器消费的四个字段，保证一期行为不变。"""
        return {
            "timing": self.timing,
            "play_during_reply": self.play_during_reply,
            "wait_prev_reply": self.wait_prev_reply,
            "expect_reply": self.expect_reply,
        }


@dataclass
class RoundObservation:
    """一轮执行产出的事实，不包含业务成败结论。"""

    round_number: int
    success: bool = True
    skipped: bool = False
    skip_reason: str = ""
    error: str = ""
    barge_in_detected: bool = False
    ai_renewed: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)
