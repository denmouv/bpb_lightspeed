"""sim.roster_value —— S5.339 阵容价值设施（完整阵容逐物品价值求和）。

用户 2026-09-16 口径：「阵容价值需要新的配套设施，通过完整阵容逐个物品价值
相加得到」。本模块=价值口径的**唯一权威实现**（数据面=ItemData_e.csv 的
price 列；阵容面=cache run 逐轮 items/gems 或任意物品集）。

------------------------------ 价值口径（源码锚） ------------------------------

    V(S) = Σ_{item ∈ S}  descriptor.price
         + Σ_{gem ∈ 镶孔(S)} descriptor.price          （vanilla 816 行号）

1. price 装载：`ItemBook.gd:821-824`（table.fillList(item, [...,"price",...])）
   → `ItemDescriptor.price`（ItemDescriptor.gd:54）→ `getPrice()`
   （ItemDescriptor.gd:236-237）→ `Item.getPrice()`（Item.gd:3938-3939）。
   数据源 `data/catalogs/ItemData_e.csv` 第 7 列（表头 price），按 **id 列键控**
   （行序≠gid 序）。
2. 游戏自有「阵容金币价值」显示：`Inventory.countGold()`（Inventory.gd:1047-1051）
   = getItemsAndGems()（物品+已镶孔宝石，Inventory.gd:371-375）逐件
   descriptor.price 求和；BuildHistory 面板 goldValueLabel 直显
   （BuildHistory.gd:264）。= 本模块口径的**游戏等价物**。
3. 游戏自有 run 有效性校验：`RunData.isRoundValid` 的 `inventoryPrice`
   （RunData.gd:403-513）：逐件 item price（:455）+ 镶孔宝石 price（:475），
   与 `goldInRound = getGainedGold(class, r) × GOLD_SUS_FACTOR + 起始物品价`
   （:476-503，factors :309-313）比对：>1.3× → Invalid；>1.0× 或 <0.5× →
   Questionable。本模块 `gold_in_round()/value_bounds()/value_verdict()`
   直译该模型（排行榜 run 均非 Invalid）。
4. 合成/升级物（fused）：`Recipe.fuse`（Utility/Recipe.gd:185-279）以
   `ItemBook.instantiateItem(fusedItem)` 新实例替换 base 物品（含宝石迁移，
   :246-263）→ **产物价=产物 CSV 价**，与 countGold/inventoryPrice 同口径。
   游戏自身的价值预算法=**成分价和**：Recombobulator（Recombobulator.gd:37-72）
   `value = Σ 成分.getPrice() + bonus` → 逐件扣产物价抽满；Lootbox
   （Lootbox.gd:42-59）/PortableAltar（:76-78）/ShinyMantle（:31-58）同为
   Σ price 记账。材料成本口径见 `crafted_pricing="material_min"`（可选估计，
   非游戏面口径）。
5. 折扣/稀有价值边界：商店打折（`ShopOffer.calcPrice/updatePrice`
   ShopOffer.gd:223-269；半价 = `getSalePrice()` = ceil(price×0.5)，
   ItemDescriptor.gd:242-243；sale roll=Shop.rollSale Shop.gd:765-789）是
   **局内报价态**——descriptor.price 不因折扣改变，物品实例不携带「实付价」
   → 阵容价值恒按基础价（折扣买的物品其经济投入会被高估，无法从 cache 反推，
   见报告 §一）。清算价（`getSellPrice` = ceil(price×0.5)；Cog.gd:22 覆写为 0）
   不进阵容价值。
6. 重复/堆叠：每件缓存物品=独立实例，逐件计一次（`count` 仅在明细聚合层）；
   同 gid 多件 → price×count。宝石索引面：`gemIndex`（RunData.serializeRound
   RunDatabase.gd:571-607 serializeRound，:600 空槽哨兵）→ `ItemBook.getGemForIndex`
   —— gemList 顺序 = CSV 行序中 type==Gem 的行（ItemBook.gd:963-966），空
   socket=totalNumGems−1 哨兵（RunDatabase.gd:46）。该映射经本任务实证
   （报告 §二·2：Wisp(idx33) Ranger 富集 78.5% vs 池基 19.6%；runes(idx29-32)
   Berserker 富集 65.9%；5 宝石族 tier 计数单调递减）。

------------------------------ 接口 ------------------------------

- `price_of_gid(gid)` / `price_of_identifier(identifier)` — 单价（硬报错）。
- `gem_gid_of_index(i)` / `gem_index_of_gid(gid)` — 宝石下标 ↔ gid。
- `value_roster(items, ...) -> RosterValue` — 任意物品集（int gid / 名称 /
  cache 物品 dict）→ 总价值 + 明细。
- `value_cache_round(round_data, ...)` / `value_cache_run(run, ...)` —
  `sim.cache_runs.parse_cache(with_gems=True)` 直喂。
- `gold_in_round(r, class_name, loadout=0)` / `value_bounds` / `value_verdict`
  — 游戏自身经济包络（RunData.gd 直译）。
- CLI：`python -m sim.roster_value --cache <runs_steam.cache> [--min-rating 300]
  [--extracted <extracted/Items>] [--out prefix]` → 逐回合价值分布统计 JSON
  （§三 联通校验；见报告 S5.339）。

口径开关（**策略选择，非兼容层**）：
- `include_socketed_gems=True`（默认，含镶孔宝石价；False=物品面下界）；
- `crafted_pricing="product"`（默认，产物 CSV 价，游戏面唯一口径）
  | `"material_min"`（合成物按**最低材料成本**递归估计：Σ 被消耗件（base +
  非催化配料）的基础价，多配方取 min；催化剂不消耗故不计入；恰为估计值——
  产物实际配方不可从阵容反推，见报告 §一）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from layout.item_data_csv import (identifier_of, row_by_id, row_by_name,
                                  rows as _csv_rows)

# ---------------------------------------------------------------------------
# 常量（vanilla 816 RunData.gd:309-313 直译）
# ---------------------------------------------------------------------------
GOLD_SUS_FACTOR1 = 0.9    # round 1
GOLD_SUS_FACTOR2 = 1.1    # round 2-3
GOLD_SUS_FACTOR3 = 1.25   # round 4+
GOLD_LOW_FACTOR = 0.5     # 下限：< 0.5× → Questionable
GOLD_INVALID_FACTOR = 1.3  # 上限：> 1.3× → Invalid

CRAFTED_PRICING_PRODUCT = "product"
CRAFTED_PRICING_MATERIAL_MIN = "material_min"
_CRAFTED_PRICING = (CRAFTED_PRICING_PRODUCT, CRAFTED_PRICING_MATERIAL_MIN)


class UnknownGidError(ValueError):
    """物品/宝石 gid 无 CSV 描述符行（坏条目/未来版本物品）。

    采集链（`tools.fetch_leaderboard --with-value`）必须捕获标记（该 run 的
    `values` 置 None + `unknown_gids` 记账），不得让单条坏数据中断整轮采集
    （S5.425）。`value_roster` 仍硬报错（不静默算 0）——容错面在
    `value_cache_run_or_none`。
    """


# ---------------------------------------------------------------------------
# 价格/宝石表（CSV 权威数据面）
# ---------------------------------------------------------------------------
def price_of_gid(gid: int) -> int:
    """gid → 基础价（ItemDescriptor.price；CSV price 列）。

    未知 gid（不在 0..518）→ ValueError（硬报错，不静默 0）。
    """
    row = row_by_id(int(gid))
    if row is None:
        raise ValueError("gid %r 无 ItemData_e.csv 行（id 0..518）" % (gid,))
    return int(float(row.get("price") or 0))


def price_of_identifier(identifier: str) -> int:
    """identifier（CSV name 列）→ 基础价；未知 → ValueError。"""
    row = row_by_name(identifier)
    if row is None:
        raise ValueError("ItemData 无 identifier: %r" % (identifier,))
    return int(float(row.get("price") or 0))


def gid_of_identifier(identifier: str) -> int:
    """identifier → gid（CSV id 列）；未知 → ValueError。"""
    row = row_by_name(identifier)
    if row is None:
        raise ValueError("ItemData 无 identifier: %r" % (identifier,))
    return int(row["id"])


_GEM_GIDS: tuple[int, ...] | None = None


def _gem_gids() -> tuple[int, ...]:
    """gemList 直译（ItemBook.gd:963-966）：CSV 行序中 type==Gem 的行。"""
    global _GEM_GIDS
    if _GEM_GIDS is None:
        gids = []
        for row in _csv_rows():
            if (row.get("type") or "").strip() == "Gem":
                gids.append(int(row["id"]))
        _GEM_GIDS = tuple(gids)
    return _GEM_GIDS


def gem_count() -> int:
    """ItemBook.getNumGems()（gemList 大小；实测 34）。"""
    return len(_gem_gids())


def binary_ceil(n: int) -> int:
    """BitStream.binaryCeil（Utility/BitStream.gd:8-9）：最小 >= n 的 2 的幂
    （n<=0 → 0；1 → 1；35 → 64）。"""
    n = int(n)
    if n <= 0:
        return 0
    return 1 << (n - 1).bit_length()


def empty_socket_id() -> int:
    """空 socket 哨兵 = totalNumGems-1（RunDatabase.gd:45-46）——34 宝石→63。"""
    return binary_ceil(gem_count() + 1) - 1


def gem_gid_of_index(index: int) -> int:
    """gemIndex → gid（gemList 下标）；越界（含空 socket 哨兵）→ ValueError。"""
    gids = _gem_gids()
    i = int(index)
    if not 0 <= i < len(gids):
        raise ValueError("gemIndex %r 越界（有效 0..%d；空 socket=%d）"
                         % (index, len(gids) - 1, empty_socket_id()))
    return gids[i]


def gem_index_of_gid(gid: int) -> int:
    """gid → gemIndex（非宝石 → ValueError）。"""
    try:
        return _gem_gids().index(int(gid))
    except ValueError:
        raise ValueError("gid %r 不是 CSV type==Gem 行（宝石下标面）" % (gid,)) from None


# ---------------------------------------------------------------------------
# 合成物材料成本（crafted_pricing="material_min" 面；非游戏面口径）
# ---------------------------------------------------------------------------

class _MaterialCycle(Exception):
    """内部：递到自身祖先（该配方材料成本无定义）。"""


def material_min_cost(identifier: str,
                      _memo: dict[str, int] | None = None,
                      _stack: tuple[str, ...] = ()) -> int:
    """合成物最低材料成本（估计口径）。

    = min over recipes_of_fused(identifier) of Σ 被消耗件基础价；
    被消耗件 = base + 非催化剂配料（Recipe.fuse:185-279 getCatalystBonds
    :280-286 / getNonCatalystBonds :287-；催化剂不消耗）；配料本身是合成物 → 递归。
    类型配料（Item.Type 词，如 Fire）若为非催化（**全表 3 例均催化**）→
    硬报错（成本不可定义，不静默记 0）。

    配方环：护符交叉（ItemBook.gd:1152-1163）构成真实环（Magic Collar ↔
    Holy Collar 等）——含环配方按「材料成本无定义」跳过（该支路不可用），
    其余配方照常取 min；全部配方含环 → 硬报错。"""
    try:
        return _material_min_cost(identifier,
                                  {} if _memo is None else _memo, _stack)
    except _MaterialCycle as e:
        raise ValueError("配方环：%s（%s）"
                         % (e.args[0], "->".join(e.args[1]))) from None


def _material_min_cost(identifier: str, memo: dict[str, int],
                       stack: tuple[str, ...]) -> int:
    from .crafting import is_crafted_item, recipes_of_fused

    if identifier in memo:
        return memo[identifier]
    if not is_crafted_item(identifier):
        return price_of_identifier(identifier)
    if identifier in stack:
        raise _MaterialCycle(identifier, stack)
    recipes = recipes_of_fused(identifier)
    if not recipes:
        raise ValueError("合成物 %r 无 originatingRecipes 行" % (identifier,))
    best: int | None = None
    for recipe in recipes:
        cost = 0
        parts = [recipe.base]
        for i, ing in enumerate(recipe.ingredients):
            if recipe.catalyst[i]:
                continue                      # 催化剂不消耗（Recipe.fuse:126-133）
            if recipe.is_type_ingredient(i):
                raise ValueError(
                    "合成物 %r 配方含非催化类型配料 %r——材料成本不可定义"
                    % (identifier, ing))
            parts.append(ing)
        try:
            for part in parts:
                cost += _material_min_cost(part, memo, stack + (identifier,))
        except _MaterialCycle:
            continue                          # 该配方含环 → 支路不可用
        best = cost if best is None else min(best, cost)
    if best is None:
        raise _MaterialCycle(identifier, stack)   # 全部配方含环 → 硬报错
    memo[identifier] = best
    return best


# ---------------------------------------------------------------------------
# 结果数据结构
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class GemValue:
    """镶孔宝石价值条目（socket=槽位序号）。"""

    socket: int
    index: int          # gemIndex（gemList 下标）
    gid: int
    identifier: str
    price: int


@dataclass(frozen=True)
class ItemValue:
    """同 gid 物品聚合明细（count=实例数；gems=各实例镶孔宝石）。"""

    gid: int
    identifier: str
    unit_price: int
    count: int
    gems: tuple[GemValue, ...]

    @property
    def gem_total(self) -> int:
        return sum(g.price for g in self.gems)

    @property
    def total(self) -> int:
        return self.unit_price * self.count + self.gem_total

    def line(self) -> str:
        s = "gid=%-3d x%-2d %-28s unit=%-3d item=%-4d gem=%d" % (
            self.gid, self.count, self.identifier, self.unit_price,
            self.unit_price * self.count, self.gem_total)
        if self.gems:
            s += "  gems=[%s]" % ", ".join(
                "#%d:%s(%d)" % (g.socket, g.identifier, g.price)
                for g in self.gems)
        return s


@dataclass(frozen=True)
class RosterValue:
    """阵容价值结果（total = item_total + gem_total）。"""

    total: int
    item_total: int
    gem_total: int
    item_count: int          # 物品实例数（不含宝石）
    gem_instances: int       # 镶孔宝石实例数
    items: tuple[ItemValue, ...]
    crafted_pricing: str
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "item_total": self.item_total,
            "gem_total": self.gem_total,
            "item_count": self.item_count,
            "gem_instances": self.gem_instances,
            "crafted_pricing": self.crafted_pricing,
            "notes": list(self.notes),
            "items": [
                {
                    "gid": it.gid,
                    "identifier": it.identifier,
                    "unit_price": it.unit_price,
                    "count": it.count,
                    "item_total": it.unit_price * it.count,
                    "gem_total": it.gem_total,
                    "total": it.total,
                    "gems": [
                        {"socket": g.socket, "index": g.index, "gid": g.gid,
                         "identifier": g.identifier, "price": g.price}
                        for g in it.gems],
                }
                for it in self.items],
        }

    def lines(self) -> list[str]:
        out = ["total=%d (item=%d + gem=%d; items=%d gems=%d)"
               % (self.total, self.item_total, self.gem_total,
                  self.item_count, self.gem_instances)]
        out.extend("  " + it.line() for it in self.items)
        out.extend("  note: " + n for n in self.notes)
        return out


# ---------------------------------------------------------------------------
# 阵容价值（核心）
# ---------------------------------------------------------------------------
def _entry_gid(entry: Any) -> int:
    if isinstance(entry, bool):
        raise TypeError("物品条目不能是 bool（gid/名称/Mapping）")
    if isinstance(entry, int):
        return entry
    if isinstance(entry, str):
        return gid_of_identifier(entry)
    if isinstance(entry, Mapping):
        if entry.get("gid") is not None:
            return int(entry["gid"])
        for key in ("identifier", "name"):
            if entry.get(key):
                return gid_of_identifier(str(entry[key]))
        raise ValueError("物品 dict 缺 gid/identifier/name 键: %r" % (entry,))
    raise TypeError("物品条目类型不支持: %r" % (entry,))


def _entry_gem_indices(entry: Any) -> list[Any]:
    """cache 物品 dict 的镶孔宝石下标（"g"；S5.175 面）；非 dict → 无宝石。"""
    if not isinstance(entry, Mapping):
        return []
    for key in ("g", "gems"):
        if key in entry:
            val = entry[key]
            return [] if val is None else list(val)
    return []


def value_roster(items: Iterable[Any], *,
                 include_socketed_gems: bool = True,
                 crafted_pricing: str = CRAFTED_PRICING_PRODUCT
                 ) -> RosterValue:
    """物品集 → RosterValue（总价值 + 明细）。

    items 元素（逐件）：
      - int gid（0..518）；或 identifier 字符串；
      - cache_runs 物品 dict：{"gid": int, "g": [gemIndex|None|空 socket 哨兵,
        ...]}（g 缺省=无宝石信息——缓存轮须 `with_gems=True` 解析才含宝石，
        否则宝石面缺失，值为物品面下界）；
      - 任意 Mapping：{"gid"|"identifier"|"name": ..., "gems"|"g": [...]}。
    未知 gid/identifier、越界 gemIndex → ValueError（硬报错，不静默）。
    """
    if crafted_pricing not in _CRAFTED_PRICING:
        raise ValueError("crafted_pricing 须 ∈ %r，得到 %r"
                         % (_CRAFTED_PRICING, crafted_pricing))
    empty = empty_socket_id()
    agg: dict[int, dict[str, Any]] = {}
    rows: dict[int, Mapping[str, str]] = {}
    order: list[int] = []
    for entry in items:
        gid = _entry_gid(entry)
        row = row_by_id(gid)
        if row is None:
            raise UnknownGidError(
                "gid %r 无 ItemData_e.csv 行（id 0..518）" % (gid,))
        rows[gid] = row
        if gid not in agg:
            order.append(gid)
            agg[gid] = {"count": 0, "gems": []}
        agg[gid]["count"] += 1
        if not include_socketed_gems:
            continue
        for socket, raw in enumerate(_entry_gem_indices(entry)):
            if raw is None:
                continue                      # 空槽（None 记号）
            idx = int(raw)
            if idx == empty:
                continue                      # 空 socket 哨兵（RunDatabase.gd:45-46）
            ggid = gem_gid_of_index(idx)      # 越界 → ValueError
            agg[gid]["gems"].append((socket, idx, ggid))
    out: list[ItemValue] = []
    item_total = gem_total = 0
    n_items = n_gems = 0
    notes: list[str] = []
    for gid in order:
        row = rows[gid]
        identifier = str(row["name"])
        price = (material_min_cost(identifier)
                 if crafted_pricing == CRAFTED_PRICING_MATERIAL_MIN
                 else int(float(row.get("price") or 0)))
        gems = []
        for socket, idx, ggid in agg[gid]["gems"]:
            gems.append(GemValue(socket=socket, index=idx, gid=ggid,
                                 identifier=identifier_of(ggid),
                                 price=price_of_gid(ggid)))
        iv = ItemValue(gid=gid, identifier=identifier, unit_price=price,
                       count=agg[gid]["count"], gems=tuple(gems))
        out.append(iv)
        item_total += iv.unit_price * iv.count
        gem_total += iv.gem_total
        n_items += iv.count
        n_gems += len(iv.gems)
    out.sort(key=lambda x: (-x.total, x.gid))
    if crafted_pricing == CRAFTED_PRICING_MATERIAL_MIN:
        notes.append("crafted_pricing=material_min：合成物按最低材料成本递归"
                     "估计（多配方取 min；催化剂不消耗不计入）——产物实际"
                     "配方不可从阵容反推，非游戏面口径")
    if not include_socketed_gems:
        notes.append("include_socketed_gems=False：仅物品面（不含镶孔宝石价）")
    return RosterValue(total=item_total + gem_total, item_total=item_total,
                       gem_total=gem_total, item_count=n_items,
                       gem_instances=n_gems, items=tuple(out),
                       crafted_pricing=crafted_pricing,
                       notes=tuple(notes))


def value_cache_round(round_data: Mapping[str, Any], **kw: Any) -> RosterValue:
    """cache 轮 dict（parse_cache 输出，with_gems=True）→ RosterValue。"""
    items = round_data.get("items")
    return value_roster(items if items is not None else [], **kw)


def value_cache_run(run: Mapping[str, Any], **kw: Any) -> list[RosterValue]:
    """cache run dict → 逐轮 RosterValue（索引=轮次-1；缺轮跳过）。"""
    rounds = run.get("rounds")
    return [value_cache_round(rd, **kw) for rd in (rounds or [])]


def value_cache_run_or_none(run: Mapping[str, Any], **kw: Any
                            ) -> tuple[list[int] | None, str | None]:
    """cache run → (逐轮价值, 错误文本)：容错面，供采集链逐 run 调用。

    任一轮含未知 gid（>518 / 新版本物品）或越界宝石索引 → `(None, 原因)`，
    不抛异常：采集面把该 run 的 `values` 置 None 并显式记账（S5.425），
    其余 run 正常估值——单条坏数据不得中断整轮采集。
    """
    try:
        return [rv.total for rv in value_cache_run(run, **kw)], None
    except ValueError as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


# ---------------------------------------------------------------------------
# 游戏经济包络（RunData.gd:476-513 直译；排行榜 run 校验模型）
# ---------------------------------------------------------------------------
_CLASS_ORDER = ("Ranger", "Reaper", "Berserker", "Pyromancer", "Mage",
                "Adventurer", "Engineer")


def class_name_of_index(class_index: int) -> str:
    """Games.Classes_Full 序号 → 职业名（Game.gd 顺序；越界 → ValueError）。"""
    i = int(class_index)
    if not 0 <= i < len(_CLASS_ORDER):
        raise ValueError("职业序号越界: %r" % (class_index,))
    return _CLASS_ORDER[i]


def start_inventory_price(class_name: str, loadout: int = 0) -> int:
    """Game.getStartInventoryPrice（Game.gd:978-982）：起始物品 price 和。"""
    from .classes_data import starting_items
    return sum(price_of_identifier(name) for name, *_ in
               starting_items(class_name, loadout))


def gold_in_round(round_num: int, *, class_name: str = "Reaper",
                  loadout: int = 0) -> float:
    """RunData.gd:476-503 goldInRound 直译。

    = getGainedGold(class, r)（classResources.gold + Σ_{1..r} getGoldGain，
    Game.gd:910-916）× GOLD_SUS_FACTOR（r1=0.9 / r2-3=1.1 / r4+=1.25）
    + getStartInventoryPrice(class, loadout)。

    loadout 默认 0：缓存 run 经 RunData.fromSerialized 装载（RunData.gd:43-65）
    **不恢复 loadout**（serialize 的 10 字段无 loadout）→ 游戏侧缓存校验恒用
    loadout=0，故包络复算取 loadout=0 与游戏一致。
    """
    from .run_rules import get_gold_gain
    from .classes_data import base_stats

    _health, _stamina, class_gold = base_stats(class_name)
    total = float(class_gold)
    for r in range(1, int(round_num) + 1):
        total += get_gold_gain(r)
    if round_num == 1:
        total *= GOLD_SUS_FACTOR1
    elif round_num <= 3:
        total *= GOLD_SUS_FACTOR2
    else:
        total *= GOLD_SUS_FACTOR3
    total += start_inventory_price(class_name, loadout)
    return total


def value_bounds(round_num: int, *, class_name: str = "Reaper",
                 loadout: int = 0) -> tuple[float, float, float]:
    """(lower, mid, upper) = (0.5×, 1.0×, 1.3×) goldInRound（RunData.gd:498-499）。"""
    g = gold_in_round(round_num, class_name=class_name, loadout=loadout)
    return (g * GOLD_LOW_FACTOR, g, g * GOLD_INVALID_FACTOR)


def value_verdict(value: float, round_num: int, *, class_name: str = "Reaper",
                  loadout: int = 0) -> str:
    """游戏有效性判定词（RunData.gd:505-513）：invalid / questionable / ok。"""
    lower, mid, upper = value_bounds(round_num, class_name=class_name,
                                     loadout=loadout)
    if value > upper:
        return "invalid"
    if value > mid or value < lower:
        return "questionable"
    return "ok"


# ---------------------------------------------------------------------------
# CLI：逐回合价值分布统计（§三 联通校验；可复现命令见报告 S5.339）
# ---------------------------------------------------------------------------
def _percentile(sorted_vals: list[float], q: float) -> float | None:
    """线性插值分位（numpy 默认口径；空 → None）。"""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _stats(vals: list[float]) -> dict[str, Any]:
    s = sorted(vals)
    n = len(s)
    if n == 0:
        mean = sd = None
    else:
        mean = sum(s) / n
        sd = (math.sqrt(sum((v - mean) ** 2 for v in s) / n) if n > 1
              else 0.0)
    return {
        "n": n,
        "mean": mean,
        "sd": sd,
        "min": s[0] if n else None,
        "p10": _percentile(s, 0.10),
        "p25": _percentile(s, 0.25),
        "p50": _percentile(s, 0.50),
        "p75": _percentile(s, 0.75),
        "p90": _percentile(s, 0.90),
        "max": s[-1] if n else None,
    }


def _hash_file(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_sockets(csv_path: str, extracted: str | None) -> dict[int, int]:
    from .cache_runs import load_num_sockets
    if extracted:
        return dict(load_num_sockets(csv_path, extracted))
    from .l3_selfplay import socket_counts
    table = dict(socket_counts())
    if not table:
        raise ValueError(
            "socket 表不可用（未传 --extracted 且自动加载为空）——含 socket "
            "物品的轮位流会错位，拒绝静默降级；请传 --extracted <extracted/Items>")
    return table


def collect_stats(runs: list[dict[str, Any]], *, min_rating: float = 0.0,
                  material: bool = False) -> dict[str, Any]:
    """cache run 列表 → 逐回合价值分布（+ 游戏包络比对 + 职业中位数矩阵）。

    ratio = value / gold_in_round(r, run.class)（loadout=0=游戏缓存校验口径）。
    problems>0 的 run 整条跳过（parse_cache 只保留解码成功轮 → 轮号会前移，
    无法定位真实轮次；跳过数 `n_runs_problems_skipped` 记账，不静默）。
    gid 无描述符行/宝石索引越界（坏条目）→ 整 run 跳过（`n_runs_value_errors`
    记账；S5.425），不中断整轮统计。
    """
    pricing = (CRAFTED_PRICING_MATERIAL_MIN if material
               else CRAFTED_PRICING_PRODUCT)
    rounds: dict[int, dict[str, Any]] = {}
    cls_matrix: dict[str, dict[int, list[int]]] = {
        c: {} for c in _CLASS_ORDER}
    n_runs = n_rounds = n_skipped = n_value_errors = 0
    for run in runs:
        if float(run.get("rating", 0.0)) < min_rating:
            continue
        if int(run.get("problems", 0)) > 0:
            n_skipped += 1
            continue
        try:
            rvs = [(i + 1, value_cache_round(rd, crafted_pricing=pricing))
                   for i, rd in enumerate(run.get("rounds") or [])]
        except ValueError:   # S5.425：gid 无描述符行/宝石索引越界 → 整 run 跳过
            n_value_errors += 1
            continue
        n_runs += 1
        ci = int(run.get("class", -1))
        cname = _CLASS_ORDER[ci] if 0 <= ci < len(_CLASS_ORDER) else None
        for r, rv in rvs:
            n_rounds += 1
            slot = rounds.setdefault(r, {
                "values": [], "items": [], "gem_values": [],
                "ratios": [], "n_low": 0, "n_high": 0, "n_invalid": 0})
            slot["values"].append(rv.total)
            slot["items"].append(rv.item_count)
            slot["gem_values"].append(rv.gem_total)
            if cname is not None:
                g = gold_in_round(r, class_name=cname)
                ratio = rv.total / g
                slot["ratios"].append(ratio)
                verdict = value_verdict(rv.total, r, class_name=cname)
                if verdict == "invalid":
                    slot["n_invalid"] += 1
                elif verdict == "questionable":
                    if ratio > 1.0:
                        slot["n_high"] += 1
                    else:
                        slot["n_low"] += 1
                cls_matrix[cname].setdefault(r, []).append(rv.total)
    out_rounds = []
    for r in sorted(rounds):
        slot = rounds[r]
        st = _stats([float(v) for v in slot["values"]])
        ist = _stats([float(v) for v in slot["items"]])
        gemst = _stats([float(v) for v in slot["gem_values"]])
        rat = _stats([float(v) for v in slot["ratios"]])
        out_rounds.append({
            "round": r,
            **{("value_" + k if k != "n" else "n_runs"): v
               for k, v in st.items()},
            "item_count_mean": ist["mean"],
            "gem_value_mean": gemst["mean"],
            "ratio_mean": rat["mean"],
            "ratio_p50": rat["p50"],
            "ratio_p90": rat["p90"],
            "ratio_max": rat["max"],
            "n_ratio": rat["n"],
            "n_questionable_low": slot["n_low"],
            "n_questionable_high": slot["n_high"],
            "n_invalid_high": slot["n_invalid"],
        })
    matrix = {}
    for cname, by_round in cls_matrix.items():
        row = {}
        for r, vals in sorted(by_round.items()):
            st = _stats([float(v) for v in vals])
            row[str(r)] = {"n": st["n"], "median": st["p50"],
                           "p25": st["p25"], "p75": st["p75"]}
        matrix[cname] = row
    return {
        "n_runs": n_runs,
        "n_runs_problems_skipped": n_skipped,
        "n_runs_value_errors": n_value_errors,
        "n_rounds": n_rounds,
        "min_rating": min_rating,
        "crafted_pricing": pricing,
        "rounds": out_rounds,
        "class_matrix": matrix,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI：cache → 逐回合阵容价值分布 JSON。

    python -m sim.roster_value --cache <runs_steam.cache> [--min-rating 300]
        [--extracted <extracted/Items>] [--max-runs N] [--material]
        [--out <前缀>]     # 产出 <前缀>.value_stats.json；缺省 → stdout 摘要
    """
    import argparse
    import json as _json

    from layout.item_data_csv import CSV_PATH

    ap = argparse.ArgumentParser(prog="roster_value")
    ap.add_argument("--cache", required=True)
    ap.add_argument("--csv", default=str(CSV_PATH))
    ap.add_argument("--extracted", default=None)
    ap.add_argument("--min-rating", type=float, default=0.0)
    ap.add_argument("--max-runs", type=int, default=None)
    ap.add_argument("--material", action="store_true",
                    help="crafted_pricing=material_min 变体口径")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(list(argv) if argv is not None else None)

    from .cache_runs import (PD_BITS_DEFAULT, ceil_log2, load_gem_count,
                             load_pd_bits, parse_cache)

    n_sock = _resolve_sockets(args.csv, args.extracted)
    gem_bits = ceil_log2(load_gem_count(args.csv) + 1)
    if gem_bits != ceil_log2(gem_count() + 1):
        raise ValueError("CSV 宝石行数与 cache 位宽口径不一致（%d vs %d）"
                         % (load_gem_count(args.csv), gem_count()))
    pd_bits = (load_pd_bits(args.csv, args.extracted) if args.extracted
               else dict(PD_BITS_DEFAULT))
    runs = parse_cache(args.cache, num_sockets=n_sock, gem_bits=gem_bits,
                       pd_bits=pd_bits, max_runs=args.max_runs,
                       with_gems=True)
    stats = collect_stats(runs, min_rating=args.min_rating,
                          material=args.material)
    stats["meta"] = {
        "cache": args.cache,
        "cache_sha256": _hash_file(args.cache),
        "runs_parsed": len(runs),
        "rounds_total": sum(len(r.get("rounds") or []) for r in runs),
        "problems_total": sum(int(r.get("problems", 0)) for r in runs),
        "gem_count": gem_count(),
        "empty_socket_id": empty_socket_id(),
        "socket_items": sum(1 for v in n_sock.values() if v),
    }
    if args.out:
        with open(args.out + ".value_stats.json", "w", encoding="utf-8") as f:
            _json.dump(stats, f, indent=1, ensure_ascii=False)
    print("runs=%d rounds=%d (cache=%s)"
          % (stats["n_runs"], stats["n_rounds"], args.cache))
    if stats["n_runs_problems_skipped"]:
        print("skipped runs with decode problems: %d"
              % stats["n_runs_problems_skipped"])
    print(" r |    n |   mean |    p25 | median |    p75 |  p90 |"
          " items |  ratio(p50/p90/max) | low/high/inv")
    for row in stats["rounds"]:
        print("%2d | %4d | %6.1f | %6.1f | %6.1f | %6.1f | %4.0f |"
              " %5.2f  | %.2f/%.2f/%.2f | %d/%d/%d"
              % (row["round"], row["n_runs"], row["value_mean"],
                 row["value_p25"], row["value_p50"], row["value_p75"],
                 row["value_p90"], row["item_count_mean"] or 0.0,
                 row["ratio_p50"] or 0.0, row["ratio_p90"] or 0.0,
                 row["ratio_max"] or 0.0, row["n_questionable_low"],
                 row["n_questionable_high"], row["n_invalid_high"]))
    if args.out:
        print("wrote %s.value_stats.json" % args.out)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
