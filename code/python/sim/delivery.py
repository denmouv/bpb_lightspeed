# -*- coding: utf-8 -*-
"""sim.delivery —— 交付面判定**单源**（S5.575 升格自 S5.563 `t2_applicability`）。

定位（S5.564 §4.3 设计；用户既有序列「重测 → 接入 → 门控」）：
contains 边语义 = 「袋 → 目标件的实际交付」。本模块是**交付面判定**的唯一定义
（生成面 `layout/gen_v1`、评分面 `layout/v2_api.score_rows`、测量/工具脚本共用；
禁止多处各自实现）：

* `BAG_MATRIX`（27 袋族 delivery 语义 + 源码锚，逐字搬自 S5.563 编码表）；
* `CAE_FN`（19 谓词；`can_apply_effect` 命中面）；
* `dst_delivery_rule(bag, cae_hit)`：dst 是否收到该袋的**直达内容物交付**；
* `delivery_scope(bag, dst)`：单条目判定 → {delivery / value_scope / applicable /
  dst_cae / state_dependent / runtime / reason}；
* `applicable_dst(bag, dst)` / `applicable_pair(src_gid, dst_gid)`：便捷面。

求值口径（**possible** 为管道默认，S5.575 新增）：

* 谓词在真实 sim 实例上求值（`sim.families.REGISTRY`，与 S5.563 装置同源）；
* **随机态物品**（构造期掷点的环：`MagicRingItem`/`SuperiorRingItem`，
  `families.py:6936-6941` randEffects）：无 `pd` 时 `hasCooldown`/`gainedStacks`
  随 RNG 掷点——旧实现（单实例按调用序求值）对同一条目**不确定**（S5.575 复核：
  [26,505]/[347,505]/[347,506]/[406,505] 四键在两次求值序间翻转）。
  本模块默认 `mode="possible"`：在**单效果状态空间**（trigger 0..3 × stack
  Lucky..Cold，经 `pd` 注入）上取 `any`——「存在一种掷点使交付成立」，
  确定性、与求值序无关；`state_dependent=True` 如实登记。
  `mode="drawn"`（单实例、按调用序掷点）仅保留给测量口径复现（历史批次），
  管道禁用。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

__all__ = [
    "DeliveryError", "BAG_MATRIX", "CAE_FN", "MODE_POSSIBLE", "MODE_DRAWN",
    "matrix_row", "bag_names", "dst_delivery_rule", "identifier_of",
    "dst_instance", "dst_states", "cae_states", "cae_hit", "delivery_scope",
    "count_scale_of", "COUNT_EDGE_MODEL", "DELIVERY_EDGE_MODEL",
    "applicable_dst", "applicable_pair", "check_matrix_completeness",
]

MODE_POSSIBLE = "possible"
MODE_DRAWN = "drawn"
_MODES = (MODE_POSSIBLE, MODE_DRAWN)

#: 边模型（`delivery_scope` 输出 `edge_model`；S5.583）：
#: ``delivery`` = dst 收到直达内容物交付（旧三类 delivery 语义）；
#: ``count_marginal`` = 计数型自身效果的逐件边际（dst 命中机制门；
#: 边值 = k 的 WR 边际，S5.583 三袋）；``none`` = 不产边。
DELIVERY_EDGE_MODEL = "delivery"
COUNT_EDGE_MODEL = "count_marginal"
EDGE_MODELS = (DELIVERY_EDGE_MODEL, COUNT_EDGE_MODEL, "none")


class DeliveryError(ValueError):
    """交付面输入/数据面错误（硬报错，不静默回落）。"""


# =========================================================================
# B) 适用矩阵（vanilla 源码核对后编码；delivery 语义）
#    delivery: filtered = 交付仅对 can_apply_effect 命中内容物
#              unfiltered = 交付对全部几何内容物（can_apply_effect 未消费）
#              none = 无内容物直达交付（自效果/计数放大/商店面）
#    value_scope: dst / self / count_scaled_self / opponent / none
# =========================================================================
BAG_MATRIX: dict[str, dict[str, Any]] = {
    "Leather Bag": dict(delivery="none", cae=None, value_scope="none",
                        runtime=[], src="LeatherBag.tscn→Bag.gd:41-43 默认 false",
                        combat="无效果（纯容器）"),
    "Stamina Sack": dict(delivery="none", cae=None, value_scope="self",
                         runtime=["bagtacular_in_inventory"],
                         src="StaminaSack.gd:13-16（onPrepare 自身耐力回复）",
                         combat="库存含 Bagtacular → 自身耐力回复"),
    "Engineer Bag 2": dict(delivery="none", cae=None, value_scope="none",
                           runtime=[], src="EngineerBag2.gd（onShopEntered）",
                           combat="商店面（送 Cog）——战斗 inert"),
    "Fanny Pack": dict(delivery="filtered", cae="cd_not_bag",
                       value_scope="dst", runtime=[],
                       src="FannyPack.gd:5-17（onCombatStart+canApplyEffect）",
                       combat="内容物（有 cd 非袋）+speed(p1/100)"),
    "Protective Purse": dict(delivery="none", cae=None, value_scope="self",
                             runtime=[], src="ProtectivePurse.gd:3-8",
                             combat="自身 block=CSV block"),
    "Portable Altar": dict(delivery="none", cae=None, value_scope="self",
                           runtime=[], src="PortableAltar.gd onCombatStart",
                           combat="自身 empower(p1)"),
    "Relic Case": dict(delivery="filtered", cae="weapon", value_scope="dst",
                       runtime=[], src="RelicCase.gd doCooldownEffect+canApplyEffect",
                       combat="武器：+bonusdam 因子 / −stamina 因子（cd 2.2）"),
    "Potion Belt": dict(delivery="filtered", cae="potion_type",
                        value_scope="self", runtime=["potion_emptied"],
                        src="PotionBelt.gd onPrepare/onPotionEmptied",
                        combat="药水喝光计数 → 自身随机 buff/净化（运行时）"),
    "Storage Coffin": dict(delivery="unfiltered", cae="can_activate_not_bag",
                           value_scope="opponent", runtime=["content_activated"],
                           src="StorageCoffin.gd onPrepare/onItemActivated",
                           combat="内容物激活 roll 22% → 毒对手（运行时；canApplyEffect 未消费）"),
    "Ranger Bag": dict(delivery="unfiltered", cae="damage",
                       value_scope="dst", runtime=[],
                       src="RangerBag.gd onPrepare（getItemsInside 未过滤）",
                       combat="全部内容物 +crit%（12；lucky 联动 +3%/点；canApplyEffect 未消费）"),
    "Bag of Giving": dict(delivery="filtered", cae="class_item",
                          value_scope="self", runtime=["content_activated"],
                          src="BagofGiving.gd onPrepare/canApplyEffect",
                          combat="职业物激活 → 自身临时最大耐力（运行时）"),
    "Berserker Bag": dict(delivery="filtered", cae="cd", value_scope="dst",
                          runtime=["battle_rage"],
                          src="BerserkerBag.gd onBattleRageStarted/Ended",
                          combat="狂暴期：内容物(cd) ±speed（运行时触发）"),
    "Fire Pit": dict(delivery="none", cae="fire_type",
                     value_scope="count_scaled_self", runtime=[],
                     count_scale=dict(
                         form="count_only", k=5.0, base=0.0,
                         unit="maxhealth", k_param="maxhealth",
                         base_param=None,
                         anchor_sim="sim/families.py:3172-3174",
                         anchor_vanilla="Exclusive/FirePit.gd "
                                        "onPreCombatStart/canApplyEffect"),
                     src="FirePit.gd onPreCombatStart/canApplyEffect",
                     combat="自身最大生命 = p×火型内容物数（计数放大）"),
    "Holdall": dict(delivery="none", cae="neutral", value_scope="count_scaled_self",
                    runtime=[],
                    count_scale=dict(
                        form="count_only", k=8.0, base=0.0,
                        unit="block", k_param="block", base_param=None,
                        anchor_sim="sim/families.py:12268-12271",
                        anchor_vanilla="Exclusive/Holdall.gd "
                                       "onCombatStart/canApplyEffect"),
                    src="Holdall.gd onCombatStart/canApplyEffect",
                    combat="自身 block = block×中性内容物数（计数放大）"),
    "Engineer Box": dict(delivery="filtered", cae="has_emit_charge",
                         value_scope="dst", runtime=["charge_emitted"],
                         src="EngineerBox.gd onPrepare/canApplyEffect",
                         combat="发射器内容物 → 延迟重发 charge（运行时）"),
    "Toolbox": dict(delivery="filtered", cae="can_be_empowered",
                    value_scope="dst", runtime=["battle_rage"],
                    src="Toolbox.gd onCombatStart/canApplyEffect",
                    combat="可强化物 −speed +dam 因子（立即）；狂暴期吸血（运行时）"),
    "Scholar Bag": dict(delivery="filtered", cae="gains_mana",
                        value_scope="mixed", runtime=[],
                        src="ScholarBag.gd onPrepare/canApplyEffect/onCombatStart",
                        combat="Mana 物增幅 +自身 mana/保护率"),
    "Puzzlebox": dict(delivery="filtered", cae="cd", value_scope="dst",
                      runtime=[], src="Puzzlebox.gd onPrepare/doCooldownEffect",
                      combat="内容物(cd) 先 −speed 后 +speed（cd 5）"),
    "Puzzlebag L": dict(delivery="filtered", cae="heal_or_lifesteal",
                        value_scope="mixed", runtime=[],
                        src="PuzzlebagL.gd onPrepare/onCombatStart",
                        combat="治疗物 heal 增幅 +自身最大生命"),
    "Puzzlebag S": dict(delivery="filtered", cae="gains_buffs",
                        value_scope="dst", runtime=[],
                        src="PuzzlebagS.gd onPrepare",
                        combat="增益物 全 buff 增幅率%"),
    "Puzzlebag Z": dict(delivery="filtered", cae="inflicts_debuffs",
                        value_scope="dst", runtime=[],
                        src="PuzzlebagZ.gd onPrepare",
                        combat="减益物 全 debuff 增幅率%"),
    "Puzzlebag T": dict(delivery="filtered", cae="uses_buffs",
                        value_scope="self", runtime=["buff_used"],
                        src="PuzzlebagT.gd onPrepare/onBuffChanged",
                        combat="buff 消耗回补（运行时）"),
    "Puzzlebag J": dict(delivery="filtered", cae="has_dur_param",
                        value_scope="dst", runtime=[],
                        src="PuzzlebagJ.gd onPrepare",
                        combat="dur 参数物 modifyParam(dur)"),
    "Vineweave Basket": dict(delivery="none", cae="nature_type",
                             value_scope="count_scaled_self", runtime=[],
                             count_scale=dict(
                                 form="count_linear", k=5.0, base=12.0,
                                 unit="healamp", k_param="ampbonus",
                                 base_param="healamp",
                                 anchor_sim="sim/families.py:6083-6086",
                                 anchor_vanilla="Exclusive/VineweaveBasket.gd "
                                                "onPrepare/canApplyEffect"),
                             src="VineweaveBasket.gd onPrepare/canApplyEffect",
                             combat="自身治疗效率 = (healamp + ampbonus×自然物数)/100"),
    "Sewing Case": dict(delivery="filtered", cae="crafted_cd_or_buffs",
                        value_scope="dst", runtime=[],
                        src="SewingCase.gd onPrepare",
                        combat="已合成且(cd 或 buff 增益)物 +speed +buff 增幅"),
    "Box of Prosperity": dict(delivery="none", cae="godly_rarity",
                              value_scope="none", runtime=[],
                              src="BoxofProsperity.gd（商店/UI）",
                              combat="战斗 inert（canApplyEffect 仅 UI 计数）"),
    "Random Loadout Bag": dict(delivery="none", cae=None, value_scope="none",
                               runtime=[], src="RandomLoadoutBag.gd（首店替换链）",
                               combat="本体 inert（首店动态替换）"),
}

#: 谓词实现（sim ItemBase 实例上求值；与 matrix cae 键对应）
CAE_FN: dict[str, Callable[[Any], bool]] = {
    "cd_not_bag": lambda it: it.has_cooldown() and not it.is_bag(),
    "cd": lambda it: it.has_cooldown(),
    "weapon": lambda it: it.is_weapon(),
    "damage": lambda it: it.can_damage(),
    "potion_type": lambda it: it.has_item_type("Potion"),
    "can_activate_not_bag": lambda it: it.can_activate() and not it.is_bag(),
    "class_item": lambda it: it.is_class_item(),
    "fire_type": lambda it: it.has_item_type("Fire"),
    "neutral": lambda it: it.is_neutral(),
    "has_emit_charge": lambda it: hasattr(it, "emit_charge"),
    "can_be_empowered": lambda it: it.can_be_empowered(),
    "gains_mana": lambda it: it.gains_stack("Mana"),
    "heal_or_lifesteal": lambda it: it.can_heal_or_lifesteal(),
    "gains_buffs": lambda it: it.gains_buffs(),
    "inflicts_debuffs": lambda it: it.inflicts_debuffs(),
    "uses_buffs": lambda it: it.uses_buffs(),
    "has_dur_param": lambda it: it.has_inventory_duration(),
    "nature_type": lambda it: it.has_item_type("Nature"),
    "crafted_cd_or_buffs": lambda it: (it.is_crafted()
                                       and (it.has_cooldown()
                                            or it.gains_buffs())),
    "godly_rarity": lambda it: it.get_rarity() == "Godly",
}


def matrix_row(bag: str) -> dict[str, Any]:
    """袋名 → 矩阵行；未登记 → 硬错（不静默按 none 处理）。"""
    m = BAG_MATRIX.get(str(bag))
    if m is None:
        raise DeliveryError("袋 %r 不在 BAG_MATRIX（交付面未登记，不静默）"
                            % (bag,))
    return m


def bag_names() -> tuple[str, ...]:
    """矩阵内袋名（升序）。"""
    return tuple(sorted(BAG_MATRIX))


def count_scale_of(bag: str) -> dict[str, Any] | None:
    """袋名的**计数缩放机制块**（S5.583；无该机制 → None）。

    返回 = {form, k, base, unit, k_param, base_param, anchor_sim,
    anchor_vanilla}（`BAG_MATRIX` 行内 `count_scale` 的副本）；未知袋名 →
    硬错（`matrix_row` 同口径，不静默）。当前登记 = Fire Pit /
    Holdall / Vineweave Basket 三袋（`sim/families.py` 内容物计数缩放）。
    """
    m = matrix_row(bag)
    cs = m.get("count_scale")
    return dict(cs) if isinstance(cs, dict) else None


def dst_delivery_rule(bag: str, cae_hit: bool) -> bool:
    """dst 是否收到该袋的**直达内容物效果**（T3 口径 2）。"""
    m = matrix_row(bag)
    if m["delivery"] == "unfiltered":
        return True
    if m["delivery"] == "filtered":
        return bool(cae_hit)
    return False


# =========================================================================
# 实例解析（谓词求值目标）
# =========================================================================

_PROBE: dict[str, Any] = {}
_INST: dict[tuple, Any] = {}
_STATES: dict[int, tuple] = {}
_SCOPE_CACHE: dict[tuple, dict[str, Any]] = {}


def _probe():
    """探针 ctx/owner（单例；谓词求值不需要对局状态，与 S5.563 mk_ctx 同构）。"""
    if "ctx" not in _PROBE:
        from sim.character import Character
        from sim.combat_log import CombatLogSim
        from sim.context import GameContext
        from sim.eventbus import EventBus
        ctx = GameContext(seed=7)
        ctx.combat_log = CombatLogSim(ctx)
        ctx.event_bus = EventBus(ctx)
        pc = Character(ctx, 0, 200, 5, 1)
        oc = Character(ctx, 1, 200, 5, 1)
        ctx.set_sides(pc, oc)
        _PROBE["ctx"] = ctx
        _PROBE["owner"] = pc
    return _PROBE["ctx"], _PROBE["owner"]


def identifier_of(gid: int) -> str:
    """gid → identifier（`layout.item_data_csv.row_by_id` 单一源；缺失硬错）。"""
    from layout.item_data_csv import row_by_id
    row = row_by_id(int(gid))
    if row is None:
        raise DeliveryError("gid=%d 无 ItemData 数据行（不静默）" % int(gid))
    return str(row["name"])


def _class_of(identifier: str):
    from sim.families import REGISTRY
    from sim.item import ItemBase
    return REGISTRY.get(str(identifier)) or ItemBase


def _is_random_state(cls) -> bool:
    """构造期掷点物品（环；`families.py:6936-6941` randEffects）。"""
    from sim.families import MagicRingItem
    return isinstance(cls, type) and issubclass(cls, MagicRingItem)


def dst_instance(gid: int, *, pd: str | None = None):
    """gid（可选 pd）→ sim 实例（缓存；构造期确定性由 pd 注入控制）。"""
    key = (int(gid), pd)
    hit = _INST.get(key)
    if hit is not None:
        return hit
    from sim.catalog import item_spec
    ctx, owner = _probe()
    ident = identifier_of(gid)
    cls = _class_of(ident)
    spec = item_spec(ident)
    if pd is not None:
        spec.desc_named["pd"] = str(pd)
    inst = cls(ctx, spec, owner)
    _INST[key] = inst
    return inst


def dst_states(gid: int) -> tuple:
    """gid 的**状态空间**探针实例（随机态物品 = 单效果全掷点；其余 = 单实例）。

    单效果状态空间（trigger 0..3 × stack Lucky..Cold，pd = 同效果 × num_effects）
    覆盖通道谓词关心的全部随机维度：通道谓词均是**单效果属性的并集**
    （`has_cooldown` = 任一 effect trigger=EVERY；`gained_stacks`/`ring_types` =
    效果 stack 的并集）——若可达多效果状态满足 P，其某个效果 e 的常量态
    （[e]×n 同样可达）也满足 P。possible 口径 = 这些状态上的 `any`。
    """
    gid = int(gid)
    hit = _STATES.get(gid)
    if hit is not None:
        return hit
    ident = identifier_of(gid)
    cls = _class_of(ident)
    if not _is_random_state(cls):
        out = (dst_instance(gid),)
    else:
        from sim.catalog import item_spec
        from sim.events import EventType
        from sim.families import ring_encode_pd
        n = int(item_spec(ident).desc_named.get("effects") or 1)
        lo = int(EventType.Lucky)
        hi = int(EventType.Cold)
        out = tuple(
            dst_instance(gid, pd=ring_encode_pd([(t, s)] * n))
            for t in range(4) for s in range(lo, hi + 1))
    _STATES[gid] = out
    return out


def cae_states(bag: str, dst_gid: int) -> dict[str, Any]:
    """cae 谓词求值结果三态：{possible, always, drawn, state_dependent}。

    * `possible` = 状态空间上 `any`（管道默认口径）；
    * `always` = 状态空间上 `all`；
    * `drawn` = 单实例掷点（= 旧 S5.563 实现口径；随机态物品按调用序变化）；
    * `state_dependent` = 状态空间非常数（随机态物品）。
    """
    m = matrix_row(bag)
    if m["cae"] is None:
        return {"possible": False, "always": False, "drawn": False,
                "state_dependent": False}
    fn = CAE_FN[m["cae"]]
    states = dst_states(int(dst_gid))
    vals = [bool(fn(x)) for x in states]
    possible = any(vals)
    always = all(vals)
    drawn = bool(fn(dst_instance(int(dst_gid))))
    return {"possible": possible, "always": always, "drawn": drawn,
            "state_dependent": (len(vals) > 1 and possible != always)}


def cae_hit(bag: str, dst: Any = None, *, dst_gid: int | None = None,
            mode: str = MODE_POSSIBLE) -> bool:
    """cae 命中判定（dst = gid 或 sim 实例）。

    `mode="possible"`（默认，确定性）= 存在掷点使谓词成立；
    `mode="drawn"` = 单实例（旧装置口径；随机态物品按调用序掷点，管道禁用）。
    """
    if str(mode) not in _MODES:
        raise DeliveryError("未知 mode=%r（仅 %s）" % (mode, _MODES))
    m = matrix_row(bag)
    if m["cae"] is None:
        return False
    fn = CAE_FN[m["cae"]]
    if dst_gid is None and not isinstance(dst, int):
        return bool(fn(dst))          # 显式实例：直求值
    gid = int(dst if isinstance(dst, int) else dst_gid)
    if str(mode) == MODE_DRAWN:
        return bool(fn(dst_instance(gid)))
    return bool(cae_states(bag, gid)["possible"])


def delivery_scope(bag: str, dst: Any = None, *, dst_gid: int | None = None,
                   mode: str = MODE_POSSIBLE) -> dict[str, Any]:
    """单条目交付面判定 → 判定字典（缓存；返回副本）。

    字段：delivery / value_scope / cae（谓词名）/ dst_cae（否定判定）/
    applicable（dst 是否收到直达交付）/ state_dependent（随机态）/
    runtime（条件交付触发）/ mode / reason（不可交付原因，如有）。
    """
    if str(mode) not in _MODES:
        raise DeliveryError("未知 mode=%r（仅 %s）" % (mode, _MODES))
    m = matrix_row(bag)
    gid = None
    inst = None
    if dst_gid is not None or isinstance(dst, int):
        gid = int(dst if isinstance(dst, int) else dst_gid)
    elif dst is not None:
        inst = dst
    key = (str(bag), ("inst", id(inst)) if inst is not None else gid,
           str(mode))
    hit = _SCOPE_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    if inst is not None:
        fn = CAE_FN.get(m["cae"]) if m["cae"] is not None else None
        val = bool(fn(inst)) if fn is not None else False
        st = {"possible": val, "always": val, "drawn": val,
              "state_dependent": False}
    elif gid is not None:
        st = cae_states(bag, gid)
    else:
        st = {"possible": False, "always": False, "drawn": False,
              "state_dependent": False}
    cae_val = st["possible"] if str(mode) == MODE_POSSIBLE else st["drawn"]
    # S5.583：`edge_model` 二分——交付边 vs 计数边际边。计数袋（`count_scale`
    # 登记）的边存在性 = 机制门命中（k 边际面），不受 `delivery=none` 阻断；
    # 交付面字段（delivery/value_scope）保持历史语义不变。
    cs = m.get("count_scale")
    if isinstance(cs, dict):
        edge_model = COUNT_EDGE_MODEL if cae_val else "none"
        applicable = bool(cae_val)
    else:
        applicable = dst_delivery_rule(bag, cae_val)
        edge_model = DELIVERY_EDGE_MODEL if applicable else "none"
    out: dict[str, Any] = {
        "delivery": str(m["delivery"]), "value_scope": str(m["value_scope"]),
        "cae": m["cae"], "dst_cae": bool(cae_val),
        "applicable": bool(applicable), "edge_model": edge_model,
        "state_dependent": bool(st["state_dependent"]),
        "runtime": list(m.get("runtime") or ()), "mode": str(mode),
    }
    if isinstance(cs, dict):
        out["count_scale"] = dict(cs)
    if not applicable:
        if isinstance(cs, dict):
            out["reason"] = "count_gate_no_hit" if not cae_val else \
                "not_applicable"
        elif m["delivery"] == "none":
            out["reason"] = "delivery_none"
        elif m["delivery"] == "filtered":
            out["reason"] = "cae_no_hit"
        else:
            out["reason"] = "not_applicable"
    _SCOPE_CACHE[key] = dict(out)
    return out


def applicable_dst(bag: str, dst_gid: int, *,
                   mode: str = MODE_POSSIBLE) -> bool:
    """袋名 + dst gid → 是否交付（`delivery_scope` 单条目便捷面）。"""
    return bool(delivery_scope(bag, dst_gid, mode=mode)["applicable"])


def applicable_pair(src_gid: int, dst_gid: int, *,
                    mode: str = MODE_POSSIBLE) -> bool:
    """(src gid, dst gid) → 是否交付（src 经 CSV 解析为袋名）。"""
    return applicable_dst(identifier_of(src_gid), dst_gid, mode=mode)


def check_matrix_completeness() -> dict[str, Any]:
    """矩阵 ↔ `families.REGISTRY` 袋族核对（测试/审计用；不静默）。

    返回 {"bags": [...], "missing": [...], "extra": [...]}——missing = REGISTRY
    袋族未登记（交付面未知），extra = 矩阵行不在 REGISTRY。
    """
    from sim.families import REGISTRY
    from sim.families import BagFamilyItem
    names = sorted({v.NAME for v in REGISTRY.values()
                    if isinstance(v, type) and issubclass(v, BagFamilyItem)
                    and getattr(v, "NAME", None)})
    missing = [n for n in names if n not in BAG_MATRIX]
    extra = [n for n in BAG_MATRIX if n not in names]
    return {"bags": names, "missing": missing, "extra": extra}
