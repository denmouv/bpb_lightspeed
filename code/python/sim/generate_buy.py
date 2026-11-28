"""sim.generate_buy —— 买后生成面（S5.1250）。

G9 物品生成（`ItemBook.gd:415-422` 四条覆写者）与 G1 八链槽替换
（`Core/Shop.gd:836-925`）。读宿主与商店状态机，写面只有「产物入储物箱」。
"""

from __future__ import annotations

from typing import Any

from .run_host import RunHost, host_round, roll_flip, roll_index, roll_weighted
from .shop_data import (
    AMULET_OF_FEASTING,
    ARCANE_INTELLECT,
    BATTERY,
    BOOKS,
    COIL,
    DECK_OF_CARDS,
    KING_OF_THE_BLING,
    ON_BOUGHT_GENERATORS,
    PUZZLE_BADGE,
    PUZZLE_BAGS,
    PUZZLEBOX,
    RESTOCK_ITEMS,
    SCROLLS,
    SEWING_CASE,
    TWINE,
    OnBoughtResult,
    ShopItem,
    counter_key,
    rarity_odds_for_round,
)
from . import chance as chance_probe

from .generate_pool import owned_scan_of


def on_bought_products(host: RunHost, item: ShopItem, gold: int | None) -> OnBoughtResult:
    """G9 onBought 物品生成（`ItemBook.gd:415-422` 四条覆写者）。

    产物经 `generateAndStorageItem` 入储物箱；金门控（Chess Board 的 `gold` 参数）
    在扣价后判定，不足则该条整块跳过。`gold=None`=无玩家金币上下文（dev 测试）。
    """
    rule = ON_BOUGHT_GENERATORS.get(item.identifier)
    if rule is None:
        return OnBoughtResult()
    gold_spent = 0
    if rule.gold_param:
        cost = int(item.p(rule.gold_param))
        if gold is None or gold < cost:
            return OnBoughtResult()
        gold_spent = cost
    names: list[str] = []
    if rule.gem_rarity >= 0:
        pool = host.shop.pool.gems_for_rarity[rule.gem_rarity]
        if pool:
            names.append(
                pool[roll_index(host.rng, len(pool), site="shop.on_bought.gem")].identifier
            )
    for ident in rule.items:
        if host.shop.pool.by_name(ident) is not None:
            names.append(ident)
    for ident in names:
        host.board.add_item(ident, 0, 0, 0, to_storage=True)
    return OnBoughtResult(tuple(names), gold_spent)


def replace_descriptor(host: RunHost, item: ShopItem | None) -> ShopItem | None:
    """Shop.onItemBought 非选一分支八链（`Core/Shop.gd:855-925`）。

    链序（elif，首中即止）：Deck of Cards → Food → Bag → Twine → Spell(scrolls) →
    Book → Coil → Accessory。RNG 消费序同源码：rarity=getRandomRarity(
    getRarityOddsForCurRound) → 链内掷骰（rollShopChance／chanceAcc／pick_random／
    WeightedBag）→ 返回。
    """
    if item is None:
        return None
    shop = host.shop
    if shop is None:
        raise ValueError("replace_descriptor 需要 host.shop（商店槽替换面读商店池）")
    shop._refresh_owned_cache()
    odds = rarity_odds_for_round(host_round(host))
    # 1) Deck of Cards → getGatedDescriptor(cardRarity)（无条件）
    if item.identifier == DECK_OF_CARDS:
        return shop._gated_descriptor(item, shop._roll_rarity(odds), 0)
    # 2) Food → 持 Amulet of Feasting → getFoodOfRarity(rarity)
    if item.has_type("Food"):
        src = _first_inventory(shop, (AMULET_OF_FEASTING,))
        if src is not None:
            return _food_of_rarity(host, shop, shop._roll_rarity(odds))
        return None
    # 3) Bag → 持 Puzzlebox（先）/Puzzle Badge → rollShopChance
    if item.has_type("Bag"):
        src = _first_inventory(shop, (PUZZLEBOX, PUZZLE_BADGE))
        if src is not None and _roll_shop_chance(host, src):
            rarity = shop._roll_rarity(odds)
            return shop.pool.by_name(PUZZLE_BAGS[min(rarity, 4)])
        return None
    # 4) Twine → 持 Sewing Case（先）/Twine Badge → rollShopChance → 新 Twine
    if item.identifier == TWINE:
        src = _first_inventory(shop, (SEWING_CASE, "Twine Badge"))
        if src is not None and _roll_shop_chance(host, src):
            return shop.pool.by_name(TWINE)
        return None
    # 5) Spell scroll → 持 Arcane Intellect → rollShopChance → 随机卷轴
    if item.has_type("Spell") and item.identifier in SCROLLS:
        src = _first_inventory(shop, (ARCANE_INTELLECT,))
        if src is not None and _roll_shop_chance(host, src):
            names = list(SCROLLS)
            return shop.pool.by_name(
                names[roll_index(host.rng, len(names), site="shop.scroll_pick")]
            )
        return None
    # 6) Book → 持 Arcane Intellect → rollShopChance(getP("bookchance")) → 随机书
    if item.has_type("Book"):
        src = _first_inventory(shop, (ARCANE_INTELLECT,))
        if src is not None and _roll_shop_chance(host, src, src.p("bookchance")):
            names = list(BOOKS)
            return shop.pool.by_name(names[roll_index(host.rng, len(names), site="shop.book_pick")])
        return None
    # 7) Coil → Battery（无条件）
    if item.identifier == COIL:
        return shop.pool.by_name(BATTERY)
    # 8) Accessory → 持 King of the Bling → rollShopChance（覆写：chanceAcc 保底）
    #    → getRestockItem（WeightedBag）
    if item.has_type("Accessory"):
        src = _first_inventory(shop, (KING_OF_THE_BLING,))
        if src is not None and _roll_king_shop_chance(host, shop, src):
            names = [n for n, _w in RESTOCK_ITEMS]
            weights = [w for _n, w in RESTOCK_ITEMS]
            return shop.pool.by_name(
                names[roll_weighted(host.rng, weights, site="shop.restock_pick")]
            )
    return None


def _first_inventory(shop: Any, identifiers: tuple[str, ...]) -> ShopItem | None:
    """getItemsInInventoryOfType(...)[0]（ItemBook.gd:272-282）：按偏好序取首个
    持有（棋盘 PlayerInventory/Socket）描述符。"""
    for ident in identifiers:
        if shop._has_owned(ident, inventory_only=True):
            return shop.pool.by_name(ident)
    return None


def _food_of_rarity(host: RunHost, shop: Any, rarity: int) -> ShopItem | None:
    """ItemBook.getFoodOfRarity（1422-1429）：Epic → ±1 flip，再
    pickRandomElement(foodsForRarity[rarity])。"""
    if rarity == 2:
        rarity += 1 if roll_flip(host.rng, 0.5, site="shop.food_rarity_up") else -1
    pool = shop.pool.foods_by_rarity[min(max(rarity, 0), 5)]
    if not pool:
        return None
    return pool[roll_index(host.rng, len(pool), site="shop.food_pick")]


def _roll_shop_chance(host: RunHost, src: ShopItem, chance: float | None = None) -> bool:
    """Item.rollShopChance（Item.gd:4397-4398）：chanceRng.rollPercent(shopChance)。

    sim 用主 rng.flip 近似（同 gate_item_roll 口径）。"""
    value = src.shop_chance if chance is None else chance
    return roll_flip(host.rng, value / 100.0, site="shop.roll_shop_chance")


def _roll_king_shop_chance(host: RunHost, shop: Any, src: ShopItem) -> bool:
    """KingoftheBling.rollShopChance 覆写（73-84）：先 chanceAcc>
    randf_range(85,125) 保底，否则 rollShopChance(shopChance) 并
    chanceAcc += shopChance。"""
    key = counter_key("kingChanceAcc", src.identifier)
    acc = float(shop.chance_accumulators.get(key, 0.0))
    u = host.rng.gen.randf_range(85.0, 125.0)
    # 保底判决：acc > U(85,125) 的概率＝(acc−85)/40（钳到 [0,1]）
    floor_hit = chance_probe.site_bernoulli(
        "shop.king_floor", min(1.0, max(0.0, (acc - 85.0) / 40.0)), acc > u
    )
    if floor_hit:
        shop.chance_accumulators[key] = 0.0
        return True
    if _roll_shop_chance(host, src):
        shop.chance_accumulators[key] = 0.0
        return True
    shop.chance_accumulators[key] = acc + src.shop_chance
    return False
