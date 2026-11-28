"""sim.generate_craft —— 熔炼产物与五型替换池（S5.1250）。

熔炼产物三处（砸开／进店炸开、Recombobulator、Anvil）与落物替换五型
（Snowman／Hypercube／Lootbox／Amulet Unidentified／Unidentified Skill）。
全部经宿主读环境，产物落点由调用方执行。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .crafting import PINATA
from .run_host import (
    RunHost,
    roll_flip_percent,
    roll_index,
    roll_shuffle,
    roll_span,
)
from .shop_data import (
    AMULET_NAMES,
    AMULET_UNIDENTIFIED,
    UNIDENTIFIED_SKILL,
    sell_price,
)

from .generate_context import ShopEnterContext
from .generate_pool import (
    FILTER_GEMS,
    FILTER_AMULETS,
    FILTER_CRAFTED,
    FILTER_GATED,
    FILTER_OTHER_CLASSES,
    FILTER_ANY_RARITY,
    GenDescriptor,
    ItemPool,
    _gen_descriptor,
    _gen_list,
    _gen_table,
    can_be_generated,
)
from .generate_sites import (
    SITE_EXPLODE_ITEM,
    SITE_EXPLODE_POOL_ORDER,
    SITE_RECOMBOBULATOR_PICK,
    SITE_RECOMBOBULATOR_POOL_ORDER,
)


def explode_pool(host: RunHost, base_name: str) -> list[GenDescriptor]:
    """炸开池（`Items/Piggybank.gd:53-59`）：本轮可生成的全部物品，除基底自身。

    过滤器位只放宽 crafted 宝石与 gated 护符，不限制类型
    （`ItemBook.canBeGenerated(descr, Gems+Amulets)`，`Sheets/ItemBook.gd:1540-1612`）：
    权重门逐件掷骰（阈值权重按已拥有件数衰减）→ transient／Unique／本轮稀有度表／
    职业／crafted 与 gated 两位／Singular 在场逐项过滤。
    """
    return [
        d
        for d in _gen_list()
        if d.name != base_name and can_be_generated(host, d, FILTER_GEMS | FILTER_AMULETS)
    ]


def explode_generate(host: RunHost, base_name: str) -> list[str]:
    """`Piggybank.explode()` 的生成面单源（`Items/Piggybank.gd:47-73`）。

    进店 `explodeRandomly`（`:14-20`）与砸开熔炼 `finishFusing`（`:75-80`）两路
    共用；两路都只在持 Piggy Pinata 时生成（`:52` 的 `hasPinata()` 门），产物逐件
    入储物箱。池序洗牌走 run 流（PD-003，登记 ``explode.pool_order`` 为不可解析
    判决点）；售价按 `getSellPrice=ceil(price*0.5)` 比较（`pool.sellPrice=true`），
    每轮 `setPrice(value)` 收缩 topIndex 后 top-heavy 抽样（90% 取最高半段均匀、
    10% 全池均匀），累计售价扣到 ≤0 即停（`:64-72`）。
    """
    ctx = ShopEnterContext(host, craft=False)
    if not ctx.has_in_inventory(PINATA):
        return []
    pool = explode_pool(host, base_name)
    roll_shuffle(host.rng, pool, site=SITE_EXPLODE_POOL_ORDER)
    pool_obj = ItemPool(pool, host.rng, site=SITE_EXPLODE_ITEM)
    pool_obj.sell_price = True
    pool_obj.sort_items()
    produced: list[str] = []
    value = 7
    guard = 0
    while value > 0 and guard < 50:  # 防御：vanilla 无守卫，池内售价 ≥1 必终止
        guard += 1
        pool_obj.set_price(value)
        desc = pool_obj.get_random_item_top_heavy()
        if desc is None:
            break
        value -= int(sell_price(desc.price))
        ctx.add_to_storage(desc.name)
        produced.append(desc.name)
    return produced


def explode_on_shop_entered(host: RunHost, identifier: str, *, enabled: bool = True) -> None:
    """进店炸开（`Piggybank.explodeRandomly`，`:14-20`）＋尾部移除自身（`:18-19`）。

    非 base／非 bonded 料 ＋ 棋盘有 Piggy Pinata 才掷：掷骰源是 Piñata 描述符的
    shopChance（`Piggybank.gd:6、16`），不是 Piggybank 自身的 shopChance。
    """
    if not enabled:
        return
    ctx = ShopEnterContext(host, craft=False)
    if not ctx.has_in_inventory(PINATA):
        return
    chance = ctx.shop_chance_of(PINATA)
    if not roll_flip_percent(host.rng, chance, site="explode.shop_enter_roll"):
        return
    explode_generate(host, identifier)
    for it in list(host.board.placed_items()):
        if it.identifier == identifier:
            ctx.remove_item(it)


def recombobulator_generate(
    host: RunHost, identifier: str, bond_names: list[str]
) -> dict[str, Any]:
    """Recombobulator.onFusingFinished（`Recombobulator.gd:37-72`）直译。

    bond_names=validBonds 名（价格取生成表 `price`）；返回
    {generated:[名], value:剩余, pool:初池大小}。

    value=bonusvalue+Σ奖励品价格（unstable 再+自身价格）→ excluded=奖励品
    +Unstable Recombobulator → filters：stable=Crafted|Gated|OtherClasses|AnyRarity /
    unstable=Amulets|Crafted|Gems → canBeGenerated 过滤 → shuffle + 价格升序
    （ItemPool.sortItems）→ while value>0：setPrice(value)（topIndex 下移至首个
    ≤value；索引 0 恒保留）→ getRandomItemTopHeavy(0)（flip(0)=false →
    getRandomItem=randi_range(0, topIndex)）→ value-=价 → generateAndStorageItem。
    """
    from .catalog import item_spec

    ctx = ShopEnterContext(host, craft=True)
    table = _gen_table()
    spec = item_spec(identifier)
    value = int(spec.desc_named.get("bonusvalue", 0.0))
    for name in bond_names:
        desc = table.get(name)
        if desc is not None:
            value += int(desc.price)
    stable = identifier.startswith("Stable")
    if not stable:
        value += int(spec.price)
    excluded = set(bond_names) | {"Unstable Recombobulator"}

    stable_filters = FILTER_CRAFTED | FILTER_GATED | FILTER_OTHER_CLASSES | FILTER_ANY_RARITY
    unstable_filters = FILTER_AMULETS | FILTER_CRAFTED | FILTER_GEMS
    filters = stable_filters if stable else unstable_filters
    pool = [d for d in _gen_list() if ctx.can_be_generated(d, filters) and d.name not in excluded]
    roll_shuffle(host.rng, pool, site=SITE_RECOMBOBULATOR_POOL_ORDER)
    pool.sort(key=lambda d: d.price)  # ItemSorter.sortPrice 升序
    top = len(pool) - 1
    generated: list[str] = []
    guard = 0
    while value > 0 and pool:
        guard += 1
        if guard > 200:  # 防退化数据（0 价物）死循环
            break
        while top > 0 and pool[top].price > value:
            top -= 1
        idx = roll_span(host.rng, 0, int(top), site=SITE_RECOMBOBULATOR_PICK)
        desc = pool.pop(idx)
        if idx <= top:
            top -= 1
        value -= int(desc.price)
        ctx.add_to_storage(desc.name)
        generated.append(desc.name)
    return {"generated": generated, "value": value, "pool": len(pool)}


def anvil_generate(host: RunHost) -> list[str]:
    """Game.item_crafted 的生成面（`Items/Exclusive/Anvil.gd:11-15`）。

    棋盘 Anvil 逐个 `placeGeneratedItem(Flame, getAdjacentCells(occupiedCells))`
    ——产物清单按棋盘扫描序给出；落点由 `place_adjacent` 承担。
    """
    out: list[str] = []
    ctx: ShopEnterContext | None = None
    for it in host.board.placed_items():
        if it.identifier != "Anvil":
            continue
        if ctx is None:
            ctx = ShopEnterContext(host, craft=True)
        ctx.place_adjacent("Flame", it)
        out.append("Flame")
    return out


#: Hypercube.replaceWithCubes 的 cube 名表（`ItemBook.hyperCubes:1090-1093`，
#: 序=Chrome Cube／Gold Cube／Plastic Cube／Bismuth Cube）。
HYPER_CUBES: tuple[str, ...] = ("Chrome Cube", "Gold Cube", "Plastic Cube", "Bismuth Cube")
#: Lootbox 开箱金值参数名（`Lootbox.gd:58` value = getP1）。
LOOTBOX_VALUE_PARAM = "gold"


@dataclass(frozen=True)
class ReplacementProducts:
    """替换链产物（落点名与商店侧钩子入参）。

    `products` 是产物名按落点序（棋盘路径逐个试位、储物箱路径逐个入箱）；
    `skill` 是未鉴定技能抽中的技能名（供商店侧 `on_item_identified`）；
    `generated` 是逐件入储物箱的生成堆（Lootbox）。
    """

    products: tuple[str, ...]
    skill: str | None = None
    generated: tuple[str, ...] = ()


def replacement_products(host: RunHost, identifier: str) -> ReplacementProducts:
    """五型替换池的产物面（落点由调用方执行）。

    链序：Snowman → Hypercube → Lootbox → Amulet Unidentified → Unidentified Skill。
    产物池与抽样：
      * Snowman（`Snowman.gd:16-46`）：固定 2 个 Snowball；
      * Hypercube（`Hypercube.gd:17-59`）：固定 4 个 Cube（`HYPER_CUBES` 序）；
      * Lootbox（`Lootbox.gd:20-75`）：池=Gated+Crafted 全候选、`setPrice(value)`
        → `getRandomItem` 逐一扣价直至 value≤0，全部入储物箱；
      * Amulet Unidentified（`AmuletUnidentified.gd:9-36`）：池=amuletNames 9 项；
      * Unidentified Skill（`UnidentifiedSkill.gd:8-40`）：池=入槽时的技能池快照
        （`shop.pick_identified_skill`）。
    """
    if identifier == "Snowman":
        return ReplacementProducts(products=("Snowball", "Snowball"))
    if identifier == "Hypercube":
        return ReplacementProducts(products=tuple(HYPER_CUBES))
    if identifier == "Lootbox":
        return ReplacementProducts(products=(), generated=tuple(_lootbox_products(host)))
    if identifier == AMULET_UNIDENTIFIED:
        names = list(AMULET_NAMES)
        if not names:
            return ReplacementProducts(products=())
        idx = roll_index(host.rng, len(names), site="identify.amulet")
        return ReplacementProducts(products=(names[idx],))
    if identifier == UNIDENTIFIED_SKILL:
        shop = host.shop
        if shop is None:
            raise ValueError("未鉴定技能替换需要 host.shop（技能池面）")
        descr = shop.pick_identified_skill()
        if descr is None:  # 池空（vanilla skillPool.pick_random 亦然）
            return ReplacementProducts(products=())
        return ReplacementProducts(products=(descr.identifier,), skill=descr.identifier)
    return ReplacementProducts(products=())


def _lootbox_products(host: RunHost) -> list[str]:
    """Lootbox 开箱产物（`Lootbox.gd:20-75`）：逐件入储物箱，返回名表。

    池 filters=ItemBook.Filter.Gated+Crafted（`Lootbox.gd:13-14`）；
    `ItemPool.setPrice(value)` → `getRandomItem` → 扣价循环（:58-72）。
    宝藏分支（:44-56）由 `ItemBook.getTreasureCapacity()>0` 门控——v0 宝藏商店面
    未建模（obs treasure_capacity 恒 0，S5.205 口径）。"""
    desc = _gen_descriptor("Lootbox")
    value = float(desc.named.get(LOOTBOX_VALUE_PARAM, 0.0)) if desc else 0.0
    ctx = ShopEnterContext(host, craft=True)
    pool = ItemPool(ctx.gen_pool(FILTER_GATED | FILTER_CRAFTED), host.rng)
    pool.sort_items()
    pool.set_price(value)
    produced: list[str] = []
    guard = 0
    while value > 0 and guard < 200:
        guard += 1
        item_desc = pool.get_random_item()
        if item_desc is None:
            break
        value -= item_desc.price
        pool.set_price(value)
        if ctx.add_to_storage(item_desc.name) is not None:
            produced.append(item_desc.name)
    return produced
