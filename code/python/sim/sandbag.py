#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""sim.sandbag —— S5.649 木桩线阶段 1：效果条目读数面（`bpb.readout.v2`）。

口径（白话）＝**只读** `SimEngine.run()` 的 `CombatResult`，把战斗日志摊成
「**效果条目 × 绝对时刻 × 参数**」的读数面，并做**归因补全**。本阶段
**不评分、不标定、不动 θ/φ/I 三表**（三表在 schema 里没有位置）。

设计权威
--------
`825/设计-木桩战斗-v1.md §9.8/§9.9/§9.10` + §六·E/G/H；
`s5646` 合并设计（统一 schema `bpb.readout.v1`→`v2`〔S5.677 加装置维度〕+ `t_cap` 口径）；
`s5638`（11 族机制清单，批 0.5；原 12 族）｜`s5648`（撤 `static_modifier` 族 ⇒ **11 族**，
定值标量面 G1/G2 走装配期 descriptor，**不在本阶段**）｜`s5647`（P0 普查：`threshold_gate`
是唯一真缺口）。

四条硬规则（违反即失败，逐条落在结构里）
----------------------------------------
1. **主键 `(t, seq, side)`；`t` ＝绝对时刻**（秒，连续时间，唯一写出点
   `sim/events.py:181`）。**禁回合桶/秒级桶**；本模块只 **读** `records["t"]`，
   **不**自行 `round(loop.now)`、**不**由 `seq` 反推。
2. **三段结构 `features` / `meta` / `normalizer`**：`round`/`health_cap`/`class`
   只进 `meta`（分层键与装置参数），`双方件数` 只进 `normalizer`（归一化分母）；
   `features` 里出现这些键 = `validate_readout()` 硬报错（不是评审意见）。
3. **缺失一律 `null + reason`，禁填 0**（三档 reason：`unobservable` /
   `not_instrumented` / `no_producer`）。「测到零」写成 0，「没测到」写 null。
4. **归因只在读数层**：环境面单列（判据＝`origin` 以 `type:` 前缀**且**码属六个
   `env_id`）＋毒层**三口径并列**——主口径＝**层·秒积分**（`∫层数ᵢ(t)dt`，时间加权，
   S5.655 / 用户 2026-10-17 裁决 S5.649-D1）、对照列＝**tick 时点份额分摊**
   （`proportional`，原主口径）、诊断列＝「最近上毒者」（`last_writer`）；
   **守恒式必过**，不闭合**逐场报告**（**禁归一化填补兜底**）。
   归属结果**不写回 `Item.metrics`**（保护既有「物品面闭合差 0」读数）。

`t_cap` 截断（U4 改写版）
-------------------------
窗口作用＝**让曲线可比**，**截断处不判胜负**；实现＝**消费端过滤**
（`in_window = t <= t_cap`），**窗口外记录全量保留**（换 `t_cap` 免重跑）；
窗口末仍生效而 `t_loss` 未观测 ⇒ **显式右删失**（`right_censored` +
`level_at_cap`），不做「假定持续到窗口末」的隐含补全。`t_cap` **默认 None**
（不预设），首批发扫 `{8, 12, 17, 30, ∞}` 五档由数据裁。

双 cap 观测窗口（S5.656；用户 2026-10-17 裁决 S5.649-D3）
-------------------------------------------------------
窗口从单一 `t_cap` 扩为**二元组 `(t_cap, damage_cap)`**，两者**都随回合档变化**，
定档由**分布**给出（每档取该档 `duration` / `累计伤害` 分布的分位点，覆盖率≈90%），
**禁为迁就既有读数倒推**。落地形状（S5.677 后）：所有窗口键＝
`<device>|<后缀>`，双 cap 后缀 `r<n>:<t_cap>/<damage_cap>` =
`{device, caps:{t_cap,damage_cap,覆盖率,…}, mode:"dual_cap", t_eff…}`；后缀沿用
`format(cap,'g')` 风格、带回合档，`caps` 内同时带两 cap/覆盖率/样本量。
（S5.656 期是「时间维键 `8`/`inf` 不动、双 cap 键另加」，S5.677 把两族键都收进装置命名空间。）
定档表是**数据文件** `sim/data/round_caps.json`（`bpb.round_caps.v1`；
缺失/非法 ⇒ 硬报错，无默认档回落）。

窗口终点 `t_eff = min(t_cap, t_at(累计伤害 ≥ damage_cap), t_end)`：累计伤害＝**双侧**命中类
事件 `damage` 之和（`t` 只读事件时刻，禁反推/插值）。`t_eff < t_end` ⇒ 窗口被截断，
**复用既有 `right_censored` 语义**（层在窗口末仍 >0 且 `t_loss` 未观测 ⇒ 显式删失），
**禁补全/外推**（不假定存活到战斗结束、不把窗口外伤害计入）。两 cap 在同一时刻
（`|Δt| ≤ tol`，tol 显式暴露）都到 ⇒ `both_simultaneous`，同时逐场记录 `cap_delta_s`
（谁先到、差多少秒）。

装置（device）维度（S5.677；用户 2026-10-18 裁「木桩单独档表 A」）
--------------------------------------------------------------
**问题**：窗口键曾是 `r<n>:<t_cap>/<damage_cap>`（如 `r12:30/1318`），木桩与真实对局
共用同一命名空间 ⇒ 同一盘同一 cap 在两台装置下会**互相覆盖**（读数层不可区分）。

**改法（breaking）**：窗口键＝**`<device>|<后缀>`**，装置是第一维：
`real`（真实对局）／`inf`（无限血桩）／`avg`（每回合平均桩）／`spec:<档名>`
（专项桩 6 档＋ `spec:d0` 白板桩）。后缀仍是旧形（时间维 `8`/`30`/`inf`；
双 cap `r12:30/1318`）⇒ 旧读数的**数值口径一点没变**，变的只是命名空间。
聚合**先按装置分组**再生窗口（`windows` 是平表，键含装置），`meta.devices` 登记
装置清单（板数/场数），`validate_readout()` 硬校验「无装置前缀的窗口键」非法。

**cap 口径**：装置维度**不换 cap 数值**——木桩沿用同一张 18 回合双 cap 表
（按 `r<回合>` 查 `sim/data/round_caps.json`），跨装置可比性由「同 caps」保证；
木桩上截断语义的差异（`inf` 桩上 `damage_cap` 永不触发、`avg` 低血档大量
`ended_before_caps`）逐窗口登记，口径说明见 `DEVICE_CAPS_ASSUMPTION`。

产物与自校验（对齐 S5.636/S5.640 范式）
--------------------------------------
`sandbag_report.json` 内嵌两个指纹：
- `meta.data_sha256`＝**数据面** canonical JSON sha256（剔除 `generated_at`/`wall_s`/
  两枚指纹本身）⇒ 同盘同 seed 两次跑**逐位一致**（判据①）的判据；
- `self_sha256`＝**整份产物** canonical JSON sha256（自身字段换定长占位符后计算，
  防自指）⇒ **手改可检出**。
`check` 子命令 rc 分流：**0** 通过｜**3** 产物被手改/损坏｜**2** 输入漂移或产物缺失。

已知缺口（登记，不静默兜底；见产物 `coverage.gaps`）
----------------------------------------------------
- 无 `item` 参数的层数变化**不入事件流**（`Core/Buff.gd:171` `if item:`）⇒ 毒层账本
  有结构性缺口，逐场报未归属量；
- `overheal` **有 metrics 面（S5.651 接线后与 vanilla 一致）但无事件出口**
  （vanilla `Character.gd:747-749` 只算局部变量：无事件、无 snapshot）⇒ 按
  `no_event_face` 单列，不进「差 0」判据；`block` 吸收量在事件流无面（同类）；
- `Item.metrics["heal"]/["overheal"]` **已按 vanilla `Character.gd:752-763` 接线**
  （S5.651）：物品 origin 的常规治疗累加 `heal`/`overheal`；复活路径
  （`Character.gd:788-789`）只累加 `heal`，其事件出口是 `Reincarnate(23)` 的
  `health` 参数（**不是** `Health(12)`）；非物品 origin（再生/吸血）vanilla 走角色级
  `snapshotMetric`（表现层，sim 裁剪）⇒ 不进物品 metrics，事件流里归环境面；
- `CooldownAdvance/AttackSpeed/CriticalResisted` 两端零产出点；
  `DamIncrease/DamReduction` vanilla 有产出点但守卫恒假（`s5643/s5648` G3）；
- `threshold_gate` 跨阈时刻无产出点（唯一真缺口）⇒ 坐标全部 `null + no_producer`；
- 事件 `origin` **只有物品名** ⇒ 同名多件在读数层不可分（按名字聚合，登记）。

CLI（cwd=`825/code/python` 或 `PYTHONPATH` 指向该目录）::

    python -m sim.sandbag build --board <board.json> --out <report.json> \\
        [--seeds 0,1,2] [--t-caps 8,12,17,30,inf] [--max-events N]
    python -m sim.sandbag check --report <report.json> [--board <board.json>]

盘面 JSON（`bpb.sandbag.board.v1`）::

    {"schema": "bpb.sandbag.board.v1",
     "boards": [{"board_id": "b0", "p_rows": [[gid,x,y,rot], ...],
                 "o_rows": [], "p_health": 190.0, "dummy_health": 190.0,
                 "round": 12, "class": 0}],
     "seeds": [0, 1, 2, 3], "t_caps": [8, 12, 17, 30, null]}

单测：`sim/test_s5649_sandbag.py`。
"""

from __future__ import annotations

import argparse
import copy as _copy
import dataclasses as DC
import hashlib
import json
import math as _math
import os
import re
import sys
from typing import Any, Iterable, Mapping, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
_CODE_PY = os.path.dirname(_HERE)
if _CODE_PY not in sys.path:  # 直跑 python sim/sandbag.py 时的包根
    sys.path.insert(0, _CODE_PY)

from . import versioning as VER  # noqa: E402
from .combat import MAX_EVENTS_DEFAULT, SimEngine  # noqa: E402
from .damage import DamageSource  # noqa: E402
from .event_recon import TYPE_NAMES  # noqa: E402
from .item import ItemBase, ItemSpec  # noqa: E402

SCHEMA_BOARD = "bpb.sandbag.board.v1"
SCHEMA_READOUT = "bpb.readout.v2"
TOOL = "825/code/python/sim/sandbag.py"
TASK = "s5649-sandbag"

DEFAULT_SEEDS = 8
DEFAULT_T_CAPS: tuple[float | None, ...] = (8.0, 12.0, 17.0, 30.0, None)
INF_TOKENS = ("inf", "infinity", "∞", "none", "null", "")

SELF_SHA_FIELD = "self_sha256"
SELF_SHA_PREFIX = "sha256:"
SELF_SHA_PLACEHOLDER = SELF_SHA_PREFIX + "0" * 64
DATA_SHA_FIELD = "data_sha256"


class SandbagError(ValueError):
    """木桩读数面硬错误（输入/口径不符——不静默回落，不做兼容）。"""


# =========================================================================
# ① 口径常量：11 族 / 族坐标 / 环境面
# =========================================================================
#: 11 族（`s5638` 12 族 − `s5648` 撤 `static_modifier`；顺序＝原清单顺序）。
FAMILIES: tuple[str, ...] = (
    "periodic_pulse",
    "one_shot_event",
    "persistent_stock",
    "reactive_trigger",
    "multiplicative_amplification",
    "threshold_gate",
    "damage_reduction_chain",
    "control",
    "reactive_reflect",
    "healing_efficiency",
    "environment_source",
)

#: 族 → 基型（`s5638 §3.3`；本模块只做**坐标**，不做基展开/评分）。
FAMILY_BASIS: dict[str, tuple[str, str]] = {
    "periodic_pulse": ("B_moment", "δ 梳（Dirac comb）：记 (t_k, 参数向量)"),
    "one_shot_event": ("B_moment", "时刻点质量（t≈0）+ 由其引发的存量"),
    "persistent_stock": ("A_interval", "区间指示基/分段常数；汇总取 ∫x dt"),
    "reactive_trigger": ("impulse", "冲击响应 h（激励签名→响应签名）"),
    "multiplicative_amplification": ("log_scale", "对数域线性项（log m）；原生无事件"),
    "threshold_gate": ("heaviside", "Heaviside 阶跃 + 门控指示函数；原生无事件"),
    "damage_reduction_chain": ("chain", "分层算子链（保留各环节净修正量）"),
    "control": ("A_interval", "区间指示函数 + 区间长度"),
    "reactive_reflect": ("clip_scale", "比例算子 + 双端截断（空盘无激励 ⇒ 响应恒零）"),
    "healing_efficiency": ("A_interval", "缩放 + 溢出截断三元组"),
    "environment_source": ("B_moment", "确定性时钟脉冲串（频率常量、幅度=层数台阶）"),
}

#: 族 → 读数坐标（**声明即口径**：`coverage` 与计算共用本表，防漂移）。
#: 值为 `null+reason` 的坐标不进本表（见 `FAMILY_MISSING`）。
FAMILY_COORDS: dict[str, tuple[str, ...]] = {
    "periodic_pulse": ("n", "t_first", "t_last", "sum_t", "sum_t2",
                       "sum_abs_amount"),
    "one_shot_event": ("n", "n_t0_burst", "sum_t", "sum_t2", "sum_abs_amount"),
    "persistent_stock": ("n", "n_gain", "n_loss", "sum_gain", "sum_loss",
                         "sum_t", "sum_abs_amount"),
    "reactive_trigger": ("n", "n_with_parent", "max_chain_depth", "sum_t",
                         "sum_abs_amount", "sum_damage"),
    "multiplicative_amplification": ("n_critical_proxy",),
    "threshold_gate": (),
    "damage_reduction_chain": ("n_hits", "sum_pre_block_damage",
                               "n_block_events", "block_unblock_amount"),
    "control": ("n", "n_intervals", "sum_duration", "sum_t"),
    "reactive_reflect": ("n_spike_stack_events", "sum_spike_stacks",
                         "reflect_damage"),
    "healing_efficiency": ("n_heal", "sum_heal_amount"),
    "environment_source": ("n", "n_by_env_id", "sum_damage", "sum_t"),
}

#: 族 → 结构缺口（坐标恒 `null + reason`；**不得用任何口径变成非零**）。
FAMILY_MISSING: dict[str, dict[str, str]] = {
    "threshold_gate": {
        "reason": "no_producer",
        "note": ("跨阈时刻无 createEvent（`s5638 §2.4(a)`、`s5647 §4.2`）；"
                 "门控条件只能由事件流间接推断 ⇒ 本阶段坐标全 null，"
                 "不得用血线代理读数把它变成非零"),
    },
}

#: 族 → 原生事件面是否缺席（`missing` 之外的「部分可观测」说明）。
FAMILY_NOTES: dict[str, str] = {
    "multiplicative_amplification": (
        "原生无事件（乘区 `typedDamageFactor`/`damage_resistance` 窗口零 createEvent）"
        "⇒ 原生坐标 null + `no_producer`；`n_critical_proxy` **只是代理读数**"
        "（CriticalDamage 条数），不得当乘区坐标用"),
    "reactive_reflect": (
        "空盘木桩不还手 ⇒ 反伤**响应面**恒零（测得零，非缺失）；层数面"
        "（Spikes 104）有读数。响应面须由激励基木桩（`s5638 §5.2` D2/D7）测"),
    "reactive_trigger": (
        "订阅本身无事件（`Activation` 从不带 parent）⇒ 触发链只能由**响应侧**"
        "事件的 `parent` 间接重建（`s5647 §2.3` 关键读数 1）"),
    "environment_source": (
        "环境面判据＝`origin` 前缀 `type:` 且码属六个 env_id；"
        "**不入任何物品**（`env` 视图单列）"),
    "persistent_stock": (
        "无 `item` 参数的层数变化不落事件（`Core/Buff.gd:171`）⇒ 层数账本为**下界**，"
        "缺口逐场登记（`stock.gap_*`）"),
}

#: 六个环境面 id（`DamageSource.Type` / `EventType` 数值 → 语义 + tick 时钟）。
ENV_IDS: dict[int, dict[str, str | None]] = {
    98: {"env_id": "unhealing", "clock": "reactive",
         "tick_missing": "reactive_no_clock"},
    99: {"env_id": "fatigue", "clock": "fatigue_3s_then_1s", "tick_missing": None},
    102: {"env_id": "regeneration", "clock": "poison_regen_1s_alternating",
          "tick_missing": None},
    103: {"env_id": "vampirism", "clock": "reactive",
          "tick_missing": "reactive_no_clock"},
    104: {"env_id": "spikes", "clock": "reactive",
          "tick_missing": "reactive_no_clock"},
    108: {"env_id": "poison", "clock": "poison_regen_1s_alternating",
          "tick_missing": None},
}

#: 终点事件（`origin=type:111/112` 系 `EventType` 数值，**不是**环境源）。
TERMINAL_CODES = frozenset({111, 112})
#: 非环境、非终点但 origin 也是 `type:N` 的（BattleRageEnd=22 直译 origin）。
NON_ENV_TYPE_CODES = frozenset({22})

#: 层数类事件（`is_stack`：Block..Cold）。
STACK_TYPES = frozenset(range(100, 111)) | frozenset({98, 99})
#: P0 普查（`s5647 census_families.cls_of`）的分类常量（逐项承用，勿改）。
ONE_SHOT_TYPES = frozenset({13, 19, 20, 21, 22, 106})
CHIP_HIT_TYPES = frozenset({1, 2})
CONTROL_TYPES = frozenset({7, 8, 9, 10, 11}) | frozenset({109, 110})
CONTROL_START_TYPES = frozenset({7, 9})  # InvulnerableStart / Stun（带 duration）
FATIGUE_FIRST_TICK = 17.0

#: 三段结构的白/黑名单（`825/报告/S5.640-5.649/S5.646-批1与快照面合并设计.md §2.7`：结构上防误用）。
FORBIDDEN_AS_FEATURE = ("round", "health_cap", "class", "opponent_health",
                        "n_items_self", "n_items_opp", "n_items",
                        "class_id", "t_cap")
NORMALIZER_KEYS = ("n_items_self", "n_items_opp", "per_board")

#: 缺口清单（`coverage.gaps`；单位＝一个缺口，不是一族）。
GAPS: tuple[dict[str, Any], ...] = (
    {"id": "stack_change_without_item", "reason": "not_instrumented",
     "note": "无 item 参数的层数变化不入事件流（Core/Buff.gd:171）⇒ 层数/毒层账本为下界",
     "stage": 1},
    {"id": "overheal", "reason": "unobservable",
     "note": ("vanilla Character.gd:747-749 只算局部变量（无事件、无 snapshot）；"
              "S5.651 后 sim 与 vanilla 一致写 item metrics['overheal'] ⇒ "
              "metrics 面可读、事件流仍无出口"),
     "stage": 1},
    {"id": "blocked_amount_event_face", "reason": "not_instrumented",
     "note": "block 吸收量只在 DamageResult.applyDamageReduction 入 metrics，事件只落格挡前值",
     "stage": 1},
    {"id": "no_producer_events", "reason": "no_producer",
     "note": "CooldownAdvance(24)/AttackSpeed(6)/CriticalResisted(11) 两端零产出点",
     "stage": 1},
    {"id": "dam_change_unreachable", "reason": "no_producer",
     "note": ("DamIncrease(18)/DamReduction(17)：vanilla 有产出点但守卫恒假"
              "（Character.gd:1376 item!=null × 27 调用点全单参）⇒ 实测恒 0（s5648 G3）"),
     "stage": 1},
    {"id": "G1_static_scalar_on_character", "reason": "not_instrumented",
     "note": "定值标量面（136 件/174 点）走装配期 descriptor/IR——**不在阶段 1**",
     "stage": 2},
    {"id": "G2_static_scalar_on_item", "reason": "not_instrumented",
     "note": "Item 面定值标量（bonusDamageFactor/staminaFactor…）同上，不在阶段 1",
     "stage": 2},
    {"id": "event_log_rejected_after_fight_end", "reason": "not_instrumented",
     "note": ("createEvent 已自增而 logEvent 在 ctx.fight_ended 后拒收"
              "（sim/combat_log.py:53-60）⇒ 末刻计数只进 Item.metrics、不入事件流"
              "（实测 OutofStamina 2 槽位差 1，见 run_summary.closure_differs）"),
     "stage": 1},
    {"id": "origin_name_only", "reason": "not_instrumented",
     "note": "事件 origin 只带物品名 ⇒ 同名多件在读数层不可分（按名字聚合）",
     "stage": 1},
    {"id": "seq_hole", "reason": "not_instrumented",
     "note": "createEvent 自增而 logEvent 战斗结束后拒收 ⇒ seq 每场有洞"
             "（825/报告/S5.640-5.649/S5.646-批1与快照面合并设计.md §2.8 B1）；"
             "本面无 seq→t 索引需求",
     "stage": 1},
)


# =========================================================================
# ② 纯函数：序列化 / 指纹
# =========================================================================
def canonical_json(obj: Any) -> str:
    """canonical JSON 文本（sort_keys + 最紧凑分隔 + UTF-8 原字符）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha256_text(text: str) -> str:
    return SELF_SHA_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _volatile_free(doc: Mapping[str, Any]) -> dict[str, Any]:
    """剔除易变字段后的视图（判据①「逐位一致」的数据面基准）。"""
    out = {k: v for k, v in doc.items() if k not in (SELF_SHA_FIELD,)}
    meta = dict(out.get("meta") or {})
    for k in ("generated_at", "wall_s", DATA_SHA_FIELD, SELF_SHA_FIELD):
        meta.pop(k, None)
    sv = meta.get("sim_version")
    if isinstance(sv, Mapping):
        sv = dict(sv)
        sv.pop("generated_at", None)
        meta["sim_version"] = sv
    out["meta"] = meta
    return out


def data_sha256(doc: Mapping[str, Any]) -> str:
    """数据面指纹（同盘同 seed 两次跑必须相等；与 `generated_at` 无关）。"""
    return sha256_text(canonical_json(_volatile_free(doc)))


def _doc_with_placeholder(doc: Mapping[str, Any]) -> dict[str, Any]:
    d = dict(doc)
    d[SELF_SHA_FIELD] = SELF_SHA_PLACEHOLDER
    return d


def doc_self_sha256(doc: Mapping[str, Any]) -> str:
    """产物自校验值＝整份产物 canonical JSON 的 sha256（自身字段换占位符）。"""
    return sha256_text(canonical_json(_doc_with_placeholder(doc)))


def declared_self_sha256(doc: Mapping[str, Any]) -> str | None:
    """读内嵌自校验值；缺字段/形态非法/未回填（占位符）→ `None`。"""
    val = doc.get(SELF_SHA_FIELD)
    if not isinstance(val, str) or val == SELF_SHA_PLACEHOLDER:
        return None
    if not val.startswith(SELF_SHA_PREFIX) or len(val) != len(SELF_SHA_PLACEHOLDER):
        return None
    body = val[len(SELF_SHA_PREFIX):]
    if any(c not in "0123456789abcdef" for c in body):
        return None
    return val


def embed_self_sha256(doc: dict[str, Any]) -> dict[str, Any]:
    """回填 `meta.data_sha256` + `self_sha256`，并做往返自检（硬报错）。"""
    meta = doc.get("meta")
    if not isinstance(meta, dict):
        raise SandbagError("产物缺 meta 段；拒绝回填自校验值")
    meta.pop(DATA_SHA_FIELD, None)
    meta[DATA_SHA_FIELD] = data_sha256(doc)
    doc.pop(SELF_SHA_FIELD, None)
    got = doc_self_sha256(doc)
    doc[SELF_SHA_FIELD] = got
    if declared_self_sha256(doc) != doc_self_sha256(doc):
        raise SandbagError("产物自校验回填自检失败（内嵌值与重算值不等）——拒绝写出")
    if meta[DATA_SHA_FIELD] != data_sha256(doc):
        raise SandbagError("数据面指纹回填自检失败（重算不等）——拒绝写出")
    return doc


# =========================================================================
# ③ 输入面：盘面 JSON
# =========================================================================
def _as_rows(value: Any, where: str) -> list[list[int]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SandbagError(f"{where} 必须是行列表（[[gid,x,y,rot], ...]）")
    rows: list[list[int]] = []
    for i, r in enumerate(value):
        if not isinstance(r, (list, tuple)) or len(r) != 4:
            raise SandbagError(f"{where}[{i}] 行格式错（需 4 元 [gid,x,y,rot]，"
                               f"实际 {r!r}）")
        try:
            rows.append([int(r[0]), int(r[1]), int(r[2]), int(r[3])])
        except (TypeError, ValueError) as exc:
            raise SandbagError(f"{where}[{i}] 非整数：{r!r}") from exc
    return rows


def _as_sockets(value: Any, where: str,
                n_rows: int) -> list[list[str] | None]:
    """`p_sockets/o_sockets` 解析：**逐行对齐**（长度必须等于 rows 数）。

    口径同 `ablation.build_side(sockets=...)`：每行 `null`（无镶嵌）或
    宝石名字符串列表。形状不合法即硬报错，不静默补 `null`/不截断。
    """
    if value is None:
        return [None] * n_rows
    if not isinstance(value, list):
        raise SandbagError(
            f"{where} 必须是列表（逐行对齐 [[宝石名, ...], ...] 或 null）")
    if len(value) != n_rows:
        raise SandbagError(
            f"{where} 长度 {len(value)} != 该侧 rows {n_rows}"
            "（sockets 与 rows 逐项对齐口径）")
    out: list[list[str] | None] = []
    for i, entry in enumerate(value):
        if entry is None:
            out.append(None)
            continue
        if not isinstance(entry, (list, tuple)):
            raise SandbagError(
                f"{where}[{i}] 必须是 null 或宝石名列表（实际 {entry!r}）")
        names: list[str] = []
        for j, gem in enumerate(entry):
            if not isinstance(gem, str) or not gem:
                raise SandbagError(
                    f"{where}[{i}][{j}] 必须是非空宝石名字符串（实际 {gem!r}）")
            names.append(gem)
        out.append(names)
    return out


def parse_t_caps(values: Iterable[Any] | None) -> list[float | None]:
    """t_cap 列表解析：数字 / `inf` 系 token → `float` 或 `None`（不截断）。"""
    if values is None:
        return list(DEFAULT_T_CAPS)
    out: list[float | None] = []
    for v in values:
        if v is None:
            out.append(None)
            continue
        if isinstance(v, str):
            tok = v.strip().lower()
            if tok in INF_TOKENS:
                out.append(None)
                continue
            try:
                v = float(tok)
            except ValueError as exc:
                raise SandbagError(f"t_cap 非法：{v!r}（数字或 inf/null）") from exc
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise SandbagError(f"t_cap 非法：{v!r}") from exc
        if f <= 0:
            raise SandbagError(f"t_cap 必须为正（实际 {f}）")
        out.append(f)
    if not out:
        raise SandbagError("t_caps 为空（至少一档；不截断写 inf/null）")
    return out


# =========================================================================
# ③ bis 双 cap：累计伤害截断 + 回合定档表（S5.656）
# =========================================================================
ROUND_CAPS_SCHEMA = "bpb.round_caps.v1"
ROUND_CAPS_REL = ("825", "code", "python", "sim", "data", "round_caps.json")
#: 两 cap「同一时刻都到」的判定容差（秒）。显式暴露在产物里，**不掩盖谁先到**。
SIMULTANEOUS_TOL_S = 0.25
#: 时刻比较容差（秒）＝`AXIS.t_precision`（6 位小数）。理由：`duration` 与事件 `t`
#: 各自 round 到 6 位，末刻事件可能比 `duration` 大 1e-7 级 —— 双 cap 窗口按
#: `t <= t_eff + T_EPS` 取行，避免把「战斗末刻」的伤害/层数误裁掉（那是精度，不是截断）。
T_EPS = 1e-6
CAP_TRIGGER_KEYS = ("t_cap", "damage_cap", "both_simultaneous", "none")

DUAL_CAP_ASSUMPTION = (
    "双 cap `(t_cap, damage_cap)`：两者**都随回合档变化**，定档由该档分布给出"
    "（覆盖率≈90%，`coverage_share` 可复算）；禁为迁就既有读数倒推。"
    "窗口终点 `t_eff = min(t_cap, t_at(累计伤害≥damage_cap), t_end)`；"
    "累计伤害＝**双侧**命中类事件（type∈CHIP_HIT_TYPES 且有 damage）之和，"
    "`t` 只读事件时刻（禁反推/禁插值）。`t_eff < t_end` ⇒ 窗口截断："
    "复用 `right_censored` 语义（窗口末层仍 >0 且 t_loss 未观测 ⇒ 显式删失），"
    "**禁补全/外推**（不假定存活到战斗结束）。两 cap 在 `|Δt| ≤ tolerance_s` 内"
    "都到 ⇒ `both_simultaneous`（tol 显式暴露；逐场 `cap_delta_s` 记录谁先到）。")


def _repo_root() -> str:
    """本文件所在仓库根（`<root>/825/code/python/sim/sandbag.py` 上溯四级）。"""
    return os.path.abspath(os.path.join(_HERE, "..", "..", "..", ".."))


def round_caps_path() -> str:
    """回合定档表路径（仓库内数据文件，非产物）。"""
    return os.path.join(_repo_root(), *ROUND_CAPS_REL)


def load_round_caps(path: str | None = None) -> dict[str, Any]:
    """`bpb.round_caps.v1` 定档表 → `{schema, source, tiers, table{r: entry}, sha256}`。

    缺失/解析失败/schema 不符/档位非法 ⇒ **硬报错**（无默认档回落：定档缺失时
    宁可红，也不静默用拍脑袋的数）。
    """
    p = path or round_caps_path()
    if not os.path.isfile(p):
        raise SandbagError(f"回合定档表缺失：{p}（禁回落默认档；先用定档脚本生成）")
    with open(p, encoding="utf-8") as fh:
        try:
            doc = json.load(fh)
        except json.JSONDecodeError as exc:
            raise SandbagError(f"回合定档表 JSON 解析失败：{p}（{exc}）") from exc
    if not isinstance(doc, Mapping):
        raise SandbagError(f"回合定档表顶层必须是对象：{p}")
    if doc.get("schema") != ROUND_CAPS_SCHEMA:
        raise SandbagError(f"回合定档表 schema {doc.get('schema')!r} != "
                           f"{ROUND_CAPS_SCHEMA!r}（不做兼容）")
    tiers = doc.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise SandbagError("回合定档表缺 tiers（非空列表）")
    table: dict[int, dict[str, Any]] = {}
    for i, t in enumerate(tiers):
        where = f"tiers[{i}]"
        if not isinstance(t, Mapping):
            raise SandbagError(f"{where} 必须是对象")
        r = t.get("round")
        if not isinstance(r, int) or isinstance(r, bool) or r < 1:
            raise SandbagError(f"{where}.round 必须是 ≥1 整数（实际 {r!r}）")
        if r in table:
            raise SandbagError(f"回合档重复：round={r}")
        for key in ("t_cap", "damage_cap"):
            v = t.get(key)
            if not isinstance(v, (int, float)) or isinstance(v, bool) \
                    or float(v) <= 0:
                raise SandbagError(f"{where}.{key} 必须是正数（实际 {v!r}）")
        table[r] = {
            "round": r,
            "t_cap": float(t["t_cap"]),
            "damage_cap": float(t["damage_cap"]),
            "n": t.get("n"),
            "coverage_t": t.get("coverage_t"),
            "coverage_d": t.get("coverage_d"),
            "coverage_joint": t.get("coverage_joint"),
            "q_t": t.get("q_t", t.get("quantile")),
            "source": t.get("source") or doc.get("source"),
        }
    out = {k: v for k, v in doc.items() if k != "tiers"}
    out["tiers"] = [dict(t) for t in tiers]
    out["table"] = table
    out["sha256"] = sha256_text(canonical_json(dict(doc)))
    out["path"] = p
    return out


def caps_for_round(round_caps: Mapping[str, Any], round_no: int) -> dict[str, Any]:
    """回合档 → `{round, t_cap, damage_cap, ...}`；档位缺失 ⇒ **硬报错**。"""
    table = round_caps.get("table") if isinstance(round_caps, Mapping) else None
    if not table:
        raise SandbagError("回合定档表缺 `table`（先 load_round_caps()）")
    r = int(round_no)
    if r not in table:
        raise SandbagError(f"回合定档表无 round={r} 档（现有 {sorted(table)}）"
                           "（禁回落：缺档＝定档面缺口，须先补分布）")
    return dict(table[r])


def dual_caps_key(round_no: int, caps: Mapping[str, Any]) -> str:
    """双 cap 窗口**后缀**：`r<n>:<t_cap>/<damage_cap>`（沿用 `format(cap,'g')` 风格）。

    S5.677 起窗口键＝`<device>|<后缀>`（装置维度是键的**第一维**，
    见 `device_window_key()`）——本函数只产出后缀，不再单独作为窗口键。
    """
    return "r%d:%s/%s" % (int(round_no), format(float(caps["t_cap"]), "g"),
                          format(float(caps["damage_cap"]), "g"))


# =========================================================================
# ③ ter 装置（device）维度（S5.677；用户 2026-10-18 裁决「木桩单独档表 A」）
# =========================================================================
#: 窗口键的装置分隔符。**只按它切第一刀**：装置名里可能带 `:`（`spec:cleanse_hi`），
#: 后缀里本就带 `:`（`r12:30/1318`），故 `|` 是唯一无歧义分隔符。
DEVICE_SEP = "|"
#: 装置枚举前三级（专项档写作 `spec:<档名>`）。
DEVICE_REAL = "real"        # 真实对局（对手盘面来自真实排位阵容，桩侧无 dummy 块）
DEVICE_INF = "inf"          # 无限血桩（tier.kind=infinite）
DEVICE_AVG = "avg"          # 每回合平均桩（tier.kind=round_average，回合在窗口后缀 r<n>）
DEVICE_SPEC_PREFIX = "spec:"  # 专项桩（tier.kind=special）＋ D0 白板桩（spec:d0）
#: 装置名合法形态（整串匹配；`spec:` 后为档名）。
DEVICE_RE = re.compile(r"^(?:real|inf|avg|spec:[a-z0-9_]+)$")
#: D0（无 dummy 块的空盘白板桩）的装置名——它**不在** 25 档桩档表内（板面
#: `dummy_health` 直接给血量），故显式登记为专项档，而不是冒充 `real`。
DEVICE_D0 = DEVICE_SPEC_PREFIX + "d0"

DEVICE_CAPS_ASSUMPTION = (
    "**cap 数值只来自一张表**（`sim/data/round_caps.json`，18 回合档，定档＝该档 "
    "sim 同回合盘分布 q90）；装置维度只回答「这个窗口是在哪台装置上算的」，**不换 "
    "cap 数值**。理由：①真机语料无 `duration`/`damage` 字段（S5.656 §3·1）⇒ 拿不到"
    "木桩口径的真实分布；②若用装置**自身**分布定 cap，cap 就由被测量对象定义"
    "（自证），且同一窗口在各装置上数值不同 ⇒ 曲线不可比。因此木桩窗口与真实对局"
    "窗口共用同一组 cap 数值、按 `r<回合>` 查同一张表，跨装置可比性由「同 caps」保证。"
    "**代价（如实登记）**：木桩上双 cap 的截断语义可能与真实对局不同——`inf` 桩不死"
    "且桩侧不出伤 ⇒ `damage_cap` 永不触发（`cap_triggered=none`）、`t_cap` 也可能不触发"
    "（疲劳先终结）；`avg` 低血量档 `t_end < t_cap` ⇒ 大量 `ended_before_caps`。这些"
    "事实逐窗口登记在 `windows[<device>|<key>]` 的 `cap_triggered`/"
    "`n_fights_ended_before_caps`/`n_fights_censored` 里，**禁把覆盖率 0.9 的语义"
    "搬到木桩窗口上**。"
)


def time_cap_key(t_cap: float | None) -> str:
    """时间维单 cap 的窗口**后缀**：`format(cap,'g')`；不截断写 `inf`。"""
    return "inf" if t_cap is None else format(float(t_cap), "g")


def device_window_key(device: str, key: str) -> str:
    """装置 + 窗口后缀 → **窗口键** `<device>|<key>`（S5.677 唯一构造入口）。"""
    dev = str(device)
    if not DEVICE_RE.match(dev):
        raise SandbagError(f"装置名非法：{dev!r}（只允许 real／inf／avg／spec:<档名>）")
    suffix = str(key)
    if not suffix:
        raise SandbagError(f"窗口后缀为空（装置 {dev!r}）")
    if DEVICE_SEP in suffix:
        raise SandbagError(f"窗口后缀不得含装置分隔符 {DEVICE_SEP!r}：{suffix!r}")
    return f"{dev}{DEVICE_SEP}{suffix}"


def split_window_key(key: str) -> tuple[str, str]:
    """窗口键 → `(device, 后缀)`；缺装置前缀/装置非法 ⇒ **硬报错**（禁无装置命名空间）。"""
    text = str(key)
    dev, sep, suffix = text.partition(DEVICE_SEP)
    if not sep:
        raise SandbagError(f"窗口键缺装置前缀（须为 `<device>|{text}`）：{text!r}")
    if not DEVICE_RE.match(dev):
        raise SandbagError(f"窗口键装置前缀非法：{text!r}（装置 {dev!r}）")
    if not suffix:
        raise SandbagError(f"窗口键缺后缀：{text!r}")
    return dev, suffix


#: `meta.round_caps` 里装置维度新增的键（回滚视图剔除；模块级常量便于复用/测试）。
DEV_KEYS_ROUND_CAPS: tuple[str, ...] = ("devices", "caps_provenance")


def device_rollback_view(doc: Mapping[str, Any]) -> dict[str, Any]:
    """**审计用**回滚视图：剔除装置维度，还原成 `bpb.readout.v1` 形状的只读副本。

    仅用于「只增不改」判据（S5.655/656/666/667 的验收方式）——**不是**读写兼容层：
    生产/读取路径一律只认 `<device>|<后缀>`（`validate_readout()` 硬拒无装置键），
    本函数只把新产物投影回旧形状，供与改动前产物逐位比对。

    碰撞即报错：同一后缀出现在多个装置下（`real|30` 与 `inf|30`）⇒ 旧形状无法
    无损表达，抛 `SandbagError`（多装置产物不能做单形状回滚）。
    """
    out: dict[str, Any] = _copy.deepcopy(dict(doc))
    meta = out.get("meta")
    if isinstance(meta, dict):
        for k in ("devices", "device_caps"):
            meta.pop(k, None)
        rc = meta.get("round_caps")
        if isinstance(rc, dict):
            for k in DEV_KEYS_ROUND_CAPS:
                rc.pop(k, None)
    for b in out.get("boards") or []:
        if isinstance(b, dict):
            b.pop("device", None)
    for f in out.get("fights") or []:
        if isinstance(f, dict):
            f.pop("device", None)
    win_map = out.get("windows") or {}
    flat: dict[str, Any] = {}
    for k, v in win_map.items():
        _dev, suffix = split_window_key(str(k))
        if suffix in flat:
            raise SandbagError(f"装置回滚撞键：后缀 {suffix!r} 出现在多台装置下"
                               "（旧形状无法无损表达）")
        vv = _copy.deepcopy(v)
        if isinstance(vv, dict):
            vv.pop("device", None)
        flat[suffix] = vv
    out["windows"] = flat
    rc_out = out.get("round_caps")
    if isinstance(rc_out, dict) and isinstance(rc_out.get("windows"), list):
        rc_out["windows"] = [split_window_key(str(k))[1]
                             for k in rc_out["windows"]]
    rs = out.get("run_summary")
    if isinstance(rs, dict) and isinstance(rs.get("dual_windows"), list):
        rs["dual_windows"] = [split_window_key(str(k))[1]
                              for k in rs["dual_windows"]]
    axis = out.get("axis")
    if isinstance(axis, dict):
        dc = (axis.get("window") or {}).get("dual_cap")
        if isinstance(dc, dict):
            for k in ("device_sep", "devices", "caps_provenance"):
                dc.pop(k, None)
    out["schema"] = "bpb.readout.v1"
    return out


def nearest_rank_quantile(values: Sequence[float],
                          q: float) -> float | None:
    """最近秩分位（**朝上取整**）：≥ q 分位的最小样本值；空样本 ⇒ None（禁填 0）。

    「朝上取整」保证 `coverage_share(values, cap) ≥ q`（覆盖率不因取整掉下来）。
    """
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    if not 0.0 < float(q) <= 1.0:
        raise SandbagError(f"分位 q 必须在 (0,1]（实际 {q!r}）")
    k = int(_math.ceil(float(q) * len(vals) - 1e-12))
    return vals[max(1, min(k, len(vals))) - 1]


def coverage_share(values: Sequence[float], cap: float | None) -> float | None:
    """覆盖率复算＝`#{v ≤ cap} / n`（含等号；`cap` 空或样本空 ⇒ None，禁填 0）。"""
    if cap is None:
        return None
    vals = [float(v) for v in values]
    if not vals:
        return None
    return sum(1 for v in vals if v <= float(cap) + 1e-12) / len(vals)


# ---------------------------------------------------------------- 伤害时间序列
def cumulative_damage_series(records: Sequence[Mapping[str, Any]]
                             ) -> list[tuple[float, float]]:
    """`(t, 累计伤害)` 阶梯点：只取**命中类**事件（`CHIP_HIT_TYPES`）的 `damage`。

    同一 `t` 的多条命中合并成一个台阶（同一时刻的累计值唯一）；
    无 `t`/无 `damage` 的记录跳过（禁凭 seq 反推时刻）。排序按 `(t, 原序)`。
    """
    ev: list[tuple[float, int, float]] = []
    for i, r in enumerate(records):
        try:
            etype = int(r.get("type", -1))
        except (TypeError, ValueError):
            continue
        if etype not in CHIP_HIT_TYPES:
            continue
        dmg = r.get("damage")
        t = r.get("t")
        if dmg is None or t is None:
            continue
        ev.append((float(t), i, float(dmg)))
    ev.sort(key=lambda x: (x[0], x[1]))
    out: list[tuple[float, float]] = []
    cum = 0.0
    for t, _i, d in ev:
        cum += d
        if out and abs(out[-1][0] - t) <= 1e-12:
            out[-1] = (t, cum)
        else:
            out.append((t, cum))
    return out


def total_damage(records: Sequence[Mapping[str, Any]]) -> float:
    """整场累计伤害（与 `cumulative_damage_series` 末值**同源同口径**）。

    只取命中类事件且有 `damage` **且有 `t`**（无时刻的记录不进，禁反推时刻）。
    """
    tot = 0.0
    for r in records:
        try:
            etype = int(r.get("type", -1))
        except (TypeError, ValueError):
            continue
        if etype not in CHIP_HIT_TYPES:
            continue
        if r.get("damage") is None or r.get("t") is None:
            continue
        tot += float(r["damage"])
    return tot


def _damage_at(series: Sequence[tuple[float, float]], t: float) -> float:
    val = 0.0
    for tt, cum in series:
        if tt <= t + 1e-12:
            val = cum
        else:
            break
    return val


def _damage_cap_reached_at(series: Sequence[tuple[float, float]],
                           damage_cap: float) -> float | None:
    """首次「累计伤害 ≥ damage_cap」的事件时刻；整场都没到 ⇒ None。"""
    for t, cum in series:
        if cum >= float(damage_cap) - 1e-12:
            return float(t)
    return None


def cap_cut(records: Sequence[Mapping[str, Any]], *,
            t_cap: float | None, damage_cap: float | None,
            t_end: float | None = None,
            tolerance_s: float = SIMULTANEOUS_TOL_S) -> dict[str, Any]:
    """双 cap 窗口终点（纯函数）：谁先到、截在哪一刻。

    `t_eff = min(t_cap, t_at(累计伤害≥damage_cap), t_end)`；`cap_triggered`：
    `t_cap`／`damage_cap`／`both_simultaneous`（`|Δt| ≤ tolerance_s`）／
    `none`（两 cap 都没在战斗内触发＝战斗自己先结束）。
    右删失语义**不在此处判定**（层数面在 `stack_seconds`/`stock` 侧按 `t_eff` 重算），
    本函数只给「窗口截在哪、为什么、超出多少」。
    """
    t_cap_f = None if t_cap is None else float(t_cap)
    d_cap_f = None if damage_cap is None else float(damage_cap)
    if t_cap_f is None and d_cap_f is None:
        raise SandbagError("双 cap 至少要给一档（t_cap / damage_cap）")
    if t_cap_f is not None and t_cap_f <= 0:
        raise SandbagError(f"t_cap 必须为正（实际 {t_cap_f}）")
    if d_cap_f is not None and d_cap_f <= 0:
        raise SandbagError(f"damage_cap 必须为正（实际 {d_cap_f}）")
    series = cumulative_damage_series(records)
    if t_end is None:
        t_end_f = 0.0
        for r in records:
            if r.get("t") is not None:
                t_end_f = max(t_end_f, float(r["t"]))
    else:
        t_end_f = float(t_end)
    t_dmg = (_damage_cap_reached_at(series, d_cap_f)
             if d_cap_f is not None else None)
    cands: list[tuple[str, float]] = []
    if t_cap_f is not None:
        cands.append(("t_cap", t_cap_f))
    if t_dmg is not None:
        cands.append(("damage_cap", t_dmg))
    inner = [(k, t) for k, t in cands if t < t_end_f - T_EPS]
    if inner:
        t_eff = min(t for _k, t in inner)
        near = [k for k, t in inner if abs(t - t_eff) <= float(tolerance_s) + 1e-12]
        triggered = "both_simultaneous" if len(near) > 1 else near[0]
    else:
        t_eff = t_end_f
        triggered = "none"
    dmg_total = total_damage(records)
    dmg_at = _damage_at(series, t_eff)
    caps_hit_both = bool(t_cap_f is not None and t_dmg is not None
                         and t_end_f > t_cap_f + T_EPS
                         and t_dmg < t_end_f - T_EPS)
    return {
        "t_cap": t_cap_f,
        "damage_cap": d_cap_f,
        "t_end": t_end_f,
        "t_damage_cap": t_dmg,
        "t_eff": t_eff,
        "cap_triggered": triggered,
        "tolerance_s": float(tolerance_s),
        "t_eps": T_EPS,
        "cap_delta_s": (None if (t_dmg is None or t_cap_f is None)
                        else t_dmg - t_cap_f),
        "caps_hit_both": caps_hit_both,
        "truncated": bool(t_eff < t_end_f - T_EPS),
        "damage_total": dmg_total,
        "damage_at_cut": dmg_at,
        "damage_after_cut": dmg_total - dmg_at,
        "frac_time_in_window": (t_eff / t_end_f) if t_end_f > 0 else None,
        "frac_damage_in_window": (dmg_at / dmg_total) if dmg_total > 1e-12 else None,
        "n_damage_events": len(series),
    }


def validate_board_doc(doc: Mapping[str, Any]) -> None:
    """盘面文档硬校验（问题即抛错，不静默剔行/不猜默认值）。"""
    if not isinstance(doc, Mapping):
        raise SandbagError("盘面 JSON 顶层必须是对象")
    if doc.get("schema") != SCHEMA_BOARD:
        raise SandbagError(f"盘面 schema {doc.get('schema')!r} != {SCHEMA_BOARD!r}"
                           "（不做兼容）")
    boards = doc.get("boards")
    if not isinstance(boards, list) or not boards:
        raise SandbagError("盘面缺 boards（非空列表）")
    seen: set[str] = set()
    for i, b in enumerate(boards):
        where = f"boards[{i}]"
        if not isinstance(b, Mapping):
            raise SandbagError(f"{where} 必须是对象")
        bid = b.get("board_id")
        if not isinstance(bid, str) or not bid:
            raise SandbagError(f"{where}.board_id 必须是非空字符串")
        if bid in seen:
            raise SandbagError(f"board_id 重复：{bid!r}")
        seen.add(bid)
        _as_rows(b.get("p_rows"), f"{where}.p_rows")
        _as_rows(b.get("o_rows"), f"{where}.o_rows")
        # A-3：宝石镶嵌面（逐行对齐；形状错即硬报错）
        p_rows_n = len(_as_rows(b.get("p_rows"), f"{where}.p_rows"))
        o_rows_n = len(_as_rows(b.get("o_rows"), f"{where}.o_rows"))
        _as_sockets(b.get("p_sockets"), f"{where}.p_sockets", p_rows_n)
        _as_sockets(b.get("o_sockets"), f"{where}.o_sockets", o_rows_n)
        for key in ("p_health", "dummy_health"):
            val = b.get(key)
            if not isinstance(val, (int, float)) or val <= 0:
                raise SandbagError(f"{where}.{key} 必须是正数（实际 {val!r}）")
        rnd = b.get("round")
        if not isinstance(rnd, int) or rnd < 1:
            raise SandbagError(f"{where}.round 必须是 ≥1 整数（实际 {rnd!r}）")
        dmy = b.get("dummy")
        if dmy is not None:
            if not isinstance(dmy, Mapping):
                raise SandbagError(f"{where}.dummy 必须是对象（桩参数向量）")
            bad = set(dmy) - set(DUMMY_BLOCK_KEYS)
            if bad:
                raise SandbagError(f"{where}.dummy 含未知键：{sorted(bad)}"
                                   f"（只允许 {list(DUMMY_BLOCK_KEYS)}）")
    seeds = doc.get("seeds")
    if seeds is not None:
        if not isinstance(seeds, list) or not seeds:
            raise SandbagError("seeds 给了就必须是非空列表")
        for s in seeds:
            if not isinstance(s, int) or s < 0:
                raise SandbagError(f"seed 必须是非负整数（实际 {s!r}）")
    parse_t_caps(doc.get("t_caps"))


def load_board_doc(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        try:
            doc = json.load(fh)
        except json.JSONDecodeError as exc:
            raise SandbagError(f"盘面 JSON 解析失败：{path}（{exc}）") from exc
    validate_board_doc(doc)
    return doc


def board_input_sha256(doc: Mapping[str, Any]) -> str:
    """输入面指纹（盘面文档 canonical；`check --board` 的漂移判据）。"""
    return sha256_text(canonical_json(dict(doc)))


def normalize_board(doc: Mapping[str, Any]) -> dict[str, Any]:
    """校验后的规范化视图（默认值显式化 ⇒ 指纹稳定）。"""
    validate_board_doc(doc)
    boards = []
    for b in doc["boards"]:
        slot = {
            "board_id": str(b["board_id"]),
            "p_rows": _as_rows(b.get("p_rows"), f"{b['board_id']}.p_rows"),
            "o_rows": _as_rows(b.get("o_rows"), f"{b['board_id']}.o_rows"),
            "p_health": float(b["p_health"]),
            "dummy_health": float(b["dummy_health"]),
            "round": int(b["round"]),
            "class": None if b.get("class") is None else int(b["class"]),
            "round_idx": b.get("round_idx"),
            "run_idx": b.get("run_idx"),
            "rating": b.get("rating"),
        }
        if b.get("dummy") is not None:      # S5.667：桩参数向量（缺省＝D0 空盘）
            slot["dummy"] = dict(b["dummy"])
        # A-3：宝石面只在给出时显式化（缺省不落键 ⇒ 既有产物形状逐位不变）
        for side in ("p", "o"):
            key = f"{side}_sockets"
            if b.get(key) is not None:
                slot[key] = _as_sockets(b[key],
                                        f"{b['board_id']}.{key}",
                                        len(slot[f"{side}_rows"]))
        boards.append(slot)
    seeds = doc.get("seeds")
    return {
        "schema": SCHEMA_BOARD,
        "boards": boards,
        "seeds": [int(s) for s in (seeds if seeds is not None
                                   else range(DEFAULT_SEEDS))],
        "t_caps": parse_t_caps(doc.get("t_caps")),
    }


# =========================================================================
# ④ 效果条目投影（`effect` 行）——纯函数
# =========================================================================
def _type_code(raw: Any) -> int | None:
    if isinstance(raw, str) and raw.startswith("type:"):
        try:
            return int(raw[5:])
        except ValueError:
            return None
    return None


def origin_view(rec: Mapping[str, Any]) -> dict[str, Any]:
    """origin → `{kind, raw, type_code, name, gid}`（gid 由调用方补）。

    `kind`：`item`（物品名）/ `env`（`type:` 且属六个 env_id）/ `terminal`
    （Win/Loss）/ `none`（无 origin 或 `type:` 但无环境语义）。**判据不看 `side`**。
    """
    raw = rec.get("origin")
    code = _type_code(raw)
    if code is not None:
        if code in ENV_IDS:
            kind = "env"
        elif code in TERMINAL_CODES:
            kind = "terminal"
        else:
            kind = "none"
        return {"kind": kind, "raw": raw, "type_code": code,
                "name": None, "gid": None,
                "note": ("non_env_type_origin" if kind == "none"
                         and code in NON_ENV_TYPE_CODES else None)}
    if isinstance(raw, str) and raw:
        return {"kind": "item", "raw": raw, "type_code": None,
                "name": raw, "gid": None, "note": None}
    return {"kind": "none", "raw": raw, "type_code": None, "name": None,
            "gid": None, "note": "no_origin"}


def families_of(rec: Mapping[str, Any]) -> list[str]:
    """事件 → 族清单（承 `s5647 census_families.cls_of`，撤 `static_modifier`）。

    一条事件可同时属多族（普查口径允许）：本函数返回**全集**，消费端按
    `primary`（首个）分桶、按全集计覆盖率。
    """
    t = int(rec["type"])
    tval = rec.get("t")
    out: list[str] = []
    if t == 0:
        out.append("periodic_pulse")
        if tval is not None and float(tval) <= 0.5:
            out.append("one_shot_event")
    if t in ONE_SHOT_TYPES and tval is not None and float(tval) <= 0.5:
        out.append("one_shot_event")
    if t in STACK_TYPES:
        out.append("persistent_stock")
        if t == 104:
            out.append("reactive_reflect")
        if t in (109, 110):
            out.append("control")
        if t == 100:
            out.append("damage_reduction_chain")
    if rec.get("parent") is not None:
        out.append("reactive_trigger")
    if t in CHIP_HIT_TYPES:
        code = _type_code(rec.get("origin"))
        if code is not None:
            if code in ENV_IDS:
                out.append("environment_source")
            if code == 104:
                out.append("reactive_reflect")
        else:
            out.append("damage_reduction_chain")
    if t == 2:
        out.append("multiplicative_amplification")
    if t in CONTROL_TYPES:
        out.append("control")
    if t == 12:
        out.append("healing_efficiency")
    return out


def _tick_of(env_code: int | None, tval: float | None) -> tuple[int | None, str | None]:
    """环境面 tick_index（时钟口径见 `CombatTimer`/`Character.on_tick`）。

    * 毒/再生：1s 交替 tick（`tickCounter%2`：偶=再生、奇=毒）⇒ `tick_index`
      取 `round(t)`（t=1.0 为首 tick）；
    * 疲劳：t=17 首 tick、其后 1s（`CombatTimer.gd:145-180`）⇒ `tick_index
      = round(t) - 16`；
    * 尖刺/不可治疗/吸血：**响应型，无自有时钟** ⇒ `None`（reason 单列）。
    """
    if env_code is None or tval is None:
        return None, None
    if env_code == 99:
        return int(round(float(tval))) - 16, "fatigue_3s_then_1s"
    if env_code in (102, 108):
        return int(round(float(tval))), "poison_regen_1s_alternating"
    return None, ENV_IDS[env_code]["tick_missing"]


def project_records(records: Sequence[Mapping[str, Any]],
                    roster: Mapping[str, Mapping[str, int]],
                    ) -> list[dict[str, Any]]:
    """`CombatResult.records` → `effect` 行（主键 `(t, seq, side)`）。

    `roster`：`{side_str: {物品名: gid}}`（由装配面 placements 提供；缺失 → gid=null）。
    **只读** `records` 字段，不重算 `t`、不插值缺失。

    ⚠ `side` 语义**随事件类型而变**（口径登记）：命中类事件（`create_event_attack`）
    的 `side`＝**施放方**；层数事件（`create_event_stack`）的 `side`＝**层持有方**
    （给对手上毒/上尖刺时是**对手侧**）。⇒ 物品归属侧另算，见
    `derived.item_owner_side`（按名字在两侧 roster 中的唯一归属判定；两侧都有 ⇒ null
    + reason，**不猜**）。
    """
    depth: dict[int, int] = {}
    rows: list[dict[str, Any]] = []
    for rec in records:
        seq = rec.get("seq")
        parent = rec.get("parent")
        chain_depth: int | None
        if parent is None:
            chain_depth = 0
        else:
            pdep = depth.get(int(parent))
            chain_depth = None if pdep is None else pdep + 1
        if seq is not None and chain_depth is not None:
            depth[int(seq)] = chain_depth
        side = rec.get("side")
        ov = origin_view(rec)
        owner_side: int | None = None
        owner_note: str | None = None
        if ov["kind"] == "item":
            name = ov["name"]
            owners = [int(k) for k in ("0", "1")
                      if name in (roster.get(k) or {})]
            if len(owners) == 1:
                owner_side = owners[0]
                ov["gid"] = (roster.get(str(owners[0])) or {}).get(name)
            elif len(owners) > 1:
                owner_note = "ambiguous_both_sides"
                ov["gid"] = (roster.get(str(owners[0])) or {}).get(name)
            else:
                owner_note = "not_in_roster"
        fams = families_of(rec)
        params = dict(rec.get("params") or {})
        tval = rec.get("t")
        env_code = ov["type_code"] if ov["kind"] == "env" else None
        tick_index, tick_clock = _tick_of(env_code, tval)
        etype = int(rec["type"])
        is_marker = ("resisted" in params) or ("protected" in params)
        level_effect = None
        if etype in STACK_TYPES and not is_marker:
            amt = rec.get("amount")
            if amt is not None:
                level_effect = "gain" if amt > 0 else ("lose" if amt < 0 else "none")
        rules: list[str] = []
        if ov["kind"] == "item":
            rules.append("origin_item")
        elif ov["kind"] == "env":
            rules.append("origin_env_type_prefix")
        elif ov["kind"] == "terminal":
            rules.append("terminal_event")
        elif ov["kind"] == "none":
            rules.append("no_origin" if ov["raw"] is None else "non_env_type_origin")
        if parent is not None:
            rules.append("parent_chain")
        if is_marker:
            rules.append("level_unchanged_marker")
        tags = ["effect", "time", "param"]
        if ov["kind"] in ("item", "env"):
            tags.append("attribution")
        if ov["kind"] == "env":
            tags.append("env")
        if parent is not None:
            tags.append("chain")
        if is_marker:
            tags.append("level_marker")
        if ov["kind"] == "terminal":
            tags.append("terminal")
        rows.append({
            "seq": seq,
            "t": tval,
            "type": etype,
            "type_name": TYPE_NAMES.get(etype, str(etype)),
            "family": fams,
            "family_primary": fams[0] if fams else None,
            "origin": ov,
            "attribution": {
                "direct": ov["kind"] == "item",
                "via_parent": parent is not None,
                "chain_depth": chain_depth,
                "rules": rules,
            },
            "target": rec.get("target"),
            "parent": parent,
            "amount": rec.get("amount"),
            "damage": rec.get("damage"),
            "damage_type": rec.get("damage_type"),
            "side": side,
            "params": params,
            "derived": {
                "tick_index": tick_index,
                "tick_clock": tick_clock,
                "level_effect": level_effect,
                "is_level_change": bool(etype in STACK_TYPES and not is_marker),
                "item_owner_side": owner_side,
                "item_owner_note": owner_note,
                "block_unblock_amount": (
                    -rec.get("amount") if etype == 100
                    and not params.get("used") and (rec.get("amount") or 0) < 0
                    else None),
            },
            "axis_tags": tags,
            "estimator": {"kind": "sample", "n": 1},
        })
    return rows


def key_collisions(rows: Sequence[Mapping[str, Any]]) -> int:
    keys = [(r["t"], r["seq"], r["side"]) for r in rows]
    return len(keys) - len(set(keys))


# =========================================================================
# ⑤ 归因补全：环境面 / 毒层账本 / 层数账本（全在读数层）
# =========================================================================
def env_view(rows: Sequence[Mapping[str, Any]],
             t_cap: float | None = None) -> dict[str, Any]:
    """环境面单列视图（六个 `env_id` 各带 `tick_index`；**不入任何物品**）。

    另给 `clock_consistency`：时钟推算的 `tick_index` 与「同类事件出现序」
    是否同步——两者不一致即登记（不静默改口径）。
    """
    out: dict[str, Any] = {"by_env": {}, "n_env_records": 0,
                           "clock_consistency": {}}
    for code, spec in ENV_IDS.items():
        env_id = str(spec["env_id"])
        out["by_env"][env_id] = {
            "code": code,
            "clock": spec["clock"],
            "tick_missing": spec["tick_missing"],
            "n": 0,
            "n_damage": 0,
            "n_heal": 0,
            "n_stack_events": 0,
            "damage": 0.0,
            "amount_sum": 0.0,
            "tick_indices": [],
            "tick_ordinals": [],
            "by_side": {},
            "by_target": {},
        }
    for r in rows:
        ov = r["origin"]
        if ov["kind"] != "env":
            continue
        if t_cap is not None and (r["t"] is None or float(r["t"]) > t_cap):
            continue
        code = int(ov["type_code"])
        env_id = str(ENV_IDS[code]["env_id"])
        rec = out["by_env"][env_id]
        rec["n"] += 1
        out["n_env_records"] += 1
        etype = int(r["type"])
        if etype in CHIP_HIT_TYPES:
            rec["n_damage"] += 1
            rec["damage"] += float(r["damage"] or 0)
        elif etype == 12:
            rec["n_heal"] += 1
        if etype in STACK_TYPES:
            rec["n_stack_events"] += 1
        if r["amount"] is not None and etype not in CHIP_HIT_TYPES:
            rec["amount_sum"] += float(r["amount"])
        side_key = "null" if r["side"] is None else str(r["side"])
        rec["by_side"][side_key] = rec["by_side"].get(side_key, 0) + 1
        tgt_key = "null" if r["target"] is None else str(r["target"])
        rec["by_target"][tgt_key] = rec["by_target"].get(tgt_key, 0) + 1
        ti = r["derived"]["tick_index"]
        if ti is not None:
            rec["tick_indices"].append(ti)
        rec["tick_ordinals"].append(len(rec["tick_ordinals"]) + 1)
    for env_id, rec in out["by_env"].items():
        tis = rec.pop("tick_indices")
        ords = rec.pop("tick_ordinals")
        rec["n_tick_index_observed"] = len(tis)
        rec["tick_index_min"] = min(tis) if tis else None
        rec["tick_index_max"] = max(tis) if tis else None
        rec["tick_index_monotonic"] = tis == sorted(tis)
        if not tis:
            # 响应型环境源无自有时钟 ⇒ 本项**不适用**（不写 False 冒充「不一致」）
            rec["clock_consistency"] = None
        else:
            rec["clock_consistency"] = bool(
                rec["tick_index_monotonic"] and len(tis) == len(ords)
                and all(b >= a for a, b in zip(ords, ords[1:])))
        out["clock_consistency"][env_id] = rec["clock_consistency"]
    return out


# ---------------------------------------------------------------- 层·秒积分器
STACK_SECONDS_ASSUMPTION = (
    "毒伤＝∫k·层数(t)dt，按来源拆成 ∫k·层数ᵢ(t)dt（时间加权：谁把层数维持得久，"
    "该区间的份额就大）。层·秒为**主口径**；每个毒 tick 的毒伤按「上一 tick 到本 tick "
    "区间内各来源的层·秒份额」分配，且**只在该 tick 时点仍在场的来源之间分**"
    "（毒 tick 的伤害来自时点层数 ⇒ 已被清掉的来源不再分本 tick；其历史层·秒仍计入积分）。"
    "时点在场来源的区间层·秒全为 0 时按该时点份额分配，计入 `n_ticks_zero_interval`"
    "（零测度区间的时均份额无定义，非降级）。"
    "**净化归因（T8）**：在场层·秒按命运三分——存活／被净化／临时层超时到期"
    "（`by_source_{survived,cleansed,expired}_stack_seconds`，恒等式 "
    "`∫层数ᵢdt = 存活ᵢ + 净化ᵢ + 超时ᵢ`）；某次扣层在扣层时刻按**各来源在场层数份额**"
    "分摊（`Buff.gd` 只报总量，随机净化抽走谁的层不可观测 ⇒ 这是**口径假设**，不是"
    "可归因事实）。**被净化层·秒不折算伤害**（伤害归因只记真实 tick），只作诊断列与"
    "评分层单独读取口。"
    "未追踪层数（`Buff.gd:171` 无 item 参数的层数变化）造成的缺口照旧单列，"
    "**不归一化、不摊入来源**。层·秒↔毒伤的换算率 k 由 `k_implied` 显式暴露"
    "（毒每 2s 结一次算、伤害＝层数 ⇒ 理论 k≈0.5/s），**不预设、不调参**")


# ------------------------------------------------------- 扣层来源四列（S5.666）
#: 扣层来源四列（用户 2026-10-19 口径：**不加事件字段**）。原版
#: `Core/CombatLog.gd:722-750 createEvent_Stack` 的 param 只有
#: `amount`/`used`/`reflected`（变体再加 `duration`/`timeout`/`resisted`/`protected`），
#: vanilla **没有**独立「净化」事件：净化＝一条 Stack 事件（负 `amount`）＋
#: `origin`＝执行净化的物品 ⇒ 「净化 vs 兑换 vs 衰减」只能**在读数层按 origin 归类**。
LOSS_CAUSES: tuple[str, ...] = ("cleansed", "exchanged", "decayed", "expired")

LOSS_CAUSE_ASSUMPTION = (
    "扣层来源四列（`by_source_loss_cause_stack_seconds`）的分类**只在读数层**做："
    "`timeout` param 存在 ⇒ `expired`（临时层超时到期，`Buff.gd:317 onTimeout` → "
    "`createEvent_StackTimeout`）；否则 `origin` 命中 `POISON_LOSS_SOURCES` 登记表 ⇒ "
    "该表的 `cleansed`（净化物品：`cleansePoison`／`cleanseRandomDebuffs`）或 "
    "`exchanged`（毒层兑换：`War Scythe` 命中且对手毒≥阈值 ⇒ `losePoison(5)` 换暴击）；"
    "**origin 未知/不在表内/非物品 ⇒ `decayed`**（兜底桶，禁摊进净化）。"
    "vanilla 1.1.9b **无周期自然衰减**（毒层只经上述三路 + 超时减少）⇒ 正常盘面上 "
    "`decayed`＝0 是**结论**（不是沉默兜底）。"
    "被扣走的层在扣层时刻按**各来源在场层数份额**摊到上毒来源（`Buff.gd` 只报总量、"
    "`pickRandomStacks` 抽走谁的层不可观测 ⇒ 这是**口径假设**，不是可归因事实）。"
    "既有 `by_source_cleansed_stack_seconds` 保持**广义扣层**语义不变（＝净化＋兑换＋"
    "兜底，timeout 除外），恒等式 `cleansed(broad) = cleansed+exchanged+decayed`；"
    "残差逐场登记在 `loss_cause_residual`（应 0）")

#: 既有 `loss_causes` 字段的分组口径（**值不变**：非超时→`cleanse`、超时→`timeout`）。
#: 四列上线后该字段仍按「广义扣层 / 超时」两组计数，新增 `loss_causes_by_cause` 给四桶。
LEGACY_LOSS_GROUPS: dict[str, str] = {
    "cleansed": "cleanse", "exchanged": "cleanse",
    "decayed": "cleanse", "expired": "timeout",
}

#: 扣毒层来源登记表（T1）：**vanilla 1.1.9b 全量扫描 + extends 继承闭包**
#: （扫描器 `825/work/tasks/s5666-loss-cause/retain/scan_loss_sources.py`，
#: 528 个 Item 脚本 → 27 个脚本命中 → 32 个物品名；单测
#: `test_loss_registry_matches_vanilla_scan` 每次跑都会重扫源码核对**集合相等**）。
#: `mechanism`＝调用原文，`anchor`＝脚本:行号（`（继承）`＝调用点在祖先脚本）。
POISON_LOSS_SOURCES: dict[str, dict[str, str]] = {
    # ---------------- 净化（cleansePoison：直扣毒层）
    "Health Potion": {"cause": "cleansed",
                      "mechanism": "cleansePoison(getP3(),triggerEvent)",
                      "anchor": "Items/HealthPotion.gd:7（Item.gd:4994-5002）"},
    "Strong Health Potion": {"cause": "cleansed",
                             "mechanism": "cleansePoison(getP3(),triggerEvent)",
                             "anchor": "Items/HealthPotion.gd:7（继承）"},
    "Holy Armor": {"cause": "cleansed",
                   "mechanism": "cleansePoison(getP2())",
                   "anchor": "Items/HolyArmor.gd:24"},
    # ---------------- 净化（cleanseRandomDebuffs：Poison ⊂ getDebuffs()）
    "Carrot": {"cause": "cleansed",
               "mechanism": "cleanseRandomDebuffs(1)",
               "anchor": "Items/Carrot.gd:4"},
    "Carrot Goobert": {"cause": "cleansed",
                       "mechanism": "cleanseRandomDebuffs(getP2())",
                       "anchor": "Items/CarrotGoobert.gd:14"},
    "Burning Coal": {"cause": "cleansed",
                     "mechanism": "cleanseRandomDebuffs(getP5())",
                     "anchor": "Items/BurningCoal.gd:26"},
    "Potion Belt": {"cause": "cleansed",
                    "mechanism": "cleanseRandomDebuffs(getP1())",
                    "anchor": "Items/PotionBelt.gd:25"},
    "Holy Spear": {"cause": "cleansed",
                   "mechanism": "cleanseRandomDebuffs(cleanses)",
                   "anchor": "Items/HolySpear.gd:41"},
    "White Bishop": {"cause": "cleansed",
                     "mechanism": "cleanseRandomDebuffs(cleanses)",
                     "anchor": "Items/Exclusive/Chess/WhiteBishop.gd:7"},
    "Automanaton": {"cause": "cleansed",
                    "mechanism": "cleanseRandomDebuffs(numDebuffs,event)",
                    "anchor": "Items/Exclusive/Automanaton.gd:40"},
    "Shelly": {"cause": "cleansed",
               "mechanism": "cleanseRandomDebuffs(cleanses)",
               "anchor": "Items/Exclusive/Shelly.gd:10"},
    "Fire Shelly": {"cause": "cleansed",
                    "mechanism": "cleanseRandomDebuffs(cleanses)",
                    "anchor": "Items/Exclusive/Shelly.gd:10（继承）"},
    "Yggdrasil Leaf": {"cause": "cleansed",
                       "mechanism": "cleanseRandomDebuffs(getP5()*activations,event)",
                       "anchor": "Items/YggdrasilLeaf.gd:26"},
    "Divine Potion": {"cause": "cleansed",
                      "mechanism": "cleanseRandomDebuffs(getP2())",
                      "anchor": "Items/Exclusive/DivinePotion.gd:15"},
    "Strong Divine Potion": {"cause": "cleansed",
                             "mechanism": "cleanseRandomDebuffs(getP2())",
                             "anchor": "Items/Exclusive/DivinePotion.gd:15（继承）"},
    "Chili Pepper": {"cause": "cleansed",
                     "mechanism": "cleanseRandomDebuffs(1)",
                     "anchor": "Items/Exclusive/ChiliPepper.gd:7"},
    "Dragonskin Boots": {"cause": "cleansed",
                         "mechanism": "cleanseRandomDebuffs(getP1(),event)",
                         "anchor": "Items/Exclusive/DragonskinBoots.gd:12"},
    "Gold Armor": {"cause": "cleansed",
                   "mechanism": "cleanseRandomDebuffs(cleanse)",
                   "anchor": "Items/Exclusive/GoldArmor.gd:26"},
    "Light Flower": {"cause": "cleansed",
                     "mechanism": "cleanseRandomDebuffs(debuffs,event)",
                     "anchor": "Items/Exclusive/LightFlower.gd:18"},
    "Magitecc Armor": {"cause": "cleansed",
                       "mechanism": "cleanseRandomDebuffs(numDebuffs,event)",
                       "anchor": "Items/Exclusive/MagiteccArmor.gd:21"},
    "Snowmaster": {"cause": "cleansed",
                   "mechanism": "cleanseRandomDebuffs(1)",
                   "anchor": "Items/Exclusive/Snowmaster.gd:20"},
    "Spell Scroll Light": {"cause": "cleansed",
                           "mechanism": "cleanseRandomDebuffs(1)",
                           "anchor": "Items/Exclusive/SpellScrollLight.gd:12"},
    "Sun Armor": {"cause": "cleansed",
                  "mechanism": "cleanseRandomDebuffs(debuffsCleansed,event)",
                  "anchor": "Items/Exclusive/SunArmor.gd:29"},
    "Winged Boots": {"cause": "cleansed",
                     "mechanism": "cleanseRandomDebuffs(debuffs)",
                     "anchor": "Items/Exclusive/WingedBoots.gd:21"},
    "Stable Recombobulator": {"cause": "cleansed",
                              "mechanism": "cleanseRandomDebuffs(1)",
                              "anchor": "Items/Exclusive/Recombobulator.gd:95"},
    "Unstable Recombobulator": {"cause": "cleansed",
                                "mechanism": "cleanseRandomDebuffs(1)",
                                "anchor": "Items/Exclusive/Recombobulator.gd:95"},
    "Chipped Amethyst": {"cause": "cleansed",
                         "mechanism": "cleanseRandomDebuffs(1)",
                         "anchor": "Items/Gems/Amethyst.gd:9"},
    "Flawed Amethyst": {"cause": "cleansed",
                        "mechanism": "cleanseRandomDebuffs(1)",
                        "anchor": "Items/Gems/Amethyst.gd:9"},
    "Regular Amethyst": {"cause": "cleansed",
                         "mechanism": "cleanseRandomDebuffs(1)",
                         "anchor": "Items/Gems/Amethyst.gd:9"},
    "Flawless Amethyst": {"cause": "cleansed",
                          "mechanism": "cleanseRandomDebuffs(1)",
                          "anchor": "Items/Gems/Amethyst.gd:9"},
    "Perfect Amethyst": {"cause": "cleansed",
                         "mechanism": "cleanseRandomDebuffs(1)",
                         "anchor": "Items/Gems/Amethyst.gd:9"},
    # ---------------- 兑换（losePoison 直扣，换暴击）
    "War Scythe": {"cause": "exchanged",
                   "mechanism": "opponent().losePoison(poisonNeeded,self)",
                   "anchor": "Items/Exclusive/WarScythe.gd:13-17"},
}


def _loss_cause_of(raw: Any) -> str:
    """扣层步骤的 `cause` → 四列之一（缺省 `decayed`；未知取值**硬报错**）。"""
    if raw is None:
        return "decayed"
    cause = str(raw)
    if cause not in LOSS_CAUSES:
        raise SandbagError(
            f"扣层步骤 `cause` 非法：{cause!r}（只允许 {list(LOSS_CAUSES)}；"
            "缺省＝`decayed`）")
    return cause


def classify_loss(origin_name: Any, params: Mapping[str, Any]) -> str:
    """一条扣层事件 → 四列之一（读数层归类；口径见 `LOSS_CAUSE_ASSUMPTION`）。

    优先级：`timeout` param ⇒ `expired`（临时层超时到期是层本身的属性，与谁扣的无关）；
    否则查 `POISON_LOSS_SOURCES`（物品名）；未登记/非物品 ⇒ `decayed`（兜底，禁摊净化）。
    """
    if "timeout" in params:
        return "expired"
    key = str(origin_name) if origin_name else ""
    entry = POISON_LOSS_SOURCES.get(key)
    if entry is not None:
        return entry["cause"]
    wb = WB_LOSS_SOURCES.get(key)          # S5.667：装置白盒净化通道
    if wb is not None:
        return wb["cause"]
    return "decayed"


def _ss_steps_sorted(steps: Sequence[Mapping[str, Any]]
                     ) -> list[tuple[float, int, str, Mapping[str, Any]]]:
    """步骤序列 → 按 `(t, 原始序)` 稳定排序（同 tick 多次变化＝按记录顺序逐条生效）。"""
    norm: list[tuple[float, int, str, Mapping[str, Any]]] = []
    for i, st in enumerate(steps):
        kind = str(st.get("kind") or "")
        if kind not in ("change", "tick"):
            raise SandbagError(
                f"层·秒积分步骤 `kind` 非法：{kind!r}（只允许 change / tick）")
        t = st.get("t")
        if t is None:      # 无时刻的记录不入积分（禁凭 seq 反推时刻）
            continue
        norm.append((float(t), i, kind, st))
    norm.sort(key=lambda x: (x[0], x[1]))
    return norm


def _ss_acc_dict(segs: Sequence[tuple[float, Mapping[str, float], float]],
                 lo: float, hi: float) -> dict[str, float]:
    """分段常数份额序列 → ∫份额ᵢ dt over [lo, hi]（每来源一路）。"""
    out: dict[str, float] = {}
    for i, (t0, shares, _lv) in enumerate(segs):
        t1 = segs[i + 1][0] if i + 1 < len(segs) else hi
        a = max(t0, lo)
        b = min(t1, hi)
        if b > a:
            for k, v in shares.items():
                out[k] = out.get(k, 0.0) + v * (b - a)
    return out


def _ss_acc_level(segs: Sequence[tuple[float, Mapping[str, float], float]],
                  lo: float, hi: float) -> float:
    """分段常数层数阶梯 → ∫层数 dt over [lo, hi]（独立于份额的恒等式校验路）。"""
    tot = 0.0
    for i, (t0, _shares, lv) in enumerate(segs):
        t1 = segs[i + 1][0] if i + 1 < len(segs) else hi
        a = max(t0, lo)
        b = min(t1, hi)
        if b > a:
            tot += lv * (b - a)
    return tot


def _ss_level_at(segs: Sequence[tuple[float, Mapping[str, float], float]],
                 t: float) -> float:
    lv = 0.0
    for t0, _shares, val in segs:
        if t0 <= t + 1e-12:
            lv = val
        else:
            break
    return lv


def _ss_fates(norm: Sequence[tuple[float, int, str, Mapping[str, Any]]],
              end: float) -> dict[str, Any]:
    """层·秒的**命运分摊**（T8 净化归因 + S5.666 四列）：在场层·秒按「存活／净化／兑换／
    衰减／超时」分摊。

    口径（写死在此，报告须同步引用）：
      * 每条来源的**在场层·秒** `A_i = ∫层数ᵢ dt`（gross，与主口径同源）；
      * **存活累积** `alive_i` 按 Little 定律维护（增量 `+层数ᵢ·dt`，扣减按**同比例**）；
      * 某次扣层（净化/兑换/衰减/超时）在 `t` 时刻按**该时刻各来源在场层数份额**分摊到来源
        （`Buff.gd` 只报总量；随机净化 `pickRandomStacks` 抽走**谁**的层不可观测 ⇒
        分摊口径**不是**可归因事实，报告须标「口径假设」）；
      * 该来源被扣掉的那部分层的**历史在场时长** ＝ `alive_i × (扣层量/层数总量)`
        （同比例 ⇒ 等价于按份额分摊），按扣层原因记入四桶之一
        （`cleansed`／`exchanged`／`decayed`／`expired`，见 `LOSS_CAUSES`）；
      * 恒等式：`A_i = alive_i + cleansed_i + exchanged_i + decayed_i + expired_i`
        （逐来源、逐场可实测残差）；
      * `loss_events` 逐事件台账（扣层时刻/原因/扣层物品 origin/实际扣层量/分摊明细）
        ——「每件净化物品扣了多少层·秒」由此聚合（`by_origin`）。
    """
    shares: dict[str, float] = {}
    level = 0.0
    gross: dict[str, float] = {}
    alive: dict[str, float] = {}
    booked: dict[str, dict[str, float]] = {}
    # 既有「广义扣层」桶的**专用累加器**：累积顺序与 S5.655 逐位相同（只增不改的
    # 位级保障——四列拆桶后再求和会差 1ULP，故此处另存一路）。
    booked_broad: dict[str, float] = {}
    gain_amounts: dict[str, float] = {}
    level_integral = 0.0
    last_t = 0.0
    causes: dict[str, int] = {}
    causes_by_cause: dict[str, int] = {c: 0 for c in LOSS_CAUSES}
    loss_events: list[dict[str, Any]] = []

    def _advance(t: float) -> None:
        nonlocal level_integral, last_t
        dt = float(t) - last_t
        if dt <= 0:
            return
        for k, v in shares.items():
            gross[k] = gross.get(k, 0.0) + v * dt
            alive[k] = alive.get(k, 0.0) + v * dt
        level_integral += level * dt
        last_t = float(t)

    for t, _i, kind, st in norm:
        if t > end + 1e-12:
            break
        _advance(t)
        if kind != "change":
            continue
        amt = float(st.get("amount") or 0.0)
        src = str(st.get("source", "unattributed"))
        if amt > 0:
            shares[src] = shares.get(src, 0.0) + amt
            level += amt
            gain_amounts[src] = gain_amounts.get(src, 0.0) + amt
            continue
        if amt >= 0:
            continue
        cause = _loss_cause_of(st.get("cause"))
        group = LEGACY_LOSS_GROUPS[cause]
        causes[group] = causes.get(group, 0) + 1
        causes_by_cause[cause] = causes_by_cause.get(cause, 0) + 1
        origin_raw = st.get("loss_origin")
        origin = ("(unknown)" if origin_raw in (None, "")
                  else str(origin_raw))
        loss = min(-amt, level)
        presence: dict[str, float] = {}
        if loss <= 0 or level <= 0:
            loss_events.append({
                "t": t, "cause": cause, "origin": origin,
                "layers": 0.0, "layers_wanted": -amt, "clamped_layers": -amt,
                "presence": {}, "presence_total": 0.0,
                "level_before": level,
            })
            continue
        frac = loss / level
        for k in list(shares):
            rec = booked.setdefault(k, {c: 0.0 for c in LOSS_CAUSES})
            removed_presence = alive.get(k, 0.0) * frac
            rec[cause] += removed_presence
            if cause != "expired":      # 旧口径「广义扣层」＝非超时
                booked_broad[k] = (booked_broad.get(k, 0.0)
                                   + removed_presence)
            presence[k] = removed_presence
            alive[k] = alive.get(k, 0.0) - removed_presence
            shares[k] -= loss * shares[k] / level
            if shares[k] <= 1e-12:
                shares.pop(k)
        level -= loss
        loss_events.append({
            "t": t, "cause": cause, "origin": origin,
            "layers": loss, "layers_wanted": -amt,
            "clamped_layers": max(0.0, (-amt) - loss),
            "presence": presence,
            "presence_total": sum(presence.values()),
            "level_before": level + loss,
        })
    _advance(end)
    return {
        "present": dict(shares),
        "level": level,
        "gross": dict(gross),
        "survived": dict(alive),
        "booked": booked,
        "booked_broad": dict(booked_broad),
        "gain_amounts": dict(gain_amounts),
        "level_integral": level_integral,
        "loss_causes": dict(causes),
        "loss_causes_by_cause": dict(causes_by_cause),
        "loss_events": loss_events,
    }


def _loss_by_origin(loss_events: Sequence[Mapping[str, Any]]
                    ) -> dict[str, dict[str, Any]]:
    """逐事件台账 → **按扣层物品（origin）聚合**（T4「每件净化物品扣了多少层·秒」）。

    注意两个轴不同：本表按**扣层物品**聚合；四列按**上毒来源**分摊。两者之和相等
    （每条扣层事件的分摊总量即 `presence_total`），可用于交叉核对。
    """
    out: dict[str, dict[str, Any]] = {}
    for ev in loss_events:
        key = str(ev["origin"])
        rec = out.setdefault(key, {
            "cause": ev["cause"], "causes": [], "n_events": 0,
            "layers": 0.0, "layers_wanted": 0.0, "clamped_layers": 0.0,
            "presence_stack_seconds": 0.0,
            "presence_by_cause": {c: 0.0 for c in LOSS_CAUSES},
            "by_source": {}})
        rec["n_events"] += 1
        rec["layers"] += float(ev["layers"])
        rec["layers_wanted"] += float(ev["layers_wanted"])
        rec["clamped_layers"] += float(ev["clamped_layers"])
        rec["presence_stack_seconds"] += float(ev["presence_total"])
        rec["presence_by_cause"][ev["cause"]] += float(ev["presence_total"])
        if ev["cause"] not in rec["causes"]:
            rec["causes"].append(ev["cause"])
        for src, val in ev["presence"].items():
            rec["by_source"][src] = rec["by_source"].get(src, 0.0) + val
    for key, rec in out.items():
        rec["cause"] = rec["causes"][0] if len(rec["causes"]) == 1 else "mixed"
        rec["causes"] = sorted(rec["causes"])
        rec["presence_by_cause"] = {c: v for c, v in
                                    rec["presence_by_cause"].items() if v}
        entry = POISON_LOSS_SOURCES.get(key)
        wb = WB_LOSS_SOURCES.get(key)
        src_entry = entry if entry is not None else wb
        rec["mechanism"] = None if src_entry is None else src_entry["mechanism"]
        rec["anchor"] = None if src_entry is None else src_entry["anchor"]
        rec["registered"] = src_entry is not None
        rec["whitebox"] = wb is not None
    return out


def stack_seconds_ledger(steps: Sequence[Mapping[str, Any]], *,
                         t_end: float | None = None,
                         t_caps: Sequence[float | None] = (None,)
                         ) -> dict[str, Any]:
    """层·秒积分器（纯函数；S5.655 用户裁决 S5.649-D1 主口径）。

    `steps` ＝**按记录顺序**（`CombatResult.records` 序）排列的步骤序列：

    * `{"kind": "change", "t": 秒, "amount": ±层, "source": 来源键}`——
      叠加（+）／衰减·清理·超时（−）；同 tick 多条按序逐条生效；
    * `{"kind": "tick", "t": 秒, "damage": 本 tick 毒伤, "seq": 事件号|None}`——
      毒伤害结账时点（`t` 与 `change` 同源：既有 `(t, seq, side)` 口径，禁另建时间轴）。

    语义：
      * 层数阶梯 = 来源份额分段常数（衰减按份额比例扣减——与份额分摊同口径）；
      * `∫层数ᵢ dt`（层·秒）＝主口径量；`∫层数 dt` 独立算一遍用于恒等式校验；
      * 每个 tick 的**已追踪质量** `alloc`（＝tick 时点已追踪层数，1 层≙1 点）按该区间
        层·秒份额分配，**只在该时点仍在场的来源之间分**（清掉的来源不再分本 tick，
        其历史层·秒仍留在积分里）；`未归属 = 本 tick 毒伤 − alloc`（缺口，**不归一化**）；
      * `t_caps` 逐档给窗口值（消费端截断 + 右删失 `right_censored`，不假定持续）。
    """
    norm = _ss_steps_sorted(steps)
    shares: dict[str, float] = {}
    level = 0.0
    segs: list[tuple[float, dict[str, float], float]] = [(0.0, {}, 0.0)]
    by_source: dict[str, dict[str, float]] = {}
    n_gain = n_loss = n_loss_clamped = 0
    clipped = 0.0
    tick_marks: list[dict[str, Any]] = []
    for t, _i, kind, st in norm:
        if kind == "tick":
            tick_marks.append({
                "t": t,
                "seq": st.get("seq"),
                "damage": float(st.get("damage") or 0.0),
                "shares": dict(shares),
                "level": level,
            })
            continue
        amt = float(st.get("amount") or 0.0)
        src = str(st.get("source", "unattributed"))
        rec = by_source.setdefault(
            src, {"gain": 0.0, "loss": 0.0, "n_gain": 0, "n_loss": 0})
        if amt > 0:
            shares[src] = shares.get(src, 0.0) + amt
            level += amt
            rec["gain"] += amt
            rec["n_gain"] += 1
            n_gain += 1
        elif amt < 0:
            want = -amt
            loss = min(want, level)
            if loss < want:                     # 层数账本缺口（下界信号）
                n_loss_clamped += 1
                clipped += want - loss
            if loss > 0 and level > 0:
                for k in list(shares):
                    shares[k] -= loss * shares[k] / level
                    if shares[k] <= 1e-12:
                        shares.pop(k)
                level -= loss
            rec["loss"] += loss
            rec["n_loss"] += 1
            n_loss += 1
        segs.append((t, dict(shares), level))
    if t_end is None:
        t_end = max((t for t, *_ in norm), default=0.0)
    t_end = float(t_end)
    caps: list[float | None] = [None if c is None else float(c)
                                for c in (t_caps or (None,))]
    per_cap: dict[str, Any] = {}
    for cap in caps:
        key = "inf" if cap is None else f"{cap:g}"
        e = t_end if cap is None else min(float(cap), t_end)
        integ = _ss_acc_dict(segs, 0.0, e)
        total = _ss_acc_level(segs, 0.0, e)
        lev_cap = _ss_level_at(segs, e)
        fates = _ss_fates(norm, e)
        # 四列（S5.666）：按扣层真实来源拆；**既有** `cleansed` 保持「广义扣层」（＝
        # 净化＋兑换＋兜底，timeout 除外）⇒ 值逐位不变（只增不改）。
        by_cause = {
            c: {k: float(v.get(c, 0.0)) for k, v in fates["booked"].items()}
            for c in LOSS_CAUSES
        }
        cleansed = {k: float(fates["booked_broad"].get(k, 0.0))
                    for k in fates["booked"]}
        expired = dict(by_cause["expired"])
        net = {k: float(v) - cleansed.get(k, 0.0)
               for k, v in fates["gross"].items()}
        fate_total = (sum(fates["survived"].values())
                      + sum(cleansed.values()) + sum(expired.values()))
        loss_cause_total = {c: float(sum(by_cause[c].values()))
                            for c in LOSS_CAUSES}
        loss_by_origin = _loss_by_origin(fates["loss_events"])
        four_total = (sum(fates["survived"].values())
                      + sum(loss_cause_total.values()))
        damage_by_source: dict[str, float] = {}
        ticks: list[dict[str, Any]] = []
        n_ticks = n_gap = n_zero = 0
        dmg_total = alloc_total = unatt_total = tick_level_total = 0.0
        prev_t = 0.0
        for tm in tick_marks:
            t = float(tm["t"])
            if t > e + 1e-12:
                continue
            # 只在本 tick **时点仍在场**的来源之间分（毒 tick 的伤害来自时点层数；
            # 已被清掉的来源不再分本 tick 的伤害，但其历史层·秒仍留在积分里）
            present = tm["shares"]
            delta_all = _ss_acc_dict(segs, prev_t, t)
            delta = {k: delta_all.get(k, 0.0) for k in present}
            delta_total = sum(delta.values())
            alloc = float(tm["level"])
            zero_interval = False
            if delta_total > 1e-12:
                frac = {k: v / delta_total for k, v in delta.items() if v > 0}
            elif alloc > 0:
                base = sum(present.values())
                frac = ({k: v / base for k, v in present.items()}
                        if base > 0 else {})
                zero_interval = True
                n_zero += 1
            else:
                frac = {}
            attributed = {k: alloc * f for k, f in frac.items()}
            unattributed = float(tm["damage"]) - alloc
            for k, v in attributed.items():
                damage_by_source[k] = damage_by_source.get(k, 0.0) + v
            dmg_total += float(tm["damage"])
            alloc_total += sum(attributed.values())
            unatt_total += unattributed
            tick_level_total += alloc
            n_ticks += 1
            if abs(unattributed) > 1e-9:
                n_gap += 1
            ticks.append({
                "t": t,
                "seq": tm["seq"],
                "damage": float(tm["damage"]),
                "interval_s": t - prev_t,
                "interval_stack_seconds": delta_total,
                "level_at_tick": alloc,
                "attributed": attributed,
                "unattributed": unattributed,
                "zero_interval": zero_interval,
            })
            prev_t = t
        per_cap[key] = {
            "t_cap": cap,
            "t_end_effective": e,
            "by_source_stack_seconds": integ,
            "stack_seconds_total": total,
            "residual_stack_seconds": total - sum(integ.values()),
            "level_at_cap": lev_cap,
            "right_censored": bool(cap is not None and cap < t_end
                                   and lev_cap > 1e-12),
            "by_source_survived_stack_seconds": fates["survived"],
            "by_source_cleansed_stack_seconds": cleansed,
            "by_source_expired_stack_seconds": expired,
            "by_source_net_stack_seconds": net,
            "cleansed_stack_seconds_total": sum(cleansed.values()),
            "expired_stack_seconds_total": sum(expired.values()),
            "survived_stack_seconds_total": sum(fates["survived"].values()),
            "fate_residual": total - fate_total,
            "loss_causes": fates["loss_causes"],
            "by_source_loss_cause_stack_seconds": by_cause,
            "loss_cause_stack_seconds_total": loss_cause_total,
            "loss_causes_by_cause": fates["loss_causes_by_cause"],
            "loss_by_origin": loss_by_origin,
            "loss_events": fates["loss_events"],
            "loss_cause_residual": (
                sum(cleansed.values())
                - (loss_cause_total["cleansed"]
                   + loss_cause_total["exchanged"]
                   + loss_cause_total["decayed"])),
            "fate_residual_four": total - four_total,
            "damage_by_source_stack_seconds": damage_by_source,
            "damage_attributed_total": alloc_total,
            "damage_unattributed_total": unatt_total,
            "damage_total": dmg_total,
            "residual_damage": dmg_total - alloc_total - unatt_total,
            "tick_level_total": tick_level_total,
            "n_ticks": n_ticks,
            "n_ticks_with_gap": n_gap,
            "n_ticks_zero_interval": n_zero,
            "k_implied": (dmg_total / total) if total > 1e-12 else None,
            "ticks": ticks,
        }
    out: dict[str, Any] = {
        "steps": {
            "n_change": n_gain + n_loss,
            "n_gain": n_gain,
            "n_loss": n_loss,
            "n_tick": len(tick_marks),
            "n_loss_clamped": n_loss_clamped,
            "clipped_stack_amount": clipped,
            "assumption": STACK_SECONDS_ASSUMPTION,
        },
        "by_source_events": by_source,
        "level_at_end": level,
        "t_end": t_end,
        "per_cap": per_cap,
    }
    return out


def poison_ledger(rows: Sequence[Mapping[str, Any]], victim_side: int,
                  t_cap: float | None = None,
                  t_end: float | None = None,
                  t_caps: Sequence[float | None] | None = None
                  ) -> dict[str, Any]:
    """毒层账本 + 三口径并列（层·秒积分**主**／份额分摊**对照**／最近上毒者**诊断**）。

    设计（`s5646 §4.2` ＋ S5.655 用户裁决 S5.649-D1）：
    * 账本源＝层数变化事件（`create_event_stack`，带 item origin）；
    * **主口径 `stack_seconds`**：`∫层数ᵢ(t)dt`（层·秒，时间加权）——每个毒 tick 的
      已追踪毒伤按「上一 tick 至本 tick 区间内各来源层·秒份额」分配（谁维持得久谁多分），
      见 `stack_seconds_ledger()`；
    * **对照口径 `proportional`**（原主口径，保留为对照列）：份额 `share_i` 按来源累加/
      按比例扣减；某 tick 的毒伤 `D` 按 `share_i` 分摊（**1 层 ≙ 1 点毒伤的折算假设**，
      见产物 `attribution.assumptions`）；
    * **诊断口径 `last_writer`**：该 tick 归到**最近上毒者**；
    * **守恒式**：`Σ attributed + unattributed = Σ D`（`unattributed = D - Σshare`
      ——**不归一化填补**）；不闭合逐场登记（`gap_*`）；层·秒侧同式成立
      （`Σ来源层·秒 = ∫层数dt`，残差为记账恒等式的浮点实测）；
    * `resisted`/`protected` 事件**不改层数**（`create_event_stack_*` 只记标记）
      ⇒ 不入账本层数，只计 `n_marker`。
    """
    shares: dict[str, float] = {}
    last_gain: str | None = None
    n_gain = n_loss = n_marker = n_loss_no_shares = 0
    ticks: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    for r in rows:
        etype = int(r["type"])
        params = r["params"]
        if etype == 108 and (r["side"] == victim_side) and "resisted" not in params \
                and "protected" not in params:
            amt = r["amount"] or 0
            if amt:
                ov = r["origin"]
                src_key = ("unattributed" if ov["kind"] != "item"
                           else str(ov["name"]))
                if amt > 0:
                    step = {"kind": "change", "t": r["t"],
                            "amount": float(amt), "source": src_key,
                            "cause": "gain"}
                else:
                    # 扣层来源四列（S5.666）：读数层按 origin + 既有 param 归类
                    step = {"kind": "change", "t": r["t"],
                            "amount": float(amt), "source": src_key,
                            "cause": classify_loss(
                                None if ov["kind"] != "item" else ov["name"],
                                params),
                            "loss_origin": (None if ov["kind"] != "item"
                                            else str(ov["name"]))}
                steps.append(step)
            if amt > 0:
                ov = r["origin"]
                key = "unattributed" if ov["kind"] != "item" else str(ov["name"])
                shares[key] = shares.get(key, 0.0) + float(amt)
                last_gain = key
                n_gain += 1
            elif amt < 0:
                total = sum(shares.values())
                loss = min(-float(amt), total)
                if total > 0 and loss > 0:
                    for k in list(shares):
                        shares[k] -= loss * shares[k] / total
                        if shares[k] <= 1e-12:
                            shares.pop(k)
                else:
                    n_loss_no_shares += 1
                n_loss += 1
            continue
        if etype == 108 and (r["side"] == victim_side) and (
                "resisted" in params or "protected" in params):
            n_marker += 1
            continue
        ov = r["origin"]
        if (etype in CHIP_HIT_TYPES and ov["kind"] == "env"
                and ov["type_code"] == 108 and r["target"] == victim_side):
            steps.append({"kind": "tick", "t": r["t"], "seq": r["seq"],
                          "damage": float(r["damage"] or 0)})
            if t_cap is not None and (r["t"] is None or float(r["t"]) > t_cap):
                continue
            dmg = float(r["damage"] or 0)
            s_hat = sum(shares.values())
            attributed = {k: v for k, v in shares.items()}
            ticks.append({
                "t": r["t"],
                "seq": r["seq"],
                "damage": dmg,
                "stacks_hat": s_hat,
                "attributed": attributed,
                "unattributed": dmg - s_hat,
                "last_writer": last_gain,
                "last_writer_damage": dmg if last_gain is not None else 0.0,
            })
    by_gid_attr: dict[str, float] = {}
    by_gid_last: dict[str, float] = {}
    for tk in ticks:
        for k, v in tk["attributed"].items():
            by_gid_attr[k] = by_gid_attr.get(k, 0.0) + v
        if tk["last_writer"] is not None:
            k = tk["last_writer"]
            by_gid_last[k] = by_gid_last.get(k, 0.0) + tk["last_writer_damage"]
    tick_total = sum(tk["damage"] for tk in ticks)
    attr_total = sum(by_gid_attr.values())
    unatt_total = sum(tk["unattributed"] for tk in ticks)
    caps = [t_cap] + [c for c in (t_caps or ()) if c != t_cap]
    ss = stack_seconds_ledger(steps, t_end=t_end, t_caps=caps)
    ss_primary = dict(ss["per_cap"]["inf" if t_cap is None else f"{t_cap:g}"])
    return {
        "victim_side": int(victim_side),
        "n_ticks": len(ticks),
        "damage_total": tick_total,
        "by_source_proportional": by_gid_attr,
        "attributed_total": attr_total,
        "unattributed_total": unatt_total,
        "residual": tick_total - attr_total - unatt_total,
        "n_ticks_with_gap": sum(1 for tk in ticks if abs(tk["unattributed"]) > 1e-9),
        "by_source_last_writer": by_gid_last,
        "n_gain_events": n_gain,
        "n_loss_events": n_loss,
        "n_marker_events": n_marker,
        "n_loss_without_shares": n_loss_no_shares,
        "shares_at_end": dict(shares),
        "ticks": ticks,
        "stack_seconds": {
            "t_cap": t_cap,
            "by_source": ss_primary["by_source_stack_seconds"],
            "total": ss_primary["stack_seconds_total"],
            "residual": ss_primary["residual_stack_seconds"],
            "by_source_survived": ss_primary[
                "by_source_survived_stack_seconds"],
            "by_source_cleansed": ss_primary[
                "by_source_cleansed_stack_seconds"],
            "by_source_expired": ss_primary[
                "by_source_expired_stack_seconds"],
            "by_source_net": ss_primary["by_source_net_stack_seconds"],
            "cleansed_total": ss_primary["cleansed_stack_seconds_total"],
            "expired_total": ss_primary["expired_stack_seconds_total"],
            "survived_total": ss_primary["survived_stack_seconds_total"],
            "fate_residual": ss_primary["fate_residual"],
            "loss_causes": ss_primary["loss_causes"],
            "by_source_loss_cause": ss_primary[
                "by_source_loss_cause_stack_seconds"],
            "loss_cause_totals": ss_primary["loss_cause_stack_seconds_total"],
            "loss_causes_by_cause": ss_primary["loss_causes_by_cause"],
            "loss_by_origin": ss_primary["loss_by_origin"],
            "loss_events": ss_primary["loss_events"],
            "loss_cause_residual": ss_primary["loss_cause_residual"],
            "fate_residual_four": ss_primary["fate_residual_four"],
            "loss_cause_assumption": LOSS_CAUSE_ASSUMPTION,
            "cleansed_note": ("被净化层·秒**不折算伤害**（伤害归因只记真实 tick），"
                              "仅作诊断列；来源分摊＝扣层时刻按在场层数份额"
                              "（随机净化不可观测到单来源 ⇒ 口径假设）"),
            "damage_by_source": ss_primary["damage_by_source_stack_seconds"],
            "damage_attributed_total": ss_primary["damage_attributed_total"],
            "damage_unattributed_total": ss_primary["damage_unattributed_total"],
            "damage_total": ss_primary["damage_total"],
            "damage_residual": ss_primary["residual_damage"],
            "tick_level_total": ss_primary["tick_level_total"],
            "n_ticks": ss_primary["n_ticks"],
            "n_ticks_with_gap": ss_primary["n_ticks_with_gap"],
            "n_ticks_zero_interval": ss_primary["n_ticks_zero_interval"],
            "level_at_end": ss["level_at_end"],
            "k_implied": ss_primary["k_implied"],
            "steps": ss["steps"],
            "ticks": ss_primary["ticks"],
            "assumption": STACK_SECONDS_ASSUMPTION,
            "per_cap": {
                key: {k: v for k, v in rec.items()
                      if k not in ("ticks", "loss_events")}
                for key, rec in ss["per_cap"].items()
            },
        },
    }


def stock_ledger(rows: Sequence[Mapping[str, Any]], t_end: float,
                 t_caps: Sequence[float | None]) -> dict[str, Any]:
    """层数账本（分段常数阶梯；**只由事件 delta 重建**——下界，缺口显式登记）。

    * 跳过 `resisted`/`protected` 标记事件（不改层数）；
    * `level = max(0, level + amount)`；被夹到 0 的次数记 `n_clamped`（真实缺口信号）；
    * `integral` ＝ Σ `level_i × Δt`（到 `t_obs`）；窗口末仍 >0 且 `t_cap < t_end`
      ⇒ `right_censored=True` + `level_at_cap`（**显式删失**，不假定持续）。
    """
    per: dict[str, dict[str, Any]] = {}
    for r in rows:
        etype = int(r["type"])
        if etype not in STACK_TYPES:
            continue
        params = r["params"]
        if "resisted" in params or "protected" in params:
            continue
        side_key = "null" if r["side"] is None else str(r["side"])
        rec = per.setdefault(side_key, {}).setdefault(
            str(etype), {"name": TYPE_NAMES.get(etype, str(etype)),
                         "points": [], "n_events": 0, "n_clamped": 0})
        rec["n_events"] += 1
        rec["points"].append((r["t"], float(r["amount"] or 0)))
    out: dict[str, Any] = {"by_side": {}, "assumption":
                           "层数由事件 delta 重建（下界；无 item 参数的层变化不入事件流）"}
    for side_key, types in per.items():
        out["by_side"][side_key] = {}
        for tcode, rec in types.items():
            pts = [(0.0, 0.0)] + [(float(t), a) for t, a in rec["points"]
                                  if t is not None]
            pts.sort(key=lambda p: p[0])
            level = 0.0
            n_clamped = 0
            series = [(0.0, 0.0)]
            for t, delta in pts[1:]:
                new_level = level + delta
                if new_level < 0:
                    n_clamped += 1
                    new_level = 0.0
                level = new_level
                if series and series[-1][0] == t:
                    series[-1] = (t, level)
                else:
                    series.append((t, level))
            integral = 0.0
            for i in range(len(series) - 1):
                integral += series[i][1] * (series[i + 1][0] - series[i][0])
            if series:
                integral += series[-1][1] * max(0.0, t_end - series[-1][0])
            entry = {
                "name": rec["name"],
                "n_events": rec["n_events"],
                "n_clamped": n_clamped + rec["n_clamped"],
                "level_at_end": level,
                "integral_to_t_end": integral,
            }
            for cap in t_caps:
                key = "inf" if cap is None else f"{cap:g}"
                lvl_cap = _value_at(series, cap if cap is not None else t_end)
                entry[f"level_at_cap[{key}]"] = lvl_cap
                entry[f"integral_to_cap[{key}]"] = _integral_to(series, cap,
                                                               t_end)
                censored = (cap is not None and cap < t_end and lvl_cap > 0)
                entry[f"right_censored[{key}]"] = bool(censored)
            out["by_side"][side_key][tcode] = entry
    return out


def _value_at(series: Sequence[tuple[float, float]], t: float) -> float:
    val = 0.0
    for tt, vv in series:
        if tt <= t + 1e-12:
            val = vv
        else:
            break
    return val


def _integral_to(series: Sequence[tuple[float, float]], t_cap: float | None,
                 t_end: float) -> float:
    end = t_end if t_cap is None else min(float(t_cap), t_end)
    total = 0.0
    for i, (tt, vv) in enumerate(series):
        nxt = series[i + 1][0] if i + 1 < len(series) else end
        lo, hi = tt, min(nxt, end)
        if hi > lo:
            total += vv * (hi - lo)
        if nxt >= end:
            break
    return total


# =========================================================================
# ⑥ 族坐标（读数面主体）
# =========================================================================
def _f(rows: Sequence[Mapping[str, Any]], key: str) -> float:
    return sum(float(r[key]) for r in rows if r.get(key) is not None)


def family_coords(fam: str, rows: Sequence[Mapping[str, Any]],
                  t_cap: float | None = None) -> dict[str, Any]:
    """某族读数组 → 声明坐标（`FAMILY_COORDS[fam]`，未声明的键不产出）。"""
    rr = [r for r in rows if fam in r["family"]]
    if t_cap is not None:
        rr = [r for r in rr if r["t"] is not None and float(r["t"]) <= t_cap]
    ts = [float(r["t"]) for r in rr if r["t"] is not None]
    coords: dict[str, Any] = {}
    declared = FAMILY_COORDS[fam]
    if "n" in declared:
        coords["n"] = len(rr)
    if "t_first" in declared:
        coords["t_first"] = min(ts) if ts else None
    if "t_last" in declared:
        coords["t_last"] = max(ts) if ts else None
    if "t" in declared:
        coords["t"] = None
    if "sum_t" in declared:
        coords["sum_t"] = sum(ts)
    if "sum_t2" in declared:
        coords["sum_t2"] = sum(t * t for t in ts)
    if "sum_abs_amount" in declared:
        coords["sum_abs_amount"] = sum(abs(float(r["amount"]))
                                       for r in rr if r["amount"] is not None)
    if "n_t0_burst" in declared:
        coords["n_t0_burst"] = sum(1 for r in rr
                                   if r["t"] is not None and float(r["t"]) <= 0.5)
    if "n_gain" in declared:
        coords["n_gain"] = sum(1 for r in rr
                               if (r["amount"] or 0) > 0 and r["derived"]["is_level_change"])
    if "n_loss" in declared:
        coords["n_loss"] = sum(1 for r in rr
                               if (r["amount"] or 0) < 0 and r["derived"]["is_level_change"])
    if "sum_gain" in declared:
        coords["sum_gain"] = sum(float(r["amount"]) for r in rr
                                 if (r["amount"] or 0) > 0
                                 and r["derived"]["is_level_change"])
    if "sum_loss" in declared:
        coords["sum_loss"] = sum(float(r["amount"]) for r in rr
                                 if (r["amount"] or 0) < 0
                                 and r["derived"]["is_level_change"])
    if "n_with_parent" in declared:
        coords["n_with_parent"] = sum(1 for r in rr if r["parent"] is not None)
    if "max_chain_depth" in declared:
        depths = [r["attribution"]["chain_depth"] for r in rr
                  if r["attribution"]["chain_depth"] is not None]
        coords["max_chain_depth"] = max(depths) if depths else None
    if "sum_damage" in declared:
        coords["sum_damage"] = _f(rr, "damage")
    if "n_critical_proxy" in declared:
        coords["n_critical_proxy"] = sum(1 for r in rr if int(r["type"]) == 2)
    if "n_hits" in declared:
        coords["n_hits"] = sum(1 for r in rr if int(r["type"]) in CHIP_HIT_TYPES)
    if "sum_pre_block_damage" in declared:
        coords["sum_pre_block_damage"] = sum(float(r["damage"]) for r in rr
                                             if int(r["type"]) in CHIP_HIT_TYPES
                                             and r["damage"] is not None)
    if "n_block_events" in declared:
        coords["n_block_events"] = sum(1 for r in rr if int(r["type"]) == 100)
    if "block_unblock_amount" in declared:
        coords["block_unblock_amount"] = sum(
            float(r["derived"]["block_unblock_amount"]) for r in rr
            if r["derived"]["block_unblock_amount"] is not None)
    if "n_intervals" in declared:
        coords["n_intervals"] = sum(1 for r in rr
                                    if int(r["type"]) in CONTROL_START_TYPES)
    if "sum_duration" in declared:
        coords["sum_duration"] = sum(float(r["params"].get("duration") or 0)
                                     for r in rr
                                     if int(r["type"]) in CONTROL_START_TYPES)
    if "n_spike_stack_events" in declared:
        coords["n_spike_stack_events"] = sum(1 for r in rr if int(r["type"]) == 104)
    if "sum_spike_stacks" in declared:
        coords["sum_spike_stacks"] = sum(float(r["amount"]) for r in rr
                                         if int(r["type"]) == 104
                                         and r["amount"] is not None)
    if "reflect_damage" in declared:
        coords["reflect_damage"] = sum(
            float(r["damage"] or 0) for r in rr
            if int(r["type"]) in CHIP_HIT_TYPES
            and r["origin"]["type_code"] == 104)
    if "n_heal" in declared:
        coords["n_heal"] = sum(1 for r in rr if int(r["type"]) == 12)
    if "sum_heal_amount" in declared:
        coords["sum_heal_amount"] = sum(float(r["amount"] or 0) for r in rr
                                        if int(r["type"]) == 12)
    if "n_by_env_id" in declared:
        by: dict[str, int] = {}
        for r in rr:
            code = r["origin"]["type_code"]
            if code is None:
                continue
            eid = str(ENV_IDS[int(code)]["env_id"])
            by[eid] = by.get(eid, 0) + 1
        coords["n_by_env_id"] = by
    # 缺口坐标：显式 null（禁填 0）
    if fam == "multiplicative_amplification":
        coords["native_coords"] = None
        coords["missing"] = {"reason": "no_producer",
                             "note": "乘区无事件（系统性）；`n_critical_proxy` 仅为代理读数"}
    if fam == "threshold_gate":
        coords["native_coords"] = None
        coords["missing"] = dict(FAMILY_MISSING["threshold_gate"])
    if fam == "healing_efficiency":
        coords["overheal"] = None
        coords["overheal_missing"] = {
            "reason": "unobservable",
            "note": ("vanilla Character.gd:747-749 只算局部变量（无事件、无 "
                     "snapshot）⇒ 事件流无出口；metrics 面自 S5.651 起与 vanilla "
                     "一致（item metrics['overheal']），族坐标仍只读事件流")}
    return coords


COORD_AGG = {"t_first": "min", "t_last": "max", "max_chain_depth": "max"}


def add_coords(acc: dict[str, Any], coords: Mapping[str, Any]) -> None:
    """跨场聚合：计数/求和型相加；`t_first`/`t_last`/`max_chain_depth` 取极值。"""
    for k, v in coords.items():
        if v is None:
            acc.setdefault(k, None)
            continue
        if isinstance(v, Mapping):
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                       for x in v.values()):
                # 非数值映射（如 `missing: {reason, note}`）：同场间恒定，取值即可
                acc[k] = dict(v)
                continue
            cur = acc.setdefault(k, {})
            if not isinstance(cur, dict):
                cur = acc[k] = {}
            for kk, vv in v.items():
                cur[kk] = cur.get(kk, 0) + vv
            continue
        if isinstance(v, bool):
            acc[k] = bool(acc.get(k, False)) or v
            continue
        if not isinstance(v, (int, float)):
            acc.setdefault(k, v)
            continue
        mode = COORD_AGG.get(k, "sum")
        if acc.get(k) is None:
            acc[k] = v
        elif mode == "min":
            acc[k] = min(acc[k], v)
        elif mode == "max":
            acc[k] = max(acc[k], v)
        else:
            acc[k] = acc[k] + v


def _quantile(values: Sequence[float], q: float) -> float | None:
    vals = sorted(values)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return vals[lo] * (1 - frac) + vals[hi] * frac


def estimator_of(values: Sequence[float]) -> dict[str, Any]:
    """估计量段（S5.646 §2.6）：`kind=sample`（逐场样本，**不是**期望）。"""
    n = len(values)
    if n == 0:
        return {"kind": "sample", "n": 0, "mean": None, "var": None,
                "q05": None, "q95": None,
                "missing": {"reason": "insufficient_samples",
                            "note": "该坐标本批无观测（禁填 0）"}}
    mean = sum(values) / n
    var = None if n < 2 else sum((v - mean) ** 2 for v in values) / (n - 1)
    return {
        "kind": "sample", "n": n, "mean": mean, "var": var,
        "q05": _quantile(values, 0.05) if n >= 2 else None,
        "q95": _quantile(values, 0.95) if n >= 2 else None,
        "missing": None if n >= 2 else {
            "reason": "insufficient_samples",
            "note": "单样本 ⇒ 方差/分位不可估（禁填 0）"},
    }


# =========================================================================
# ⑦ metrics 闭合（判据 G2；只读 `ctx` 的物品 metrics，**不写回**）
# =========================================================================
METRIC_KEYS = ("damage", "activations", "misses", "out_of_stamina", "heal")
METRIC_NO_EVENT_FACE = {
    "damage_blocked": ("metrics 面有（damage.py:261），事件流只落格挡前值"
                       "⇒ 无事件面可比（not_instrumented）"),
    "overheal": ("vanilla 有 metrics（Character.gd:760，S5.651 已接线）但只算局部"
                 "变量、无事件、无 snapshot ⇒ 事件流无出口（no_event_face）"),
}
#: vanilla `Heal` metric 的**两个事件出口**（S5.651）：
#: 常规治疗 → `Health(12)` 的 `amount`；复活 → `Reincarnate(23)` 的 `health`
#: （Character.gd:788-789 `item.addMetric(Heal,healAmount)` 不经 heal()）。
REINCARNATE_EVENT_TYPE = 23


def item_roster(side_obj: Any) -> list[dict[str, Any]]:
    """装配面 → `[{index, name, gid, rows_index}]`（`setup.items` 与 `placements` 同序）。

    白盒驱动器（`wb:` 前缀）**不算物品**：不进 roster（S5.667 装置面）。
    """
    out: list[dict[str, Any]] = []
    for i, entry in enumerate(getattr(side_obj.setup, "items", ())):
        name = entry[1].name
        if str(name).startswith(WB_PREFIX):
            continue
        gid = None
        try:
            gid = int(side_obj.placements[i].gid)
        except (AttributeError, IndexError, TypeError, ValueError):
            gid = None
        rows_index = None
        try:
            rows_index = int(side_obj.index_map[i])
        except (AttributeError, IndexError, TypeError, ValueError):
            rows_index = None
        out.append({"index": i, "name": name, "gid": gid,
                    "rows_index": rows_index})
    return out


def metrics_closure(rows: Sequence[Mapping[str, Any]],
                    items_by_side: Mapping[str, Sequence[Any]],
                    roster: Mapping[str, Mapping[str, int]] | None = None,
                    ) -> dict[str, Any]:
    """逐物品 `metrics` × `origin` 归因（判据 G2；差 0 为过）。

    `items_by_side`：`{"0": [ItemBase, ...], "1": [...]}`（`ctx.player.items`）。
    `roster`：`{side_str: {物品名: gid}}`（只用于给条目补 gid 显示；不影响判据）。
    同名多件按名字聚合（事件 origin 只有名字，登记为边界）。

    `heal` 的两个事件出口（S5.651）：`Health(12)` 的 `amount`（常规治疗）+
    `Reincarnate(23)` 的 `health`（复活，vanilla 在同一处写 `Heal` metric 而不发
    `Health` 事件）——两者相加才是 metrics `heal` 的对照面；不归一化、不补事件。
    """
    roster = roster or {}
    # metrics 面全量键＝对拍键 + 无事件出口键（overheal/damage_blocked 也要给读数）
    agg_keys = (*METRIC_KEYS, *METRIC_NO_EVENT_FACE)
    per_side: dict[str, Any] = {}
    max_abs_diff = 0.0
    nonzero: list[str] = []
    differs_detail: list[dict[str, Any]] = []
    for side_key, items in items_by_side.items():
        side = int(side_key)
        agg: dict[str, dict[str, float]] = {}
        for it in items:
            name = it.name
            if str(name).startswith(WB_PREFIX):
                continue          # 白盒驱动器无 vanilla metrics 面（S5.667）
            slot = agg.setdefault(name, {k: 0.0 for k in agg_keys})
            for k in agg_keys:
                slot[k] += float(getattr(it, "metrics", {}).get(k, 0) or 0)
        ev: dict[str, dict[str, float]] = {}
        for r in rows:
            ov = r["origin"]
            if ov["kind"] != "item":
                continue
            if str(ov["name"] or "").startswith(WB_PREFIX):
                continue          # 白盒事件不入物品面（闭合判据只覆盖 vanilla 物品）
            owner = r["derived"]["item_owner_side"]
            eff_side = owner if owner in (0, 1) else r["side"]
            if eff_side != side:
                continue
            name = ov["name"]
            slot = ev.setdefault(name, {"damage": 0.0, "activations": 0.0,
                                        "misses": 0.0, "out_of_stamina": 0.0,
                                        "heal": 0.0, "damage_blocked_unblock": 0.0})
            etype = int(r["type"])
            if etype in CHIP_HIT_TYPES and r["damage"] is not None:
                slot["damage"] += float(r["damage"])
            elif etype == 0:
                slot["activations"] += 1
            elif etype == 3:
                slot["misses"] += 1
            elif etype == 15:
                slot["out_of_stamina"] += 1
            elif etype == 12:
                slot["heal"] += float(r["amount"] or 0)
            elif etype == REINCARNATE_EVENT_TYPE:
                slot["heal"] += float(
                    (r.get("params") or {}).get("health") or 0)
            if r["derived"]["block_unblock_amount"] is not None:
                slot["damage_blocked_unblock"] += float(
                    r["derived"]["block_unblock_amount"])
        names = sorted(set(agg) | set(ev))
        side_out: dict[str, Any] = {}
        for name in names:
            m = agg.get(name, {k: 0.0 for k in METRIC_KEYS})
            e = ev.get(name, {})
            gid = roster.get(side_key, {}).get(name)
            entry: dict[str, Any] = {"gid": gid, "metrics": {}, "events": {},
                                     "diff": {}, "status": {}}
            for k in METRIC_KEYS:
                mv = float(m.get(k, 0.0))
                if k == "heal":
                    evv = float(e.get("heal", 0.0))
                else:
                    evv = float(e.get(k, 0.0))
                if k == "damage":
                    evv += float(e.get("damage_blocked_unblock", 0.0))
                entry["metrics"][k] = mv
                entry["events"][k] = evv
                diff = mv - evv
                entry["diff"][k] = diff
                if abs(diff) > 1e-9:
                    entry["status"][k] = "differs"
                    nonzero.append(f"{side_key}/{name}/{k}")
                    max_abs_diff = max(max_abs_diff, abs(diff))
                    differs_detail.append({
                        "side": side, "name": name, "key": k,
                        "metrics": mv, "events": evv, "diff": diff,
                        "gid": gid,
                    })
                else:
                    entry["status"][k] = "match"
            for k, note in METRIC_NO_EVENT_FACE.items():
                entry["metrics"][k] = float(m.get(k, 0.0))
                entry["events"][k] = None
                entry["diff"][k] = None
                entry["status"][k] = "no_event_face"
                entry.setdefault("missing", {})[k] = {
                    "reason": "not_instrumented", "note": note}
            side_out[name] = entry
        per_side[side_key] = side_out
    return {
        "per_side": per_side,
        "max_abs_diff": max_abs_diff,
        "n_nonzero": len(nonzero),
        "nonzero": nonzero,
        "differs_detail": differs_detail,
        "verdict": "match" if not nonzero else "differs",
        "no_event_face_keys": sorted(METRIC_NO_EVENT_FACE),
        "cause_hypothesis": (
            None if not nonzero else
            "metrics − events 差值主因＝事件被 log_event 在 ctx.fight_ended 后拒收"
            "（sim/combat_log.py:53-60：create 已自增、log 被丢）⇒ 末刻窗口内的"
            "计数只进 metrics、不入事件流"
            "（825/报告/S5.640-5.649/S5.646-批1与快照面合并设计.md §2.8 B1 的具体后果）；"
            "heal 键另需两出口齐全（Health(12)+Reincarnate(23)）。"
            "本面如实报差异，不做归一化或补事件"),
    }


# =========================================================================
# ⑧ 单场读数
# =========================================================================
def build_sides(board: Mapping[str, Any],
                tiers: Mapping[str, Any] | None = None
                ) -> tuple[Any, Any, dict[str, Any]]:
    """盘面 → `(p_side, o_side, roster)`（`ablation.build_side`，零 sim 改动）。

    `roster` = `{"0"/"1": {物品名: gid}}`（由 placements 与 setup.items 平行取；
    事件 `origin` 只有名字，gid 由本表补，**不猜**）。**白盒驱动器不入 roster**
    （`wb:` 前缀剔除）⇒ 其事件留在 `effects`，但不进物品面。

    S5.667：板面带 `dummy` 块时按生效参数把**白盒驱动器**接进 `SimSetup.items`
    （激励侧＝上毒；桩侧＝净化/护甲/出伤/回血）——桩侧仍**不摆任何物品**。
    """
    from .ablation import build_side

    rnd = int(board["round"])
    # A-3：宝石镶嵌面走 `ablation.build_side(sockets=...)`（S5.699 §三·7 口径）
    p = build_side(board["p_rows"], r=rnd, health=float(board["p_health"]),
                   sockets=board.get("p_sockets"))
    o_args = dict(r=rnd, health=float(board["dummy_health"]),
                  sockets=board.get("o_sockets"))
    o = build_side(board["o_rows"], **o_args)
    # 木桩（空盘）设定满血开局（S5.647 同口径）；有还手的对手保持默认满血语义
    cur = float(board["dummy_health"]) if not board["o_rows"] else None
    o = DC.replace(o, setup=DC.replace(o.setup, health=float(board["dummy_health"]),
                                       cur_health=cur))
    dummy = resolve_dummy(board, tiers)
    if dummy is not None:
        p_drv, o_drv = _dummy_drivers(dummy, board)
        if p_drv:
            p = DC.replace(p, setup=DC.replace(
                p.setup, items=list(p.setup.items) + p_drv))
        if o_drv:
            o = DC.replace(o, setup=DC.replace(
                o.setup, items=list(o.setup.items) + o_drv))
        o.meta["dummy"] = dummy
    roster = {"0": {}, "1": {}}
    for side_key, side in (("0", p), ("1", o)):
        for i, entry in enumerate(side.setup.items):
            name = entry[1].name
            if name.startswith(WB_PREFIX):
                continue                    # 白盒驱动器不是物品（不入 roster）
            gid = None
            try:
                gid = int(side.placements[i].gid)
            except (AttributeError, IndexError, TypeError, ValueError):
                gid = None
            roster[side_key].setdefault(name, gid)
    return p, o, roster


def run_fight(board: Mapping[str, Any], seed: int,
              sides: tuple[Any, Any, Mapping[str, Mapping[str, int]]],
              t_caps: Sequence[float | None],
              max_events: int = MAX_EVENTS_DEFAULT,
              device: str | None = None, *,
              return_result: bool = False,
              item_metrics: bool | None = None
              ) -> dict[str, Any] | tuple[dict[str, Any], Any]:
    """单场：跑战斗 + 摊成读数（**只读** result/records；不改任何 sim 文件）。

    `device`＝装置名（S5.677；缺省由 `resolve_device(board)` 现算）——逐场记进
    `fights[*].device`，窗口聚合据此分组（同 cap 不同装置**不得**互相覆盖）。

    S5.712 两个**可选**出口参数（默认值＝1.16 行为，**产物逐位不变**）：

    * `item_metrics=None`（默认）⇒ **不向 `SimEngine` 传该参数**（沿用引擎默认关：
      不建 item metric 历史、零记录、零行为影响）；显式 `True/False` 才透传；
    * `return_result=False`（默认）⇒ 只回投影 dict；`True` ⇒ 回
      `(fight, result)`，`result` 是 `CombatResult`——曲线/护盾读数的唯一原料
      （官方出口 `sim/fight_readout.py` 走这条，消费方不得自建装配）。

    开关不改变战斗语义：`item_metrics` 开/关两档的 `records`/`winner`/`duration`/
    `n_events` 逐位相同（`sim/test_s5712_fight_export.py` 硬断言）。
    """
    dev = str(device) if device is not None else resolve_device(board)
    if not DEVICE_RE.match(dev):
        raise SandbagError(f"装置名非法：{dev!r}")
    p, o, roster = sides
    engine_kwargs: dict[str, Any] = {"seed": int(seed), "below_master": True,
                                     "max_events": max_events}
    if item_metrics is not None:
        engine_kwargs["item_metrics"] = bool(item_metrics)
    engine = SimEngine(**engine_kwargs)
    res = engine.run(p.setup, o.setup)
    ended = bool(res.ctx is not None and res.ctx.fight_ended)
    records = list(res.records)
    roster = {"0": dict(roster.get("0") or {}), "1": dict(roster.get("1") or {})}
    items_by_side: dict[str, list[Any]] = {"0": [], "1": []}
    if res.ctx is not None:
        for side_key, ch in (("0", res.ctx.player), ("1", res.ctx.opponent)):
            for it in getattr(ch, "items", ()):
                items_by_side[side_key].append(it)
    rows = project_records(records, roster)
    seqs = [r["seq"] for r in rows if r["seq"] is not None]
    seq_holes = (sorted(set(range(min(seqs), max(seqs) + 1)) - set(seqs))
                 if seqs else [])
    t_end = float(res.duration)
    wb: dict[str, list[dict[str, Any]]] = {"0": [], "1": []}
    if res.ctx is not None:
        for side_key, ch in (("0", res.ctx.player), ("1", res.ctx.opponent)):
            for it in getattr(ch, "items", ()):
                if isinstance(it, WhiteboxDriver):
                    wb[side_key].append(dict(it.ledger))
    fight = {
        "fight_id": f"{board['board_id']}#s{int(seed)}",
        "board_id": board["board_id"],
        "device": dev,
        "seed": int(seed),
        "round": int(board["round"]),
        "ended": ended,
        "excluded": (not ended),
        "truncated": (not ended),
        "exclusion_reason": None if ended else "fight_ended_false（截断场，读数排除）",
        "winner": int(res.winner),
        "duration": t_end,
        "t_end": t_end,
        "damage_total": total_damage(records),
        "n_damage_events": len(cumulative_damage_series(records)),
        "n_events": int(res.n_events),
        "n_records": len(records),
        "key_collisions": key_collisions(rows),
        "n_seq_holes": len(seq_holes),
        "seq_holes": seq_holes,
        "item_roster": {"0": item_roster(p), "1": item_roster(o)},
        "effects": rows,
        "env": env_view(rows),
        "poison": {str(v): poison_ledger(rows, v, t_end=t_end, t_caps=t_caps)
                   for v in (0, 1)},
        "stock": stock_ledger(rows, t_end, t_caps),
        "closure": metrics_closure(rows, items_by_side, roster),
        "features": feature_view(rows, t_end, t_caps),
        "whitebox": wb,
        "dummy": getattr(sides[1], "meta", {}).get("dummy"),
    }
    if return_result:
        return fight, res
    return fight


def feature_view(rows: Sequence[Mapping[str, Any]], t_end: float,
                 t_caps: Sequence[float | None]) -> dict[str, Any]:
    """逐场特征视图：`{side: {name: {families: {fam: coords}}}}`（+ 全局 env 族）。

    分桶键＝**物品归属侧**（`derived.item_owner_side`），不是记录 `side`
    （层数事件的 `side` 是层持有方 ⇒ 直接按它还账会把「给对手上毒/上刺」
    记到对手名下）。归属侧无法唯一判定（两侧同名 / 不在 roster）⇒ 不入物品面，
    仅留在 `effects`（登记 `item_owner_note`）。
    """
    per: dict[str, dict[str, dict[str, Any]]] = {"0": {}, "1": {}}
    for r in rows:
        ov = r["origin"]
        owner = r["derived"]["item_owner_side"]
        if ov["kind"] != "item" or owner not in (0, 1):
            continue
        name = ov["name"]
        slot = per[str(int(owner))].setdefault(
            name, {"gid": ov["gid"], "families": {}, "_rows": []})
        slot["_rows"].append(r)
    out: dict[str, Any] = {"0": {}, "1": {}, "env": {}}
    for side_key, names in per.items():
        for name, slot in names.items():
            fams: dict[str, Any] = {}
            for fam in FAMILIES:
                if fam in ("threshold_gate", "environment_source"):
                    continue
                coords = family_coords(fam, slot["_rows"])
                if coords.get("n", 0) or fam == "multiplicative_amplification":
                    fams[fam] = coords
            out[side_key][name] = {"gid": slot["gid"], "families": fams}
    env_rows = [r for r in rows if r["origin"]["kind"] == "env"]
    for fam in ("environment_source", "reactive_reflect"):
        coords = family_coords(fam, env_rows)
        if coords.get("n", 0):
            out["env"][fam] = coords
    return out


# =========================================================================
# ⑨ 聚合：features / normalizer / windows / env / attribution / coverage
# =========================================================================
def aggregate_fights(fights: Sequence[Mapping[str, Any]],
                     t_caps: Sequence[float | None],
                     boards: Sequence[Mapping[str, Any]],
                     round_caps: Mapping[str, Any] | None = None
                     ) -> dict[str, Any]:
    kept = [f for f in fights if not f["excluded"]]
    features: dict[str, Any] = {"0": {}, "1": {}, "env": {}}
    est: dict[str, Any] = {"0": {}, "1": {}}
    for f in kept:
        for side_key in ("0", "1"):
            for name, slot in f["features"][side_key].items():
                tgt = features[side_key].setdefault(
                    name, {"gid": slot["gid"], "families": {}})
                acc = tgt["families"]
                for fam, coords in slot["families"].items():
                    add_coords(acc.setdefault(fam, {}), coords)
        for fam, coords in f["features"]["env"].items():
            add_coords(features["env"].setdefault(fam, {}), coords)
    # 估计量：逐场坐标 → (side, name, fam, coord) 的 sample 估计
    for side_key in ("0", "1"):
        est[side_key] = {}
        for f in kept:
            for name, slot in f["features"][side_key].items():
                e = est[side_key].setdefault(name, {})
                for fam, coords in slot["families"].items():
                    ef = e.setdefault(fam, {})
                    for k, v in coords.items():
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            ef.setdefault(k, []).append(float(v))
    estimators: dict[str, Any] = {"0": {}, "1": {}}
    for side_key, names in est.items():
        for name, fams in names.items():
            estimators[side_key][name] = {}
            for fam, coords in fams.items():
                estimators[side_key][name][fam] = {
                    k: estimator_of(vals) for k, vals in coords.items()}
    normalizer = {
        "n_items_self": [len(b["p_rows"]) for b in boards],
        "n_items_opp": [len(b["o_rows"]) for b in boards],
        "per_board": [{"board_id": b["board_id"], "n_items_self": len(b["p_rows"]),
                       "n_items_opp": len(b["o_rows"])} for b in boards],
    }
    # 窗口面（S5.677）：**先按装置分组**再生窗口——木桩与真实对局共用同一命名空间
    # 是 breaking 缺陷（同 cap 会互相覆盖）；键恒为 `<device>|<后缀>`。
    devices = sorted({str(f["device"]) for f in fights})
    windows = {}
    for dev in devices:
        dev_fights = [f for f in fights if str(f["device"]) == dev]
        for cap in t_caps:
            key = device_window_key(dev, time_cap_key(cap))
            windows[key] = window_slice(dev_fights, cap)
            windows[key]["device"] = dev
    round_caps_info: dict[str, Any] = {
        "enabled": round_caps is not None,
        "schema": (None if round_caps is None
                   else round_caps.get("schema")),
        "table_sha256": (None if round_caps is None
                         else round_caps.get("sha256")),
        "devices": list(devices),
        "caps_provenance": DEVICE_CAPS_ASSUMPTION,
        "windows": [],
        "missing_rounds": [],
        "assumption": DUAL_CAP_ASSUMPTION,
    }
    if round_caps is not None:
        for dev in devices:
            by_round: dict[int, list[Mapping[str, Any]]] = {}
            for f in fights:
                if str(f["device"]) != dev:
                    continue
                by_round.setdefault(int(f["round"]), []).append(f)
            for r in sorted(by_round):
                table = round_caps.get("table") or {}
                if r not in table:
                    # 缺档＝定档面缺口：登记（不静默跳过、也不拿别档顶上）
                    if r not in round_caps_info["missing_rounds"]:
                        round_caps_info["missing_rounds"].append(r)
                    continue
                caps = caps_for_round(round_caps, r)
                key = device_window_key(dev, dual_caps_key(r, caps))
                windows[key] = window_slice_dual(by_round[r], caps, round_no=r)
                windows[key]["device"] = dev
                round_caps_info["windows"].append(key)
    env = _aggregate_env(kept)
    attribution = _aggregate_attribution(fights, kept)
    coverage = build_coverage(fights, kept)
    return {
        "features": features,
        "estimators": estimators,
        "normalizer": normalizer,
        "windows": windows,
        "round_caps": round_caps_info,
        "env": env,
        "attribution": attribution,
        "coverage": coverage,
    }


def _acc_effect_rows(out: dict[str, Any],
                     rows: Sequence[Mapping[str, Any]]) -> None:
    """窗口内 effect 行 → 记录计数 + 伤害/物品分桶（time-only 与 dual 共用）。"""
    for r in rows:
        out["n_records_in_window"] += 1
        ov = r["origin"]
        if int(r["type"]) not in CHIP_HIT_TYPES or r["damage"] is None:
            continue
        kind = ov["kind"]
        bucket = ("item" if kind == "item"
                  else ("env" if kind == "env" else "none"))
        out["damage"][bucket] += float(r["damage"])
        out["damage"]["total"] += float(r["damage"])
        if kind == "item":
            owner = r["derived"]["item_owner_side"]
            eff = owner if owner in (0, 1) else r["side"]
            if eff in (0, 1):
                nm = out["items"][str(int(eff))].setdefault(
                    str(ov["name"]), {"gid": ov["gid"], "damage": 0.0,
                                      "n_hits": 0})
                nm["damage"] += float(r["damage"])
                nm["n_hits"] += 1


def _acc_stock_window(out: dict[str, Any], side_key: str, tcode: str,
                      rec: Mapping[str, Any], lvl: Any, integ: Any,
                      cens: Any) -> None:
    tgt = out["stock"][side_key].setdefault(
        tcode, {"name": rec["name"], "level_at_cap_sum": 0.0,
                "integral_sum": 0.0, "right_censored_fights": 0,
                "n_events": 0})
    tgt["level_at_cap_sum"] += float(lvl or 0)
    tgt["integral_sum"] += float(integ or 0)
    tgt["right_censored_fights"] += 1 if cens else 0
    tgt["n_events"] += int(rec["n_events"])
    if cens:
        out["right_censored_any"] = True


def _acc_poison_window(out: dict[str, Any], side_key: str,
                       led: Mapping[str, Any]) -> None:
    tgt = out["poison"][side_key]
    for k, v in led["by_source_proportional"].items():
        tgt[k] = tgt.get(k, 0.0) + v
    for key in ("damage_total", "attributed_total", "unattributed_total",
                "n_ticks", "n_ticks_with_gap"):
        tgt[key] = tgt.get(key, 0) + led[key]
    tgt["residual"] = (tgt.get("damage_total", 0.0)
                       - tgt.get("attributed_total", 0.0)
                       - tgt.get("unattributed_total", 0.0))
    ss = led["stack_seconds"]
    tgt["stack_seconds_total"] = (tgt.get("stack_seconds_total", 0.0)
                                  + ss["total"])
    tgt["tick_level_total"] = (tgt.get("tick_level_total", 0.0)
                               + ss["tick_level_total"])
    tgt["damage_attributed_stack_seconds"] = (
        tgt.get("damage_attributed_stack_seconds", 0.0)
        + ss["damage_attributed_total"])
    tgt["damage_unattributed_stack_seconds"] = (
        tgt.get("damage_unattributed_stack_seconds", 0.0)
        + ss["damage_unattributed_total"])
    tgt["n_ticks_zero_interval"] = (tgt.get("n_ticks_zero_interval", 0)
                                    + ss["n_ticks_zero_interval"])
    tgt["cleansed_stack_seconds_total"] = (
        tgt.get("cleansed_stack_seconds_total", 0.0)
        + ss["cleansed_total"])
    tgt["expired_stack_seconds_total"] = (
        tgt.get("expired_stack_seconds_total", 0.0)
        + ss["expired_total"])
    for key, tgt_key in (("by_source", "stack_seconds_by_source"),
                         ("damage_by_source",
                          "damage_by_source_stack_seconds"),
                         ("by_source_cleansed",
                          "cleansed_stack_seconds_by_source"),
                         ("by_source_net",
                          "net_stack_seconds_by_source")):
        bucket = tgt.setdefault(tgt_key, {})
        for k, v in ss[key].items():
            bucket[k] = bucket.get(k, 0.0) + v
    tgt["stack_seconds_residual"] = (
        tgt["stack_seconds_total"]
        - sum(tgt["stack_seconds_by_source"].values()))
    tgt["fate_residual"] = (tgt["stack_seconds_total"]
                            - sum(tgt["net_stack_seconds_by_source"]
                                  .values())
                            - tgt["cleansed_stack_seconds_total"]
                            - tgt["expired_stack_seconds_total"])
    tgt["damage_residual_stack_seconds"] = (
        tgt["damage_total"]
        - tgt["damage_attributed_stack_seconds"]
        - tgt["damage_unattributed_stack_seconds"])
    # ---- 扣层来源四列（S5.666；只增）
    for cause, tot in ss["loss_cause_totals"].items():
        bucket = tgt.setdefault("loss_cause_stack_seconds_total", {})
        bucket[cause] = bucket.get(cause, 0.0) + float(tot)
    by_cause = tgt.setdefault("by_source_loss_cause_stack_seconds", {})
    for cause, d in ss["by_source_loss_cause"].items():
        bucket = by_cause.setdefault(cause, {})
        for k, v in d.items():
            bucket[k] = bucket.get(k, 0.0) + v
    agg_origin = tgt.setdefault("loss_by_origin", {})
    for origin, rec in ss["loss_by_origin"].items():
        slot = agg_origin.setdefault(origin, {
            "cause": rec["cause"], "causes": list(rec["causes"]),
            "mechanism": rec["mechanism"], "anchor": rec["anchor"],
            "registered": rec["registered"], "n_events": 0, "layers": 0.0,
            "layers_wanted": 0.0, "clamped_layers": 0.0,
            "presence_stack_seconds": 0.0,
            "presence_by_cause": {c: 0.0 for c in LOSS_CAUSES},
            "by_source": {}})
        for k in ("n_events",):
            slot[k] += int(rec[k])
        for k in ("layers", "layers_wanted", "clamped_layers",
                  "presence_stack_seconds"):
            slot[k] += float(rec[k])
        for c, v in rec["presence_by_cause"].items():
            slot["presence_by_cause"][c] = \
                slot["presence_by_cause"].get(c, 0.0) + float(v)
        for src, v in rec["by_source"].items():
            slot["by_source"][src] = slot["by_source"].get(src, 0.0) + float(v)
        if rec["cause"] not in slot["causes"]:
            slot["causes"].append(rec["cause"])
        slot["causes"] = sorted(slot["causes"])
        slot["cause"] = (slot["causes"][0] if len(slot["causes"]) == 1
                         else "mixed")
    lt = tgt["loss_cause_stack_seconds_total"]
    tgt["survived_stack_seconds_total"] = (
        tgt.get("survived_stack_seconds_total", 0.0) + ss["survived_total"])
    tgt["loss_cause_residual"] = (tgt["cleansed_stack_seconds_total"]
                                  - lt["cleansed"] - lt["exchanged"]
                                  - lt["decayed"])
    tgt["fate_residual_four"] = (
        tgt["stack_seconds_total"]
        - tgt["survived_stack_seconds_total"]
        - sum(lt[c] for c in LOSS_CAUSES))
    for origin, rec in agg_origin.items():
        rec["presence_by_cause"] = {c: v for c, v in
                                    rec["presence_by_cause"].items() if v}


def _acc_env_families(out: dict[str, Any],
                      rows_in_window: Sequence[Mapping[str, Any]]) -> None:
    ev = env_view(rows_in_window)
    out["env"] = {
        eid: {"n": rec["n"], "n_damage": rec["n_damage"],
              "n_heal": rec["n_heal"], "n_stack_events": rec["n_stack_events"],
              "damage": rec["damage"], "amount_sum": rec["amount_sum"],
              "clock": rec["clock"], "tick_missing": rec["tick_missing"],
              "tick_index_min": rec["tick_index_min"],
              "tick_index_max": rec["tick_index_max"],
              "clock_consistency": rec["clock_consistency"]}
        for eid, rec in ev["by_env"].items()}
    for fam in FAMILIES:
        if fam == "threshold_gate":
            out["families"][fam] = {
                "n_records": 0,
                "coords": {"native_coords": None,
                           "missing": dict(FAMILY_MISSING[fam])},
            }
            continue
        out["families"][fam] = {
            "n_records": sum(1 for r in rows_in_window if fam in r["family"]),
            "coords": family_coords(fam, rows_in_window),
        }


def _window_skeleton() -> dict[str, Any]:
    out: dict[str, Any] = {
        "n_records_total": 0,
        "n_records_in_window": 0,
        "frac_records": None,
        "damage": {"item": 0.0, "env": 0.0, "none": 0.0, "total": 0.0},
        "env": {},
        "items": {"0": {}, "1": {}},
        "families": {},
        "stock": {"0": {}, "1": {}},
        "poison": {"0": {}, "1": {}},
        "right_censored_any": False,
    }
    for fam in FAMILIES:
        out["families"][fam] = {}
    return out


def window_slice(fights: Sequence[Mapping[str, Any]],
                 t_cap: float | None) -> dict[str, Any]:
    """窗口内曲线（消费端过滤 + 右删失；**不改任何 `t`**）。

    单 cap（时间维）口径：**S5.649/S5.655 原样**（本函数行为不变，只把内部聚合
    抽成 `_acc_*` 辅助函数；双 cap 走 `window_slice_dual`）。
    """
    out = _window_skeleton()
    out["t_cap"] = t_cap
    out["n_fights_total"] = len(fights)
    out["n_fights_ended_before_cap"] = 0
    out["n_fights_censored"] = 0
    rows_in_window: list[Mapping[str, Any]] = []
    for f in fights:
        out["n_records_total"] += int(f["n_records"])
        if t_cap is not None and float(f["t_end"]) <= float(t_cap):
            out["n_fights_ended_before_cap"] += 1
        elif t_cap is not None:
            out["n_fights_censored"] += 1
        sel = [r for r in f["effects"]
               if t_cap is None or (r["t"] is not None
                                    and float(r["t"]) <= t_cap)]
        rows_in_window.extend(sel)
        _acc_effect_rows(out, sel)
        for side_key, types in f["stock"]["by_side"].items():
            for tcode, rec in types.items():
                key = "inf" if t_cap is None else format(float(t_cap), "g")
                _acc_stock_window(out, side_key, tcode, rec,
                                  rec.get(f"level_at_cap[{key}]"),
                                  rec.get(f"integral_to_cap[{key}]"),
                                  rec.get(f"right_censored[{key}]"))
        for side_key in ("0", "1"):
            led = poison_ledger(f["effects"], int(side_key), t_cap=t_cap,
                                t_end=float(f["t_end"]))
            _acc_poison_window(out, side_key, led)
    if out["n_records_total"]:
        out["frac_records"] = out["n_records_in_window"] / out["n_records_total"]
    _acc_env_families(out, rows_in_window)
    return out


def window_slice_dual(fights: Sequence[Mapping[str, Any]],
                      caps: Mapping[str, Any], *,
                      round_no: int | None = None,
                      tolerance_s: float = SIMULTANEOUS_TOL_S
                      ) -> dict[str, Any]:
    """双 cap 窗口（`t_cap` × `damage_cap`）：**逐场**先定 `t_eff` 再切片。

    与 `window_slice` 的差别只有两点（其余字段与聚合口径逐项对齐）：
      ① 窗口终点逐场不同（`t_eff = min(t_cap, t_at(累计伤害≥cap), t_end)`），
         故 `poison`/`stock` 侧**按 `t_eff` 重算**（不读 `t_cap` 预算表的键）；
      ② 多出 `caps`/`cap_triggered`/`per_fight`/`per_cap_effective_keys` 四个块
         （谁先到、差多少秒、每场截在哪、右删失逐场登记）。
    右删失语义与单 cap 完全一致（`right_censored` = 截断且窗口末层仍 >0），
    **不做补全/外推**。
    """
    t_cap = caps.get("t_cap")
    d_cap = caps.get("damage_cap")
    out = _window_skeleton()
    out.update({
        "mode": "dual_cap",
        "round": None if round_no is None else int(round_no),
        "t_cap": t_cap,
        "damage_cap": d_cap,
        "caps": {
            "t_cap": t_cap,
            "damage_cap": d_cap,
            "round": None if round_no is None else int(round_no),
            "n_tier": caps.get("n"),
            "coverage_t": caps.get("coverage_t"),
            "coverage_d": caps.get("coverage_d"),
            "coverage_joint": caps.get("coverage_joint"),
            "source": caps.get("source"),
        },
        "tolerance_s": float(tolerance_s),
        "assumption": DUAL_CAP_ASSUMPTION,
        "n_fights_total": len(fights),
        "n_fights_ended_before_caps": 0,
        "n_fights_censored": 0,
        "cap_triggered": {k: 0 for k in CAP_TRIGGER_KEYS},
        "n_caps_hit_both": 0,
        "per_cap_effective_keys": {},
        "per_fight": [],
    })
    rows_in_window: list[Mapping[str, Any]] = []
    for f in fights:
        cut = cap_cut(f["effects"], t_cap=t_cap, damage_cap=d_cap,
                      t_end=float(f["t_end"]), tolerance_s=tolerance_s)
        t_eff = float(cut["t_eff"])
        out["n_records_total"] += int(f["n_records"])
        if cut["truncated"]:
            out["n_fights_censored"] += 1
        else:
            out["n_fights_ended_before_caps"] += 1
        out["cap_triggered"][cut["cap_triggered"]] += 1
        out["n_caps_hit_both"] += 1 if cut["caps_hit_both"] else 0
        # 未截断（战斗自己先结束）⇒ 用 `None`（＝整场）而非 t_end：
        # 末刻事件可能比 `duration` 大 1e-7 级（各自的 round 精度），用 None 才不会
        # 把「战斗末刻」的 tick/层数误裁掉（精度不是截断）。
        led_cap: float | None = t_eff if cut["truncated"] else None
        ekey = "inf" if led_cap is None else format(t_eff, "g")
        out["per_cap_effective_keys"][ekey] = (
            out["per_cap_effective_keys"].get(ekey, 0) + 1)
        sel = [r for r in f["effects"]
               if r["t"] is not None and float(r["t"]) <= t_eff + T_EPS]
        rows_in_window.extend(sel)
        _acc_effect_rows(out, sel)
        stock = stock_ledger(f["effects"], float(f["t_end"]), [led_cap])
        censored_sides: list[str] = []
        for side_key, types in stock["by_side"].items():
            for tcode, rec in types.items():
                cens = rec.get(f"right_censored[{ekey}]")
                _acc_stock_window(out, side_key, tcode, rec,
                                  rec.get(f"level_at_cap[{ekey}]"),
                                  rec.get(f"integral_to_cap[{ekey}]"), cens)
                if cens and side_key not in censored_sides:
                    censored_sides.append(side_key)
        level_at_cut: dict[str, float] = {}
        for side_key in ("0", "1"):
            led = poison_ledger(f["effects"], int(side_key), t_cap=led_cap,
                                t_end=float(f["t_end"]))
            _acc_poison_window(out, side_key, led)
            level_at_cut[side_key] = float(
                led["stack_seconds"]["level_at_end"] or 0.0)
        right_censored = bool(cut["truncated"]
                             and max(level_at_cut.values() or [0.0]) > 1e-12)
        out["per_fight"].append({
            **{k: cut[k] for k in ("t_end", "t_cap", "damage_cap",
                                   "t_damage_cap", "t_eff", "cap_triggered",
                                   "cap_delta_s", "caps_hit_both", "truncated",
                                   "damage_total", "damage_at_cut",
                                   "damage_after_cut", "frac_time_in_window",
                                   "frac_damage_in_window")},
            "fight_id": f["fight_id"],
            "board_id": f["board_id"],
            "seed": int(f["seed"]),
            "poison_level_at_cut": level_at_cut,
            "right_censored": right_censored,
            "stock_right_censored_sides": censored_sides,
        })
    if out["n_records_total"]:
        out["frac_records"] = out["n_records_in_window"] / out["n_records_total"]
    _acc_env_families(out, rows_in_window)
    return out


def _aggregate_env(kept: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    agg: dict[str, Any] = {"by_env": {}, "n_env_records": 0}
    for f in kept:
        eview = f["env"]
        agg["n_env_records"] += eview["n_env_records"]
        for env_id, rec in eview["by_env"].items():
            tgt = agg["by_env"].setdefault(env_id, {
                "code": rec["code"], "clock": rec["clock"],
                "tick_missing": rec["tick_missing"], "n": 0, "n_damage": 0,
                "n_heal": 0, "n_stack_events": 0, "damage": 0.0,
                "amount_sum": 0.0, "by_side": {}, "by_target": {},
                "tick_index_min": None, "tick_index_max": None,
                "n_tick_index_observed": 0, "clock_consistency_all": None,
                "n_clock_checked": 0, "n_clock_inconsistent": 0,
            })
            for k in ("n", "n_damage", "n_heal", "n_stack_events",
                      "n_tick_index_observed"):
                tgt[k] += rec[k]
            for k in ("damage", "amount_sum"):
                tgt[k] += rec[k]
            for kk in ("by_side", "by_target"):
                for k2, v2 in rec[kk].items():
                    tgt[kk][k2] = tgt[kk].get(k2, 0) + v2
            if rec["tick_index_min"] is not None:
                tgt["tick_index_min"] = (rec["tick_index_min"]
                                         if tgt["tick_index_min"] is None
                                         else min(tgt["tick_index_min"],
                                                  rec["tick_index_min"]))
                tgt["tick_index_max"] = (rec["tick_index_max"]
                                         if tgt["tick_index_max"] is None
                                         else max(tgt["tick_index_max"],
                                                  rec["tick_index_max"]))
            if rec["clock_consistency"] is not None:
                tgt["n_clock_checked"] += 1
                if not rec["clock_consistency"]:
                    tgt["n_clock_inconsistent"] += 1
    for env_id, rec in agg["by_env"].items():
        rec["clock_consistency_all"] = (
            None if rec["n_clock_checked"] == 0
            else rec["n_clock_inconsistent"] == 0)
        if rec["n_tick_index_observed"]:
            rec["tick_index"] = {"min": rec["tick_index_min"],
                                 "max": rec["tick_index_max"],
                                 "n_observed": rec["n_tick_index_observed"],
                                 "missing": None}
        else:
            rec["tick_index"] = {"min": None, "max": None, "n_observed": 0,
                                 "missing": rec["tick_missing"] or "not_observed"}
    return agg


def _rank_calibers(pooled: Mapping[str, Mapping[str, float]],
                   n: int = 0) -> dict[str, Any]:
    """四口径名次（同分母：只排**物品来源**，`unattributed` 桶不入榜）。

    列：`stack_seconds`（主口径，在场层·秒 gross）／`net_stack_seconds`
    （＝gross − 被净化层·秒，「不含净化」对照）／`proportional`（对照列）／
    `last_writer`（诊断列）。名次方向＝贡献降序（1 = 最大）。
    `delta_rank_proportional_minus_stack_seconds`：**正数＝该物品在层·秒主口径下上移**
    （层数维持得久 ⇒ 时间加权更高）。
    `delta_rank_net_minus_gross`：**正数＝扣掉被净化层·秒后名次下降**
    （＝该物品的层被大量净化，长线价值被稀释）。
    """
    keys = sorted({k for col in pooled.values() for k in col
                   if k != "unattributed"})
    rows: list[dict[str, Any]] = []
    calibers = ("stack_seconds", "net_stack_seconds", "proportional",
                "last_writer")
    for cal in calibers:
        col = pooled.get(cal) or {}
        order = sorted(keys, key=lambda k: (-float(col.get(k, 0.0)), k))
        for rank, k in enumerate(order, start=1):
            row = next((r for r in rows if r["source"] == k), None)
            if row is None:
                row = {"source": k}
                rows.append(row)
            row[f"rank_{cal}"] = rank
            row[f"value_{cal}"] = float(col.get(k, 0.0))
    cleansed = pooled.get("cleansed_stack_seconds") or {}
    for row in rows:
        row["value_cleansed_stack_seconds"] = float(
            cleansed.get(row["source"], 0.0))
        gross = float(row["value_stack_seconds"])
        row["cleansed_share"] = (row["value_cleansed_stack_seconds"] / gross
                                 if gross > 1e-12 else None)
        row["delta_rank_proportional_minus_stack_seconds"] = (
            int(row["rank_proportional"]) - int(row["rank_stack_seconds"]))
        row["delta_rank_proportional_minus_stack_seconds_note"] = (
            "正数＝层·秒主口径下上移（把层数维持得久）")
        row["delta_rank_net_minus_gross"] = (
            int(row["rank_net_stack_seconds"]) - int(row["rank_stack_seconds"]))
        row["delta_rank_net_minus_gross_note"] = (
            "正数＝扣掉「被净化层·秒」后名次下降（层被净化多 ⇒ 长线价值被稀释）")
        row["delta_value_stack_seconds_minus_proportional"] = (
            float(row["value_stack_seconds"]) - float(row["value_proportional"]))
    order_ss = [r["source"] for r in sorted(
        rows, key=lambda r: int(r["rank_stack_seconds"]))]
    order_pr = [r["source"] for r in sorted(
        rows, key=lambda r: int(r["rank_proportional"]))]
    order_net = [r["source"] for r in sorted(
        rows, key=lambda r: int(r["rank_net_stack_seconds"]))]
    return {
        "n_sources": len(rows),
        "n_fights_pooled": n,
        "sources": rows,
        "order_stack_seconds": order_ss,
        "order_proportional": order_pr,
        "order_net_stack_seconds": order_net,
        "order_last_writer": [r["source"] for r in sorted(
            rows, key=lambda r: int(r["rank_last_writer"]))],
        "n_rank_changed": sum(
            1 for r in rows
            if r["delta_rank_proportional_minus_stack_seconds"] != 0),
        "n_rank_changed_cleansed": sum(
            1 for r in rows if r["delta_rank_net_minus_gross"] != 0),
    }


def _aggregate_attribution(fights: Sequence[Mapping[str, Any]],
                           kept: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    per_side: dict[str, Any] = {}
    pooled: dict[str, dict[str, float]] = {
        "stack_seconds": {}, "proportional": {}, "last_writer": {},
        "net_stack_seconds": {}, "cleansed_stack_seconds": {},
        "expired_stack_seconds": {}, "survived_stack_seconds": {}}
    for side in (0, 1):
        tot = {"damage_total": 0.0, "attributed_total": 0.0,
               "unattributed_total": 0.0, "n_ticks": 0, "n_ticks_with_gap": 0,
               "by_source_proportional": {}, "by_source_last_writer": {},
               "by_source_stack_seconds": {},
               "damage_by_source_stack_seconds": {},
               "by_source_survived_stack_seconds": {},
               "by_source_cleansed_stack_seconds": {},
               "by_source_expired_stack_seconds": {},
               "by_source_net_stack_seconds": {},
               "stack_seconds_total": 0.0,
               "survived_stack_seconds_total": 0.0,
               "cleansed_stack_seconds_total": 0.0,
               "expired_stack_seconds_total": 0.0,
               "damage_attributed_stack_seconds": 0.0,
               "damage_unattributed_stack_seconds": 0.0,
               "tick_level_total": 0.0, "n_ticks_zero_interval": 0,
               "by_source_loss_cause_stack_seconds":
                   {c: {} for c in LOSS_CAUSES},
               "loss_cause_stack_seconds_total": {c: 0.0 for c in LOSS_CAUSES},
               "loss_causes_by_cause": {c: 0 for c in LOSS_CAUSES},
               "loss_by_origin": {}}
        per_fight = []
        for f in kept:
            led = f["poison"][str(side)]
            for k in ("damage_total", "attributed_total", "unattributed_total",
                      "n_ticks", "n_ticks_with_gap"):
                tot[k] += led[k]
            for key in ("by_source_proportional", "by_source_last_writer"):
                for k2, v2 in led[key].items():
                    tot[key][k2] = tot[key].get(k2, 0.0) + v2
            ss = led["stack_seconds"]
            tot["stack_seconds_total"] += ss["total"]
            tot["survived_stack_seconds_total"] += ss["survived_total"]
            tot["cleansed_stack_seconds_total"] += ss["cleansed_total"]
            tot["expired_stack_seconds_total"] += ss["expired_total"]
            tot["damage_attributed_stack_seconds"] += ss[
                "damage_attributed_total"]
            tot["damage_unattributed_stack_seconds"] += ss[
                "damage_unattributed_total"]
            tot["tick_level_total"] += ss["tick_level_total"]
            tot["n_ticks_zero_interval"] += ss["n_ticks_zero_interval"]
            for key, tgt_key in (("by_source", "by_source_stack_seconds"),
                                 ("damage_by_source",
                                  "damage_by_source_stack_seconds"),
                                 ("by_source_survived",
                                  "by_source_survived_stack_seconds"),
                                 ("by_source_cleansed",
                                  "by_source_cleansed_stack_seconds"),
                                 ("by_source_expired",
                                  "by_source_expired_stack_seconds"),
                                 ("by_source_net",
                                  "by_source_net_stack_seconds")):
                for k2, v2 in ss[key].items():
                    tot[tgt_key][k2] = tot[tgt_key].get(k2, 0.0) + v2
            # 扣层来源四列（S5.666；只增不改既有桶）
            for cause, v2 in ss["loss_cause_totals"].items():
                tot["loss_cause_stack_seconds_total"][cause] += float(v2)
            for cause, d in ss["by_source_loss_cause"].items():
                bucket = tot["by_source_loss_cause_stack_seconds"][cause]
                for k2, v2 in d.items():
                    bucket[k2] = bucket.get(k2, 0.0) + v2
            for cause, v2 in ss["loss_causes_by_cause"].items():
                tot["loss_causes_by_cause"][cause] += int(v2)
            for origin, rec in ss["loss_by_origin"].items():
                slot = tot["loss_by_origin"].setdefault(origin, {
                    "cause": rec["cause"], "causes": list(rec["causes"]),
                    "mechanism": rec["mechanism"], "anchor": rec["anchor"],
                    "registered": rec["registered"], "n_events": 0,
                    "layers": 0.0, "layers_wanted": 0.0,
                    "clamped_layers": 0.0, "presence_stack_seconds": 0.0,
                    "presence_by_cause": {c: 0.0 for c in LOSS_CAUSES},
                    "by_source": {}})
                slot["n_events"] += int(rec["n_events"])
                for k2 in ("layers", "layers_wanted", "clamped_layers",
                           "presence_stack_seconds"):
                    slot[k2] += float(rec[k2])
                for c2, v2 in rec["presence_by_cause"].items():
                    slot["presence_by_cause"][c2] = \
                        slot["presence_by_cause"].get(c2, 0.0) + float(v2)
                for s2, v2 in rec["by_source"].items():
                    slot["by_source"][s2] = slot["by_source"].get(s2, 0.0) + v2
                if rec["cause"] not in slot["causes"]:
                    slot["causes"].append(rec["cause"])
                slot["causes"] = sorted(slot["causes"])
                slot["cause"] = (slot["causes"][0]
                                 if len(slot["causes"]) == 1 else "mixed")
            per_fight.append({
                "fight_id": f["fight_id"],
                "n_ticks": led["n_ticks"],
                "damage_total": led["damage_total"],
                "attributed_total": led["attributed_total"],
                "unattributed_total": led["unattributed_total"],
                "n_ticks_with_gap": led["n_ticks_with_gap"],
                "n_gain_events": led["n_gain_events"],
                "n_loss_events": led["n_loss_events"],
                "n_marker_events": led["n_marker_events"],
                "n_loss_without_shares": led["n_loss_without_shares"],
                "residual": led["residual"],
                "stack_seconds_total": ss["total"],
                "residual_stack_seconds": ss["residual"],
                "damage_attributed_stack_seconds": ss["damage_attributed_total"],
                "damage_unattributed_stack_seconds": ss[
                    "damage_unattributed_total"],
                "damage_residual_stack_seconds": ss["damage_residual"],
                "tick_level_total": ss["tick_level_total"],
                "n_ticks_zero_interval": ss["n_ticks_zero_interval"],
                "k_implied": ss["k_implied"],
                "cleansed_stack_seconds_total": ss["cleansed_total"],
                "expired_stack_seconds_total": ss["expired_total"],
                "survived_stack_seconds_total": ss["survived_total"],
                "fate_residual": ss["fate_residual"],
                "loss_cause_stack_seconds_total": dict(ss["loss_cause_totals"]),
                "loss_causes_by_cause": dict(ss["loss_causes_by_cause"]),
                "loss_cause_residual": ss["loss_cause_residual"],
                "fate_residual_four": ss["fate_residual_four"],
                "loss_by_origin": {
                    k2: {"cause": v2["cause"], "n_events": v2["n_events"],
                         "layers": v2["layers"],
                         "presence_stack_seconds":
                             v2["presence_stack_seconds"]}
                    for k2, v2 in ss["loss_by_origin"].items()},
            })
        tot["residual"] = (tot["damage_total"] - tot["attributed_total"]
                           - tot["unattributed_total"])
        tot["residual_stack_seconds"] = (tot["stack_seconds_total"]
                                         - sum(tot["by_source_stack_seconds"]
                                               .values()))
        tot["fate_residual"] = (tot["stack_seconds_total"]
                                - tot["survived_stack_seconds_total"]
                                - tot["cleansed_stack_seconds_total"]
                                - tot["expired_stack_seconds_total"])
        tot["cleansed_share"] = (tot["cleansed_stack_seconds_total"]
                                 / tot["stack_seconds_total"]
                                 if tot["stack_seconds_total"] > 1e-12 else None)
        tot["damage_residual_stack_seconds"] = (
            tot["damage_total"] - tot["damage_attributed_stack_seconds"]
            - tot["damage_unattributed_stack_seconds"])
        tot["k_implied"] = ((tot["damage_total"] / tot["stack_seconds_total"])
                            if tot["stack_seconds_total"] > 1e-12 else None)
        # 四列守恒（T3）：Σ存活 + Σ净化 + Σ兑换 + Σ衰减 + Σ超时 = Σ在场层·秒
        lt = tot["loss_cause_stack_seconds_total"]
        tot["loss_cause_share"] = {
            c: (lt[c] / tot["stack_seconds_total"]
                if tot["stack_seconds_total"] > 1e-12 else None)
            for c in LOSS_CAUSES}
        tot["loss_cause_residual"] = (
            tot["cleansed_stack_seconds_total"]
            - lt["cleansed"] - lt["exchanged"] - lt["decayed"])
        tot["fate_residual_four"] = (
            tot["stack_seconds_total"] - tot["survived_stack_seconds_total"]
            - sum(lt[c] for c in LOSS_CAUSES))
        for origin, rec in tot["loss_by_origin"].items():
            rec["presence_by_cause"] = {c: v for c, v in
                                        rec["presence_by_cause"].items() if v}
        tot["per_fight"] = per_fight
        tot["excluded_fights"] = [f["fight_id"] for f in fights if f["excluded"]]
        per_side[str(side)] = tot
        for cal, key in (("stack_seconds", "by_source_stack_seconds"),
                         ("proportional", "by_source_proportional"),
                         ("last_writer", "by_source_last_writer"),
                         ("net_stack_seconds", "by_source_net_stack_seconds"),
                         ("cleansed_stack_seconds",
                          "by_source_cleansed_stack_seconds"),
                         ("expired_stack_seconds",
                          "by_source_expired_stack_seconds"),
                         ("survived_stack_seconds",
                          "by_source_survived_stack_seconds")):
            for k2, v2 in tot[key].items():
                pooled[cal][k2] = pooled[cal].get(k2, 0.0) + v2
    return {
        "policy": {
            "env_separation": "origin 前缀 `type:` 且码属六个 env_id（不看 side）",
            "poison_primary": ("stack_seconds（层·秒积分 ∫层数ᵢ(t)dt，时间加权："
                              "按区间层·秒份额分配毒伤——谁把层数维持得久谁多分）"),
            "poison_contrast": ("proportional（对照列：tick 时点按当时生效层数的"
                                "来源份额分摊——抹掉刷新/衰减/叠加的时间信息）"),
            "poison_diagnostic": "last_writer（诊断列：最近上毒者）",
            "poison_cleansed": ("cleansed_stack_seconds（净化归因诊断列：被净化掉的"
                                "层·秒，按扣层时刻的在场层数份额摊到上毒来源；"
                                "**不折算伤害**——伤害归因只记真实 tick）"),
            "poison_fate_partition": ("∫层数ᵢdt = 存活ᵢ + 被净化ᵢ + 超时到期ᵢ"
                                     "（逐场恒等式，残差 `fate_residual`）"),
            "poison_calibers": ["stack_seconds", "proportional", "last_writer"],
            "poison_calibers_source": "用户 2026-10-17 裁决 S5.649-D1（不可改判）",
            "poison_cleansed_source": ("用户 2026-10-18 追加口径 T8（净化归因显式记账）"),
            "poison_loss_cause": (
                "扣层来源四列（S5.666）：`by_source_loss_cause_stack_seconds"
                "[cleansed|exchanged|decayed|expired]`——分类只在读数层按事件 "
                "`origin` + 既有 param 做（`timeout`⇒expired；origin 命中登记表⇒"
                "cleansed/exchanged；未知⇒decayed）。既有 `by_source_cleansed_*` "
                "保持**广义扣层**语义不变"),
            "poison_loss_cause_source": "用户 2026-10-19 口径（禁加事件字段）",
            "cross_window_comparison": (
                "扣层类读数（四列＋既有 `cleansed_*`）**只能在同一 `caps` 内比较，"
                "禁跨窗口比**：单场会被某一个扣层事件主导（S5.656 §3·6 实测峰值 "
                "31.7%），聚合被层·秒免费增长平滑（7.0%）；引用时必须连同 "
                "`windows[*].caps`（t_cap/damage_cap/覆盖率）一起引"),
            "spikes": "不做物品归属（转响应面，本阶段只单列）",
            "fatigue": "不做物品归属（转窗口面，本阶段只单列）",
            "writeback": "禁止写回 Item.metrics（归属只在读数层）",
        },
        "assumptions": {
            "unit_scale": ("毒 tick 的份额→伤害折算取 1 层 ≙ 1 点（毒源无抗性/格挡时成立；"
                           "偏离量由 `unattributed_total` 显式暴露，不归一化）"),
            "stack_ledger_lower_bound": ("层数账本由事件 delta 重建 ⇒ 下界"
                                        "（无 item 参数的层变化不入事件流）"),
            "name_aggregation": "事件 origin 只有物品名 ⇒ 同名多件按名字聚合（不可分）",
            "stack_seconds_k": ("层·秒↔毒伤换算率 k 不预设：`by_side[*].k_implied` "
                                "＝毒伤总量/层·秒总量（毒每 2s 结算、伤害＝层数 "
                                "⇒ 理论 ≈0.5/s）；未调参迁就排序"),
            "stack_seconds_zero_interval": ("时点在场的来源其区间层·秒全为 0（如层数恰在 "
                                            "tick 时刻才出现）⇒ 按该时点份额分配并计 "
                                            "`n_ticks_zero_interval`（零测度区间的"
                                            "时均份额无定义，非降级）"),
            "stack_seconds_presence": ("每 tick 只在**该时点仍在场**的来源之间分配"
                                       "（清掉的来源不再分本 tick 的毒伤，其历史层·秒"
                                       "仍计入 `by_source_stack_seconds`）"),
            "cleansed_attribution": ("净化归因＝**口径假设**：`Buff.gd` 只报扣层总量、"
                                     "`pickRandomStacks` 抽走谁的层不可观测 ⇒ 按扣层"
                                     "时刻各来源在场层数份额摊到来源（不是可归因事实）"),
            "cleansed_not_damage": ("被净化层·秒**不折算成伤害**：它只记在场时长损失，"
                                    "不进毒伤归因（否则会把没发生的伤害算进来源）"),
            "cleansed_fate_partition": ("三分命运（存活／被净化／超时到期）逐场满足 "
                                        "`∫层数ᵢdt = 存活ᵢ + 净化ᵢ + 超时ᵢ`"
                                        "（残差 `fate_residual` 实测；临时层超时到期"
                                        "不并入净化，防「净化」口径被稀释）"),
            "loss_cause_four": LOSS_CAUSE_ASSUMPTION,
        },
        "loss_cause_registry": {
            "columns": list(LOSS_CAUSES),
            "registry": {k: dict(v) for k, v in POISON_LOSS_SOURCES.items()},
            "n_registered": len(POISON_LOSS_SOURCES),
            "scan_source": ("vanilla 1.1.9b `Items/**/*.gd` 全量扫描 + extends "
                            "继承闭包（528 脚本 → 27 命中 → 32 物品名）；"
                            "单测 `test_loss_registry_matches_vanilla_scan` 重扫核对"),
            "unknown_policy": ("origin 不在登记表 / 非物品 origin ⇒ `decayed`"
                               "（兜底桶；**禁**摊进净化）"),
            "natural_decay": ("vanilla 1.1.9b 毒层**无周期自然衰减**（只经净化／"
                              "兑换／临时层超时减少）⇒ 正常盘面 `decayed`＝0 是结论"),
        },
        "by_side": per_side,
        "ranking": _rank_calibers(pooled, n=len(kept)),
    }


# =========================================================================
# ⑩ 族覆盖（11 族坐标表）
# =========================================================================
def build_coverage(fights: Sequence[Mapping[str, Any]],
                   kept: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    fam_tot: dict[str, int] = {f: 0 for f in FAMILIES}
    fam_fights: dict[str, int] = {f: 0 for f in FAMILIES}
    fam_items: dict[str, set[tuple[int, str]]] = {f: set() for f in FAMILIES}
    rows_all: list[Mapping[str, Any]] = []
    for f in kept:
        per_fight: dict[str, int] = {x: 0 for x in FAMILIES}
        for r in f["effects"]:
            rows_all.append(r)
            for fam in r["family"]:
                per_fight[fam] += 1
                ov = r["origin"]
                if ov["kind"] == "item":
                    owner = r["derived"]["item_owner_side"]
                    eff = owner if owner in (0, 1) else r["side"]
                    if eff in (0, 1):
                        fam_items[fam].add((int(eff), str(ov["name"])))
        for fam in FAMILIES:
            fam_tot[fam] += per_fight[fam]
            if per_fight[fam]:
                fam_fights[fam] += 1
    out: dict[str, Any] = {"families": {}, "gaps": [dict(g) for g in GAPS],
                           "n_families": len(FAMILIES),
                           "n_records": sum(1 for _ in rows_all),
                           "families_source":
                               "s5638 §2.2（12 族）− s5648 撤 static_modifier = 11 族",
                           "classifier_source":
                               "s5647 census_families.cls_of（撤 static_modifier 分支）"}
    global_coords: dict[str, dict[str, Any]] = {}
    for fam in FAMILIES:
        coords = family_coords(fam, rows_all)
        global_coords[fam] = coords
        entry = {
            "family": fam,
            "basis": FAMILY_BASIS[fam][0],
            "basis_note": FAMILY_BASIS[fam][1],
            "coords_declared": list(FAMILY_COORDS[fam]),
            "coords": coords,
            "n_records": fam_tot[fam],
            "n_fights_nonzero": fam_fights[fam],
            "n_fights_total": len(kept),
            "n_item_keys": len(fam_items[fam]),
            "missing": None,
            "note": FAMILY_NOTES.get(fam),
        }
        if fam in FAMILY_MISSING:
            entry["missing"] = dict(FAMILY_MISSING[fam])
            entry["coords_status"] = "missing"
        elif fam == "multiplicative_amplification":
            entry["missing"] = {"reason": "no_producer",
                                "note": "原生乘区无事件；坐标仅代理 `n_critical_proxy`"}
            entry["coords_status"] = "proxy_only"
        else:
            entry["coords_status"] = "native" if fam_tot[fam] else "empty_but_produced"
        out["families"][fam] = entry
    # 环境面族坐标（单列视图；不入物品）
    out["families"]["environment_source"]["env_by_id"] = {
        eid: {"n": rec["n"], "damage": rec["damage"],
              "n_damage": rec["n_damage"], "clock": rec["clock"],
              "tick_missing": rec["tick_missing"]}
        for eid, rec in _aggregate_env(kept)["by_env"].items()}
    return out


# =========================================================================
# ⑪ 产物组装
# =========================================================================
AXIS = {
    "clock": "sim_des_event_clock（ctx.loop.now）",
    "t_origin": 0.0,
    "t_origin_note": "0.0 ≡ combat_start 三 pass 开始（COMBAT_DELAY 2.5s 已裁剪）",
    "t_unit": "s",
    "t_precision": 6,
    "t_source": "sim/events.py:181（CombatEvent.timestamp round(,6)）——本面只读，不重算",
    "key": ["t", "seq", "side"],
    "bucketing": False,
    "side_semantics": ("`side` 语义随事件类型：命中类＝施放方；层数类＝层持有方；"
                       "环境伤害＝受益方（target 为受害方）。物品归属侧另见 "
                       "`derived.item_owner_side`（读数层显式区分，防把对敌施加"
                       "的层数记到对手名下）"),
    "seq_holes": ("createEvent 自增而 logEvent 在 ctx.fight_ended 后拒收 ⇒ seq 空间"
                  "不连续（本批 32 场实测 0/1/2 洞并存；逐场登记在 "
                  "fights[*].seq_holes）——**本面不依赖 seq→t 索引**，洞不影响 t"),
    "bucketing_note": "禁回合桶/秒级桶（非零 t 步长 201 种、最小 0.00248s，s5646 §3.2）",
    "t_end_definition": "CombatResult.duration（战斗秒，activate 起）",
    "window": {
        "semantics": "窗口作用＝让曲线可比；截断处不判胜负（U4 改写版）",
        "implementation": "消费端过滤 in_window = t <= t_cap；窗口外记录全量保留",
        "implementation_dual": ("双 cap 窗口：in_window = t <= t_eff，"
                                "t_eff = min(t_cap, t_at(累计伤害≥damage_cap), t_end)"
                                "（逐场；窗口外记录同样全量保留）"),
        "right_censoring": "窗口末仍生效而 t_loss 未观测 ⇒ right_censored=true + level_at_cap（显式删失）",
        "t_cap_default": None,
        "t_caps_run": [c for c in DEFAULT_T_CAPS],
        "dual_cap": {
            "caps": "(t_cap, damage_cap) 二元组按回合查表（sim/data/round_caps.json）",
            "t_eff": "min(t_cap, t_at(累计伤害≥damage_cap), t_end)",
            "keys": ("窗口键＝`<device>|<后缀>`（S5.677 起装置是第一维）：后缀＝"
                     "时间维 `format(cap,'g')`／`inf`，或双 cap `r<n>:<t_cap>/<damage_cap>`；"
                     "同一 cap 在不同装置下键不同、按装置分组聚合（不互相覆盖）"),
            "device_sep": DEVICE_SEP,
            "devices": ("real／inf／avg／spec:<档名>（含 `spec:d0` 白板桩）——"
                        "由板面 `dummy` 块与 `o_rows` 全函数判定，见 `resolve_device()`"),
            "caps_provenance": DEVICE_CAPS_ASSUMPTION,
            "simultaneous_tol_s": SIMULTANEOUS_TOL_S,
            "assumption": DUAL_CAP_ASSUMPTION,
        },
    },
    "real_machine_offset": "与真机物理帧钟差 COMBAT_DELAY 常量 2.5s（跨链对账须带偏移）",
}

FEATURE_POLICY = {
    "features": ("11 族坐标（每条 effect 行的族归属 + 时间矩/区间量）"
                 "＋环境面单列视图；参数维＝{回合}（U6 修正后本线不复用回合口径）"),
    "forbidden_as_feature": list(FORBIDDEN_AS_FEATURE),
    "meta_only": ["task", "sim_version", "board_id", "seed", "round", "class",
                  "health_cap", "dummy_spec", "t_cap", "generated_at"],
    "normalizer_only": ["n_items_self", "n_items_opp"],
    "enforcement": "validate_readout() 硬校验（违反＝schema 校验错误，不是评审意见）",
    "theta_phi_i": "三表在 schema 里没有位置（只作参考基线，本阶段不读不写）",
}


def validate_readout(doc: Mapping[str, Any]) -> None:
    """三段结构硬校验（`825/报告/S5.640-5.649/S5.646-批1与快照面合并设计.md §2.7`）
    + 装置维度硬校验（S5.677）。

    装置校验是**结构判据**（不是评审意见）：窗口键缺 `<device>|` 前缀、装置名非法、
    窗口键的装置不在 `meta.devices` 里、`boards[*]` 缺装置 ⇒ 一律抛错 ——
    木桩读数与真实对局读数在结构上**不可误混**。
    """
    for key in ("schema", "meta", "features", "normalizer", "axis",
                "feature_policy"):
        if key not in doc:
            raise SandbagError(f"读数产物缺 `{key}` 段")
    if doc["schema"] != SCHEMA_READOUT:
        raise SandbagError(f"读数 schema {doc['schema']!r} != {SCHEMA_READOUT!r}")
    meta = doc.get("meta")
    if not isinstance(meta, Mapping):
        raise SandbagError("`meta` 必须是对象")
    devices = meta.get("devices")
    if not isinstance(devices, list) or not devices:
        raise SandbagError("`meta.devices` 必须是非空列表（装置清单是窗口键的第一维）")
    known: dict[str, Any] = {}
    for i, d in enumerate(devices):
        if not isinstance(d, Mapping):
            raise SandbagError(f"meta.devices[{i}] 必须是对象")
        name = str(d.get("device") or "")
        if not DEVICE_RE.match(name):
            raise SandbagError(f"meta.devices[{i}].device 非法：{name!r}")
        if name in known:
            raise SandbagError(f"meta.devices 装置重复：{name!r}")
        known[name] = d
    boards = doc.get("boards")
    if not isinstance(boards, list) or not boards:
        raise SandbagError("`boards` 必须是非空列表")
    for i, b in enumerate(boards):
        dev = str((b or {}).get("device") or "")
        if not DEVICE_RE.match(dev):
            raise SandbagError(f"boards[{i}] 缺合法 `device`：{dev!r}")
        if dev not in known:
            raise SandbagError(f"boards[{i}].device={dev!r} 不在 meta.devices")
    wins = doc.get("windows")
    if not isinstance(wins, Mapping) or not wins:
        raise SandbagError("`windows` 必须是非空对象（键＝`<device>|<后缀>`）")
    for k in wins:
        dev, _suffix = split_window_key(str(k))
        if dev not in known:
            raise SandbagError(f"窗口键 {k!r} 的装置 {dev!r} 不在 meta.devices"
                               f"（现有 {sorted(known)}）")
    for f in doc.get("fights") or []:
        dev = str((f or {}).get("device") or "")
        if not DEVICE_RE.match(dev) or dev not in known:
            raise SandbagError(f"fights[*] 装置非法/未登记：{dev!r}")
    feats = doc["features"]
    if not isinstance(feats, Mapping):
        raise SandbagError("`features` 必须是对象")
    bad: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if str(k) in FORBIDDEN_AS_FEATURE:
                    bad.append(f"{path}/{k}")
                walk(v, f"{path}/{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    walk(feats, "features")
    if bad:
        raise SandbagError("`features` 出现禁止键（只可进 meta/normalizer）："
                           + "、".join(sorted(bad)[:5]))
    norm = doc["normalizer"]
    if not isinstance(norm, Mapping):
        raise SandbagError("`normalizer` 必须是对象")
    extra = [k for k in norm if k not in NORMALIZER_KEYS]
    if extra:
        raise SandbagError(f"`normalizer` 出现非分母键：{extra}（只允许 {NORMALIZER_KEYS}）")


def build_readout(board_doc: Mapping[str, Any], *,
                  seeds: Sequence[int] | None = None,
                  t_caps: Sequence[float | None] | None = None,
                  round_caps: Mapping[str, Any] | str | None = None,
                  max_events: int = MAX_EVENTS_DEFAULT) -> dict[str, Any]:
    """盘面 → `bpb.readout.v2` 产物（单进程、串行、零 sim 改动）。

    `round_caps`：回合定档表（`load_round_caps()` 的返回、或表文件路径）。
    **None ⇒ 载入仓库默认表**（`sim/data/round_caps.json`；缺失即硬报错，
    不回落「无双 cap」的旧形状）。传 `False` 显式关闭双 cap 窗口（只给单 cap 面），
    用于对照实验（产物 `meta.round_caps.enabled=False` 如实登记）。

    S5.677：每个板面先解析**装置**（`resolve_device`）；窗口键一律
    `<device>|<窗口后缀>`、窗口按装置分组聚合（`meta.devices` 登记装置清单）。
    """
    import time as _time

    t0 = _time.time()
    norm = normalize_board(board_doc)
    boards = norm["boards"]
    seed_list = [int(s) for s in (seeds if seeds is not None else norm["seeds"])]
    if not seed_list:
        raise SandbagError("seeds 为空")
    caps = parse_t_caps(t_caps if t_caps is not None else norm["t_caps"])
    if round_caps is False:
        caps_table = None
    elif isinstance(round_caps, str):
        caps_table = load_round_caps(round_caps)
    elif round_caps is None:
        caps_table = load_round_caps()
    else:
        caps_table = dict(round_caps)
        if "table" not in caps_table:
            raise SandbagError("round_caps 必须是 load_round_caps() 的结果"
                               "（含 `table`）或表文件路径")
    fights: list[dict[str, Any]] = []
    board_meta: list[dict[str, Any]] = []
    tiers: dict[str, Any] | None = None
    if any(isinstance(b.get("dummy"), Mapping) and b["dummy"].get("tier")
           is not None for b in boards):
        tiers = load_dummy_tiers()
    device_counts: dict[str, dict[str, Any]] = {}
    for b in boards:
        device = resolve_device(b, tiers)
        p_side, o_side, _roster = build_sides(b, tiers)
        sides = (p_side, o_side, _roster)
        board_meta.append({
            "board_id": b["board_id"],
            "device": device,
            "round": b["round"],
            "class": b["class"],
            "round_idx": b.get("round_idx"),
            "run_idx": b.get("run_idx"),
            "rating": b.get("rating"),
            "p_health": b["p_health"],
            "p_stamina": float(p_side.setup.stamina),
            "dummy_health": b["dummy_health"],
            "n_items_self": len(b["p_rows"]),
            "n_items_opp": len(b["o_rows"]),
            "n_registered": int(p_side.meta.get("n_registered", 0)),
            "geometry_problems": list(p_side.meta.get("geometry_problems") or []),
            "duplicate_names": _duplicate_names(p_side),
            "assembly_meta": {
                "p": {k: v for k, v in p_side.meta.items()
                      if k in ("n_rows_raw", "n_placements", "n_items", "n_bag",
                               "stamina", "health", "round")},
                "o": {k: v for k, v in o_side.meta.items()
                      if k in ("n_rows_raw", "n_placements", "n_items", "n_bag",
                               "stamina", "health", "round")},
            },
            "dummy": resolve_dummy(b, tiers),
        })
        slot = device_counts.setdefault(device, {"device": device, "board_ids": [],
                                                 "n_boards": 0, "n_fights": 0})
        slot["board_ids"].append(b["board_id"])
        slot["n_boards"] += 1
        slot["n_fights"] += len(seed_list)
        for sd in seed_list:
            fights.append(run_fight(b, sd, sides, caps, max_events=max_events,
                                    device=device))
    agg = aggregate_fights(fights, caps, boards, round_caps=caps_table)
    doc: dict[str, Any] = {
        "schema": SCHEMA_READOUT,
        "tool": TOOL,
        "meta": {
            "task": TASK,
            "sim_version": VER.sim_version(),
            "generated_at": _time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "wall_s": None,
            "board_sha256": board_input_sha256(board_doc),
            "round": [b["round"] for b in boards],
            "class": [b["class"] for b in boards],
            # S5.677：装置维度（窗口键的第一维＝`<device>|<窗口后缀>`）
            "devices": [device_counts[k] for k in sorted(device_counts)],
            "device_caps": DEVICE_CAPS_ASSUMPTION,
            "health_cap": {b["board_id"]: b["dummy_health"] for b in boards},
            "dummy_spec": {
                "rows": [],
                "health": [b["dummy_health"] for b in boards],
                "note": "D0 无还手白板木桩（空盘；满血开局）",
            },
            "t_cap": None,
            "t_caps_run": caps,
            "seeds": seed_list,
            "boards": board_meta,
            "metrics_source": ("CombatResult.ctx.{player,opponent}.items[*].metrics"
                               "（只读；G2 闭合判据需要）"),
            "read_face": ("只读 CombatResult（records/winner/duration/n_events/"
                          "ctx.fight_ended + ctx 物品 metrics 只读面）；"
                          "不改任何既有 sim 文件"),
            "detail_volume_note": ("明细行（effects）全量保留；体积见 wall_s 相邻字段"
                                   "——若显著超预算按设计 ⑥·风险④先报告再议，不静默降级"),
            "round_caps": _round_caps_meta(caps_table),
            "dummy_tiers": (None if tiers is None else {
                "schema": tiers.get("schema"),
                "path": tiers.get("path"),
                "sha256": tiers.get("sha256"),
                "source": tiers.get("source"),
                "n_tiers": len(tiers.get("tiers") or {}),
                "tiers": sorted(tiers.get("tiers") or {}),
            }),
            "whitebox": {"assumption": WHITEBOX_ASSUMPTION,
                         "prefix": WB_PREFIX,
                         "channels": [WB_DOSE, WB_CLEANSE, WB_ARMOR,
                                      WB_STRIKE, WB_REGEN],
                         "loss_sources": {k: dict(v) for k, v in
                                          WB_LOSS_SOURCES.items()}},
        },
        "axis": AXIS,
        "feature_policy": FEATURE_POLICY,
        "boards": board_meta,
        "fights": fights,
        "features": agg["features"],
        "estimators": agg["estimators"],
        "normalizer": agg["normalizer"],
        "windows": agg["windows"],
        "round_caps": agg["round_caps"],
        "env": agg["env"],
        "attribution": agg["attribution"],
        "coverage": agg["coverage"],
        "run_summary": _run_summary(fights, agg["round_caps"]),
    }
    doc["meta"]["wall_s"] = round(_time.time() - t0, 3)
    validate_readout(doc)
    return embed_self_sha256(doc)


def _round_caps_meta(caps_table: Mapping[str, Any] | None) -> dict[str, Any]:
    """定档表 → `meta.round_caps`（档位表 + 出处 + 覆盖率；缺失时如实 enabled=False）。"""
    if caps_table is None:
        return {"enabled": False,
                "note": ("调用方显式关闭双 cap 窗口（round_caps=False）"
                         "——单 cap 面照旧可用")}
    tiers = []
    for r in sorted(caps_table.get("table") or {}):
        e = (caps_table.get("table") or {})[r]
        tiers.append({
            "round": r, "t_cap": e["t_cap"], "damage_cap": e["damage_cap"],
            "n": e.get("n"), "coverage_t": e.get("coverage_t"),
            "coverage_d": e.get("coverage_d"),
            "coverage_joint": e.get("coverage_joint"),
        })
    return {
        "enabled": True,
        "schema": caps_table.get("schema"),
        "path": caps_table.get("path"),
        "sha256": caps_table.get("sha256"),
        "source": caps_table.get("source"),
        "definition": caps_table.get("definition"),
        "tolerance_s": SIMULTANEOUS_TOL_S,
        "n_tiers": len(tiers),
        "tiers": tiers,
        "assumption": DUAL_CAP_ASSUMPTION,
    }


def _duplicate_names(side_obj: Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in getattr(side_obj.setup, "items", ()):
        name = entry[1].name
        if str(name).startswith(WB_PREFIX):
            continue
        counts[name] = counts.get(name, 0) + 1
    return {k: v for k, v in counts.items() if v > 1}


def _run_summary(fights: Sequence[Mapping[str, Any]],
                 round_caps: Mapping[str, Any] | None = None) -> dict[str, Any]:
    kept = [f for f in fights if not f["excluded"]]
    durations = [float(f["duration"]) for f in kept]
    differs: list[dict[str, Any]] = []
    for f in kept:
        for side_key, names in f["closure"]["per_side"].items():
            for name, ent in names.items():
                for k, st in ent["status"].items():
                    if st == "differs":
                        differs.append({"fight_id": f["fight_id"],
                                        "side": int(side_key), "name": name,
                                        "key": k, "diff": ent["diff"][k],
                                        "metrics": ent["metrics"][k],
                                        "events": ent["events"][k]})
    return {
        "n_fights": len(fights),
        "n_fights_kept": len(kept),
        "n_truncated": len(fights) - len(kept),
        "n_key_collisions": sum(int(f["key_collisions"]) for f in fights),
        "n_records": sum(int(f["n_records"]) for f in fights),
        "duration_mean": (sum(durations) / len(durations)) if durations else None,
        "duration_min": min(durations) if durations else None,
        "duration_max": max(durations) if durations else None,
        "n_wins_side0": sum(1 for f in kept if int(f["winner"]) == 0),
        "n_seq_holes": sum(int(f["n_seq_holes"]) for f in fights),
        "seq_hole_histogram": _hist(int(f["n_seq_holes"]) for f in fights),
        "closure_verdict": ("match"
                            if not differs else "differs"),
        "closure_max_abs_diff": max((f["closure"]["max_abs_diff"] for f in kept),
                                    default=0.0),
        "closure_differs": differs,
        "dual_caps_enabled": bool(round_caps and round_caps.get("enabled")),
        "dual_windows": list((round_caps or {}).get("windows") or []),
        "n_rounds_without_caps": len((round_caps or {}).get("missing_rounds")
                                     or []),
        "rounds_without_caps": list((round_caps or {}).get("missing_rounds")
                                    or []),
    }


def _hist(values: Iterable[int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(int(v))] = out.get(str(int(v)), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def write_report(doc: Mapping[str, Any], path: str) -> None:
    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
        fh.write("\n")


# =========================================================================
# ⑬ 木桩装置（S5.667）：三类桩 + 白盒激励通道
# =========================================================================
#: 桩档表 schema（数据文件 `sim/data/dummy_tiers.json`，与 `round_caps.json` 同范式：
#: 缺失/非法 ⇒ **硬报错**，无默认档回落）。
DUMMY_TIERS_SCHEMA = "bpb.dummy_tiers.v1"
DUMMY_TIERS_REL = ("825", "code", "python", "sim", "data", "dummy_tiers.json")

#: 三类桩的 `kind`（第四类典型阵容桩＝S5.669，本表不含）。
DUMMY_KINDS = ("infinite", "round_average", "special")

#: 白盒激励通道名前缀（**不是游戏物品**：无 gid、无摆放、无 catalog 行；事件 `origin`
#: 取该名仅为可追溯——读数层按前缀把它们从物品面/闭合判据里剔除）。
WB_PREFIX = "wb:"
WB_DOSE = WB_PREFIX + "dose"        # 上毒速率（激励侧驱动，作用于桩）
WB_CLEANSE = WB_PREFIX + "cleanse"  # 净化速率（桩方驱动，等价 cleansePoison 路径）
WB_ARMOR = WB_PREFIX + "armor"      # 护甲（桩方 Block 层：初始 + 每秒补充）
WB_STRIKE = WB_PREFIX + "strike"    # 桩方出伤（按 `damage_type` 的 chip 伤害）
WB_REGEN = WB_PREFIX + "regen"      # 回血（桩方 vanilla Regeneration 层）

#: 白盒通道的**参数键**（板面 `dummy` 块与桩档表共用；未知键 ⇒ 硬报错）。
#: `*_offset_s`＝该通道首个脉冲的相位偏移（0 ≤ offset < period）：上毒与净化若
#: 落在**同一 1s 网格**上，整数层会把「净化≥上毒」压成恒 0-层（完全压制），
#: 这是装置相位伪影而非物理结论 ⇒ 网格默认用反相（offset=0.5）并显式给相位对照。
DUMMY_PARAM_KEYS: tuple[str, ...] = (
    "regen_stacks", "block_stacks", "block_per_s",
    "cleanse_per_s", "cleanse_period_s", "cleanse_offset_s",
    "dose_per_s", "dose_period_s", "dose_offset_s",
    "damage_per_s", "damage_type",
)
#: 板面 `dummy` 块允许的键（`tier` ＋ 参数键；其余一律报错，不静默忽略）。
DUMMY_BLOCK_KEYS: tuple[str, ...] = ("tier",) + DUMMY_PARAM_KEYS

#: 白盒扣层来源登记（S5.666 登记表的**装置扩展**，与 vanilla 32 项严格分开：
#: `test_loss_registry_matches_vanilla_scan` 仍只核 `POISON_LOSS_SOURCES`）。
#: 语义：净化走**同一条 vanilla 路径**（`Character.lose_poison` → `Buff.lose_stacks`
#: → `createEvent_Stack(amount<0)`），只是执行者由白盒驱动器充当 ⇒ 归类为 `cleansed`。
WB_LOSS_SOURCES: dict[str, dict[str, str]] = {
    WB_CLEANSE: {
        "cause": "cleansed",
        "mechanism": "Character.lose_poison(amount, item=wb:cleanse)"
                     "（＝vanilla cleansePoison 的底层路径，执行者为白盒驱动器）",
        "anchor": "sim/sandbag.py:WhiteboxDriver（装置面，非 vanilla 物品）",
    },
}

#: 白盒面口径（随产物走；报告须同步引用）。
WHITEBOX_ASSUMPTION = (
    "木桩装置**桩侧不摆任何物品**：血上限沿用板面 `dummy_health`，桩方其余自由度"
    "（回血／护甲／净化速率／出伤）与激励（上毒速率）由**白盒驱动器**按板面 `dummy` "
    "块参数注入——驱动器不是游戏物品（无 gid、无摆放、无 catalog 行），只把参数翻译成 "
    "vanilla 机制调用：回血＝`gain_regeneration`（env 102 每秒回血，vanilla 同路径）、"
    "护甲＝`gain_block`（初始层 + 每秒补充）、净化＝`lose_poison`（与 `cleansePoison` "
    "底层同一条路径）、出伤＝`take_damage(chip DamageSource)`、上毒＝`gain_poison`。"
    "读数层把 `wb:` 前缀的 origin 从**物品面**（features/closure/roster）剔除，"
    "事件仍全量留在 `effects`；扣层归类把 `wb:cleanse` 登记为 `cleansed`（白盒标记 "
    "`whitebox=true`，不计入 vanilla 32 项登记表）。"
    "**边界**：白盒层不是「真实对手」的替代品——回血/护甲/出伤数值的来源见桩档表 "
    "`provenance`（能取真实语料就取，缺字段的**如实标红**，不编造真实平均）。"
)


def dummy_tiers_path() -> str:
    """桩档表路径（仓库内数据文件）。"""
    return os.path.join(_repo_root(), *DUMMY_TIERS_REL)


def load_dummy_tiers(path: str | None = None) -> dict[str, Any]:
    """`bpb.dummy_tiers.v1` 桩档表 → `{schema, tiers, sha256, path, ...}`。

    缺失/解析失败/schema 不符/档位非法 ⇒ **硬报错**（无默认档回落）。
    """
    p = path or os.environ.get("BPB_DUMMY_TIERS") or dummy_tiers_path()
    if not os.path.isfile(p):
        raise SandbagError(f"桩档表缺失：{p}（禁回落默认档；先用生成脚本产出）")
    with open(p, encoding="utf-8") as fh:
        try:
            doc = json.load(fh)
        except json.JSONDecodeError as exc:
            raise SandbagError(f"桩档表 JSON 解析失败：{p}（{exc}）") from exc
    if not isinstance(doc, Mapping):
        raise SandbagError(f"桩档表顶层必须是对象：{p}")
    if doc.get("schema") != DUMMY_TIERS_SCHEMA:
        raise SandbagError(f"桩档表 schema {doc.get('schema')!r} != "
                           f"{DUMMY_TIERS_SCHEMA!r}（不做兼容）")
    tiers = doc.get("tiers")
    if not isinstance(tiers, Mapping) or not tiers:
        raise SandbagError("桩档表缺 tiers（非空对象：档名 → 参数向量）")
    for name, t in tiers.items():
        if not isinstance(t, Mapping):
            raise SandbagError(f"桩档 {name!r} 必须是对象")
        kind = t.get("kind")
        if kind not in DUMMY_KINDS:
            raise SandbagError(f"桩档 {name!r}.kind 非法：{kind!r}"
                               f"（只允许 {list(DUMMY_KINDS)}）")
        bad = set(t) - set(DUMMY_BLOCK_KEYS) - {
            "kind", "round", "health", "provenance", "red", "note"}
        if bad:
            raise SandbagError(f"桩档 {name!r} 含未知键：{sorted(bad)}")
        if kind == "round_average" and not isinstance(t.get("round"), int):
            raise SandbagError(f"桩档 {name!r}（round_average）必须带整数 round")
    out = dict(doc)
    out["tiers"] = {k: dict(v) for k, v in tiers.items()}
    out["sha256"] = sha256_text(canonical_json(dict(doc)))
    out["path"] = p
    return out


def resolve_dummy(board: Mapping[str, Any],
                  tiers: Mapping[str, Any] | None = None
                  ) -> dict[str, Any] | None:
    """板面 `dummy` 块 → **生效参数向量**（档位默认值 + 板面显式覆盖）。

    无 `dummy` 块 ⇒ `None`（＝D0 空盘白板木桩，行为与 S5.667 前逐位一致）。
    档名不存在 / 显式参数与档位 `health` 不一致 ⇒ **硬报错**（不静默回落）。
    """
    raw = board.get("dummy")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise SandbagError(f"{board.get('board_id')}.dummy 必须是对象")
    bad = set(raw) - set(DUMMY_BLOCK_KEYS)
    if bad:
        raise SandbagError(f"{board.get('board_id')}.dummy 含未知键：{sorted(bad)}"
                           f"（只允许 {list(DUMMY_BLOCK_KEYS)}）")
    tier_name = raw.get("tier")
    tier: Mapping[str, Any] | None = None
    if tier_name is not None:
        table = tiers if tiers is not None else load_dummy_tiers()
        tier = (table.get("tiers") or {}).get(str(tier_name))
        if tier is None:
            raise SandbagError(
                f"{board.get('board_id')}.dummy.tier={tier_name!r} 不在桩档表"
                f"（现有 {sorted((table.get('tiers') or {}))}；禁回落默认档）")
        h = tier.get("health")
        if h is not None:
            got = float(board["dummy_health"])
            if abs(float(h) - got) > 1e-9:
                raise SandbagError(
                    f"{board.get('board_id')}：dummy_health={got!r} 与桩档 "
                    f"{tier_name!r}.health={float(h)!r} 不一致（档位血上限即口径，"
                    "禁默默采用其中一个）")
    params: dict[str, Any] = {}
    if tier is not None:
        for k in DUMMY_PARAM_KEYS:
            if k in tier:
                params[k] = tier[k]
    for k in DUMMY_PARAM_KEYS:
        if k in raw:
            params[k] = raw[k]
    return {
        "tier": None if tier_name is None else str(tier_name),
        "kind": None if tier is None else str(tier.get("kind")),
        "health": float(board["dummy_health"]),
        "params": _normalize_dummy_params(params, board),
        "provenance": ({} if tier is None
                       else dict(tier.get("provenance") or {})),
        "red": ({} if tier is None else dict(tier.get("red") or {})),
    }


def resolve_device(board: Mapping[str, Any],
                   tiers: Mapping[str, Any] | None = None) -> str:
    """板面 → **装置名**（`real` / `inf` / `avg` / `spec:<档名>` / `spec:d0`）。

    判定是**全函数**（每个板面恰好一个装置，无默认档回落）：

    * 有 `dummy` 块 ⇒ 按桩档表 `kind` 定装置：`infinite`→`inf`、
      `round_average`→`avg`、`special`→`spec:<档名>`；`dummy` 块无 `tier`
      （只给参数向量）⇒ 装置仍是白板桩 `spec:d0`；
    * 无 `dummy` 块 ∧ `o_rows` 非空 ⇒ `real`（对手是真实排位阵容盘面）；
    * 无 `dummy` 块 ∧ `o_rows` 为空 ⇒ `spec:d0`（D0 空盘白板桩，血量取板面
      `dummy_health`；**不是** `real`——桩侧没有任何物品，读数不可与真实对局混引）。

    `dummy` 块与 `o_rows` 同时出现 ⇒ **硬报错**（既摆对手又声明桩档＝口径自相矛盾）。
    """
    raw = board.get("dummy")
    has_opp = bool(board.get("o_rows"))
    where = str(board.get("board_id") or "board")
    if raw is not None and has_opp:
        raise SandbagError(
            f"{where}：`dummy` 块与 `o_rows` 同时存在（装置自相矛盾：桩侧不得摆物品，"
            "真实对局不得声明桩档参数）")
    if raw is None:
        return DEVICE_REAL if has_opp else DEVICE_D0
    if not isinstance(raw, Mapping):
        raise SandbagError(f"{where}.dummy 必须是对象")
    tier_name = raw.get("tier")
    if tier_name is None:
        return DEVICE_D0
    table = tiers if tiers is not None else load_dummy_tiers()
    tier = (table.get("tiers") or {}).get(str(tier_name))
    if tier is None:
        raise SandbagError(f"{where}.dummy.tier={tier_name!r} 不在桩档表"
                           f"（现有 {sorted((table.get('tiers') or {}))}；禁回落默认档）")
    kind = str(tier.get("kind"))
    if kind == "infinite":
        return DEVICE_INF
    if kind == "round_average":
        return DEVICE_AVG
    if kind == "special":
        return DEVICE_SPEC_PREFIX + str(tier_name)
    raise SandbagError(f"{where}.dummy.tier={tier_name!r} 的 kind={kind!r} 非法"
                       f"（只允许 {list(DUMMY_KINDS)}）")


def _normalize_dummy_params(params: Mapping[str, Any],
                            board: Mapping[str, Any]) -> dict[str, Any]:
    """参数向量 → 显式数值面（非法值硬报错：负数/非数/非法伤害型）。"""
    where = f"{board.get('board_id')}.dummy"
    out: dict[str, Any] = {
        "regen_stacks": 0,
        "block_stacks": 0,
        "block_per_s": 0.0,
        "cleanse_per_s": 0.0,
        "cleanse_period_s": 1.0,
        "cleanse_offset_s": 0.0,
        "dose_per_s": 0.0,
        "dose_period_s": 1.0,
        "dose_offset_s": 0.0,
        "damage_per_s": 0.0,
        "damage_type": "Melee",
    }
    for k in ("regen_stacks", "block_stacks"):
        if k in params:
            v = params[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise SandbagError(f"{where}.{k} 必须是非负整数（实际 {v!r}）")
            out[k] = int(v)
    for k in ("block_per_s", "cleanse_per_s", "dose_per_s", "damage_per_s",
              "cleanse_offset_s", "dose_offset_s"):
        if k in params:
            v = params[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise SandbagError(f"{where}.{k} 必须是非负数（实际 {v!r}）")
            out[k] = float(v)
    for k in ("cleanse_period_s", "dose_period_s"):
        if k in params:
            v = params[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                raise SandbagError(f"{where}.{k} 必须是正数（实际 {v!r}）")
            out[k] = float(v)
    for chan, per_key in (("cleanse", "cleanse_period_s"),
                          ("dose", "dose_period_s")):
        off_key = f"{chan}_offset_s"
        if out[off_key] >= out[per_key]:
            raise SandbagError(
                f"{where}.{off_key}={out[off_key]!r} 必须小于 "
                f"{per_key}={out[per_key]!r}（相位偏移定义在一个周期内）")
    if "damage_type" in params:
        v = str(params["damage_type"])
        if v not in DamageSource.Type:
            raise SandbagError(f"{where}.damage_type 非法：{v!r}"
                               f"（只允许 {sorted(DamageSource.Type)}）")
        out["damage_type"] = v
    if out["damage_per_s"] > 0 and out["damage_type"] in ("Poison", "Fatigue",
                                                          "Unhealing"):
        raise SandbagError(
            f"{where}.damage_type={out['damage_type']!r} 与环境面时钟源冲突"
            "（这三型由引擎自己的时钟产出；白盒出伤请用 Melee/Ranged/Effect）")
    return out


def _wb_spec(channel: str, params: Mapping[str, Any]) -> ItemSpec:
    """白盒驱动器 → `ItemSpec`（无 cd、无伤害面；参数走 `desc_named`）。"""
    return ItemSpec(
        channel, cd=0.0,
        desc_named={"whitebox": True, "wb_channel": channel,
                    "wb_params": dict(params)})


class WhiteboxDriver(ItemBase):
    """白盒激励驱动器（S5.667）：把装置参数翻译成 **vanilla 机制调用**。

    不是游戏物品：无 gid、无摆放、无 catalog 行；`origin` 取 `wb:*` 名只为可追溯。
    周期语义＝`ctx.register(period, tick)` 自链（与 `CombatTimer` 同范式，DES 原生），
    不做帧积分、不另建时间轴；`fight_ended` 后不再续链。
    """

    def __init__(self, ctx: Any, spec: ItemSpec, owner: Any) -> None:
        super().__init__(ctx, spec, owner)
        self.channel = str(spec.desc_named.get("wb_channel"))
        self.params = dict(spec.desc_named.get("wb_params") or {})
        self._has_on_combat_start = True
        self._period = float(self.params.get("period_s") or 1.0)
        self._offset = float(self.params.get("offset_s") or 0.0)
        self._handle: int | None = None
        self._acc = 0.0
        # A-1：本脉冲的**配置发量**（`get_min_damage()/get_max_damage()` 出口；
        # `Character._rand_damage` 对 is_attack() 的 Item origin 用这两个值重算
        # 覆盖 `DamageSource.set_damage()`，白盒 spec 无 min_dam/max_dam ⇒ 恒 0）
        self._pulse_damage = 0
        self._ds: DamageSource | None = None
        if self.channel == WB_STRIKE:
            self._ds = DamageSource().init(
                self, DamageSource.Type[str(self.params.get("damage_type")
                                            or "Melee")])
            self._ds.flags = DamageSource.effect_flags
        self.ledger: dict[str, Any] = {
            "channel": self.channel,
            "owner_side": int(owner.player_id),
            "period_s": self._period,
            "configured": dict(self.params),
            "n_pulses": 0,
            "amount_applied": 0.0,
            "amount_dropped": 0.0,
        }
        self._enabled = bool(self._rate())

    # ---------------------------------------------------------------- 生命周期
    def get_trigger_priority(self) -> int:
        return 0

    # ------------------------------------------------------------ 伤害面（A-1）
    # 白盒驱动器**不是武器**：无 spec 伤害面、无增益链、无 typed 因子。
    # 出伤走 vanilla `take_damage`，其 `_rand_damage`（character.py:381-395）
    # 对 `is_attack()` 的 Item origin 会用 `get_min_damage()/get_max_damage()`
    # **重算**伤害（`spec.min_dam + bonus_min_dam` ⇒ 白盒恒 0）。故把本脉冲
    # 配置发量作为 **min=max** 出口：区间零宽 ⇒ 掷骰不改变取値，RNG 消耗
    # 与修前同形（修前也在 `rand_int_range(0,0)` 上消耗一次）。
    def get_min_damage(self, dam_source: DamageSource | None = None) -> int:
        return int(self._pulse_damage)

    def get_max_damage(self, dam_source: DamageSource | None = None) -> int:
        return int(self._pulse_damage)

    def _rate(self) -> float:
        if self.channel in (WB_DOSE, WB_CLEANSE):
            return float(self.params.get("per_s") or 0.0)
        if self.channel == WB_ARMOR:
            return float(self.params.get("block_per_s") or 0.0)
        if self.channel == WB_STRIKE:
            return float(self.params.get("damage_per_s") or 0.0)
        return 0.0

    def _victim(self) -> Any:
        """dose/strike 作用于对手；cleanse/armor/regen 作用于自身。"""
        ch = self.character()
        return ch.opponent if self.channel in (WB_DOSE, WB_STRIKE) else ch

    def on_prepare(self) -> None:
        """开局面：回血（Regeneration 层，走 vanilla env 102 时钟）与护甲初始层。"""
        ch = self.character()
        n_regen = int(self.params.get("regen_stacks") or 0)
        if n_regen > 0:
            ch.gain_regeneration(n_regen, self)
            self.ledger["amount_applied"] += float(n_regen)
        n_block = int(self.params.get("block_stacks") or 0)
        if n_block > 0:
            ch.gain_block(n_block, self)
            self.ledger["amount_applied"] += float(n_block)

    def on_combat_start(self) -> None:
        if self._enabled and self._period > 0:
            self._schedule(self._offset if self._offset > 0 else None)

    def on_combat_end(self) -> None:
        if self._handle is not None:
            self.ctx.loop.cancel(self._handle)
            self._handle = None

    def rearm_cd(self, now: float) -> None:   # ctx.speed_dirty 会逐物调用
        return None

    # ---------------------------------------------------------------- 周期脉冲
    def _schedule(self, delay: float | None = None) -> None:
        self._handle = self.ctx.register(
            self._period if delay is None else float(delay), self._tick)

    def _tick(self) -> None:
        self._handle = None
        if self.ctx.fight_ended:
            return
        self._pulse()
        self._schedule()

    def _pulse(self) -> None:
        """一个周期：**小数余量累积**（速率不整除周期时按均值精确，不丢量）。"""
        self.ledger["n_pulses"] += 1
        self._acc += self._rate() * self._period
        whole = int(self._acc)
        if whole <= 0:
            return
        self._acc -= whole
        if self.channel in (WB_DOSE, WB_CLEANSE):
            victim = self._victim()
            if self.channel == WB_DOSE:
                victim.gain_poison(whole, self)
                self.ledger["amount_applied"] += float(whole)
            else:
                cur = int(victim.get_poison())
                take = min(cur, whole)
                if take > 0:
                    victim.lose_poison(take, self)
                    self.ledger["amount_applied"] += float(take)
                if cur < whole:
                    self.ledger["amount_dropped"] += float(whole - max(cur, 0))
        elif self.channel == WB_ARMOR:
            self.character().gain_block(whole, self)
            self.ledger["amount_applied"] += float(whole)
        elif self.channel == WB_STRIKE:
            if self._ds is not None:
                self._pulse_damage = whole      # A-1：供 get_min/max_damage 出口
                self._ds.set_damage(whole)
                self.character().opponent.take_damage(self._ds)
                self.ledger["amount_applied"] += float(whole)


def _dummy_drivers(dummy: Mapping[str, Any],
                   board: Mapping[str, Any]) -> tuple[list, list]:
    """生效参数 → `(激励侧驱动器表, 桩侧驱动器表)`（`[(cls, spec)]`，可直接接 `items`）。

    激励侧（side0）＝上毒；桩侧（side1）＝净化/护甲/出伤/回血。**桩不摆物品**：
    这些条目没有 rows、没有摆放、没有 gid（`item_roster` 按前缀剔除）。
    """
    p = dict(dummy.get("params") or {})
    dose: list = []
    dummy_side: list = []
    if float(p.get("dose_per_s") or 0.0) > 0:
        dose.append((WhiteboxDriver, _wb_spec(WB_DOSE, {
            "per_s": float(p["dose_per_s"]),
            "period_s": float(p.get("dose_period_s") or 1.0),
            "offset_s": float(p.get("dose_offset_s") or 0.0)})))
    if float(p.get("cleanse_per_s") or 0.0) > 0:
        dummy_side.append((WhiteboxDriver, _wb_spec(WB_CLEANSE, {
            "per_s": float(p["cleanse_per_s"]),
            "period_s": float(p.get("cleanse_period_s") or 1.0),
            "offset_s": float(p.get("cleanse_offset_s") or 0.0)})))
    if (float(p.get("block_per_s") or 0.0) > 0
            or int(p.get("block_stacks") or 0) > 0):
        dummy_side.append((WhiteboxDriver, _wb_spec(WB_ARMOR, {
            "block_stacks": int(p.get("block_stacks") or 0),
            "block_per_s": float(p.get("block_per_s") or 0.0),
            "period_s": 1.0})))
    if int(p.get("regen_stacks") or 0) > 0:
        dummy_side.append((WhiteboxDriver, _wb_spec(WB_REGEN, {
            "regen_stacks": int(p["regen_stacks"]), "period_s": 1.0})))
    if float(p.get("damage_per_s") or 0.0) > 0:
        dummy_side.append((WhiteboxDriver, _wb_spec(WB_STRIKE, {
            "damage_per_s": float(p["damage_per_s"]),
            "damage_type": str(p.get("damage_type") or "Melee"),
            "period_s": 1.0})))
    return dose, dummy_side


# =========================================================================
# ⑫ 自校验 CLI
# =========================================================================
def check_report(report_path: str, board_path: str | None = None) -> int:
    """产物同步/自校验：rc 0 通过｜3 产物被手改/损坏｜2 输入漂移或产物缺失。"""
    if not os.path.exists(report_path):
        print(f"[sandbag] 产物缺失：{report_path}（先跑 build）", file=sys.stderr)
        return 2
    try:
        with open(report_path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[sandbag] 失败类别＝产物损坏（无法解析）：{exc}", file=sys.stderr)
        return 3
    if not isinstance(doc, Mapping):
        print("[sandbag] 失败类别＝产物损坏（顶层非对象）", file=sys.stderr)
        return 3
    declared = declared_self_sha256(doc)
    if declared is None:
        print(f"[sandbag] 产物缺 `{SELF_SHA_FIELD}` 固定点或未回填（旧产物/"
              "生成器未重跑）", file=sys.stderr)
        return 2
    want = doc_self_sha256(doc)
    if declared != want:
        print("[sandbag] 失败类别＝产物被手改 / 未重新生成：\n"
              f"  - 产物 canonical sha256 {want} ≠ 内嵌自校验值 {declared}\n"
              f"  - 处置：回滚手改并重跑 `python -m sim.sandbag build ...`",
              file=sys.stderr)
        return 3
    meta = doc.get("meta") or {}
    stored_data = meta.get(DATA_SHA_FIELD)
    if stored_data != data_sha256(doc):
        print("[sandbag] 失败类别＝数据面指纹不自洽（产物内部不一致）",
              file=sys.stderr)
        return 3
    if board_path is not None:
        try:
            board = load_board_doc(board_path)
        except SandbagError as exc:
            print(f"[sandbag] 输入面不可读/非法：{exc}", file=sys.stderr)
            return 2
        got = board_input_sha256(board)
        if got != meta.get("board_sha256"):
            print("[sandbag] 失败类别＝输入漂移（盘面变了而产物未重建）：\n"
                  f"  - 盘面内嵌 {meta.get('board_sha256')} ≠ 现算 {got}\n"
                  f"  - 处置：重跑 build",
                  file=sys.stderr)
            return 2
    print(f"[sandbag] OK（self_sha256={declared}；data_sha256={stored_data}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="S5.649 木桩效果条目读数面")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="盘面 → sandbag_report.json（bpb.readout.v2）")
    b.add_argument("--board", required=True, help="盘面 JSON（bpb.sandbag.board.v1）")
    b.add_argument("--out", required=True, help="产物路径（sandbag_report.json）")
    b.add_argument("--seeds", default=None,
                   help="逗号分隔 seed 覆盖（默认取盘面 seeds）")
    b.add_argument("--t-caps", default=None,
                   help="逗号分隔 t_cap 档（数字或 inf；默认取盘面/内置五档）")
    b.add_argument("--max-events", type=int, default=MAX_EVENTS_DEFAULT)
    b.add_argument("--round-caps", default=None,
                   help=("回合定档表路径（默认 825/code/python/sim/data/"
                         "round_caps.json；缺失即硬报错）"))
    b.add_argument("--no-dual-caps", action="store_true",
                   help="显式关闭双 cap 窗口（只给单 cap 面；对照实验用）")
    c = sub.add_parser("check", help="产物自校验（rc 0/2/3 分流）")
    c.add_argument("--report", required=True)
    c.add_argument("--board", default=None, help="同时校验输入面（漂移 → rc=2）")
    return ap


def _split_csv(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [tok for tok in (x.strip() for x in value.split(",")) if tok != ""]


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "check":
        return check_report(args.report, board_path=args.board)
    seeds = _split_csv(args.seeds)
    seeds_i = [int(s) for s in seeds] if seeds is not None else None
    caps = parse_t_caps(_split_csv(args.t_caps)) if args.t_caps else None
    try:
        board = load_board_doc(args.board)
        doc = build_readout(board, seeds=seeds_i, t_caps=caps,
                            round_caps=(False if args.no_dual_caps
                                        else args.round_caps),
                            max_events=args.max_events)
        write_report(doc, args.out)
    except SandbagError as exc:
        print(f"[sandbag] 硬错误：{exc}", file=sys.stderr)
        return 2
    rs = doc["run_summary"]
    print("[sandbag] OK %s → %s（%d 场/保留 %d；records=%d；截断 %d；"
          "closure=%s；双 cap 窗口 %d 个；wall=%.3fs）"
          % (rs["n_fights"], args.out, rs["n_fights"], rs["n_fights_kept"],
             rs["n_records"], rs["n_truncated"], rs["closure_verdict"],
             len(rs["dual_windows"]), float(doc["meta"]["wall_s"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
