#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""sim.synth_capture —— S5.424 合成面真实数据捕捉（真实盘面 → 合成事件索引）。

口径（用户 2026-09-19 四条更正 + 任务书；预注册见 `825/报告/S5.420-5.429/
S5.424-合成面真实数据捕捉.md` 预注册段）：

  * 语料**不存 bond/curRecipe** → 从源盘（r−1）**自主重建候选激活**：材质齐
    （base + 非催化成分在盘）+ 相邻（4-邻 ∪ touched bags；几何与 `sim.crafting`
    同源）+ 催化实例在盘；
  * **产物须下场**：产物 gid ∈ 差分 added；base 与各非催化成分计入差分 removed
    预算；催化不消耗（熔后保留）；
  * **集合包装**：一个实例至多参与一个配方；同一转移允许多起互不共享实例的
    合成；**不建模链式合成**（产物不得在同一转移内再作 base/成分）；
  * **多解不猜**：极大解释 ≥2 → 歧义，整转移剔除并登记；枚举触顶 → capped。

本模块只做“盘面 + 差分 → 事件”的纯函数层（无 IO）；语料遍历/写盘在脚本层
（`825/work/eval/s5424/scripts/`）。sim 既有行为不受影响（本模块为新增面）。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from layout.item_data_csv import row_by_id, row_by_name

from .board_parse import parse_layout
from .crafting import (BoardItem, RECIPES, _TYPE_SET, Recipe,
                       recipes_of_base, types_of)

# 完整配方图（S5.424 更正：4 来源；sim.crafting 仅含来源 1+2——缺口登记见报告）
_TOOLBOX_ALT_ANCHOR = "ItemBook.gd:1145-1148（Toolbox 在催化位替代 Forging Hammer）"
_COLLAR_X_ANCHOR = "ItemBook.gd:1152-1163（6 条护符交叉配方，催化位）"
_COLLAR_X: tuple[tuple[str, str, str], ...] = (
    ("Magic Collar", "Blood Amulet", "Vampiric Collar"),
    ("Holy Collar", "Blood Amulet", "Vampiric Collar"),
    ("Holy Collar", "Mana Orb", "Magic Collar"),
    ("Vampiric Collar", "Mana Orb", "Magic Collar"),
    ("Magic Collar", "Holy Armor", "Holy Collar"),
    ("Vampiric Collar", "Holy Armor", "Holy Collar"),
)
_FULL_CACHE: list | None = None
_FULL_BY_BASE: dict[str, list] | None = None
_FULL_BY_FUSED: dict[str, list] | None = None


def full_recipes() -> list:
    """完整配方图（4 来源，模块级缓存）：

      ① CSV recipes 列（sim.crafting.RECIPES 内的 209 条）；
      ② Cauldron 强化药水（sim.crafting.RECIPES 内的 8 条）；
      ③ Toolbox 替代 Forging Hammer（10 条；`ItemBook.gd:1145-1148`：对
         `forgingHammerDescriptor.recipesAsIngredient` 逐条以 Toolbox 作唯一
         催化位重建同名产物配方）；
      ④ 6 条护符交叉（`ItemBook.gd:1152-1163`；催化位不消耗）。

    缺失时**硬报错**（不允许静默回落成缺图）。
    """
    global _FULL_CACHE, _FULL_BY_BASE, _FULL_BY_FUSED
    if _FULL_CACHE is not None:
        return _FULL_CACHE
    out = list(RECIPES)
    seen = {recipe_key(r) for r in out}
    n_fh = 0
    for r in RECIPES:
        if "Forging Hammer" in r.ingredients:
            _add_recipe(out, seen, r.base, ("Toolbox",), (True,), r.fused)
            n_fh += 1
    if n_fh != 10:
        raise SynthCaptureError(
            "Toolbox 替代面基准配方数=%d（预期 10；%s）"
            % (n_fh, _TOOLBOX_ALT_ANCHOR))
    for base, ing, fused in _COLLAR_X:
        _add_recipe(out, seen, base, (ing,), (True,), fused)
    _FULL_CACHE = out
    _FULL_BY_BASE = {}
    _FULL_BY_FUSED = {}
    for r in out:
        _FULL_BY_BASE.setdefault(str(r.base), []).append(r)
        _FULL_BY_FUSED.setdefault(str(r.fused), []).append(r)
    return out


def _add_recipe(out: list, seen: set, base: str, ings: tuple,
                cats: tuple, fused: str) -> None:
    r = Recipe(base=str(base), ingredients=tuple(str(x) for x in ings),
               catalyst=tuple(bool(c) for c in cats), fused=str(fused))
    k = recipe_key(r)
    if k in seen:
        return
    seen.add(k)
    out.append(r)


def full_recipes_of_base(identifier: str) -> list:
    full_recipes()
    return list((_FULL_BY_BASE or {}).get(str(identifier), ()))


def full_recipes_of_fused(identifier: str) -> list:
    full_recipes()
    return list((_FULL_BY_FUSED or {}).get(str(identifier), ()))


SCHEMA_EVENT = "bpb.s5424.event.v1"

# 任务排除件（run 级；gid 实现，名字核对见报告 §〇·4）：
#   441 Engineer Bag 2（display "Box of Cogs"）/ 515 Cog Badge /
#   279 Stable Recombobulator / 280 Unstable Recombobulator /
#   254 Portable Altar（display "Offering Bowl"）/
#   342 Shiny Mantle（熔炼完成按价值随机生成宝石入储物箱——非配方熔炼路径）
EXCLUDE_GIDS_TASK: tuple[int, ...] = (441, 515, 279, 280, 254, 342)
ENGINEER_CLASS = 6

# 枚举上限（触顶 → capped 桶，剔除并登记；不静默降级）
CAP_MATCHINGS = 16          # 每 (base 实例, 配方) 的成分匹配数
CAP_ACTS = 600              # 每转移候选激活数
CAP_SETS = 64               # 每转移极大解释枚举数
CAP_NODES = 200_000         # 每转移搜索节点数
CAP_BUCKET_ROWS = 500       # 记账桶明细行数（超出只记计数）


class SynthCaptureError(ValueError):
    """捕捉面硬错误（非法输入/几何问题——不静默回落）。"""


class CapItem(BoardItem):
    """带 gid 的盘面条目（BoardItem + corpus gid；uid = bid#序号）。"""

    def __init__(self, uid: str, gid: int, identifier: str, x: int, y: int,
                 rot: int, occ: tuple[tuple[int, int], ...], is_bag: bool,
                 is_gem: bool = False) -> None:
        super().__init__(uid=uid, identifier=identifier, x=x, y=y, rot=rot,
                         occ=occ, is_bag=is_bag, is_gem=is_gem)
        self.gid = int(gid)


def recipe_key(recipe: Any) -> tuple[str, tuple[str, ...], tuple[bool, ...],
                                     str]:
    """配方稳定标识（base, ingredients, catalyst, fused）。"""
    return (str(recipe.base), tuple(str(x) for x in recipe.ingredients),
            tuple(bool(x) for x in recipe.catalyst), str(recipe.fused))


def is_gem_identifier(identifier: str) -> bool:
    """identifier/类型键是否 Gem 面（插槽宝石覆盖缺口判定用）。"""
    if identifier in _TYPE_SET:
        return identifier == "Gem"
    row = row_by_name(identifier)
    return bool(row) and str(row.get("type") or "") == "Gem"


# --------------------------------------------------------------- 盘面构造

def board_items_from_rows(rows: Sequence[Sequence[int]], bid: str
                          ) -> list[CapItem]:
    """corpus 轮 items（[gid,x,y,rot]）→ CapItem 列表（几何问题硬报错）。

    rot 为度数（corpus `f`×90，与 `crossset.rows_from_round` 同口径）。
    """
    placements, problems = parse_layout([list(r) for r in rows])
    if problems:
        raise SynthCaptureError("盘面几何问题（%s）：%s" % (bid, problems[0]))
    out: list[CapItem] = []
    for i, p in enumerate(placements):
        row = row_by_id(p.gid)
        is_gem = bool(row) and str(row.get("type") or "") == "Gem"
        out.append(CapItem(uid="%s#%d" % (bid, i), gid=p.gid,
                           identifier=p.identifier, x=p.x, y=p.y, rot=p.rot,
                           occ=p.occ, is_bag=p.is_bag, is_gem=is_gem))
    return out


def craftable_neighbors(item: BoardItem, items: Sequence[BoardItem]
                        ) -> list[BoardItem]:
    """候选邻居 = 4-邻 ∪ touched bags（去重保序；不做 available 过滤）。

    vanilla `getCraftableNeighbors`（Item.gd:5823-5835）另含 socket 宝石与
    `isAvailableForCrafting` 过滤——捕捉面为“候选激活”面，故取几何并集；
    socket 宝石不可见（corpus 无宝石位数据）→ 覆盖缺口（报告 §〇·6）。
    """
    out = list(item.cell_neighbors(list(items)))
    seen = {it.uid for it in out}
    for bag in item.touched_bags(list(items)):
        if bag.uid not in seen:
            out.append(bag)
            seen.add(bag.uid)
    return out


# --------------------------------------------------------------- 激活枚举

@dataclass(frozen=True)
class Activation:
    """一条候选激活（具体实例级；= 一次可能的熔炼）。"""

    key: tuple                                  # recipe_key
    base_uid: str
    base_gid: int
    product_gid: int
    slot_uids: tuple[str, ...]                  # 与 recipe.ingredients 同位
    consumed: tuple[tuple[int, int], ...]       # ((gid,count),...) 升序
    uids: frozenset                              # 参与实例（含催化）
    has_gem_slot: bool

    def to_json(self) -> dict[str, Any]:
        return {"recipe": list(self.key), "base_uid": self.base_uid,
                "base_gid": int(self.base_gid),
                "product_gid": int(self.product_gid),
                "consumed": [[int(g), int(c)] for g, c in self.consumed],
                "has_gem_slot": bool(self.has_gem_slot)}


def _match_slots(recipe: Any, neighbors: Sequence[BoardItem], cap: int
                 ) -> tuple[list[tuple[str, ...]], bool]:
    """成分位 → 邻居实例匹配（互不相同）；返回 (slot_uids 元组列表, capped)。

    同 (非催化 uid 集, 催化 uid 集) 的匹配去重（事件面只关心消耗多重集与
    实例占用）。capped=True 表示超 cap 截断（登记）。
    """
    ings = tuple(recipe.ingredients)
    n = len(ings)
    out: list[tuple[str, ...]] = []
    seen: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    capped = False
    used: list[str] = []
    slot_uids: list[str] = []

    def rec(i: int) -> None:
        nonlocal capped
        if len(out) >= cap:
            capped = True
            return
        if i == n:
            non_cat = tuple(sorted(slot_uids[j] for j in range(n)
                                   if not recipe.catalyst[j]))
            cat = tuple(sorted(slot_uids[j] for j in range(n)
                               if recipe.catalyst[j]))
            sig = (non_cat, cat)
            if sig not in seen:
                seen.add(sig)
                out.append(tuple(slot_uids))
            return
        for nb in neighbors:
            if nb.uid in used:
                continue
            if not recipe.fits(nb.identifier, types_of(nb.identifier)):
                continue
            used.append(nb.uid)
            slot_uids.append(nb.uid)
            rec(i + 1)
            slot_uids.pop()
            used.pop()
            if len(out) >= cap:
                capped = True
                return

    rec(0)
    return out, capped


def activations_of_items(items: Sequence[BoardItem], *,
                         cap_matchings: int = CAP_MATCHINGS,
                         sim_only_recipes: bool = False
                         ) -> tuple[list[Activation], bool]:
    """候选激活（无预算过滤）+ capped 标记。

    sim_only_recipes=True → 只用 `sim.crafting.RECIPES`（来源 1+2，敏感性对照）；
    缺省 = 完整配方图（4 来源，见 `full_recipes`）。
    """
    by_uid = {it.uid: it for it in items}
    acts: list[Activation] = []
    capped = False
    for base in items:
        recs = (recipes_of_base(base.identifier) if sim_only_recipes
                else full_recipes_of_base(base.identifier))
        if not recs:
            continue
        nbs = craftable_neighbors(base, items)
        if not nbs:
            continue
        for recipe in recs:
            matchings, mc = _match_slots(recipe, nbs, cap_matchings)
            capped = capped or mc
            fused = row_by_name(str(recipe.fused))
            if fused is None:
                raise SynthCaptureError("产物名无 CSV 行: %r" % (recipe.fused,))
            for slot_uids in matchings:
                consumed = Counter({int(base.gid): 1})
                has_gem = False
                for j, uid in enumerate(slot_uids):
                    nb = by_uid[uid]
                    if not recipe.catalyst[j]:
                        consumed[int(nb.gid)] += 1
                    if is_gem_identifier(str(recipe.ingredients[j])):
                        has_gem = True
                acts.append(Activation(
                    key=recipe_key(recipe), base_uid=base.uid,
                    base_gid=int(base.gid), product_gid=int(fused["id"]),
                    slot_uids=tuple(slot_uids),
                    consumed=tuple(sorted((int(g), int(c))
                                          for g, c in consumed.items())),
                    uids=frozenset([base.uid] + list(slot_uids)),
                    has_gem_slot=bool(has_gem)))
    return acts, capped


# --------------------------------------------------------------- 解释枚举

def _fits_budget(act: Activation, prod_used: Mapping[int, int],
                 cons_used: Mapping[int, int], added: Mapping[int, int],
                 removed: Mapping[int, int]) -> bool:
    if prod_used.get(act.product_gid, 0) + 1 > int(
            added.get(act.product_gid, 0)):
        return False
    for g, c in act.consumed:
        if cons_used.get(g, 0) + c > int(removed.get(g, 0)):
            return False
    return True


def maximal_explanations(acts: Sequence[Activation],
                         added: Mapping[int, int],
                         removed: Mapping[int, int], *,
                         cap_sets: int = CAP_SETS,
                         cap_nodes: int = CAP_NODES
                         ) -> tuple[list[list[int]], bool, int]:
    """极大解释枚举（集合包装 + 预算）；返回 (解集列表[激活下标], capped, 节点数)。

    极大 = 不能再加入任一候选（实例冲突或预算越界）。解按事件多重集
    （recipe_key + 产物 gid）去重；内部按稳定序处理（确定性）。
    """
    order = sorted(range(len(acts)),
                   key=lambda i: (acts[i].base_uid, acts[i].product_gid,
                                  acts[i].key))
    aa = [acts[i] for i in order]
    n = len(aa)
    sets: list[list[int]] = []
    seen: set[tuple] = set()
    nodes = 0
    capped = False

    def addable(j: int, used_uids: frozenset, pu: Mapping[int, int],
                cu: Mapping[int, int], sel: frozenset) -> bool:
        if j in sel:
            return False
        act = aa[j]
        if used_uids & act.uids:
            return False
        return _fits_budget(act, pu, cu, added, removed)

    def rec(i: int, used_uids: frozenset, pu: Counter, cu: Counter,
            sel: list[int]) -> None:
        nonlocal nodes, capped
        nodes += 1
        if nodes > cap_nodes or len(sets) >= cap_sets:
            capped = True
            return
        if i == n:
            selset = frozenset(sel)
            if any(addable(j, used_uids, pu, cu, selset)
                   for j in range(n)):
                return
            sig = tuple(sorted((aa[j].key, int(aa[j].product_gid))
                               for j in sel))
            if sig not in seen:
                seen.add(sig)
                sets.append([order[j] for j in sel])
            return
        act = aa[i]
        if addable(i, used_uids, pu, cu, frozenset(sel)):
            pu2 = pu + Counter({act.product_gid: 1})
            cu2 = cu + Counter(dict(act.consumed))
            rec(i + 1, used_uids | act.uids, pu2, cu2, sel + [i])
        if not capped:
            rec(i + 1, used_uids, pu, cu, sel)

    rec(0, frozenset(), Counter(), Counter(), [])
    return sets, capped, nodes


def explain_transition(items: Sequence[BoardItem],
                       added: Mapping[str, Any],
                       removed: Mapping[str, Any], *,
                       cap_matchings: int = CAP_MATCHINGS,
                       cap_acts: int = CAP_ACTS, cap_sets: int = CAP_SETS,
                       cap_nodes: int = CAP_NODES,
                       sim_only_recipes: bool = False) -> dict[str, Any]:
    """源盘 + 差分 → 事件解释（unique / ambiguous / none / capped）。"""
    add: Counter = Counter({int(g): int(c) for g, c in (added or {}).items()})
    rem: Counter = Counter({int(g): int(c) for g, c in (removed or {}).items()})
    acts_all, match_capped = activations_of_items(
        list(items), cap_matchings=cap_matchings,
        sim_only_recipes=sim_only_recipes)
    cand: list[Activation] = []
    for act in acts_all:
        if int(add.get(act.product_gid, 0)) <= 0:
            continue
        if int(rem.get(act.base_gid, 0)) <= 0:
            continue
        if any(int(rem.get(g, 0)) < c for g, c in act.consumed):
            continue
        cand.append(act)
    acts_capped = len(cand) > cap_acts
    if acts_capped:
        cand = cand[:cap_acts]
    if not cand:
        # 无候选：不存在任何可解释的合成（空集不算“极大解释”，不记为 unique）
        return {"schema": SCHEMA_EVENT, "status": "none", "n_sets": 0,
                "n_cand": 0, "n_nodes": 0,
                "caps": {"matchings": bool(match_capped),
                         "acts": False, "sets": False},
                "events": [], "n_diff": int(sum(add.values())
                                            + sum(rem.values())),
                "n_explained": 0, "n_other": int(sum(add.values())
                                                  + sum(rem.values())),
                "events_all_sets": []}
    sets, sets_capped, nodes = maximal_explanations(
        cand, add, rem, cap_sets=cap_sets, cap_nodes=cap_nodes)
    capped = bool(match_capped or acts_capped or sets_capped)
    status = ("capped" if capped else
              "none" if not sets else
              "unique" if len(sets) == 1 else "ambiguous")
    events: list[dict[str, Any]] = []
    if status == "unique":
        events = [_event_doc(cand[j]) for j in sets[0]]
    n_explained = 0
    for ev in events:
        n_explained += 1 + sum(int(c) for _g, c in ev["consumed"])
    n_diff = int(sum(add.values()) + sum(rem.values()))
    return {"schema": SCHEMA_EVENT, "status": status, "n_sets": len(sets),
            "n_cand": len(cand), "n_nodes": int(nodes),
            "caps": {"matchings": bool(match_capped),
                     "acts": bool(acts_capped), "sets": bool(sets_capped)},
            "events": events, "n_diff": n_diff,
            "n_explained": int(n_explained),
            "n_other": int(n_diff - n_explained),
            "events_all_sets": (
                [[_event_doc(cand[j]) for j in s] for s in sets[:CAP_SETS]]
                if status == "ambiguous" else [])}


def _event_doc(act: Activation) -> dict[str, Any]:
    base, ings, cats, fused = act.key
    return {"recipe": {"base": base, "ingredients": list(ings),
                       "catalyst": list(cats), "fused": fused},
            "product_gid": int(act.product_gid),
            "base_gid": int(act.base_gid),
            "consumed": [[int(g), int(c)] for g, c in act.consumed],
            "has_gem_slot": bool(act.has_gem_slot),
            "uids": sorted(act.uids)}


# --------------------------------------------------------------- 记账桶

def accounting_product_invisible(items: Sequence[BoardItem],
                                 added: Mapping[int, int],
                                 removed: Mapping[int, int], *,
                                 cap: int = CAP_BUCKET_ROWS
                                 ) -> dict[str, Any]:
    """桶 3：组件在 removed 预算内、几何可行，但产物 ∉ added（只记账）。

    取候选激活（未按产物过滤）中满足「base+非催化成分 ∈ removed 预算」且
    产物不在 added 者；按 (配方, base gid, 产物 gid) 去重。
    """
    acts, capped = activations_of_items(list(items))
    add = Counter({int(k): int(v) for k, v in (added or {}).items()})
    rem = Counter({int(k): int(v) for k, v in (removed or {}).items()})
    seen: set[tuple] = set()
    rows: list[dict[str, Any]] = []
    n = 0
    for act in acts:
        if int(add.get(act.product_gid, 0)) > 0:
            continue
        if int(rem.get(act.base_gid, 0)) <= 0:
            continue
        if any(int(rem.get(g, 0)) < c for g, c in act.consumed):
            continue
        sig = (act.key, int(act.base_gid), int(act.product_gid))
        if sig in seen:
            continue
        seen.add(sig)
        n += 1
        if len(rows) < cap:
            rows.append(_event_doc(act))
    return {"n": int(n), "capped": bool(capped), "rows": rows}


def accounting_gem_gap(added: Mapping[int, int], removed: Mapping[int, int],
                       *, cap: int = CAP_BUCKET_ROWS) -> dict[str, Any]:
    """桶 4：产物 ∈ added、base ∈ removed，但配方缺非催化成分——Gem 型缺失
    记为 gem_gap（插槽宝石不可见）；非 Gem 缺失记为 near_miss（诊断）。

    说明：本桶不做几何/实例校验（诊断面）；只要求 base 在 removed 预算内。
    配方面 = 完整图（含 Toolbox 替代面与护符交叉）。
    """
    gem_rows: list[dict[str, Any]] = []
    near_rows: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    n_gem = n_near = 0
    for g, c in sorted(added.items()):
        if int(c) <= 0:
            continue
        prod = row_by_id(int(g))
        if prod is None:
            continue
        for recipe in full_recipes_of_fused(str(prod["name"])):
            b = row_by_name(str(recipe.base))
            if b is None:
                continue
            bag = Counter({int(k): int(v) for k, v in removed.items()})
            if bag.get(int(b["id"]), 0) <= 0:
                continue
            bag[int(b["id"])] -= 1
            missing: list[str] = []
            for j, name in enumerate(recipe.ingredients):
                if recipe.catalyst[j] or name in _TYPE_SET:
                    continue
                rr = row_by_name(str(name))
                if rr is None:
                    missing.append(str(name))
                    continue
                gid = int(rr["id"])
                if bag.get(gid, 0) > 0:
                    bag[gid] -= 1
                else:
                    missing.append(str(name))
            if not missing:
                continue
            sig = (recipe_key(recipe), int(g))
            if sig in seen:
                continue
            seen.add(sig)
            doc = {"product_gid": int(g), "recipe": list(recipe_key(recipe)),
                   "missing": missing}
            if any(is_gem_identifier(m) for m in missing):
                n_gem += 1
                if len(gem_rows) < cap:
                    gem_rows.append(doc)
            else:
                n_near += 1
                if len(near_rows) < cap:
                    near_rows.append(doc)
    return {"n_gem_gap": int(n_gem), "n_near_miss": int(n_near),
            "gem_rows": gem_rows, "near_rows": near_rows}


# --------------------------------------------------------------- 汇总辅助

def merge_events(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """事件明细行 → 汇总（配方/产物/回合/职业规模）。"""
    by_recipe: Counter = Counter()
    by_product: Counter = Counter()
    by_round: Counter = Counter()
    by_cls: Counter = Counter()
    n_events = 0
    n_rows = 0
    for doc in rows:
        n_rows += 1
        cls = doc.get("cls")
        for ev in doc.get("events") or ():
            n_events += 1
            rc = ev["recipe"]
            by_recipe["%s>%s" % (rc["base"], rc["fused"])] += 1
            by_product[str(ev["product_gid"])] += 1
            by_round[str(int(doc["r"]))] += 1
            if cls is not None:
                by_cls[str(int(cls))] += 1
    return {"n_rows": n_rows, "n_events": n_events,
            "by_recipe": dict(by_recipe.most_common()),
            "by_product": dict(by_product.most_common()),
            "by_round": dict(sorted(by_round.items(),
                                    key=lambda kv: int(kv[0]))),
            "by_class": dict(sorted(by_cls.items(), key=lambda kv: int(kv[0])))}
