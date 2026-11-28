"""sim.generate_trade —— 交易生成面（S5.1250）。

startTrade 的 want 池（含洗牌）、give 池（`canBeGenerated` 的 filters=112 变体）、
环展示三掷（`ChestnutTrade.gd:118-122`）。状态机与接受语义留在 `sim/trade.py`。
"""

from __future__ import annotations

from collections import Counter

from layout.item_data_csv import rows as csv_rows

from .crafting import class_avail_recipes_of_fused, recipes_of_fused
from .run_host import RunHost, roll_flip, roll_index, roll_shuffle
from .shop_data import (
    AMULET_NAMES,
    _NEUTRAL_CLASSES,
    ShopItem,
    ShopPool,
    cur_shop_classes,
    rarity_odds_for_round,
)

from .generate_pool import SPIRIT_COMPANIONS, TRADE_EXCLUDES, UNIQUE_RARITY
from .generate_sites import (
    SITE_TRADE_GIVE_PICK,
    SITE_TRADE_WANT_ORDER,
)


def trade_owned_entries(host: RunHost) -> list[str]:
    """getOwnedItems（`ItemBook.gd:220-228`）展开面：棋盘+storage 条目
    + 各条目 socket 宝石（getItemsAndGems，`Inventory.gd:371-375`）；
    dragged 面（Game.draggedItem）sim 无拖拽态。"""
    out: list[str] = []
    for it in host.board.items:
        out.append(it.identifier)
        out.extend(getattr(it, "gems", []) or [])
    return out


def trade_want_candidates(host: RunHost) -> list[str]:
    """startTrade want 池（`ChestnutTrade.gd:66-78`）。

    过滤：rarity != Unique、非背包类物品、非 chessboard/deckOfCards；
    filterDuplicates 按 descriptor 去重（保首现序）。
    """
    shop = host.shop
    pool = shop.pool if shop is not None else None
    out: list[str] = []
    seen: set[str] = set()
    for name in trade_owned_entries(host):
        if name in seen:
            continue
        item = pool.by_name(name) if pool is not None else None
        if item is None:
            continue
        if item.rarity == UNIQUE_RARITY:
            continue
        if item.is_bag:
            continue
        if name in TRADE_EXCLUDES:
            continue
        seen.add(name)
        out.append(name)
    return out


def trade_want_order(host: RunHost) -> list[str]:
    """startTrade 的 want 池顺序（`ChestnutTrade.gd:71` `shuffle()`）。

    池序洗牌不可解析（PD-003·5）：同流位置可复现、分布同源，逐点登记
    ``trade.want_pool_order``。"""
    wants = trade_want_candidates(host)
    roll_shuffle(host.rng, wants, site=SITE_TRADE_WANT_ORDER)
    return wants


def trade_give_pool(host: RunHost, pool: ShopPool, round_num: int) -> list[ShopItem]:
    """startTrade give 池（`ChestnutTrade.gd:80-94` + canBeGenerated）。

    遍历 ItemBook.items.values()（=pool._by_name，CSV 行序）；
    filters=Gems|Amulets|Crafted；`itemPool.sortItems()` 按 price 升序
    （ItemPool.gd ItemSorter.sortPrice）。
    """
    counter = trade_item_counter(host)
    on_screen = trade_on_screen_names(host)
    stashed = trade_stashed_names(host)
    odds = rarity_odds_for_round(round_num)
    out: list[ShopItem] = []
    for item in pool._by_name.values():
        if trade_can_be_generated(host, pool, item, odds, counter, on_screen, stashed):
            out.append(item)
    out.sort(key=lambda x: (x.price, x.identifier))
    return out


def trade_can_be_generated(
    host: RunHost,
    pool: ShopPool,
    item: ShopItem,
    odds: tuple[float, ...],
    counter: Counter,
    on_screen: set[str],
    stashed: set[str],
) -> bool:
    """canBeGenerated（`ItemBook.gd:1526-1616`），filters=112（Gems|Amulets|Crafted）。

    顺序同源码（RNG 消费序=weight flip 位置）：weight → transient → Unique →
    rarityOdds → 职业可用 → （Crafted 分支跳过）→ gated（非护身符未持 gate 排除）→
    Singular 在屏/暂存 → spirit companion。
    """
    weight = _trade_threshold_weight(item, counter)
    if weight < 1.0 and not roll_flip(host.rng, weight, site="trade.weight_gate"):
        return False
    if "Transient" in item.tags:
        return False
    if item.rarity == UNIQUE_RARITY:
        return False
    if item.rarity < len(odds) and odds[item.rarity] <= 0:
        return False
    if not trade_available_for_classes(host, pool, item):
        return False
    # filters&Filter.Crafted → crafted 物品不排除（ItemBook.gd:1580-1587）
    if item.gate_item and not trade_is_owned(host, item.gate_item):
        if item.identifier not in AMULET_NAMES:
            return False
        # filters&Filter.Amulets → 护身符放行（ItemBook.gd:1589-1597）
    if "Singular" in item.tags and (item.identifier in on_screen or item.identifier in stashed):
        return False
    if item.identifier in SPIRIT_COMPANIONS and not trade_can_have_more_companions(host, on_screen):
        return False
    return True


def trade_item_counter(host: RunHost) -> Counter:
    """countItems（`ItemBook.gd:434-439`）：getOwnedAndReservedItems 逐件计数
    + baseIngredients 展开（递归到基础材料）。"""
    counter: Counter = Counter()
    names = trade_owned_entries(host)
    shop = host.shop
    if shop is not None:
        for offer in shop.offers:
            if offer.reserved and offer.item is not None:
                names.append(offer.item.identifier)
    for name in names:
        counter[name] += 1
        for base, n in _base_ingredients(name).items():
            counter[base] += n
    return counter


def trade_is_owned(host: RunHost, name: str) -> bool:
    """isItemOwned（`ItemBook.gd:361-371`）：棋盘+storage+socket 存在。"""
    return name in trade_owned_names(host)


def trade_owned_names(host: RunHost) -> set[str]:
    out: set[str] = set()
    for it in host.board.items:
        out.add(it.identifier)
        out.update(getattr(it, "gems", []) or [])
    return out


def trade_on_screen_names(host: RunHost) -> set[str]:
    """isItemOnScreen（`ItemBook.gd:244-251` = descriptor in ownableItems）：
    ownable 实例 = 棋盘+storage+商店槽（Item.isOwnable:964-967）。"""
    out = trade_owned_names(host)
    shop = host.shop
    if shop is not None:
        for offer in shop.offers:
            if offer.item is not None:
                out.add(offer.item.identifier)
    return out


def trade_stashed_names(host: RunHost) -> set[str]:
    """isItemStashed（`ItemBook.gd:268-270`）：chooseOneShop 暂存的 reserved 槽物品。"""
    out: set[str] = set()
    shop = host.shop
    if shop is None:
        return out
    for entry in getattr(shop, "_stashed", []) or []:
        item = entry[0] if isinstance(entry, tuple) else entry
        if item is not None:
            out.add(item.identifier)
    return out


def trade_can_have_more_companions(host: RunHost, on_screen: set[str] | None = None) -> bool:
    """canHaveMoreCompanions（`ItemBook.gd:1604-1614`）：持 Spirit Bells → true；
    否则任一 spirit companion 在屏 → false。"""
    if trade_is_owned(host, "Spirit Bells"):
        return True
    if on_screen is None:
        on_screen = trade_on_screen_names(host)
    return not any(s in on_screen for s in SPIRIT_COMPANIONS)


def trade_classes_of(name: str) -> int:
    """calcClassAvailability 后 classes（`ItemDescriptor.gd:178-210`；
    `ItemBook.gd:1286-1301` 按 craftingDepth 升序——递归缓存等价）。"""
    cached = _CLASSES_CACHE.get(name)
    if cached is not None:
        return cached
    return _calc_trade_classes(name, set())


def trade_available_for_classes(host: RunHost, pool: ShopPool, item: ShopItem) -> bool:
    """isAvailableForClasses（`ItemBook.gd:1714-1717`）：Neutral 或与
    curShopClasses（=职业位+徽章并/差）交非空。"""
    cls = trade_classes_of(item.identifier)
    mask = cur_shop_classes(host.board.items, pool.class_bit)
    return cls == _NEUTRAL_CLASSES or bool(cls & mask)


def _trade_threshold_weight(item: ShopItem, counter: Counter) -> float:
    """getThresholdWeight（`ItemDescriptor.gd:278-291`）。"""
    num = counter.get(item.identifier, 0)
    thr = item.threshold
    if num >= thr + 3:
        return 0.02
    if num >= thr + 2:
        return 0.1
    if num >= thr + 1:
        return 0.2
    if num >= thr:
        return 0.4
    return 1.0


def trade_display_pd(host: RunHost, want: str, give: ShopItem) -> str | None:
    """交易展示面环掷点（`ChestnutTrade.gd:118-122`；`MagicRing.gd:167-194`）。

    真机序（同一 Util.rng 流）：
      ① `wantItem=initItem(wantDescriptor,…)`（:118）→ `add_child` → `_ready`
         （:167-178）→ `randEffects()`（:180-194，ownerType=BuildViewerIcon 属
         `isOnlyDisplay` ⇒ `clearIfOnlyDisplay=true` 掷后清空，**只消费 rng**）；
      ② `giveItem=initItem(giveDescriptor,…)`（:119）→ 同上一次掷点；
      ③ `if ItemBook.isRing(giveItem): giveItem.randEffects(false)`（:121-122）→
         **保留**为 `getTradeGiveData()`（:161-167），即接受交易时 copyFrom 的源数据。
    非环物品零消费（`ItemBook.isRing` 只认 Magic Ring / Superior Ring）。
    返回 ③ 的 pd 串（give 非环 → None）。
    """
    from .families import PD_RING_NAMES, roll_ring_pd

    if want in PD_RING_NAMES:
        roll_ring_pd(host.rng, num_ring_effects(want))  # ①（丢弃）
    data: str | None = None
    if give.identifier in PD_RING_NAMES:
        n_eff = num_ring_effects(give.identifier)
        roll_ring_pd(host.rng, n_eff)  # ②（丢弃）
        data = roll_ring_pd(host.rng, n_eff)  # ③（保留）
    return data


def num_ring_effects(identifier: str) -> int:
    """numEffects（`MagicRing.gd:3` `int(getP("effects"))`）。

    CSV p* 列 `N:effects` → namedParams（`ItemBook.gd:859-863`）；缺失/非正 =
    上游数据缺口 → 硬错（禁 0 掷点静默产出 pd）。
    """
    from .catalog import item_spec

    n = int(item_spec(identifier).desc_named.get("effects") or 0)
    if n <= 0:
        raise ValueError(
            f"环 {identifier!r} 的 effects 参数缺失/非正（{n}）——"
            "pd 掷点宽度不可定，禁静默当 0（S5.709 批 B）"
        )
    return n


# ---- 交易面缓存（纯函数于 CSV 行表，与 run 无关） ----
_CLASSES_CACHE: dict[str, int] = {}
_BASE_CACHE: dict[str, Counter] = {}
_ROWS_BY_NAME: dict[str, dict[str, str]] | None = None


def _rows_by_name() -> dict[str, dict[str, str]]:
    """CSV 行表（name → row；CSV 行序=ItemBook.items 插入序）。"""
    global _ROWS_BY_NAME
    if _ROWS_BY_NAME is None:
        _ROWS_BY_NAME = {row["name"]: row for row in csv_rows()}
    return _ROWS_BY_NAME


def _base_ingredients(name: str) -> Counter:
    """getBaseIngredients/addBaseIngredients（`ItemBook.gd:1802-1813`）：
    originatingRecipes[0].getAllIngredients()（=[baseItem]+ingredients）递归到
    无配方的材料。"""
    cached = _BASE_CACHE.get(name)
    if cached is not None:
        return cached
    return _calc_base_ingredients(name, set())


def _calc_base_ingredients(name: str, visiting: set[str]) -> Counter:
    cached = _BASE_CACHE.get(name)
    if cached is not None:
        return cached
    if name in visiting:  # 环防护（源码无环假设）
        return Counter({name: 1})
    visiting.add(name)
    recs = recipes_of_fused(name)
    out: Counter = Counter()
    if not recs:
        out[name] = 1
    else:
        rec = recs[0]
        parts = [rec.base]
        for i, ing in enumerate(rec.ingredients):
            if not rec.is_type_ingredient(i):
                parts.append(ing)
        for part in parts:
            for key, val in _calc_base_ingredients(part, visiting).items():
                out[key] += val
    visiting.discard(name)
    _BASE_CACHE[name] = out
    return out


def _calc_trade_classes(name: str, visiting: set[str]) -> int:
    cached = _CLASSES_CACHE.get(name)
    if cached is not None:
        return cached
    if name in visiting:
        return 0
    visiting.add(name)
    row = _rows_by_name().get(name)
    if row is None:
        _CLASSES_CACHE[name] = 0
        visiting.discard(name)
        return 0
    shop = (row.get("shop") or "").strip()
    cls = ShopPool._classes_of(row, shop)
    gate = (row.get("gateItem") or "").strip()
    if gate and cls == 0:  # classes==None → gateItem.classes
        cls = _calc_trade_classes(gate, visiting)
    fused = class_avail_recipes_of_fused(name)
    if fused:  # originatingRecipes 全参与
        if cls == -1:
            cls = 0
        for rec in fused:
            recipe_classes = _NEUTRAL_CLASSES
            for i, ing in enumerate(rec.ingredients):
                if rec.is_type_ingredient(i):
                    continue
                recipe_classes &= _calc_trade_classes(ing, visiting)
            recipe_classes &= _calc_trade_classes(rec.base, visiting)
            cls |= recipe_classes
    if cls == -1:
        cls = 0
    _CLASSES_CACHE[name] = cls
    visiting.discard(name)
    return cls
