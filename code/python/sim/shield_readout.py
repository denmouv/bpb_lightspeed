# -*- coding: utf-8 -*-
"""sim.shield_readout —— 护盾**两层**读数（S5.702；D0226=(a) 落地）。

背景：vanilla 的护盾观测量分属**两个不同的观测面**（L1 `机制观测面口径` §一、
`机制基与曲线评分` §五·14），口径、量纲、可切窗口性都不同：

============  =======================  ==============  ======================
层            观测面                    单位             可切窗口
============  =======================  ==============  ======================
``block_layer`` ② 状态快照（`CombatLog.snapshotStack`）  **层数（stacks）**   ✅ 按事件号
``shield_absorb`` ③ 累计 metric（`DamageBlocked`）      **伤害量（damage）** ✅ 装置层逐事件差分
============  =======================  ==============  ======================

**两层不得相加**（L1 §五·14④：Block 是「挡掉的层数」、DamageBlocked 是
「减掉的伤害量」，在 Θ 里分属不同 ``effect_class``）：本模块每个读数都带
``effect_class``/``unit``，:func:`assert_not_additive` 与 :func:`add_layers`
对任何相加尝试**硬报错**（配置事故不静默）。

三个读数的可取性（禁当 0、禁用别面冒充）：

* 层① ``block_layer``：走 `sim.combat_stat_logger.curves()` 的 ``block_curve``
  （**采样格点**：S5.702 起 vanilla 六处挂钩全部在位 ⇒ 墙内增益/损耗可见）；
  ``block_gain``/``block_lost`` 是**曲线派生量**（公式见
  `combat_stat_logger._delta_split`），受击消耗（`lose_block(item=None)`）在
  vanilla 里**零事件**、只能靠相邻采样点差分看到；
* 层② ``shield_absorb``：`damage_blocked` 的**逐事件时间线**（opt-in
  ``item_metrics=True``）→ 窗口边界差分 = ``shield_absorbed[window]``；
  口径 = **实扣量** ``min(amount, left_over)``（``sim/damage.py:271-275``，
  S5.644 坑：禁按配置 damblock 计）；
* 层② 的**可取性逐侧三态**（S5.712 正式口径，`shield_layer()` 每侧一条）：
  ``status="computed"``（有 item metric 历史；含「可证明的全程零吸收」⇒
  ``total=0.0`` 是**测得零**）／``status="not_computable"``＋
  ``not_computable{reason_code:"no_item_metric_history", condition, device_hint,
  forbidden, detail}``（该侧**一件物品都没有** ⇒ 结构性不可算；装置档
  ``inf``／``avg`` 的空图桩侧即此档）／整场 ``enabled=False``
  （``reason_code:"item_metric_timeline_off"``，两侧都不判）；**三态之下禁填 0**；
* 闭合交叉校验：``Σ 逐事件增量 == 终值 metric``（容差 0）。另给
  :func:`closed_form` 用**挡格实例**（装置层
  :class:`DamageBlockProbe` 采集，独立于 metric 历史）算
  ``Σ min(damblock, left_over)`` 与 ``挡格次数 × damblock`` 两种闭式，
  与时间线差分**超容差即红**（:class:`ShieldClosureError`）。

**未接的面（显式缺口）**：面④ ``Items/Shield.gd:32 EventBus.emitSignal(self,
"blocked", …)``（物品信号，非 combat event；vanilla `afterBlock` 钩子用）——
本模块不接、不当 0；``drainStamina``（木盾挡后抽攻方耐力）在伤害表无栏目
（L1 §五·14④），同样登记为缺口。
"""
from __future__ import annotations

import bisect
from typing import Any, Iterable

from .character import Stat
from .combat_stat_logger import _delta_split, curves, damage_blocked_timeline
from .events import EventType

#: 读数 schema 标签
SHIELD_READOUT_SCHEMA = "bpb.shield_layers.v1"

#: 层 ① 的 effect_class / 单位（层数）
EFFECT_CLASS_BLOCK_LAYER = "block_layer"
UNIT_BLOCK_LAYER = "stacks"
#: 层 ② 的 effect_class / 单位（伤害量）
EFFECT_CLASS_SHIELD_ABSORB = "shield_absorb"
UNIT_SHIELD_ABSORB = "damage"

#: 闭合判据容差（写死 0.0：逐位闭合，不设模糊阈值）
TOLERANCE = 0.0

#: 层② 观测面（写进每条读数 ⇒ 消费方按「面」引用，而不是「看数字像什么」）
LAYER2_FACE = ("③ 累计 metric（ItemMetrics.DamageBlocked；装置层逐事件差分）")

#: 层②「不可算」原因码（S5.712 正式口径；**禁填 0**）
REASON_TIMELINE_OFF = "item_metric_timeline_off"          # opt-in 开关关（整场层面）
REASON_NO_ITEM_METRIC_HISTORY = "no_item_metric_history"  # 该侧无物品 ⇒ 无历史

#: 层② **可算的条件**（逐字写进 `not_computable.condition`，禁含糊一句）
LAYER2_CONDITION = (
    "该侧至少一件已 prepare 的物品（含 socket 宝石与白盒驱动器 `wb:*`）**且** "
    "`item_metrics=True`（opt-in item metric 时间线打开）——两者齐备才谈得上"
    "「层② 等于多少」；缺一即不可算")

#: 不可算时**禁做的事**（随读数同行，防下游「看着像 0 就填 0」）
LAYER2_FORBIDDEN = (
    "禁以 0／空值代替，也禁拿层①（Block 层数）或「伤害−掉血」反推来冒充"
    "（L1 `机制观测面口径` §二·4：「测得零」与「没测到」是两回事）")

#: 装置档维度说明（回答「哪些桩档结构性不可算」）
LAYER2_DEVICE_HINT = (
    "装置档 `inf`／`avg` 的**空图桩侧**没有任何物品 ⇒ 该侧无 item metric 历史 ⇒ "
    "层② 结构性不可算（不是「测得 0」）；专项档带白盒驱动器（`spec:strike_hi` 出伤／"
    "`spec:armor_hi` 护甲／`spec:regen_hi` 回血／`spec:cleanse_*` 净化）或真实对局"
    "（两侧均有物品）⇒ 可算")

#: 穿盾/破盾判别结果标签
PIERCE = "pierce"              # 穿盾：有 Block 却不变、伤害全额进血（Spectral）
BLOCK_BREAK = "block_break"    # 破盾：Block 减少但非受击（loseBlock 类）
BLOCKED = "absorbed"           # 格挡：Block 减少且进了血但少于伤害
REDUCED_NOT_BLOCK = "reduced_not_block"  # 非 Block 面减伤（Shield 层② / DamageReduction）
HIT_NO_BLOCK = "hit_no_block"  # 无 Block 可挡的普通命中（疲劳/毒/无护甲）
DIRECT_HEALTH_LOSS = "lose_health"  # 直接扣血（loseHealth，非受击非破盾）
NO_EFFECT = "none"             # 三量全 0

_NOT_ADDITIVE = (
    "护盾两层读数禁相加：block_layer 的单位是「层数(stacks)」、shield_absorb 的"
    "单位是「伤害量(damage)」，分属不同 effect_class（L1 `机制基与曲线评分` "
    "§五·14④）——相加即口径事故。要合并请分别进各自的 effect_class 通道。")


class ShieldReadoutError(RuntimeError):
    """护盾读数面硬报错（口径误用/闭合失败）——禁静默回落。"""


class ShieldClosureError(ShieldReadoutError):
    """闭合校验超容差（逐事件增量 ≠ 终值/闭式）。"""


class ShieldLayerMixError(ShieldReadoutError, TypeError):
    """两层相加尝试（禁相加，configuration 事故）。"""


# ---------------------------------------------------------------------------
# 工具：分段常数回放 / 事件时间索引 / 窗口
# ---------------------------------------------------------------------------
def series_value_at(series: Iterable[Iterable[Any]], event_num: int) -> float:
    """按事件号回放分段常数序列 ``[[event_num, value], ...]``（容差面同 StatHistory）。

    语义 = `StatHistory.getValueAt`：``event_num < 首条目`` → 首值；末条目
    ``<= event_num`` → 末值；否则「最后一个 ``<= event_num``」的条目。
    """
    pts = [(int(e), float(v)) for e, v in series]
    if not pts:
        raise ShieldReadoutError(
            "series_value_at：序列为空（无采样点 ⇒ 该量 not_computable，禁当 0）")
    if event_num < pts[0][0]:
        return pts[0][1]
    if pts[-1][0] <= event_num:
        return pts[-1][1]
    idx = bisect.bisect_right([e for e, _ in pts], event_num) - 1
    return pts[idx][1]


def event_time_index(result: Any) -> list[tuple[int, float]]:
    """事件号 → 战斗秒（``[(event_num, t), ...]``，按事件号升序）。"""
    log = getattr(getattr(result, "ctx", None), "combat_log", None)
    if log is None:
        raise ShieldReadoutError("event_time_index：result.ctx.combat_log 缺失")
    return [(int(ev.id), float(ev.timestamp)) for ev in log.events]


def event_num_at_time(index: list[tuple[int, float]], t: float) -> int:
    """``≤ t`` 的最后一个事件号（窗口**右**边界：含 t 时刻的事件；无事件则 -1）。"""
    hit = -1
    for event_num, ts in index:
        if ts <= t + 1e-9:
            hit = event_num
        else:
            break
    return hit


def event_num_before_time(index: list[tuple[int, float]], t: float) -> int:
    """``< t`` 的最后一个事件号（窗口**左**边界：t 时刻的事件属于本窗口）。"""
    hit = -1
    for event_num, ts in index:
        if ts < t - 1e-9:
            hit = event_num
        else:
            break
    return hit


def windows_from(duration: float, window_s: float) -> list[tuple[float, float]]:
    """``[0, duration)`` 按 ``window_s`` 切成左闭右开窗口（末窗口右端 = duration）。"""
    if window_s <= 0:
        raise ShieldReadoutError("windows_from：window_s 必须 > 0")
    out: list[tuple[float, float]] = []
    t = 0.0
    while t < float(duration) - 1e-9:
        out.append((t, min(t + window_s, float(duration))))
        t += window_s
    if not out:
        out.append((0.0, float(duration)))
    return out


def window_deltas(series: Iterable[Iterable[Any]],
                  index: list[tuple[int, float]],
                  windows: Iterable[tuple[float, float]]) -> list[dict[str, Any]]:
    """窗口边界差分：``value(t1) − value(t0)``（逐窗递推，**严格可加**）。

    边界口径：右端取 ``≤ t1`` 的切片点（含 t1 当刻事件）；下一窗的左端**沿用**
    上一窗的右端切片点（而不是重新按 ``< t0`` 找）⇒ 相邻窗口既不重不漏，
    且 ``Σ 窗口差分 == 末窗右端值 − 首窗左端前值``（与总量逐位闭合）。
    """
    pts = list(series)
    wins = list(windows)
    if not wins:
        return []
    prev_num = event_num_before_time(index, wins[0][0])
    prev_val = series_value_at(pts, prev_num)
    out: list[dict[str, Any]] = []
    for t0, t1 in wins:
        n1 = event_num_at_time(index, t1)
        v1 = series_value_at(pts, n1)
        out.append({"window": [round(float(t0), 6), round(float(t1), 6)],
                    "event_span": [prev_num, n1],
                    "value": round(v1 - prev_val, 9)})
        prev_num, prev_val = n1, v1
    return out


# ---------------------------------------------------------------------------
# 层 ①：Block（快照面 / 采样格点）
# ---------------------------------------------------------------------------
def block_layer(result: Any, *, windows=None, window_s: float = 2.0) -> dict:
    """层 ① Block 读数：``block_curve`` / ``block_gain`` / ``block_lost`` +
    窗口差分 + 自洽校验（``gain − lost == 末采样值 − 首采样值``）。

    ``windows=None`` ⇒ 按 ``window_s`` 秒切全程窗口。
    ``self_consistent`` = 自洽判据逐位成立（容差见 :data:`TOLERANCE`）；
    ``final_sample_gap`` = 战斗结束时 live Block − 曲线末采样值（采样格点未覆盖
    的尾巴，显式登记，**禁当 0**）。
    """
    ctx = getattr(result, "ctx", None)
    log = getattr(ctx, "combat_log", None)
    if log is None:
        raise ShieldReadoutError("block_layer：result.ctx.combat_log 缺失")
    cv = curves(result)
    index = event_time_index(result)
    ws = windows_from(float(getattr(result, "duration", 0.0)), window_s) \
        if windows is None else list(windows)
    out: dict[str, Any] = {
        "schema": SHIELD_READOUT_SCHEMA, "layer": "block",
        "effect_class": EFFECT_CLASS_BLOCK_LAYER, "unit": UNIT_BLOCK_LAYER,
        "face": "② 状态快照（CombatLog.snapshotStack；采样格点，非事件账本）",
        "window_s": None if windows is not None else float(window_s),
        "tolerance": TOLERANCE, "sides": {},
    }
    for side in sorted(cv["block_gain"]):
        series = cv["block_curve"][side]
        gain = float(cv["block_gain"][side])
        lost = float(cv["block_lost"][side])
        first = float(series[0][1]) if series else None
        last = float(series[-1][1]) if series else None
        self_ok = (series and abs((gain - lost) - (last - first)) <= TOLERANCE)
        live_final = None
        ch = log.get_character_from_id(int(side))
        if ch is not None:
            live_final = float(ch.get_block())
        out["sides"][int(side)] = {
            "block_curve": [[int(e), float(v)] for e, v in series],
            "block_gain": gain, "block_lost": lost,
            "first_sample": first, "last_sample": last,
            "self_consistent": bool(self_ok),
            "final_sample_gap": (None if live_final is None or last is None
                                 else round(live_final - last, 9)),
            "windows": window_deltas(series, index, ws),
        }
    out["windows"] = [[round(a, 6), round(b, 6)] for a, b in ws]
    return out


# ---------------------------------------------------------------------------
# 层 ②：Shield 系格挡吸收（累计 metric 的逐事件时间线，装置层派生）
# ---------------------------------------------------------------------------
def _zero_baseline_series(log: Any, side: int) -> list[list[float]]:
    """某侧全程**零吸收**时的基线序列 ``[[-1, 0.0]]``（**可证明**才给，否则硬报错）。

    证明条件：该侧每个已 prepare 的物品的 ``damage_blocked`` 历史只有开局
    ``addValue(-1, 0)`` 一条（⇒ 全程恒 0，不是"缺面"）。**没有任何 item metric
    历史**（该侧一件物品都没有）时抛 :class:`ShieldReadoutError`——调用方
    :func:`shield_layer` 把它转成**正式口径** ``not_computable``
    （``reason_code="no_item_metric_history"``）；两种情形都不许当 0。
    """
    histories = [h["damage_blocked"] for h in
                 log.stat_loggers[int(side)].item_metric_histories.values()
                 if "damage_blocked" in h]
    if not histories:
        raise ShieldReadoutError(
            f"shield_layer：side={side} 无 item metric 历史（该侧无任何已 prepare "
            "物品）⇒ 层②无产出（not_computable(no_item_metric_history)），禁当 0")
    for hist in histories:
        if [int(e) for e in hist.event_numbers] != [-1] or \
                float(hist.values[0]) != 0.0:
            raise ShieldReadoutError(
                f"shield_layer：side={side} 的 damage_blocked 历史非常量 0，"
                "但聚合序列为空（口径异常，禁静默补 0）")
    return [[-1, 0.0]]


def shield_layer(result: Any, *, windows=None, window_s: float = 2.0,
                 strict: bool = True) -> dict:
    """层 ② Shield 吸收读数：``damage_blocked[eventNum]`` 时间线 + 窗口差分
    ``shield_absorbed[window]`` + 闭合校验（``Σ 逐事件增量 == 终值 metric``）。

    三种可取性（逐侧判定，**全部显式，禁用 0 含糊过去**）：

    * ``status="computed"``：该侧有 item metric 历史（含**可证明**的全程零吸收：
      历史只有开局 ``addValue(-1, 0)`` 一条 ⇒ ``total=0.0`` 是「测得零」）；
    * ``status="not_computable"`` ＋ ``not_computable{reason_code,condition,...}``：
      该侧**无任何物品**（装置档 `inf`/`avg` 的空图桩侧）⇒ 结构性不可算
      （原因码 :data:`REASON_NO_ITEM_METRIC_HISTORY`）；
    * ``enabled=False``（``item_metrics`` 开关关，整场层面）：``sides`` 为空、
      ``not_computable`` 写明 :data:`REASON_TIMELINE_OFF`。

    ``strict=True`` 且闭合差 > :data:`TOLERANCE` ⇒ :class:`ShieldClosureError`
    （只在**可算**的侧上判；不可算的侧没有「闭合」可言）。
    """
    log = getattr(getattr(result, "ctx", None), "combat_log", None)
    if log is None:
        raise ShieldReadoutError("shield_layer：result.ctx.combat_log 缺失")
    db = damage_blocked_timeline(log)
    index = event_time_index(result)
    ws = windows_from(float(getattr(result, "duration", 0.0)), window_s) \
        if windows is None else list(windows)
    out: dict[str, Any] = {
        "schema": SHIELD_READOUT_SCHEMA, "layer": "shield",
        "effect_class": EFFECT_CLASS_SHIELD_ABSORB, "unit": UNIT_SHIELD_ABSORB,
        "face": LAYER2_FACE,
        "derived": ("窗口/逐事件量 = 分段常数时间线的边界差分（**派生量**；"
                    "vanilla 该通道无事件面，L1 §五·12②）"),
        "condition": LAYER2_CONDITION,
        "window_s": None if windows is not None else float(window_s),
        "tolerance": TOLERANCE, "enabled": bool(db["enabled"]),
        "not_computable": db["not_computable"], "sides": {},
        "sides_computed": [], "sides_not_computable": {},
    }
    if not db["enabled"]:
        out["windows"] = [[round(a, 6), round(b, 6)] for a, b in ws]
        return out
    for side in sorted(db["curve"]):
        curve = db["curve"][side]
        if not curve:
            # 该侧全程零吸收 **或** 该侧无物品（不可算）——二者必须分清：
            # 前者可证明（历史只有 -1 基线 0），后者没有历史 ⇒ not_computable。
            try:
                curve = _zero_baseline_series(log, side)
            except ShieldReadoutError as exc:
                out["sides"][int(side)] = _layer2_not_computable_side(
                    int(side), str(exc))
                out["sides_not_computable"][int(side)] = \
                    REASON_NO_ITEM_METRIC_HISTORY
                continue
        else:
            # 补开局基线（`prepareItem` 的 addValue(-1, 0)）：聚合序列只保留
            # e>=0 的变化点 ⇒ 首个变化点之前的回放值必须是 0，不是首条目值。
            curve = [[-1, 0.0]] + [[int(e), float(v)] for e, v in curve]
        per_event = {int(k): float(v) for k, v in db["per_event"][side].items()}
        total = float(db["final"][side])
        closure = float(db["closure"][side])
        n_absorb = sum(1 for v in per_event.values() if v > 0)
        wins = window_deltas(curve, index, ws)
        sum_windows = float(sum(w["value"] for w in wins))
        out["sides"][int(side)] = {
            "status": "computed",
            "not_computable": None,
            "damage_blocked_curve": [[int(e), float(v)] for e, v in curve],
            "per_event": {str(e): v for e, v in sorted(per_event.items())},
            "n_absorb_events": n_absorb,
            "total": total,
            "closure_diff": closure,
            "windows": wins,
            "sum_windows": round(sum_windows, 9),
            "windows_vs_total_diff": round(sum_windows - total, 9),
            "by_item": db["by_item"][side],
        }
        out["sides_computed"].append(int(side))
        if strict and abs(closure) > TOLERANCE:
            raise ShieldClosureError(
                f"shield_layer：side={side} 逐事件增量 − 终值 = {closure}"
                f"（容差 {TOLERANCE}）")
        if strict and abs(sum_windows - total) > TOLERANCE:
            raise ShieldClosureError(
                f"shield_layer：side={side} 窗口差分和 − 终值 = "
                f"{sum_windows - total}（容差 {TOLERANCE}）")
    out["windows"] = [[round(a, 6), round(b, 6)] for a, b in ws]
    return out


def _layer2_not_computable_side(side: int, detail: str) -> dict[str, Any]:
    """层② 单侧「不可算」条目（正式口径；**每个量都给 ``None`` 不给 0**）。"""
    return {
        "status": "not_computable",
        "effect_class": EFFECT_CLASS_SHIELD_ABSORB, "unit": UNIT_SHIELD_ABSORB,
        "face": LAYER2_FACE,
        "not_computable": {
            "reason_code": REASON_NO_ITEM_METRIC_HISTORY,
            "condition": LAYER2_CONDITION,
            "device_hint": LAYER2_DEVICE_HINT,
            "forbidden": LAYER2_FORBIDDEN,
            "detail": detail,
        },
        "damage_blocked_curve": None, "per_event": None,
        "n_absorb_events": None, "total": None, "closure_diff": None,
        "windows": None, "sum_windows": None,
        "windows_vs_total_diff": None, "by_item": None,
    }


# ---------------------------------------------------------------------------
# 禁相加（schema 断言 + 负例入口）
# ---------------------------------------------------------------------------
def assert_not_additive(*readouts: dict) -> None:
    """断言这些读数**两两 effect_class/unit 不同** ⇒ 结构上禁相加。

    这是 schema 自检（`shield_layers` 每次调用都会过一遍）：两层若被改成同一个
    ``effect_class``/``unit``（口径回退），本条立即硬报错。
    """
    if len(readouts) < 2:
        return
    keys = [(r.get("effect_class"), r.get("unit")) for r in readouts]
    if len(set(keys)) != len(keys):
        raise ShieldLayerMixError(_NOT_ADDITIVE)


def add_layers(*_readouts: dict) -> float:
    """**永久硬报错**：护盾两层量禁相加（负例测试的入口；任何调用即事故）。"""
    raise ShieldLayerMixError(_NOT_ADDITIVE)


# ---------------------------------------------------------------------------
# 穿盾 / 破盾判别（三量：block 变化 / damage / healthDamage）
# ---------------------------------------------------------------------------
def classify_shield_event(d_block: float, damage: float,
                          health_damage: float, *, block_before: float = 0.0) -> str:
    """三量判别（**纯函数**，口径见 L1 `机制观测面口径` §二）：

    ``d_block`` = 本事件 Block **减少量**（≥0；由快照曲线相邻点差得到）
    ``damage`` = 事件 ``damage`` 参数（请求伤害，not 实扣）
    ``health_damage`` = 本事件进血量（``DamageResult.healthDamage``）
    ``block_before`` = 本事件**之前**该方 Block 值（判「穿盾」必须 > 0：有盾却
    没被挡才叫穿盾；本来没盾的普通命中不是穿盾）

    判定表：

    ==========================================  ===================================
    条件                                        结果
    ==========================================  ===================================
    ``damage>0, d_block==0, hd==damage, b>0``    :data:`PIERCE` 穿盾（Spectral）
    ``damage>0, d_block==0, hd==damage, b==0``   :data:`HIT_NO_BLOCK` 无盾普通命中
    ``damage==0, d_block>0``                     :data:`BLOCK_BREAK` 破盾（loseBlock）
    ``damage>0, d_block>0, hd<damage``           :data:`BLOCKED` 格挡（部分/全部）
    ``damage>0, d_block==0, hd<damage``          :data:`REDUCED_NOT_BLOCK`（**非 Block
                                                 面**减伤：Shield 层② / DamageReduction）
    ``damage==0, d_block==0, hd>0``              :data:`DIRECT_HEALTH_LOSS`（直接扣血）
    三量全 0                                     :data:`NO_EFFECT`
    ==========================================  ===================================

    不满足以上任一（如 ``damage>0 且 hd>damage``、``d_block>0 且 hd==damage``）
    ⇒ :class:`ShieldReadoutError`（口径异常，禁静默归类）。
    """
    d_block = float(d_block)
    damage = float(damage)
    health_damage = float(health_damage)
    block_before = float(block_before)
    if d_block < 0:
        raise ShieldReadoutError("classify_shield_event：d_block 是「减少量」，须 ≥ 0")
    if damage > 0 and d_block == 0 and health_damage == damage:
        return PIERCE if block_before > 0 else HIT_NO_BLOCK
    if damage == 0 and d_block > 0:
        return BLOCK_BREAK
    if damage > 0 and d_block > 0 and health_damage < damage:
        return BLOCKED
    if damage > 0 and d_block == 0 and health_damage < damage:
        return REDUCED_NOT_BLOCK
    if damage == 0 and d_block == 0 and health_damage > 0:
        return DIRECT_HEALTH_LOSS
    if damage == 0 and d_block == 0 and health_damage == 0:
        return NO_EFFECT
    raise ShieldReadoutError(
        f"classify_shield_event：三量组合无法归类（d_block={d_block}, "
        f"damage={damage}, health_damage={health_damage}, "
        f"block_before={block_before}）")


def classify_shield_events(result: Any) -> dict:
    """逐事件判别（三量全部由**快照面 + 事件账本**取，不装钩子）。

    取法（派生口径 + 失效条件，L1 `机制观测面口径` §二·4）：

    * ``d_block`` = ``block_at(n−1) − block_at(n)``（快照曲线分段常数回放）；
    * ``damage`` = 事件 ``damage`` 参数（``DealDamage``/``CriticalDamage``）；
      非伤害事件取 0（Block 事件用 ``amount<0`` 判破盾）；
    * ``health_damage`` = ``health_at(n−1) − health_at(n)``（**派生量**）。
      失效条件：同一事件号内若还有别的改血路径（无事件的 ``loseHealth``
      ＝healthToBlock 等），该差值会混入 ⇒ 此时用装置层
      :class:`DamageBlockProbe` 的 ``health_damage`` 精确值替代。
    """
    log = getattr(getattr(result, "ctx", None), "combat_log", None)
    if log is None:
        raise ShieldReadoutError("classify_shield_events：result.ctx.combat_log 缺失")
    cv = curves(result)
    out: dict[str, Any] = {"schema": SHIELD_READOUT_SCHEMA, "counts": {},
                           "events": []}
    for side in sorted(cv["block_curve"]):
        block_series = cv["block_curve"][side]
        health_series = cv["health_curve"][side]
        logger = log.stat_loggers[int(side)]
        last_ev = log.event_num
        for ev in log.events:
            n = int(ev.id)
            if n > last_ev:
                continue
            # 「当事方」= 事件的 target（攻/伤=受击方、Block/Heal=该方）；
            # side 是**施放方**（攻方），不能用来筛受击方。
            party = ev.target if ev.target is not None else ev.side
            if party is None or int(party) != int(side):
                continue
            d_block = (series_value_at(block_series, n - 1)
                       - series_value_at(block_series, n))
            block_before = series_value_at(block_series, n - 1)
            damage = float(ev.params.get("damage") or 0.0)
            if int(ev.type) == int(EventType.Block):
                amt = float(ev.params.get("amount") or 0.0)
                d_block = -amt if amt < 0 else 0.0
            d_health = (series_value_at(health_series, n - 1)
                        - series_value_at(health_series, n))
            health_damage = max(0.0, d_health)
            if d_block == 0 and damage == 0 and health_damage == 0:
                continue
            kind = classify_shield_event(d_block, damage, health_damage,
                                         block_before=block_before)
            out["counts"][kind] = out["counts"].get(kind, 0) + 1
            out["events"].append({
                "seq": n, "t": round(float(ev.timestamp), 6), "side": int(side),
                "type": int(ev.type), "kind": kind,
                "block_before": round(float(block_before), 9),
                "d_block": round(float(d_block), 9),
                "damage": damage,
                "health_damage": round(float(health_damage), 9),
                "health_at_event": float(logger.get_character_stat_at(
                    int(Stat.Health), n)),
            })
    return out


# ---------------------------------------------------------------------------
# 全程闭合式（挡格次数 × 实扣量）交叉校验
# ---------------------------------------------------------------------------
class DamageBlockProbe:
    """**装置层**采样器：包住 ``DamageResult.apply_damage_reduction``，逐次记录
    ``(side, item, damblock, damage, left_over, actual)``。

    与 metric 时间线**相互独立**（不读 ``item.metrics``）：``actual`` 是调用点
    当场算出的实扣量 ``min(amount, left_over)``；用于
    :func:`closed_form` 的「挡格次数 × 实扣量」闭式与时间线差分对拍。

    用法::

        with DamageBlockProbe() as probe:
            res = engine.run(...)
        closed = closed_form(res, probe.instances, log=res.ctx.combat_log)
    """

    def __init__(self) -> None:
        self.instances: list[dict[str, Any]] = []
        self._orig = None

    def __enter__(self) -> "DamageBlockProbe":
        from .damage import DamageResult
        self._orig = DamageResult.apply_damage_reduction
        probe = self

        def apply_damage_reduction(res, amount, item):
            left_over = max(0, res.damage - res.damage_reduction)
            actual = min(amount, left_over)
            probe.instances.append({
                "side": (int(item.character().player_id)
                         if item is not None and item.character() is not None
                         else None),
                "item": (item.get_name() if item is not None else None),
                "damblock": int(amount),
                "damage": float(res.damage),
                "left_over": float(left_over),
                "actual": float(actual),
            })
            return probe._orig(res, amount, item)

        DamageResult.apply_damage_reduction = apply_damage_reduction
        return self

    def __exit__(self, *exc):
        from .damage import DamageResult
        DamageResult.apply_damage_reduction = self._orig
        self._orig = None
        return False

    def by_side(self) -> dict[int, list[dict[str, Any]]]:
        out: dict[int, list[dict[str, Any]]] = {}
        for ins in self.instances:
            if ins["side"] is None:
                continue
            out.setdefault(int(ins["side"]), []).append(ins)
        return out


def closed_form(result: Any, instances: Iterable[dict[str, Any]], *,
                strict: bool = True) -> dict:
    """全程闭式（挡格次数 × 实扣量）与层②时间线的交叉校验。

    两种闭式（同一批实例）：

    * ``sum_actual`` = ``Σ min(damblock, left_over)``（**实扣量**，S5.644 口径）；
    * ``count_times_damblock`` = ``挡格次数 × damblock``（vanilla 解析式；
      当 ``left_over < damblock`` 时会**高估**——差额即 ``truncated``）。

    判据：``|Σ时间线增量 − sum_actual|`` 与 ``|Σ时间线增量 − 终值 metric|``
    均 ≤ :data:`TOLERANCE`（`:class:`ShieldClosureError` 超容差即红）。
    """
    log = getattr(getattr(result, "ctx", None), "combat_log", None)
    if log is None:
        raise ShieldReadoutError("closed_form：result.ctx.combat_log 缺失")
    db = damage_blocked_timeline(log)
    if not db["enabled"]:
        raise ShieldClosureError(
            "closed_form：item metric 时间线未开启（opt-in 默认关）⇒ "
            "层②无产出，禁与闭式对拍（not_computable(item_metric_timeline_off)）")
    per_side: dict[int, list[dict[str, Any]]] = {}
    for ins in instances:
        if ins.get("side") is None:
            continue
        per_side.setdefault(int(ins["side"]), []).append(ins)
    out: dict[str, Any] = {"schema": SHIELD_READOUT_SCHEMA, "tolerance": TOLERANCE,
                           "sides": {}}
    for side in sorted(db["final"]):
        rows = per_side.get(int(side), [])
        sum_actual = float(sum(r["actual"] for r in rows))
        count_by_damblock: dict[int, int] = {}
        for r in rows:
            count_by_damblock[int(r["damblock"])] = (
                count_by_damblock.get(int(r["damblock"]), 0) + 1)
        count_times = float(sum(k * v for k, v in count_by_damblock.items()))
        timeline = float(sum(float(v) for v in
                             db["per_event"][side].values()))
        total = float(db["final"][side])
        out["sides"][int(side)] = {
            "n_blocks": len(rows),
            "n_absorb_blocks": sum(1 for r in rows if r["actual"] > 0),
            "count_by_damblock": {str(k): v for k, v in
                                  sorted(count_by_damblock.items())},
            "sum_actual": sum_actual,
            "count_times_damblock": count_times,
            "truncated": round(sum(r["damblock"] for r in rows) - sum_actual, 9),
            "timeline_sum": timeline,
            "total_metric": total,
            "diff_vs_sum_actual": round(timeline - sum_actual, 9),
            "diff_vs_total": round(timeline - total, 9),
        }
        for key in ("diff_vs_sum_actual", "diff_vs_total"):
            if strict and abs(out["sides"][int(side)][key]) > TOLERANCE:
                raise ShieldClosureError(
                    f"closed_form：side={side} {key}="
                    f"{out['sides'][int(side)][key]}（容差 {TOLERANCE}）")
    return out


# ---------------------------------------------------------------------------
# 汇总出口
# ---------------------------------------------------------------------------
def shield_layers(result: Any, *, windows=None, window_s: float = 2.0,
                  strict: bool = True) -> dict:
    """两层读数汇总（**结构上一并给出、语义上禁相加**）。

    ``additive: False`` 是 schema 断言字段：消费侧任何合并都要先过
    :func:`assert_not_additive`／:func:`add_layers`（后者恒抛错）。
    层② 的逐侧可取性（computed / not_computable 原因码）原样透传，
    见 :func:`shield_layer`。
    """
    block = block_layer(result, windows=windows, window_s=window_s)
    shield = shield_layer(result, windows=windows, window_s=window_s,
                          strict=strict)
    assert_not_additive(block, shield)
    return {
        "schema": SHIELD_READOUT_SCHEMA,
        "additive": False,
        "not_additive_reason": _NOT_ADDITIVE,
        "effect_classes": {EFFECT_CLASS_BLOCK_LAYER: UNIT_BLOCK_LAYER,
                           EFFECT_CLASS_SHIELD_ABSORB: UNIT_SHIELD_ABSORB},
        "block_layer": block,
        "shield_absorb": shield,
    }
