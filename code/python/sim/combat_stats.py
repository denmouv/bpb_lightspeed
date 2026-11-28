"""sim.combat_stats —— 战斗事件流 → 战斗统计聚合 dict（S5.154 批 2 Part 3）。

用途：SimBackend 战斗 obs 的 meta.combat_stats（真机 AIBridge v2.4 三路读法
聚合、raw 契约面 (2,9)）；扩展事件键（crit/bleed/reborn）与事件计数同
schema，模拟器事件流 → 统计备料面齐。

口径对照（AIBridgeTrain.gd _combat_stats_read，2026-09-08 源码直读）：
  - DealDamage(type=1) 事件：按 **target** 侧归属 damage 参数——target==0 →
    dmg_taken（我方承伤）、target==1 → dmg_dealt（我方造成）；type==2
    （CriticalDamage）**不进本聚合**（真机读法同构：只处理 type 1——crit
    伤害单独以 event_type_counts["CriticalDamage"] 计数，dense ext 键
    crit=2 消费方走事件计数而非 dmg 面；模拟器同构不改判据）；
  - Health(type=12) 事件：按 target 侧归属 amount——0 → heal_self、
    1 → heal_opp；
  - Activation(type=0) 事件：按施放方 side 计数（act_self/act_opp）——
    sim CombatLogSim 已在 create_event_activation 直填 side（整数 origin
    忽略语义同真机 _origin_side）；
  - events = CombatLog 全事件数。
  - window（K=5s 滚窗）：真机战斗期实时读 getTimeStamp 取最后 5 游戏秒
    聚合；模拟器同步结算无实时帧 → 战斗结束瞬间等价窗口 = ts >=
    (max_ts − 5.0) 的事件聚合（events 时间轴=ctx.loop.now 战斗秒）。无
    事件 → 空窗全 0（同真机无 panel 防御）。dense_reward_mode="window"
    时的裁剪注记：真机 window 是「obs 采样时刻的滚动窗」，模拟器给
    「战斗终态的最后 5s 窗」（S5.63 dense 默认关，差异只影响显式开
    window 模式的 shaping 面）。

schema 键冻结（消费方引用；追加键先审）：
  {window:{6}, total:{6}, events} 6 键 = dmg_dealt/dmg_taken/heal_self/
  heal_opp/act_self/act_opp（同序）；扩展事件计数键
  crit/bleed/reborn 挂 total/window（EXT_KEYS={2:crit, 5:bleed,23:reborn}
  的 stats 读键）。
"""

from __future__ import annotations

from typing import Any

from .events import EventType

# 6 键序 = 战斗统计契约（S5.63 定稿，勿改）
STAT_KEYS = ("dmg_dealt", "dmg_taken", "heal_self", "heal_opp",
             "act_self", "act_opp")
# dense 扩展事件键（EXT_KEYS 读键）
EXT_KEYS = {"crit": EventType.CriticalDamage,   # 2
            "bleed": EventType.LoseHealth,      # 5
            "reborn": EventType.Reincarnate}    # 23
WINDOW_SECONDS = 5.0


def _new_agg() -> dict[str, int]:
    return {k: 0 for k in STAT_KEYS}


def _fold(agg: dict[str, int], ev, in_window: bool, win: dict[str, int]) -> None:
    """单事件聚合（真机 _combat_stats_read 直译：t=1 damage 按 target、
    t=12 amount 按 target、t=0 激活按 side；type/值不符 → 忽略）。"""
    t = int(ev.type)
    if t == EventType.DealDamage:                      # 1
        dmg = int(ev.params.get("damage", 0) or 0)
        if dmg <= 0:
            return
        side = ev.target if ev.target is not None else ev.side
        if side == 0:
            agg["dmg_taken"] += dmg
            if in_window:
                win["dmg_taken"] += dmg
        elif side == 1:
            agg["dmg_dealt"] += dmg
            if in_window:
                win["dmg_dealt"] += dmg
    elif t == EventType.Health:                        # 12
        amt = int(ev.params.get("amount", 0) or 0)
        if amt <= 0:
            return
        side = ev.target if ev.target is not None else ev.side
        if side == 0:
            agg["heal_self"] += amt
            if in_window:
                win["heal_self"] += amt
        elif side == 1:
            agg["heal_opp"] += amt
            if in_window:
                win["heal_opp"] += amt
    elif t == EventType.Activation:                    # 0
        if ev.side == 0:
            agg["act_self"] += 1
            if in_window:
                win["act_self"] += 1
        elif ev.side == 1:
            agg["act_opp"] += 1
            if in_window:
                win["act_opp"] += 1


def _ext_counts(evs, lo: float | None) -> dict[str, int]:
    """扩展事件计数（crit/bleed/reborn）——dense ext 备料面。"""
    out = {k: 0 for k in EXT_KEYS}
    for ev in evs:
        if lo is not None and ev.timestamp < lo:
            continue
        for key, etype in EXT_KEYS.items():
            if int(ev.type) == int(etype):
                out[key] += 1
    return out


def battle_combat_stats(result: Any) -> dict[str, Any]:
    """CombatResult（sim.combat.CombatResult，events 字段）→ env 聚合 dict。

    返回 {window:{6+ext}, total:{6+ext}, events:n}（键冻结，追加先审）。
    """
    total = _new_agg()
    win = _new_agg()
    evs = list(getattr(result, "events", []) or [])
    max_ts = max((float(ev.timestamp) for ev in evs), default=0.0)
    w_lo = max_ts - WINDOW_SECONDS
    for ev in evs:
        _fold(total, ev, ev.timestamp >= w_lo, win)
    out: dict[str, Any] = {
        "window": {**win, **_ext_counts(evs, w_lo)},
        "total": {**total, **_ext_counts(evs, None)},
        "events": len(evs),
    }
    return out


def outcome_combat_stats(battle_outcome: dict[str, Any]) -> dict[str, Any]:
    """m4.battle_outcome.v1 dict → env 聚合 dict（无 events 流时的降级面）。

    从事件计数面推导：event_type_counts 有全型计数但无 amount——dmg/heal
    面无法还原 → 全 0 + events 计数 + ext 事件计数（crit/bleed/reborn 有
    计数可直接给）；consistency 面：battle_outcome.include_records=True 的
    records 流才能完整聚合（records → CombatEvent 结构不同，走
    records_battle_combat_stats）。本函数供对账/离线引用（obs 在线投影走
    battle_combat_stats）。
    """
    counts = (battle_outcome.get("event_type_counts") or {})
    total = {k: 0 for k in STAT_KEYS}
    for key, etype in EXT_KEYS.items():
        total[key] = int(counts.get(EventType(etype).name, 0) or 0)
    return {"window": dict(total), "total": dict(total),
            "events": int(battle_outcome.get("n_events", 0) or 0)}
