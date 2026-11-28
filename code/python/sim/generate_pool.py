"""sim.generate_pool —— 生成表、生成判据与生成池（S5.1250）。

三段一体：CSV 行 → `GenDescriptor` 单表（候选全集）；`can_be_generated`
（`Sheets/ItemBook.gd:1540-1612`）的单一实现与按过滤器位取池；`ItemPool`
（`Utility/ItemPool.gd`）的价格升序 topIndex 收缩抽样。
"""

from __future__ import annotations

from dataclasses import dataclass

from layout.item_data_csv import rows as csv_rows

from .crafting import is_crafted_item
from .run_host import (
    RunHost,
    host_class_bit,
    host_load_exclusive,
    host_round,
    roll_flip,
    roll_index,
    roll_span,
    scan_owned,
)
from .shop_data import (
    _CLASS_BIT,
    _NEUTRAL_CLASSES,
    AMULET_NAMES,
    rarity_odds_for_round,
    sell_price,
)


# ItemBook.Filter（Sheets/ItemBook.gd:1526-1537）
FILTER_TREASURES = 1
FILTER_OTHER_CLASSES = 2
FILTER_ANY_RARITY = 4
FILTER_GATED = 8
FILTER_CRAFTED = 16
FILTER_GEMS = 32
FILTER_AMULETS = 64
FILTER_IGNORE_WEIGHT = 128
FILTER_ONLY_CRAFTED = 256

_RARITY_INDEX = {
    "Common": 0,
    "Rare": 1,
    "Epic": 2,
    "Legendary": 3,
    "Godly": 4,
    "Unique": 5,
}
#: 交易 give 池 filters（`Gems|Amulets|Crafted` = 32+64+16，`ItemBook.gd:1536`）。
TRADE_FILTERS = FILTER_GEMS | FILTER_AMULETS | FILTER_CRAFTED
#: 交易 want 池排除项（`ChestnutTrade.gd:20-23` tradeExcludeItems）。
TRADE_EXCLUDES = frozenset(("Chess Board", "Deck of Cards"))
#: 精灵同伴（`ItemBook.gd:1029-1031` spiritCompanionDescriptors）。
SPIRIT_COMPANIONS = frozenset(("Cat Spirit", "Badger Spirit", "Owl Spirit"))
UNIQUE_RARITY = 5


@dataclass(frozen=True)
class GenDescriptor:
    """canBeGenerated/生成池消费的最小描述符面（CSV 直读）。"""

    name: str
    price: float
    rarity: int
    types: tuple[str, ...]
    tags: tuple[str, ...]
    classes: int
    gate_item: str
    crafted: bool
    transient: bool
    singular: bool
    demo: str
    shop_chance: float
    weight: float
    threshold: int
    params: tuple[float, ...]
    named: dict[str, float]

    def has_type(self, type_name: str) -> bool:
        return type_name in self.types

    @property
    def is_bag(self) -> bool:
        return "Bag" in self.types

    @property
    def is_gem(self) -> bool:
        return "Gem" in self.types

    @property
    def is_amulet(self) -> bool:
        return self.name in AMULET_NAMES


_GEN_TABLE: dict[str, GenDescriptor] | None = None
_GEN_LIST: list[GenDescriptor] = []


def _classes_of(row: dict) -> int:
    """ItemBook._ready shop 列 classes 解析（`sim.shop_data.ShopPool` 同构）。"""
    shop = (row.get("shop") or "").strip()
    if shop == "no":
        return 0
    if shop in ("unique", "special"):
        return _NEUTRAL_CLASSES
    if ">" in shop:
        return _CLASS_BIT.get(shop.split(">", 1)[0], 0)
    if row["type"] == "Skill":
        parts = shop.split(" ")
        if len(parts) < 2:
            return _NEUTRAL_CLASSES
        cls = 0
        for word in parts[0].split(","):
            word = word.strip()
            cls |= _NEUTRAL_CLASSES if word == "Neutral" else _CLASS_BIT.get(word, 0)
        return cls or 0
    if shop in _CLASS_BIT:
        return _CLASS_BIT[shop]
    if shop == "":
        return _NEUTRAL_CLASSES
    return 0


def _shop_chance_value(cell: str) -> float:
    """shopChance 列 `X` 或 `X:tag` → X（S5.147 变体语义）。"""
    cell = (cell or "").strip()
    if not cell:
        return 0.0
    if ":" in cell:
        cell = cell.split(":", 1)[0]
    return float(cell)


def _gen_table() -> dict[str, GenDescriptor]:
    """CSV → 生成描述符表（进程内单次构建；候选全集按 CSV 行序）。"""
    global _GEN_TABLE, _GEN_LIST
    if _GEN_TABLE is not None:
        return _GEN_TABLE
    from layout.item_data_csv import parse_params

    table: dict[str, GenDescriptor] = {}
    out: list[GenDescriptor] = []
    for row in csv_rows():
        name = row["name"]
        parsed = parse_params(row)
        tags = tuple(t.strip() for t in (row.get("tags") or "").split(",") if t.strip())
        types = [row["type"]]
        extra = (row.get("extraTypes") or "").strip()
        if extra:
            types.extend(t.strip() for t in extra.split(",") if t.strip())
        desc = GenDescriptor(
            name=name,
            price=float(row.get("price") or 0),
            rarity=_RARITY_INDEX.get((row.get("rarity") or "").strip(), 0),
            types=tuple(types),
            tags=tags,
            classes=_classes_of(row),
            gate_item=(row.get("gateItem") or "").strip(),
            crafted=is_crafted_item(name),
            transient="Transient" in tags,
            singular="Singular" in tags,
            demo=(row.get("demo") or "").strip(),
            shop_chance=_shop_chance_value(row.get("shopChance")),
            weight=float(row.get("weight") or 1.0),
            threshold=int(float(row.get("threshold") or 100)),
            params=tuple(float(v) for v, _n in parsed),
            named={n: float(v) for v, n in parsed if n},
        )
        table[name] = desc
        out.append(desc)
    _GEN_TABLE = table
    _GEN_LIST = out
    return table


def _gen_list() -> list[GenDescriptor]:
    """候选全集（CSV 行序）。"""
    if _GEN_TABLE is None:
        _gen_table()
    return _GEN_LIST


def _gen_descriptor(name: str) -> GenDescriptor | None:
    """按名取描述符（无该行 → None）。"""
    return _gen_table().get(name)


def _is_released(desc: GenDescriptor, load_exclusive: bool) -> bool:
    """ItemDescriptor.isReleased（349-355）：demo='nooo'=Unreleased。"""
    if desc.demo == "nooo":
        return False
    if desc.demo == "no":
        return bool(load_exclusive)
    return True


def _threshold_weight(desc: GenDescriptor, owned: dict[str, int]) -> float:
    """getThresholdWeight（ItemDescriptor.gd:278-292）直译。"""
    num_owned = owned.get(desc.name, 0)
    if num_owned >= desc.threshold + 3:
        return 0.02
    if num_owned >= desc.threshold + 2:
        return 0.1
    if num_owned >= desc.threshold + 1:
        return 0.2
    if num_owned >= desc.threshold:
        return 0.4
    return 1.0


def owned_scan_of(host: RunHost) -> OwnedScan:
    """宿主持有面扫描（棋盘＋储物箱＋镶嵌态宝石三表一次扫清）。"""
    return scan_owned(host.board.items, host.shop.pool if host.shop is not None else None)


def can_be_generated(
    host: RunHost,
    desc: GenDescriptor,
    filters: int,
    owned: dict[str, int] | None = None,
) -> bool:
    """canBeGenerated（`Sheets/ItemBook.gd:1540-1612`）直译。

    判据顺序＝RNG 消费序：阈值权重门（`1-rng.flip(weight)`）→ transient →
    Unique → 本轮稀有度表 → 职业位 → crafted 两位 → gated 两位 → Singular 在场。
    """
    board = host.board
    if owned is None:
        owned = scan_owned(board.items, None).owned
    if not (filters & FILTER_IGNORE_WEIGHT):
        weight = _threshold_weight(desc, owned)
        if weight < 1.0 and not roll_flip(host.rng, weight, site="generate.weight_gate"):
            return False
    if desc.transient:
        return False
    if desc.rarity == 5:  # Unique 不可生成
        return False
    if not _is_released(desc, host_load_exclusive(host)):
        return False
    if not (filters & FILTER_ANY_RARITY):
        if rarity_odds_for_round(host_round(host))[desc.rarity] <= 0:
            return False
    if filters & FILTER_OTHER_CLASSES:
        if desc.classes == 0:
            return False
    elif not (desc.classes == _NEUTRAL_CLASSES or desc.classes & host_class_bit(host)):
        return False
    if filters & FILTER_ONLY_CRAFTED:
        if not desc.crafted:
            return False
    elif not (filters & FILTER_CRAFTED):
        if desc.crafted and not (desc.is_gem and filters & FILTER_GEMS):
            return False
    if not (filters & FILTER_GATED):
        if desc.gate_item and not _has_owned(board, desc.gate_item):
            if not (desc.is_amulet and filters & FILTER_AMULETS):
                return False
    else:
        if desc.has_type("Card") and not _has_in_inventory(board, "Deck of Cards"):
            return False
        if desc.has_type("ChessPiece") and not _has_in_inventory(board, "Chess Board"):
            return False
    if desc.singular and _is_on_screen(host, desc.name):
        return False
    return True


def gen_pool(host: RunHost, filters: int) -> list[GenDescriptor]:
    """按过滤器位从候选全集取池（逐件过 `can_be_generated`）。"""
    owned = scan_owned(host.board.items, None).owned
    return [d for d in _gen_list() if can_be_generated(host, d, filters, owned)]


def gem_of_rarity(host: RunHost, rarity: int = 0) -> str | None:
    """ItemBook.getGemOfRarity（1419-1420）：gemsForRarity pickRandom。"""
    pool = [
        d.name
        for d in _gen_list()
        if d.is_gem and d.rarity == rarity and _is_released(d, host_load_exclusive(host))
    ]
    if not pool:
        return None
    return pool[roll_index(host.rng, len(pool), site="generate.gem_of_rarity")]


def random_bag_descriptor(host: RunHost) -> GenDescriptor | None:
    """ItemBook.getRandomBagDescriptor（479-480）：shopBags pickRandom。

    shopBags（ItemBook.gd:837-838）= 已发布且 rarity≠Unique 的背包类物品，CSV 序。
    """
    pool = [
        d
        for d in _gen_list()
        if d.is_bag and d.rarity != 5 and _is_released(d, host_load_exclusive(host))
    ]
    if not pool:
        return None
    return pool[roll_index(host.rng, len(pool), site="generate.random_bag")]


def _has_owned(board: PlayerBoard, name: str) -> bool:
    """ItemBook.isItemOwned（361-371）：棋盘 + storage + socket。"""
    return any(
        it.identifier == name and not getattr(it, "is_socketed", False) for it in board.items
    )


def _inventory_count(board: PlayerBoard, name: str) -> int:
    """棋盘在盘面条目计数（`getItemsInInventoryOfType`）。"""
    return sum(1 for it in board.items if it.identifier == name and getattr(it, "placed", False))


def _has_in_inventory(board: PlayerBoard, name: str) -> bool:
    """ItemBook.isItemInInventory（272-281）：棋盘（placed）或 socket。"""
    return _inventory_count(board, name) > 0


def _is_on_screen(host: RunHost, name: str) -> bool:
    """isItemOnScreen（ItemBook）：棋盘/storage/商店槽。"""
    if _has_owned(host.board, name):
        return True
    shop = host.shop
    if shop is not None:
        for offer in getattr(shop, "offers", []) or []:
            item = getattr(offer, "item", None)
            if item is not None and item.identifier == name:
                return True
    return False


class ItemPool:
    """ItemPool.gd 直译（Utility/ItemPool.gd）：price 升序 + topIndex 收缩。

    `sort_items` 用 Python 稳定排序（Godot sort_custom 同价序未定义 → sim 取
    CSV 行序，确定性）。`sell_price=True` 时按 getSellPrice（ceil(price*0.5)）
    比较（Piggybank 炸开面）。

    `site` 是逐次抽样的判决点名（机会节点登记面）：分位抽取与 top-heavy 门用它
    加后缀。
    """

    __slots__ = (
        "pool",
        "top_index",
        "sell_price",
        "delete_after_draw",
        "rng",
        "site",
    )

    def __init__(
        self, descriptors: list[GenDescriptor], rng: RngApi, site: str = "lootbox.item"
    ) -> None:
        self.pool = list(descriptors)
        self.top_index = len(self.pool) - 1
        self.sell_price = False
        self.delete_after_draw = False
        self.rng = rng
        self.site = site

    def sort_items(self) -> None:
        self.pool.sort(key=lambda d: d.price)
        self.top_index = len(self.pool) - 1

    def reset_price(self) -> None:
        self.top_index = len(self.pool) - 1

    def set_price(self, price: float) -> None:
        index = self.top_index
        while index > 0:
            item = self.pool[index]
            value = sell_price(item.price) if self.sell_price else item.price
            if value <= price:
                break
            index -= 1
        self.top_index = index

    def get_item(self, index: int) -> GenDescriptor | None:
        if not (0 <= index <= self.top_index):
            return None
        item = self.pool[index]
        if self.delete_after_draw or item.singular:
            self.pool.pop(index)
            if index <= self.top_index:
                self.top_index -= 1
        return item

    def get_random_item(self) -> GenDescriptor | None:
        if self.top_index < 0:
            return None
        idx = roll_span(self.rng, 0, int(self.top_index), site=self.site)
        return self.get_item(idx)

    def get_random_item_within_quantile(self, quantile: float) -> GenDescriptor | None:
        if self.top_index < 0:
            return None
        lower = int(self.top_index * quantile)
        idx = roll_span(self.rng, lower, int(self.top_index), site=self.site + ".quantile")
        return self.get_item(idx)

    def get_random_item_top_heavy(
        self, top_quantile_chance: float = 0.9, top_quantile: float = 0.5
    ) -> GenDescriptor | None:
        top = roll_flip(self.rng, top_quantile_chance, site=self.site + ".top_heavy")
        if top:
            return self.get_random_item_within_quantile(top_quantile)
        return self.get_random_item()
