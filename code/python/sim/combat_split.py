# -*- coding: utf-8 -*-
"""sim.combat_split —— 开战步五段计时钩子（S5.1271）。

**缺省关闭**：`MutableState.combat_split` 为 None 时开战链路只多一次属性判断，不取时间、
不写状态、不消费随机流。打开时（调用方设 `state.combat_split = CombatSplit()`）把开战步
拆成五段，逐段累计秒数：

| 段 | 覆盖区间 | 计时点 |
|---|---|---|
| `opponent` | 对手抽样：`OpponentProvider.round_data` 的首次与叶评估重抽 | `sim/combat_prepare.py::_sample_round_data` |
| `prepare` | 开战装配：`combat_prepare` 里除对手抽样之外的全部工作（模式回退、交易收尾、开战钩子、双方布局行解析与规范序、装配、战斗种子一掷） | `sim/run_turn.py::fight` 扣除本步已记入 `opponent` 的秒数 |
| `combat` | 战斗本体：战斗核 `SimEngine.run` 与战斗结果入历史面 | `sim/run_turn.py::fight` |
| `settle` | 结算：胜负记账、r8 回调、survival 起手、满血回店、轮次推进、终局判定 | `sim/run_turn.py::fight` |
| `open_round` | 进店开店：`_open_round`（轮记账、进店钩子、熔炼、商店抽取） | `sim/run_turn.py::fight` |

五段之和与开战步总墙钟之差即步封套（动作面掩码构建、公开面投影、动作校验），由调用方
在 `finish(step_seconds)` 里一次算出，不在本模块猜测。装配几何重试用的
`OpponentProvider.next_candidate` 抽样记在 `prepare` 段。

用法::

    split = CombatSplit()
    state.combat_split = split
    split.begin()                                      # 开一步
    step = advance_step(state, action, opponent=src)    # 开战动作
    record = split.finish(step_seconds)                # 五段 + 总墙钟 + 残差

`begin`／`finish` 由调用方开合，`sim` 内部只做分段记账：开战步每次两处
`time.perf_counter()`，非开战步零开销。
"""

from __future__ import annotations

import time
from typing import Any

#: 五段段名（顺序即报告顺序）
SEGMENTS: tuple[str, ...] = ("opponent", "prepare", "combat", "settle", "open_round")

__all__ = ["SEGMENTS", "CombatSplit"]


class CombatSplit:
    """开战步五段计时器（分段累计；每段的边界由 `sim` 内的计时点给出）。"""

    __slots__ = ("cur", "steps", "totals")

    def __init__(self) -> None:
        self.totals: dict[str, float] = {name: 0.0 for name in SEGMENTS}
        self.cur: dict[str, float] = {name: 0.0 for name in SEGMENTS}
        self.steps = 0

    def begin(self) -> None:
        """开一步：清空本步记录（累计面保留）。"""
        self.cur = {name: 0.0 for name in SEGMENTS}

    def book(self, name: str, mark: float) -> float:
        """把 `[mark, 现在)` 记入 `name`，返回现在（交界点由调用方持有）。"""
        if name not in self.cur:
            raise ValueError("未登记的段名 %r（已登记 %r）" % (name, SEGMENTS))
        now = time.perf_counter()
        self.cur[name] += now - mark
        return now

    def add(self, name: str, seconds: float) -> None:
        """把一段已量好的秒数记入 `name`（装配段扣掉对手抽样时用）。"""
        if name not in self.cur:
            raise ValueError("未登记的段名 %r（已登记 %r）" % (name, SEGMENTS))
        self.cur[name] += float(seconds)

    def finish(self, step_seconds: float) -> dict[str, Any]:
        """收一步：返回五段、总墙钟与残差，并把五段累加进合计面。"""
        record: dict[str, Any] = {name: float(self.cur[name]) for name in SEGMENTS}
        record["step_s"] = float(step_seconds)
        record["residual_s"] = float(step_seconds) - sum(record[name] for name in SEGMENTS)
        for name in SEGMENTS:
            self.totals[name] += record[name]
        self.steps += 1
        return record

    def reset(self) -> None:
        """清累计面（换一轮样本时由调用方决定是否清零）。"""
        self.totals = {name: 0.0 for name in SEGMENTS}
        self.cur = {name: 0.0 for name in SEGMENTS}
        self.steps = 0
