"""sim.battle_metrics —— M4 输出面：战斗结果 → 布局级判据（M5 对账引用，S5.150）。

用途：M5 对账工具链（真游戏 300 场 vs 模拟器同布局对）的判据输入——
把 sim 一场战斗（SimEngine.run 的 CombatResult）投影为布局级指标字典，
schema 键冻结（M5 判据脚本按本模块 SCHEMA 引用；漂移即红）。

口径：
  - winner/round_result/hp 终态：主判据（真游戏可同键对账；
    CombatResult 已含 combatEndDeferred 终态修正——胜方 max(1,hp)/
    负方置 0，combat.py:118-126）；
  - duration/n_events：战斗量面（COMBAT_DELAY 等纯等待已裁剪，时轴=
    activate 时刻 0——spec.md §9 注记）；
  - event_type_counts：全量事件按 EventType.name 计数（双方合计；
    side_counts 按施放方 playerId 分层）。dense 备料键（crit=2/
    fatigue=99/毒=108…）字段齐备，判据脚本自行聚合（events.py schema
    v0.1；Game.gd:413-462 数值冻结）；
  - include_records=True → 'records'：CombatResult.records 全量事件
    dict（to_record schema，同 v0.1）——事件流级对账副判据。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .events import EventType

SCHEMA = "m4.battle_outcome.v1"


def battle_outcome(result, *, include_records: bool = False) -> dict[str, Any]:
    """CombatResult → 布局级判据字典（schema 键冻结，M5 引用）。"""
    ctx = result.ctx
    counts: Counter[str] = Counter()
    side_counts: dict[int, Counter[str]] = {0: Counter(), 1: Counter()}
    for ev in result.events:
        name = EventType(ev.type).name
        counts[name] += 1
        if ev.side is not None:
            side_counts[ev.side][name] += 1
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "seed": ctx.seed if ctx is not None else None,
        "winner": result.winner,
        "round_result": result.round_result,
        "player_hp": result.player_hp,
        "opponent_hp": result.opponent_hp,
        "duration": result.duration,
        "n_events": result.n_events,
        "event_type_counts": dict(counts),
        "side_counts": {str(side): dict(c) for side, c in side_counts.items()},
    }
    if include_records:
        out["records"] = result.records
    return out
