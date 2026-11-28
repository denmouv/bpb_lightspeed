# -*- coding: utf-8 -*-
"""sim.fight_readout —— 单场战斗读数的**官方唯一出口**（S5.712）。

## 为什么有这个模块

S5.673 批 A 的前端要「选盘面 → 跑一场 → 看曲线」，但当时没有官方出口：
`sandbag.run_fight` 只回投影 dict（`item_metrics` 固定关、不外露 `CombatResult`）
⇒ `web/curves.py` 只能自己串 `build_sides` + `SimEngine(item_metrics=True)` +
`curves()` + `shield_layer()`。**那是第一份重复装配代码**：每加一个消费方就多一份，
两模式分区（sim 迭代模式 / 解析模式，用户 2026-10-20）也无从谈起。

本模块把「跑一场 → 摊成读数」这条链收成**唯一一处**：消费方（前端 CLI/HTTP、
脚本、后续编译器对拍）**只调用本模块**，不得再自建装配（红线：禁复制装配、
禁为某个消费方开特例分支）。引擎调用点仍只有一个，即 `sandbag.run_fight`
（本模块走它的 `return_result=True, item_metrics=True` 出口）。

## 一次调用给出什么（全部**只读** `CombatResult`）

=================  ==========================================================
键                  内容
=================  ==========================================================
``fight``          `sandbag.run_fight` 的投影（effects/env/poison/stock/
                   closure/features/whitebox/dummy…；`t_caps=(None,)` 全程窗口）
``curves``         `combat_stat_logger.curves()` 的 **12 键**读数：5 条曲线
                   （block/gain/lost/health/stamina）＋ `damage_blocked` 的
                   7 个子键（enabled/curve/per_event/final/closure/by_item/
                   not_computable）
``shields``        `shield_readout.shield_layers()` 两层读数（`additive=False`
                   schema 断言；层② 逐侧 computed / not_computable 原因码）
``roster``         `{side: {物品名: gid}}`（事件 origin 只有名字，gid 由此补）
``event_index``    `[[event_num, t]]`（前端画时间轴；与曲线同一事件号主键）
``sides``          逐侧 `{stamina, geometry_problems, n_registered, dummy}`
``meta``           **版本锚 + 测量态**（`meta.curves.enabled=True` 的显式声明）
=================  ==========================================================

## 口径纪律（写进产物，不靠口头）

1. **开关零语义**：`item_metrics` 只决定「要不要记 item metric 历史」，
   不改变战斗结算——开/关两档的 `records`/`winner`/`duration`/`n_events`
   逐位相同（`sim/test_s5712_fight_export.py` 硬断言）；
2. **两层禁相加**：`shields.additive=False` 原样透传（`effect_class`/`unit`
   分属不同量纲，`shield_readout.add_layers()` 恒抛错）；
3. **派生量 ≠ 事件账本**（坑 S5704-2）：`block_gain`/`block_lost` 是**采样格点**
   上的曲线派生量、`damage_blocked.per_event` 是**累计 metric 的逐事件差分**，
   都不当事件流用；本模块只做搬运，不再加工；
4. **不可算禁填 0**：层② 无物品的侧给 `not_computable{reason_code, condition,
   device_hint, forbidden}`，量值一律 `None`；
5. **测量态必带**（L1 `机制基与曲线评分` §五·9/§六·2）：装置、回合、双 cap、
   种子、引擎开关、`window_s` 全写进 `meta.curves.measurement`——禁止跨窗口/
   跨装置比。

自检：`sim/test_s5712_fight_export.py`；消费方示例：`825/code/python/web/curves.py`。
"""
from __future__ import annotations

from typing import Any, Mapping

from . import versioning as VER
from .combat import MAX_EVENTS_DEFAULT
from .combat_stat_logger import curves
from .sandbag import (SCHEMA_BOARD, build_sides, caps_for_round, dual_caps_key,
                      load_dummy_tiers, load_round_caps, resolve_device,
                      run_fight, validate_board_doc)
from .shield_readout import shield_layers

#: 产物 schema 标签（单场读数出口）
SCHEMA_FIGHT_READOUT = "bpb.fight_readout.v1"

#: 一次读数只算**一个窗口**：`t_cap=None` ⇒ 全程（双 cap 档位只作测量态标注，
#: 不参与截断——截断读数走 `sandbag` 的窗口面）。禁跨窗口比（L1 §六·2）。
READOUT_T_CAPS: tuple[float | None, ...] = (None,)

#: 窗口切分的默认秒宽（护盾两层的窗口差分口径；显式写进测量态）
DEFAULT_WINDOW_S = 2.0


def _validate(board: Mapping[str, Any], seed: int) -> dict[str, Any]:
    """输入硬校验（非法即 `SandbagError`，禁静默剔行/猜默认值）。

    包成单板面文档走 `sandbag.validate_board_doc`——盘面口径只有一个校验入口。
    """
    doc = {"schema": SCHEMA_BOARD, "boards": [dict(board)],
           "seeds": [int(seed)], "t_caps": [None]}
    validate_board_doc(doc)
    return doc["boards"][0]


def measurement_state(board: Mapping[str, Any], *, seed: int, device: str,
                      max_events: int, window_s: float,
                      stamina: Mapping[str, float]) -> dict[str, Any]:
    """测量态（读数引用时必须一起引；L1 `机制基与曲线评分` §五·9）。"""
    caps = caps_for_round(load_round_caps(), int(board["round"]))
    return {
        "round": int(board["round"]),
        "device": str(device),
        "p_health": float(board["p_health"]),
        "o_health": float(board["dummy_health"]),
        "p_stamina": float(stamina["0"]),
        "o_stamina": float(stamina["1"]),
        "t_cap": caps.get("t_cap"),
        "damage_cap": caps.get("damage_cap"),
        "caps_key": dual_caps_key(int(board["round"]), caps),
        "caps_source": "sim/data/round_caps.json（18 回合定档，q90）",
        "seed": int(seed),
        "windows": {"t_caps_run": [None], "note": (
            "一次读数只算一个窗口（t_cap=None ⇒ 全程）；双 cap 档位随测量态列出，"
            "禁跨窗口比（L1 §六·2）")},
        "engine": {"below_master": True, "max_events": int(max_events),
                   "item_metrics": True},
        "window_s": float(window_s),
    }


def single_fight_readout(board: Mapping[str, Any], *, seed: int,
                         tiers: Mapping[str, Any] | None = None,
                         max_events: int = MAX_EVENTS_DEFAULT,
                         window_s: float = DEFAULT_WINDOW_S) -> dict[str, Any]:
    """单盘面单 seed 一场 → 完整读数（**官方唯一出口**；见模块 docstring）。

    `board`＝单板面条目（`bpb.sandbag.board.v1:boards[i]`）；`tiers` 缺省取
    仓库桩档表。跑的是**全程窗口**（`t_caps=(None,)`），双 cap 档位只作测量态标注。
    """
    slot = _validate(board, seed)
    tiers = load_dummy_tiers() if tiers is None else tiers
    device = resolve_device(slot, tiers)
    p, o, roster = build_sides(slot, tiers)
    fight, res = run_fight(slot, int(seed), (p, o, roster), READOUT_T_CAPS,
                           max_events=int(max_events), device=device,
                           return_result=True, item_metrics=True)
    cv = curves(res)
    shields = shield_layers(res, window_s=float(window_s))
    stamina = {"0": float(p.setup.stamina), "1": float(o.setup.stamina)}
    return {
        "schema": SCHEMA_FIGHT_READOUT,
        "board_id": str(slot["board_id"]),
        "seed": int(seed),
        "device": device,
        "fight": fight,
        "curves": cv,
        "shields": shields,
        "roster": {"0": dict(roster.get("0") or {}),
                   "1": dict(roster.get("1") or {})},
        "event_index": [[int(ev.id), float(ev.timestamp)]
                        for ev in res.ctx.combat_log.events],
        "sides": {
            "0": {"stamina": stamina["0"],
                  "geometry_problems": list(p.meta.get("geometry_problems") or []),
                  "n_registered": int(p.meta.get("n_registered", 0)),
                  "dummy": None},
            "1": {"stamina": stamina["1"],
                  "geometry_problems": list(o.meta.get("geometry_problems") or []),
                  "n_registered": int(o.meta.get("n_registered", 0)),
                  "dummy": (None if slot.get("dummy") is None
                            else dict(getattr(o, "meta", {}).get("dummy") or {}))},
        },
        "meta": {
            "sim_version": VER.sim_version(),
            # `meta.curves`＝「曲线面确实开了」的显式声明（默认关路径不产生本模块）
            "curves": {
                "enabled": True,
                "schema": cv["schema"],
                "tolerance": cv["tolerance"],
                "derived_note": (
                    "block_gain/block_lost 是曲线派生量（采样格点差分）、"
                    "damage_blocked.per_event 是累计 metric 的逐事件差分；"
                    "均非事件账本（坑 S5704-2）"),
                "measurement": measurement_state(
                    slot, seed=int(seed), device=device,
                    max_events=int(max_events), window_s=float(window_s),
                    stamina=stamina),
            },
            "shields": {"schema": shields["schema"],
                        "additive": bool(shields["additive"]),
                        "not_additive_reason": shields["not_additive_reason"],
                        "layer2_condition": shields["shield_absorb"]["condition"]},
            "faces": {
                "block_layer": "② 状态快照（CombatLog.snapshotStack；采样格点）",
                "shield_absorb": ("③ 累计 metric（ItemMetrics.DamageBlocked；"
                                  "装置层逐事件差分）"),
                "effects": "① 战斗事件流（CombatLog.createEvent_*）",
            },
        },
    }


__all__ = ["DEFAULT_WINDOW_S", "READOUT_T_CAPS", "SCHEMA_FIGHT_READOUT",
           "measurement_state", "single_fight_readout"]
