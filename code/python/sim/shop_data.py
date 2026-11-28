"""sim.shop_data —— 商店池与生成规则的纯数据面（S5.1206）。

本模块不含随机数消费、不含引擎对象引用，是商店三类判据的非引擎单源：

| 判据 | 入口 |
|---|---|
| 稀有度分布 | `RARITY_ODDS`／`rarity_odds_for_round`／`shift_rarity_odds`（`Shop.gd:30-41/465-468`） |
| CSV `shopChance` 面 | `_shop_chance_of` → `ShopItem.shop_chance`（`ItemBook.gd:826-942` 行解析） |
| 打折概率的钩子规则 | `SHOP_HOOKS[*].sale`（`SaleRule`／`_match_sale_rule`） |
| 权重因子钩子 | `SHOP_HOOKS[*].weight`（`WeightRule`／`_match_weight_rule`） |
| gate 生成规则 | `SHOP_HOOKS[*].gate`（`GateRule`） |
| 计数键面 | `counter_key`／`counter_value` |

消费面：`sim/shop_sampler.py`（生成抽样）、`sim/shop.py`（状态机外壳）、
`sim/analytic_view.py`（三项概率重算）、`sim/trade.py`（交易概率与 give 池）。

对照源码 = `825/work/decrypted_src_vanilla_1.1.10/`（行号见各常量注释）。
"""

from __future__ import annotations

from dataclasses import dataclass

from layout.item_data_csv import row_by_name
from layout.item_data_csv import rows as csv_rows

from .prices import sell_price

# ---- 常量直译（Shop.gd / ItemBook.gd / Game.gd）----
# ---- 常量直译（Shop.gd / ItemBook.gd / Game.gd）----
REROLL_THRESHOLD1 = 4  # Shop.gd:78 —— 本轮 reroll <4 次 → 1 金
REROLL_THRESHOLD2 = 9_999_999
SALE_CHANCE = 0.1  # Shop.gd:81
# SpeakwithAnimals.gd:5-20 const pets 逐名直译（49 名）：getGatedDescriptor
# 的池 = 该列表按 rarity 分桶（_ready 里 isReleased 过滤，未发布行
# demo=nooo 在 _load 已剔除）——**非** CSV type=="Pet"（多类型宠物如
# Sapphire Whelp/Forest Dragon/Courage Puppy 的 type 是武器列，蛋类不在
# 该列表内）。
SPEAK_WITH_ANIMALS_PETS = (
    "Rat",
    "Squirrel",
    "Rat Chef",
    "Hedgehog",
    "Squirrel Archer",
    "Hyper Hedgehog",
    "Carrot Goobert",
    "Snowmaster",
    "Forest Dragon",
    "Toad",
    "Poison Goobert",
    "Poison Frog",
    "Ruby Chonk",
    "Frog Prince",
    "Crow",
    "Ice Dragon",
    "Courage Puppy",
    "Wisdom Puppy",
    "Power Puppy",
    "Armored Courage Puppy",
    "Armored Wisdom Puppy",
    "Armored Power Puppy",
    "Cheese Goobert",
    "Steel Dragon",
    "Chili Goobert",
    "Fire Shelly",
    "Phoenix",
    "Phoenix2",
    "Emerald Whelp",
    "Sapphire Whelp",
    "Amethyst Whelp",
    "Obsidian Dragon",
    "Cat Spirit",
    "Owl Spirit",
    "Badger Spirit",
    "Cupcake Goobert",
    "Cupcake Dragon",
    "Broccoli Goobert",
    "Dragon Knight",
    "Jynx Staff",
    "Robodog",
    "Toast Goobert",
    "Mecha Bat",
    "Thunder Drake",
    "Goobling",
    "Shelly",
    "Steel Goobert",
    "Blood Goobert",
    "Ruby Whelp",
)

UNIQUE_CHANCES = (0.3, 0.2, 0.2, 0.07)  # Shop.gd:79-83（round1..4+）
NOT_ENCOUNTERED = -1000  # ItemBook.gd:9
BAG_PITY_TIMER = 9  # Game.gd:200
COMPLETION_THRESHOLD = 0.5  # ItemBook.gd:12
COMPLETION_WEIGHT = 0.8  # ItemBook.gd:13
NORMAL_SLOTS = 5
# ItemBook.gd:1029-1032：spiritCompanionDescriptors / spiritBellsDescriptor
# （randomItemOfRarity 502-520 的伴随唯一剔除源）
SPIRIT_COMPANIONS: frozenset[str] = frozenset(("Cat Spirit", "Badger Spirit", "Owl Spirit"))
SPIRIT_BELLS = "Spirit Bells"

# Shop.gd:30-41 rarityOdds：轮 1..12 × 5 稀有度（Common..Godly 概率和=1）
RARITY_ODDS: tuple[tuple[float, ...], ...] = (
    (0.9, 0.1, 0.0, 0.0, 0.0),
    (0.84, 0.15, 0.01, 0.0, 0.0),
    (0.75, 0.2, 0.05, 0.0, 0.0),
    (0.64, 0.25, 0.1, 0.01, 0.0),
    (0.45, 0.35, 0.15, 0.05, 0.0),
    (0.29, 0.4, 0.2, 0.1, 0.01),
    (0.2, 0.35, 0.25, 0.15, 0.05),
    (0.2, 0.3, 0.25, 0.15, 0.1),
    (0.2, 0.28, 0.25, 0.15, 0.12),
    (0.2, 0.25, 0.25, 0.15, 0.15),
    (0.2, 0.23, 0.23, 0.17, 0.17),
    (0.2, 0.2, 0.2, 0.2, 0.2),
)

# CSV 列值（item_master/ItemData 同源词表）
_CLASS_WORDS = ("Ranger", "Reaper", "Berserker", "Pyromancer", "Mage", "Adventurer", "Engineer")
_RARITY_INDEX = {"Common": 0, "Rare": 1, "Epic": 2, "Legendary": 3, "Godly": 4, "Unique": 5}

# ---- 技能轮/子类轮常量（Shop.gd:169-180/278-354；ItemBook.gd:1746-1800）----
JUST_STATS = "Just Stats"
MORE_STATS = "More Stats"
UNIDENTIFIED_SKILL = "Unidentified Skill"
NON_GENERATABLE_SKILLS = frozenset(
    (JUST_STATS, MORE_STATS, UNIDENTIFIED_SKILL)
)  # ItemBook.gd:1056-1058
DUAL_CLASS_WEIGHT = 2.0  # ItemBook.gd:13（非本职业双职业技能权重）
SKILL_PICK_COUNT = 3  # getRandomSkills(num=3)（ItemBook.gd:1775）

# rollSale 的 saleChance 乘子（Shop.gd:774-776 `saleChance*=slot.item
# .getSalesMultiplier()`）：getSalesMultiplier 覆写面 = grep 全库（vanilla
# 816 .gd）仅两处——基类 Item.gd:3950 返回 1.0，Items/Exclusive/
# JustStats.gd:26-27 与 MoreStats.gd:30-31 返回 0.2（"Always Offered"
# 技能：r3/r10 固定槽 [1]）。乘子在 CustomRules SalesChance 规则取默认值
# 时生效（Shop.gd:775 isRuleDefault）；训练语境无 CustomRules → 恒生效。
SALES_MULTIPLIER_OVERRIDES: dict[str, float] = {
    JUST_STATS: 0.2,
    MORE_STATS: 0.2,
}

# ---- S5.205 identify 链常量（ItemBook.gd:111-121；AmuletUnidentified.gd:
# 9-36；UnidentifiedSkill.gd:8-40）----
AMULET_UNIDENTIFIED = "Amulet Unidentified"
# amuletNames（ItemBook.gd:111-121 顺序=`amulets` 数组 push 序=identify
# 采样序）：Util.pickRandomElement(ItemBook.amulets)
AMULET_NAMES: tuple[str, ...] = (
    "Amulet of Life",
    "Amulet of Steel",
    "Amulet of Feasting",
    "Amulet of Darkness",
    "Amulet of Agility",
    "Amulet of the Wild",
    "Amulet of Alchemy",
    "Amulet of Fortune",
    "Amulet of Light",
)

# ---- unique 容量/客户卡/持物加成物品（ItemBook.gd:1000-1066 描述符引用）----
PLATIN_CARD = "Platin Customer Card"
CUSTOMER_CARD = "Customer Card"
MEGA_CLOVER = "Mega Clover"
STAR_OF_COURAGE = "Star of Courage"
UNIQUELY_UNIQUE = "Uniquely Unique"
FEDORA = "Fedora"
FORGING_HAMMER = "Forging Hammer"


def _parse_named_params(row: dict[str, str]) -> tuple[tuple[str, float], ...]:
    """p1-p10 列 namedParams（ItemBook.gd:846-870："值:名"，逗号分隔多个）。"""
    out: list[tuple[str, float]] = []
    for i in range(1, 11):
        cell = (row.get("p%d" % i) or "").strip()
        if not cell:
            continue
        for part in cell.split(","):
            part = part.strip()
            if ":" not in part:
                continue
            val_s, name = part.split(":", 1)
            try:
                out.append((name.strip(), float(val_s)))
            except ValueError:
                continue
    return tuple(out)


def _parse_list(cell: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in (cell or "").split(",") if x.strip())


def _shop_chance_of(row: dict[str, str]) -> float:
    """CSV shopChance 列（可带 "30:pet" 形式）→ 数值。"""
    cell = (row.get("shopChance") or "").strip()
    if not cell:
        return 0.0
    try:
        return float(cell.split(":", 1)[0].strip())
    except ValueError:
        return 0.0


def rarity_odds_for_round(round_num: int) -> tuple[float, ...]:
    """getRarityOddsForCurRound（Shop.gd:465-468）：min(size-1, round-1)。"""
    return RARITY_ODDS[min(len(RARITY_ODDS) - 1, max(0, round_num - 1))]


def shift_rarity_odds(base_odds: tuple[float, ...], shift: int) -> tuple[float, ...]:
    """品质 shift（稀有度向 Godly 上移；sim 侧分布等价形式）。

    语义：原 rarity 概率整体搬到 min(size-1, rarity+shift) 槽累加——等价于
    vanilla 生成面逐槽 `rarity=min(Item.Rarity.Godly, rarity+highRollBuckets[i])`
    （vanilla Shop.gd:545-546）在单槽固定 shift 下的分布。
    """
    out = [0.0] * len(base_odds)
    for rarity, prob in enumerate(base_odds):
        to_index = min(len(base_odds) - 1, rarity + shift)
        out[to_index] += prob
    return tuple(out)


def item_classes_bit(identifier: str) -> int:
    """identifier → ItemBook classes 位（ItemBook.gd:826-942 shop 列解析）。
    消费面：Item.isNeutral（ItemDescriptor.gd:160-161 classes==Neutral）。"""
    row = row_by_name(identifier)
    if row is None:
        return 0
    return ShopPool._classes_of(row, (row.get("shop") or "").strip())


@dataclass(frozen=True)
class ShopItem:
    """商店池条目（descriptor 商店采样面字段）。"""

    identifier: str
    rarity: int  # 0..5（Item.Rarity 直译）
    price: float
    weight: float  # CSV weight 列
    threshold: int  # CSV threshold 列（默认 100）
    is_bag: bool
    is_weapon: bool  # 类型含 Weapon（CSV type Melee/Ranged/Weapon）
    starting_weapon: bool  # 起始武器（isStartingWeapon=isWeapon ∧
    # identifier!="Stone"，ItemDescriptor.gd:318-319）
    random_unique_pool: bool  # shop='unique'（treasure 池）
    earliest_round: int = 1
    latest_round: int = 18
    classes: int = 0  # StuffedClasses 位（0=不可获取；127=Neutral 全类）
    # ---- S5.176 新增（技能轮/子类轮/商店钩子数据面）----
    named_params: tuple[tuple[str, float], ...] = ()  # p 列 "值:名"
    skill_rounds: tuple[int, ...] = ()  # 技能轮次（shop 列 "职业 1,2"）
    starts_subclass: str = ""  # 子类物品（shop 列 "职业>子类"）
    gate_item: str = ""  # CSV gateItem 列（非空=非普通池）
    required_item: str = ""  # CSV requires 列（技能池条件）
    types: tuple[str, ...] = ()  # type+extraTypes（钩子条件）
    tags: tuple[str, ...] = ()  # CSV tags 列（钩子条件）
    shop_chance: float = 0.0  # CSV shopChance 列（gate 概率）

    def p(self, name: str, default: float = 0.0) -> float:
        """getP("名")（ItemDescriptor.gd:138-142 namedParams）。"""
        for key, val in self.named_params:
            if key == name:
                return val
        return default

    def has_type(self, type_name: str) -> bool:
        return type_name in self.types


# StuffedClasses（ItemDescriptor.gd:9-20）——sim 只消费 Reaper/Neutral 位
_NEUTRAL_CLASSES = 127
_CLASS_BIT = {
    "Ranger": 1,
    "Reaper": 2,
    "Berserker": 4,
    "Pyromancer": 8,
    "Mage": 16,
    "Adventurer": 32,
    "Engineer": 64,
}
# 职业徽章 → StuffedClasses 位（ItemBook.gd:1018-1024 classBadges）
_CLASS_BADGE_BITS = {
    "Leaf Badge": 1,
    "Skull Badge": 2,
    "Wolf Badge": 4,
    "Flame Badge": 8,
    "Magic Badge": 16,
    "Twine Badge": 32,
    "Cog Badge": 64,
}
# 玩家职业位 → 职业徽章名（classBadges[Game.curClass] 反查；S5.186
# _roll_unique 排除本职业徽章用——ItemBook.gd:607）
_BADGE_OF_CLASS = {bit: name for name, bit in _CLASS_BADGE_BITS.items()}
_NEUTRAL_BADGES = frozenset(("Rainbow Badge", "Bag of Giving"))
STONE_BADGE = "Stone Badge"
TOOLBOX = "Toolbox"
_HAMMER_BADGES = frozenset(("Wolf Badge", "Rainbow Badge", "Bag of Giving"))


def cur_shop_classes(items, base_bit: int) -> int:
    """ItemBook.updateClass 的职业位计算（ItemBook.gd:1692-1702）纯函数化。

    语义（逐徽章核实）：
      - 基准 = stuffClassIndex(Game.curClass)（=1<<curClass）；
      - 棋盘（PlayerInventory）持有职业徽章 → |= 该职业位；
      - 棋盘持有 Rainbow Badge / Bag of Giving → |= Neutral(127)；
      - **任意位置**（棋盘或 storage）持有 Stone Badge → &= ~当前职业位
        （源码该分支缩进在 PlayerInventory 判断之外，1695/1701）。
    items 迭代棋盘条目（identifier/placed）；storage 条目 placed=False
    （非 Stone 徽章在 storage 不计、Stone 计——源码同）。
    """
    mask = base_bit
    for it in items:
        ident = getattr(it, "identifier", None)
        if not ident:
            continue
        if getattr(it, "placed", False):
            bit = _CLASS_BADGE_BITS.get(ident)
            if bit is not None:
                mask |= bit
                continue
            if ident in _NEUTRAL_BADGES:
                mask |= _NEUTRAL_CLASSES
        if ident == STONE_BADGE:
            mask &= ~base_bit
    return mask


class ShopPool:
    """ItemBook.curShopItems 等池面（按职业+释放过滤构建，构建期纯数据）。

    语义源：
      - 行装载面 = ItemBook._ready 810-950 的 loadItem 过滤（isReleased：
        demo='nooo'=Unreleased → 排除；demo='no'=Full → 仅 load_exclusive
        载入；demo=''=Demo → 恒载入）+ shop 列 classes 解析（919-939）；
      - curShopItems 构建 = updateClass（1674-1713）：isShopItem（=shop
        列为 neutral/class 时 addToShop 设 shopItem=true 的恒真面，
        ItemBook.gd:1226）+ isAvailableForClasses（classes 与当前职业位
        交非空）；技能物品全 rarity=Unique → 恒不进 rarity 0-4 普通池
        （数据实证 58/58），同 subclass 35/35（Unique）→ 普通池天然无
        技能/子类物品（真游戏同：rollItems 只 roll rarity 0-4 + 独立
        treasure 池）。
      - uniqueItems = shop='unique' 的 35 行（getRandomTreasureDescriptor
        池；price 上限/round 窗口/onScreen 排重在采样时做）。
    """

    def __init__(self, class_name: str = "Reaper", *, load_exclusive: bool = True) -> None:
        self.class_name = class_name
        self.class_bit = _CLASS_BIT[class_name]
        self.load_exclusive = load_exclusive
        # rarity 0..5 桶（稀有度 0-4 采样面；5=Unique 桶保留作对照面）
        self.shop_items: list[list[ShopItem]] = [[] for _ in range(6)]
        # 其它职业 rarity 0-4 行（B3/S5.185：徽章扩展 curShopClasses 时
        # 经 candidates() 并入采样池；无徽章时零参与）
        self.other_shop_items: list[list[ShopItem]] = [[] for _ in range(6)]
        self._cand_cache: dict[tuple[int, int], list[ShopItem]] = {}
        self.bags: list[list[ShopItem]] = [[] for _ in range(6)]
        self.unique_items: list[ShopItem] = []  # treasure 池
        self.skills: dict[int, list[ShopItem]] = {1: [], 2: []}  # 技能轮 1/2
        self.subclasses: dict[str, list[ShopItem]] = {
            c: [] for c in _CLASS_WORDS
        }  # 职业 → 子类物品（CSV 行序）
        # gate 池索引（Box of Riches 宝石 / Rainbow Potion 法杖 /
        # Speak with Animals 宠物 / Furcifer Prime crafted）
        self.gems_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
        # ItemBook.gd:1106-1110 gemsForRarity：**只**收 gateItem=="Box of
        # Riches" 的宝石（getGemOfRarity 消费面——Box of Riches 高阶 roll
        # 与 King of the Bling onBought 生成；S5.186 修）
        self.gems_for_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
        # G1 getFoodOfRarity 池（ItemBook.gd:939 foodsForRarity：全部已
        # 加载 type 含 Food 的行按 rarity；1422-1429 消费）
        self.foods_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
        self.staffs: list[ShopItem] = []
        self.pets_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
        self.crafted_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
        self._by_name: dict[str, ShopItem] = {}
        self._load(load_exclusive)

    # ------------------------------------------------------------- 装载
    def _load(self, load_exclusive: bool) -> None:
        """装载静态池表（S5.263：跨实例复用缓存表 + 每实例浅拷贝骨架）。

        表内容只取决于 (class_name, load_exclusive)——原实现每局新建 RunEngine
        → ShopPool 时逐行重解析 519 行 CSV。ShopItem 为 frozen dataclass
        （不可变）→ 缓存只共享不可变条目；实例各持独立 list/dict 骨架
        （就地改动不串态）。首次构建=原逐行解析；之后=引用拷贝（微秒级）。
        """
        tables = _pool_tables(self.class_name, load_exclusive)
        self.shop_items = [list(b) for b in tables["shop_items"]]
        self.other_shop_items = [list(b) for b in tables["other_shop_items"]]
        self.bags = [list(b) for b in tables["bags"]]
        self.unique_items = list(tables["unique_items"])
        self.skills = {rnd: list(b) for rnd, b in tables["skills"].items()}
        self.subclasses = {c: list(b) for c, b in tables["subclasses"].items()}
        self.gems_by_rarity = [list(b) for b in tables["gems_by_rarity"]]
        self.gems_for_rarity = [list(b) for b in tables["gems_for_rarity"]]
        self.foods_by_rarity = [list(b) for b in tables["foods_by_rarity"]]
        self.staffs = list(tables["staffs"])
        self.pets_by_rarity = [list(b) for b in tables["pets_by_rarity"]]
        self.crafted_by_rarity = [list(b) for b in tables["crafted_by_rarity"]]
        self._by_name = dict(tables["by_name"])

    @staticmethod
    def _skill_rounds(row: dict[str, str], shop: str) -> tuple[int, ...]:
        """技能行 shop 列 "职业 1,2" → 技能轮次（ItemBook.gd:912-926）。"""
        if row["type"] != "Skill":
            return ()
        parts = shop.split(" ")
        if len(parts) < 2:
            return ()
        out = []
        for tok in parts[1].split(","):
            try:
                out.append(int(tok))
            except ValueError:
                continue
        return tuple(out)

    @staticmethod
    def _classes_of(row: dict[str, str], shop: str) -> int:
        """ItemBook._ready shop 列 classes 解析（826-942 直译子集）。"""
        if shop == "no":
            return 0
        if shop == "unique":
            return _NEUTRAL_CLASSES
        if shop == "special":
            return _NEUTRAL_CLASSES
        if ">" in shop:
            return _CLASS_BIT.get(shop.split(">", 1)[0], 0)
        if row["type"] == "Skill":
            parts = shop.split(" ")
            if len(parts) < 2:
                return _NEUTRAL_CLASSES
            cls = 0
            for name in parts[0].split(","):
                name = name.strip()
                if name == "Neutral":
                    cls |= _NEUTRAL_CLASSES
                else:
                    cls |= _CLASS_BIT.get(name, 0)
            return cls or 0
        if shop in _CLASS_WORDS:
            return _CLASS_BIT[shop]
        if shop == "":
            return _NEUTRAL_CLASSES
        if " " in shop:  # 防御：未归类格式（技能变体等）
            return 0
        return 0

    # ------------------------------------------------------------- 采样面
    def is_available(self, item: ShopItem, cur_classes: int | None = None) -> bool:
        """isAvailableForClasses（ItemBook.gd:1714-1717）：Neutral 或与
        curShopClasses 交非空。cur_classes=None → 构造期职业位（旧调用面）。"""
        mask = self.class_bit if cur_classes is None else cur_classes
        return (
            item.classes == _NEUTRAL_CLASSES or bool(item.classes & mask) or item.random_unique_pool
        )

    def candidates(self, rarity: int, cur_classes: int | None = None) -> list[ShopItem]:
        """curShopItems[rarity]（ItemBook.gd:1711-1712）动态等价。

        cur_classes==class_bit（无徽章）→ 直接返回构造期桶（对象同一，
        零行为差）；否则合并 other_shop_items 并按职业位过滤（Neutral
        恒可用；Stone Badge 移除当前职业位后本职业物品同样被滤除）。
        """
        mask = self.class_bit if cur_classes is None else cur_classes
        if mask == self.class_bit:
            return self.shop_items[rarity]
        key = (rarity, mask)
        cached = self._cand_cache.get(key)
        if cached is None:
            cached = [
                it
                for it in (self.shop_items[rarity] + self.other_shop_items[rarity])
                if it.classes == _NEUTRAL_CLASSES or bool(it.classes & mask)
            ]
            self._cand_cache[key] = cached
        return cached

    def by_name(self, identifier: str) -> ShopItem | None:
        return self._by_name.get(identifier)


# ---- S5.263：静态池表缓存（ShopPool 跨实例复用）----
# ShopPool._load 是纯数据面（CSV 行 → ShopItem 解析），内容只取决于
# (class_name, load_exclusive)；RunEngine 每局新建 ShopPool（构造后只读，
# 见 run_engine.snapshot 注释），构建成本逐局重复。缓存只共享不可变
# ShopItem（frozen dataclass），实例拿各桶浅拷贝骨架 → 容器层面隔离
# （即使调用方就地改动也不串态）。线程：GIL 下 dict get/set 原子（竞态最多
# 重复构建一次，内容等价）；进程：模块级缓存随 spawn 子进程独立导入隔离。
_POOL_TABLES_CACHE: dict[tuple[str, bool], dict] = {}


def _pool_tables(class_name: str, load_exclusive: bool) -> dict:
    """(class_name, load_exclusive) → 静态池表（进程内单例）。

    调用方**不得就地改写缓存值**（ShopPool._load 只读 + 浅拷贝）。
    """
    key = (class_name, bool(load_exclusive))
    got = _POOL_TABLES_CACHE.get(key)
    if got is None:
        got = _build_pool_tables(class_name, bool(load_exclusive))
        _POOL_TABLES_CACHE[key] = got
    return got


def _dedup_keep_order(items: list[ShopItem]) -> list[ShopItem]:
    """identifier 保序去重（自 ShopPool._finalize 抽出；构建期一次）。"""
    seen: set[str] = set()
    out: list[ShopItem] = []
    for it in items:
        if it.identifier not in seen:
            seen.add(it.identifier)
            out.append(it)
    return out


def _build_pool_tables(class_name: str, load_exclusive: bool) -> dict:
    """逐行解析 CSV → 池表（原 ShopPool._load 主体，S5.263 抽出为缓存构建面）。

    语义与逐字注释同原实现（isReleased/load_exclusive 过滤、shop 列 classes
    解析、各池分桶、shop='special'/gateItem 排除、其它职业桶分流、每桶保序
    去重）。
    """
    shop_items: list[list[ShopItem]] = [[] for _ in range(6)]
    other_shop_items: list[list[ShopItem]] = [[] for _ in range(6)]
    bags: list[list[ShopItem]] = [[] for _ in range(6)]
    unique_items: list[ShopItem] = []
    skills: dict[int, list[ShopItem]] = {1: [], 2: []}
    subclasses: dict[str, list[ShopItem]] = {c: [] for c in _CLASS_WORDS}
    gems_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
    gems_for_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
    foods_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
    staffs: list[ShopItem] = []
    pets_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
    crafted_by_rarity: list[list[ShopItem]] = [[] for _ in range(6)]
    by_name: dict[str, ShopItem] = {}
    for row in csv_rows():
        demo = (row.get("demo") or "").strip()
        if demo == "nooo":  # Unreleased（isReleased=False）
            continue
        if demo == "no" and not load_exclusive:
            continue
        shop = (row.get("shop") or "").strip()
        cls = ShopPool._classes_of(row, shop)
        types = [row["type"]] + list(_parse_list(row.get("extraTypes")))
        item = ShopItem(
            identifier=row["name"],
            rarity=_RARITY_INDEX[(row.get("rarity") or "").strip()],
            price=float(row.get("price") or 0),
            weight=float(row.get("weight") or 1.0),
            threshold=int(float(row.get("threshold") or 100)),
            is_bag=row["type"] == "Bag",
            is_weapon=row["type"] in ("Melee Weapon", "Ranged Weapon", "Weapon"),
            starting_weapon=(
                row["type"] in ("Melee Weapon", "Ranged Weapon", "Weapon")
                and row["name"] != "Stone"
            ),
            random_unique_pool=(shop == "unique"),
            earliest_round=int(float(row.get("earliestRound") or 4)),
            latest_round=int(float(row.get("latestRound") or 18)),
            classes=cls,
            named_params=_parse_named_params(row),
            skill_rounds=ShopPool._skill_rounds(row, shop),
            starts_subclass=(shop.split(">", 1)[1].strip() if ">" in shop else ""),
            gate_item=(row.get("gateItem") or "").strip(),
            required_item=(row.get("requires") or "").strip(),
            types=tuple(types),
            tags=_parse_list(row.get("tags")),
            shop_chance=_shop_chance_of(row),
        )
        # 描述符查找表=全部已发布物品（含非商店池：宝石/宠物/卡牌/
        # 护符等 gate 池目标）；池装载在 cls==0 处终止
        by_name[row["name"]] = item
        if item.rarity <= 5:
            if row["type"] == "Gem":
                gems_by_rarity[item.rarity].append(item)
                if item.gate_item == "Box of Riches":
                    gems_for_rarity[item.rarity].append(item)
            # petDescriptors（SpeakwithAnimals.gd:5-20 const 列表
            # + _ready 按 rarity 分桶）；蛋类等非列表宠物不入池
            if row["name"] in SPEAK_WITH_ANIMALS_PETS:
                pets_by_rarity[item.rarity].append(item)
            if (row.get("recipes") or "").strip():
                crafted_by_rarity[item.rarity].append(item)
        # foodsForRarity（ItemBook.gd:939）：hasType(Food) 的全部已
        # 加载行（含 shop='no' 的 gate 目标），按 rarity 入桶
        if "Food" in types:
            foods_by_rarity[item.rarity].append(item)
        if "Staff" in item.tags:
            staffs.append(item)
        if cls == 0:
            continue
        if shop == "unique":
            unique_items.append(item)
            continue
        # 技能物品：进 skills[轮]（getSkillPool 面，ItemBook.gd:1746-1773）
        if item.rarity == 5 and item.skill_rounds:
            for rnd in item.skill_rounds:
                skills.setdefault(rnd, []).append(item)
        # 子类物品：subclassUniques[职业][子类]（ItemBook.gd:904-911，
        # Dictionary 插入序=CSV 行序 → getSubclassItemDescr().values()）
        if item.starts_subclass:
            for cls_name, bit in _CLASS_BIT.items():
                if cls & bit:
                    subclasses[cls_name].append(item)
                    break
        # shop='special'（2 行，Random Loadout Bag 系）：真机 classes=
        # Neutral 但不调 addToShop（shopItem=false）→ isShopItem 由
        # (not crafted and not gated) 判；Random Loadout Bag 不可普通
        # roll（price 9999 行）——special 不入池（对齐 isShopItem：
        # crafted/gated 判定下 special 行 2 个均 crafted→False）
        if shop == "special":
            continue
        if item.gate_item:  # isGatedItem → isShopItem=false（不在普通池）
            continue
        if not (shop == "" or shop == class_name):
            # 其它职业专属/技能轮格式等：非本职业 rarity 0-4 不入
            # 构造期池，但存 other_shop_items 供徽章扩展（updateClass
            # 的 curShopItems，B3/S5.185）时动态并入；技能/子类/Unique
            # 已在上方分流，不落此分支。
            if item.rarity <= 4:
                other_shop_items[item.rarity].append(item)
                continue
        shop_items[item.rarity].append(item)
        if item.is_bag and item.rarity != 5:
            bags[item.rarity].append(item)
    # 每桶去重排序（确定性；CSV 行序已稳定——保留行序更贴真机
    # possibleItems 序（excluded 减法序影响 roll 序无关——权重采样
    # 与顺序无关；bsearch tie 语义需要确定序））
    for b in shop_items + bags:
        b[:] = _dedup_keep_order(b)
    return {
        "shop_items": shop_items,
        "other_shop_items": other_shop_items,
        "bags": bags,
        "unique_items": unique_items,
        "skills": skills,
        "subclasses": subclasses,
        "gems_by_rarity": gems_by_rarity,
        "gems_for_rarity": gems_for_rarity,
        "foods_by_rarity": foods_by_rarity,
        "staffs": staffs,
        "pets_by_rarity": pets_by_rarity,
        "crafted_by_rarity": crafted_by_rarity,
        "by_name": by_name,
    }


# ---- S5.176 持有物商店修饰钩子（Shop.gd:454-463/478-602 + 物品覆写）----


@dataclass(frozen=True)
class WeightRule:
    """pre_item_roll 权重因子（Item.onItemRoll → ItemBook.multiplyWeight）。"""

    factor: float = 1.0
    factor_param: str = ""  # 从持有物品 namedParams 取因子（Extra Bags 等）
    names: frozenset[str] = frozenset()
    not_names: frozenset[str] = frozenset()
    types: frozenset[str] = frozenset()
    is_bag: bool = False
    is_class_item: bool = False
    is_melee: bool = False
    rarity: int | None = None
    available_class: str = ""
    owned_lt_names: tuple[str, ...] = ()
    owned_lt_n: int = 0
    not_owned: tuple[str, ...] = ()
    no_common_melee: bool = False
    counter: str = ""  # boosted 计数（>0 才生效；S5.177 前恒 0）


@dataclass(frozen=True)
class SaleRule:
    """roll_sale 概率加成（Item.onSaleRoll → Shop.addBonusSalesChance）。"""

    bonus_param: str = "sales"  # getP("sales")/100
    bonus_fixed: float = 0.0
    names: frozenset[str] = frozenset()
    types: frozenset[str] = frozenset()
    is_bag: bool = False
    is_class_item: bool = False
    available_class: str = ""
    rounds: tuple[int, ...] = ()
    always: bool = False
    counter: str = ""
    # BuytheHolyLight.gd:27-29：`Holy ∨ lamp` 的 OR 判据（names/types 二者
    # 命中任一即中；默认 False=names∧types 同时校验，既有规则语义不变）。
    any_match: bool = False


@dataclass(frozen=True)
class GateRule:
    """getGatedDescriptor（持有物 → 商店槽直接生成该物品）。"""

    mode: str  # pick/bowl/deck/box/frozen/chess/pets/
    # staff/crafted/fixed
    pool: tuple[str, ...] = ()
    weights: tuple[float, ...] = ()
    fixed: str = ""
    counter: str = ""  # active 门控（Furcifer Prime）
    rarity_map: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class ShopHook:
    weight: tuple[WeightRule, ...] = ()
    sale: tuple[SaleRule, ...] = ()
    gate: GateRule | None = None
    # *移动入 StorageBox 后仍接入的钩子*（Item.gd:1619-1620 moveToStorage 的
    # Util.connectIfExists("roll_sale"→onSaleRoll_storage / "gate_item_roll"→
    # onGateItemRoll_storage)：只有定义了该 _storage 变体的物品在存储态继续
    # 生效（vanilla 仅 FurciferPrime.gd:35/66 定义）；pre_item_roll/item_rolled
    # 在入场时接（Item.gd:1356-1357）→ 存储态不参与。
    storage: bool = False


# 钩子表（逐物品直译；行号见各项注释。池常量取物品脚本内 const）
SHOP_HOOKS: dict[str, ShopHook] = {
    # ---- onItemRoll 权重修饰（pre_item_roll）----
    "Acorn Ace": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Acorn Collar",)), counter="boostedCollars"),)
    ),
    "Blood Manipulation": ShopHook(
        weight=(
            WeightRule(1.5, names=frozenset(("Blood Amulet",))),
            WeightRule(1.3, types=frozenset(("Vampiric",)), not_names=frozenset(("Blood Amulet",))),
        )
    ),
    "Buy the Holy Light": ShopHook(
        weight=(
            WeightRule(1.3, types=frozenset(("Holy",))),
            WeightRule(1.3, names=frozenset(("Oil Lamp", "Djinn Lamp"))),
        ),
        # onSaleRoll（BuytheHolyLight.gd:27-29）：item.hasType(Holy) ∨ isLamp
        sale=(
            SaleRule(
                types=frozenset(("Holy",)),
                names=frozenset(("Oil Lamp", "Djinn Lamp")),
                any_match=True,
            ),
        ),
    ),
    "Dark Ritual": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Corrupted Crystal",)), counter="boosted"),)
    ),
    "Dragon Set": ShopHook(
        weight=(
            WeightRule(
                1.3,
                names=frozenset(("Leather Armor",)),
                not_owned=("Dragonscale Armor", "Leather Armor"),
            ),
            WeightRule(
                1.3,
                names=frozenset(("Leather Boots",)),
                not_owned=("Dragonskin Boots", "Leather Boots"),
            ),
            WeightRule(
                1.3,
                names=frozenset(("Gloves of Haste",)),
                not_owned=("Dragon Claws", "Gloves of Haste"),
            ),
        )
    ),
    "Engineer Bag 2": ShopHook(weight=(WeightRule(0.0, names=frozenset(("Cog",))),)),
    "Extra Bags": ShopHook(
        weight=(WeightRule(factor_param="bagweight", is_bag=True),), sale=(SaleRule(is_bag=True),)
    ),
    "Girl Power": ShopHook(weight=(WeightRule(1.2, is_class_item=True),)),
    "Hardwood": ShopHook(weight=(WeightRule(1.5, is_melee=True, rarity=0, no_common_melee=True),)),
    "Heavy Drinking": ShopHook(
        weight=(WeightRule(1.5, types=frozenset(("Potion",)), counter="boostedPotions"),)
    ),
    "King of the Bling": ShopHook(
        weight=(
            WeightRule(1.7, names=frozenset(("Amulet Unidentified",)), counter="amuletsBoosted"),
        ),
        sale=(SaleRule(names=frozenset(("Amulet Unidentified", "Blood Amulet"))),),
    ),
    "Knife to Meet You": ShopHook(
        weight=(WeightRule(1.7, names=frozenset(("Dagger",)), counter="boosted"),)
    ),
    "Mana Mastery": ShopHook(
        weight=(WeightRule(1.8, names=frozenset(("Mana Orb",)), counter="boosted"),)
    ),
    # MushroomFarm.gd:48-52：num=countOwned(Fly Agaric)+countOwned(Doom
    # Cap) < getP("num")=2 → ×1.7（S5.186 修：原 owned_lt_n=0 恒不生效）
    "Mushroom Farm": ShopHook(
        weight=(
            WeightRule(
                1.7,
                names=frozenset(("Fly Agaric",)),
                owned_lt_names=("Fly Agaric", "Doom Cap"),
                owned_lt_n=2,
            ),
        )
    ),
    "Piggy Pinata": ShopHook(weight=(WeightRule(1.5, names=frozenset(("Piggybank",))),)),
    "Power of the Moon": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Mana Orb",)), counter="boosted"),)
    ),
    "Shielded": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Shield of Valor",)), counter="boostedShields"),)
    ),
    "Smelly Barrier": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Garlic",)), counter="boostedGarlic"),)
    ),
    "Smithing For Dummies": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Whetstone",)), counter="boostedWhetstones"),)
    ),
    "Solaris": ShopHook(
        weight=(
            WeightRule(1.5, names=frozenset(("Shield of Valor", "Holy Armor")), counter="boosted"),
        )
    ),
    "Spicy Banana": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Banana",)), counter="boostedBananas"),)
    ),
    "Spirit Bells": ShopHook(
        weight=(
            WeightRule(
                1.5,
                names=frozenset(("Cat Spirit", "Badger Spirit", "Owl Spirit")),
                counter="boostedCompanions",
            ),
        )
    ),
    "Stoned": ShopHook(
        weight=(WeightRule(1.7, names=frozenset(("Stone",)), counter="boostedStones"),)
    ),
    "Tesla Coil": ShopHook(
        weight=(WeightRule(factor_param="weight", is_class_item=True, available_class="Engineer"),),
        sale=(SaleRule(is_class_item=True, available_class="Engineer"),),
    ),
    "Uniquely Unique": ShopHook(
        weight=(WeightRule(1.5, names=frozenset(("Customer Card",)), counter="boosted"),)
    ),
    # ---- onSaleRoll 概率加成（roll_sale）----
    "Book of Basics": ShopHook(
        sale=(
            SaleRule(
                types=frozenset(("Book", "Spell")),
            ),
        )
    ),
    "Furcifer Prime": ShopHook(
        sale=(SaleRule(always=True, counter="active"),),
        gate=GateRule("crafted", counter="active"),
        storage=True,
    ),
    "Lucky Cat": ShopHook(sale=(SaleRule(always=True),)),
    "Mega Clover": ShopHook(sale=(SaleRule(always=True),)),
    "Speak with Animals": ShopHook(
        sale=(
            SaleRule(
                types=frozenset(("Pet",)),
            ),
        ),
        gate=GateRule("pets"),
    ),
    "Vineweave Basket": ShopHook(sale=(SaleRule(rounds=(4, 8)),)),
    # ---- getGatedDescriptor（gate_item_roll → gated 槽）----
    "Box of Riches": ShopHook(gate=GateRule("box")),
    "Deck of Cards": ShopHook(
        gate=GateRule(
            "deck",
            rarity_map=(
                (0, "The Lovers"),
                (1, "Ace of Spades"),
                (2, "White-Eyes Blue Dragon"),
                (3, "Holo Fire Lizard"),
                (4, "Darkest Lotus"),
            ),
        )
    ),
    "Bowl of Treats": ShopHook(
        gate=GateRule("bowl", rarity_map=((0, "Rat"), (1, "Squirrel"), (2, "Hedgehog")))
    ),
    "Chess Board": ShopHook(
        gate=GateRule(
            "chess",
            pool=(
                "Black Pawn",
                "Black Knight",
                "Black Bishop",
                "Black Rook",
                "Black Queen",
                "Black King",
                "White Pawn",
                "White Knight",
                "White Bishop",
                "White Rook",
                "White Queen",
                "White King",
            ),
        )
    ),
    "Dragon Nest": ShopHook(
        gate=GateRule("pick", pool=("Emerald Egg", "Amethyst Egg", "Sapphire Egg"))
    ),
    "Frozen Flame": ShopHook(
        gate=GateRule(
            "frozen",
            pool=(
                "Spell Scroll Frostbolt",
                "Book of Ice",
                "Frostbite",
                "Frozen Buckler",
                "Ice Armor",
                "Ice Dragon",
                "Spell Scroll Ice",
                "Magic Mirror",
                "Ice Flower",
                "Devouring Sphere",
                "Snowmaster",
            ),
            weights=(2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1),
        )
    ),
    "Rainbow Potion": ShopHook(gate=GateRule("staff")),
    "Shaman Mask": ShopHook(
        gate=GateRule("pick", pool=("Badger Rune", "Elephant Rune", "Hawk Rune"))
    ),
    "Slime Time": ShopHook(gate=GateRule("fixed", fixed="Goobling")),
    "Wolf Emblem": ShopHook(
        gate=GateRule("pick", pool=("Courage Puppy", "Wisdom Puppy", "Power Puppy"))
    ),
    "Mr Struggles": ShopHook(gate=GateRule("pick", pool=("Mrs Struggles", "Miss Fortune"))),
}


# ---- S5.182 G1：购买后槽替换数据面（Shop.gd:855-925）----
DECK_OF_CARDS = "Deck of Cards"  # ItemBook.gd:998
AMULET_OF_FEASTING = "Amulet of Feasting"  # ItemBook.gd:1008
PUZZLEBOX = "Puzzlebox"  # ItemBook.gd:1061
PUZZLE_BADGE = "Puzzle Badge"  # ItemBook.gd:1062
SEWING_CASE = "Sewing Case"  # ItemBook.gd:1063
TWINE = "Twine"  # ItemBook.gd:1064
ARCANE_INTELLECT = "Arcane Intellect"  # ItemBook.gd:1065
COIL = "Coil"  # ItemBook.gd:1077
BATTERY = "Battery"  # ItemBook.gd:1076
KING_OF_THE_BLING = "King of the Bling"  # ItemBook.gd:1013 附近
# ItemBook.gd:1067-1071：for puzzleBag in ["L","S","Z","T","J"]
PUZZLE_BAGS: tuple[str, ...] = (
    "Puzzlebag L",
    "Puzzlebag S",
    "Puzzlebag Z",
    "Puzzlebag T",
    "Puzzlebag J",
)
# ItemBook.gd:1036-1039 / 1041-1044（push 序）
SCROLLS: tuple[str, ...] = (
    "Spell Scroll Ice",
    "Spell Scroll Nature",
    "Spell Scroll Light",
    "Spell Scroll Dark",
)
BOOKS: tuple[str, ...] = ("Book of Ice", "Book of Nature", "Book of Light", "Book of Darkness")
# KingoftheBling.getRestockItem（KingoftheBling.gd:52-66）：WeightedBag
# [Magic Ring 100, Amulet Unidentified 35, Blood Amulet 4]
RESTOCK_ITEMS: tuple[tuple[str, float], ...] = (
    ("Magic Ring", 100.0),
    ("Amulet Unidentified", 35.0),
    ("Blood Amulet", 4.0),
)

# ---- S5.182 G2：onBought 计数注入表（Items/Exclusive/*.gd onBought）----
# 每项 = 购买该物品时其**自身实例**的 boosted 计数初值（vanilla 逐实例
# 变量，sim 以 per-source 键 "计数@来源" 累加；onItemRolled 逐次递减）。
# 锚点：AcornAce.gd:29-30 / DarkRitual.gd:19-20 / HeavyDrinking.gd:16-17 /
# KingoftheBling.gd:16-17 / KnifetoMeetYou.gd:10-11 / ManaMastery.gd:16-17 /
# PoweroftheMoon.gd:20-21 / Shielded.gd:16-17 / SmellyBarrier.gd:14-15 /
# SmithingForDummies.gd:26-27 / Solaris.gd:16-17 / SpicyBanana.gd:13-14 /
# SpiritBells.gd:9-10 / Stoned.gd:20-21 / UniquelyUnique.gd:8-9
ON_BOUGHT_COUNTERS: dict[str, tuple[tuple[str, int], ...]] = {
    "Acorn Ace": (("boostedCollars", 1),),
    "Dark Ritual": (("boosted", 1),),
    "Heavy Drinking": (("boostedPotions", 3),),
    "King of the Bling": (("amuletsBoosted", 3),),
    "Knife to Meet You": (("boosted", 3),),
    "Mana Mastery": (("boosted", 1),),
    "Power of the Moon": (("boosted", 1),),
    "Shielded": (("boostedShields", 1),),
    "Smelly Barrier": (("boostedGarlic", 3),),
    "Smithing For Dummies": (("boostedWhetstones", 1),),
    "Solaris": (("boosted", 1),),
    "Spicy Banana": (("boostedBananas", 3),),
    "Spirit Bells": (("boostedCompanions", 1),),
    "Stoned": (("boostedStones", 4),),
    "Uniquely Unique": (("boosted", 2),),
}


# ---- S5.186 G9：onBought 物品生成面（ShopOffer.buy:315 → item.onBought）----
# 产物入 STORAGEBOX（ItemBook.generateAndStorageItem:415-422 = generateItem
# + pushToStorage）——sim 等价 = Board.add_item(..., to_storage=True)。
# 生成先于 G1 槽替换（ShopOffer.buy:319 → Shop.onItemBought:344）：vanilla
# 生成的 storage 物对 G1 的 getItemsInInventoryOfType/countOwnedItemsOfType
# 立即可见 → sim 在 _apply_on_bought 内落板，G1 再 _refresh_owned_cache。


@dataclass(frozen=True)
class OnBoughtGenerate:
    """onBought 生成规则。

    items = 固定产物（CSV 名，CSV 序）；gem_rarity>=0 → getGemOfRarity
    (rarity)（ItemBook.gd:1419-1420，池=gemsForRarity）；gold_param 非空
    → 需 gold>=getP(param) 才生成且扣该金（ChessBoard.gd:24-31）。
    """

    items: tuple[str, ...] = ()
    gem_rarity: int = -1
    gold_param: str = ""


ON_BOUGHT_GENERATORS: dict[str, OnBoughtGenerate] = {
    # ChessBoard.gd:24-31：金≥getP("gold")=2 → 扣 2 + 白兵/黑兵各 1
    "Chess Board": OnBoughtGenerate(items=("White Pawn", "Black Pawn"), gold_param="gold"),
    # SlimeTime.gd:8-11：无条件 Goobling
    "Slime Time": OnBoughtGenerate(items=("Goobling",)),
    # KingoftheBling.gd:16-24：getGemOfRarity(Rarity.Common)=0
    "King of the Bling": OnBoughtGenerate(gem_rarity=0),
    # SmithingForDummies.gd:22-27：无条件 Whetstone
    "Smithing For Dummies": OnBoughtGenerate(items=("Whetstone",)),
}


@dataclass(frozen=True)
class OnBoughtResult:
    """onBought 执行结果（run_engine 消费：扣金 + 事件记账）。"""

    generated: tuple[str, ...] = ()
    gold_spent: int = 0


def counter_key(name: str, source: str) -> str:
    """per-source 计数键（S5.182）：vanilla 计数=物品实例变量，同名
    "boosted" 被 6 件物品共用 → sim 以 "名@来源" 隔离实例面。"""
    return "%s@%s" % (name, source)


def counter_value(counters: dict[str, int], name: str, source: str = "") -> int:
    """计数解析：per-source 键优先，缺省回落同名扁平键（兼容既有
    hook_counters["boostedBananas"]/["active"] 注入面）。"""
    if source:
        per = counters.get(counter_key(name, source))
        if per is not None:
            return per
    return counters.get(name, 0)


def _match_weight_rule(
    rule: WeightRule,
    item: ShopItem,
    owned: dict[str, int],
    counters: dict[str, int],
    source: str = "",
) -> bool:
    """WeightRule 条件求值（物品 onItemRoll 逐条直译）。"""
    if rule.counter and counter_value(counters, rule.counter, source) <= 0:
        return False
    if rule.names and item.identifier not in rule.names:
        return False
    if rule.not_names and item.identifier in rule.not_names:
        return False
    if rule.types and not (rule.types & set(item.types)):
        return False
    if rule.is_bag and not item.is_bag:
        return False
    if rule.is_class_item and item.classes in (0, _NEUTRAL_CLASSES):
        return False
    if rule.is_melee and "Melee Weapon" != (item.types[0] if item.types else ""):
        return False
    if rule.rarity is not None and item.rarity != rule.rarity:
        return False
    if rule.available_class and not (item.classes & _CLASS_BIT[rule.available_class]):
        return False
    if rule.owned_lt_names and sum(owned.get(n, 0) for n in rule.owned_lt_names) >= rule.owned_lt_n:
        return False
    if rule.not_owned and any(owned.get(n, 0) > 0 for n in rule.not_owned):
        return False
    if rule.no_common_melee and owned.get("#common_melee", 0) > 0:
        return False
    return True


def _match_sale_rule(
    rule: SaleRule,
    item: ShopItem | None,
    round_num: int,
    counters: dict[str, int],
    source: str = "",
) -> bool:
    """SaleRule 条件求值（物品 onSaleRoll 逐条直译）。"""
    if rule.counter and counter_value(counters, rule.counter, source) <= 0:
        return False
    if rule.always:
        return True
    if item is None:
        return False
    if rule.any_match and (rule.names or rule.types):
        # BuytheHolyLight.gd:27-29：names/types 命中任一即中（OR）
        if not (
            (rule.names and item.identifier in rule.names)
            or (rule.types and (rule.types & set(item.types)))
        ):
            return False
    else:
        if rule.names and item.identifier not in rule.names:
            return False
        if rule.types and not (rule.types & set(item.types)):
            return False
    if rule.is_bag and not item.is_bag:
        return False
    if rule.is_class_item and item.classes in (0, _NEUTRAL_CLASSES):
        return False
    if rule.available_class and not (item.classes & _CLASS_BIT[rule.available_class]):
        return False
    if rule.rounds and round_num not in rule.rounds:
        return False
    return True


class ShopRollError(RuntimeError):
    """商店 roll 无候选（S5.328）。

    S5.328：randomItemOfRarity 的「排除 + 唯一持有剔除」可能把候选清空
    （vanilla ItemBook.gd:520-521 以 excluded 回退；回退仍空 = 无法复现
    的非法态）→ 硬错暴露（工程原则②：禁静默退化/静默空值）。
    """


class ShopMemory:
    """encounteredRoll/rerolledRoll run 级记忆（Shop.gd:74-75/115-119）。

    encountered[idx] = 该物品最近一次被 roll 出时的 rollsThisRun；
    NOT_ENCOUNTERED=-1000=从未出现过。rerolledRoll 源码只写不读（Shop.gd
    813 写入；无消费方——实证死面），保留记录面供审计。采样加权在
    ShopEngine._item_weight。
    """

    def __init__(self) -> None:
        self.encountered: dict[str, int] = {}
        self.rerolled: dict[str, int] = {}

    def reset(self) -> None:
        self.encountered.clear()
        self.rerolled.clear()

    def note_rolled(self, identifier: str, rolls_this_run: int) -> None:
        """rollItems 每 roll 出物品（Shop.gd:586：encountered[idx]=rolls）。"""
        self.encountered[identifier] = rolls_this_run

    def note_rerolled(self, identifier: str, rolls_this_run: int) -> None:
        """reroll 丢弃物品（Shop.gd:745；只记录不参与采样）。"""
        self.rerolled[identifier] = rolls_this_run

    def last_encounter(self, identifier: str, rolls_this_run: int) -> int:
        """numRolls - encountered[idx]（ItemBook.gd:531；NOT_ENCOUNTERED
        恒为「从未遇到」——lastEncounter 不用于未遇到分支）。"""
        last = self.encountered.get(identifier, NOT_ENCOUNTERED)
        if last == NOT_ENCOUNTERED:
            return NOT_ENCOUNTERED
        return rolls_this_run - last


@dataclass
class ShopOffer:
    """单个槽位（ShopOffer.tscn 状态面）。"""

    slot_index: int
    item: ShopItem | None = None
    bought: bool = False
    reserved: bool = False  # freeze（跨轮保留）
    on_sale: bool = False
    sale_mode: int = 0  # 0=Roll 1=NoSale 2=Sale 3=Free
    bought_name: str = ""  # 已购槽残留名称（批 2 obs：真机 offer 残留
    # item 引用可读名；sim buy 后 item 清空 →
    # run_engine.buy 记录，obs 已购分支投影用）
    pd: str = ""  # 报价实例持久位（S5.324 批 4：Magic Ring 族
    # 报价生成时 randEffects 擩定；随购买进板）
    restock_from: int = -1  # 补货触发件 gid（`Shop.onItemBought` 替换分支写入；
    # 换槽即复位；S5.1363 起进公开面 `shop[].restock_from_gid`）

    def clear(self) -> None:
        self.item = None
        self.bought = False
        self.on_sale = False
        self.sale_mode = 0
        self.bought_name = ""
        self.pd = ""
        self.restock_from = -1

    @property
    def price(self) -> float:
        if self.item is None:
            return 0.0
        if self.on_sale:
            return sell_price(self.item.price)
        return self.item.price


# ======================================================================
# 概率判据的纯函数面（S5.1206：非引擎单源）
# ======================================================================
#: `Sellbox.getTradeChance` 的订阅者（`Item.gd:1352-1359` + 各覆写
#: `onCalcTradeChance`）：逐持有实例累加 `getShopChance()/100`。
TRADE_CHANCE_ITEMS = frozenset(
    (
        "Customer Card",
        "Platin Customer Card",
        "Employee Uniform",
        "Little Mimic",
        "Scale",
        "Seal the Deal",
    )
)

#: 交易价值加成参数（`SealtheDeal.gd:9-13`：`tradeBonusValue` = `getP("gold")`）。
TRADE_BONUS_ITEMS = {"Seal the Deal": "gold"}


def _hook_sources(inventory, storage, want) -> list[tuple[str, int]]:
    """持有实例 → `(identifier, 件数)` 序列（`ShopSampler._hook_idents` 的纯函数面）。

    `inventory`／`storage` 是**扫描序**的 identifier 序列（同一 identifier 连续出现
    即同件数）；在场实例恒参与，背包态实例仅当钩子定义了 `hook.storage` 变体
    （`Item.gd:1619-1620` 的 `connectIfExists` 语义）时参与。
    """
    out: list[tuple[str, int]] = []
    for ident, count in _counts(inventory):
        hook = SHOP_HOOKS.get(ident)
        if hook is not None and want(hook):
            out.append((ident, count))
    for ident, count in _counts(storage):
        hook = SHOP_HOOKS.get(ident)
        if hook is not None and hook.storage and want(hook):
            out.append((ident, count))
    return out


def _counts(identifiers) -> list[tuple[str, int]]:
    """扫描序 identifier 序列 → 首次出现序的 `(identifier, 件数)`。"""
    order: list[str] = []
    seen: dict[str, int] = {}
    for ident in identifiers:
        name = str(ident)
        if name not in seen:
            seen[name] = 0
            order.append(name)
        seen[name] += 1
    return [(name, seen[name]) for name in order]


def sale_bonus_of(
    item: "ShopItem | None",
    inventory,
    storage,
    round_num: int,
    counters: dict[str, int],
    pool: "ShopPool",
) -> float:
    """`Shop.addBonusSalesChance` 面（`Shop.gd:390-401` 的 bonusSaleChance）。

    `inventory`／`storage` 为扫描序 identifier 序列；`round_num` 进 `SaleRule.rounds`
    判定；`counters` 是 run 级钩子计数（`raw obs.meta.hook_counters`）。
    """
    bonus = 0.0
    if not inventory and not storage:
        return bonus
    for ident, count in _hook_sources(inventory, storage, lambda h: bool(h.sale)):
        hook = SHOP_HOOKS[ident]
        src = pool.by_name(ident)
        for _ in range(count):
            for rule in hook.sale:
                if not _match_sale_rule(rule, item, round_num, counters, ident):
                    continue
                if rule.bonus_fixed:
                    bonus += rule.bonus_fixed
                elif src is not None:
                    bonus += src.p(rule.bonus_param) / 100.0
    return bonus


def sale_chance_of(
    item: "ShopItem", inventory, storage, round_num: int, counters: dict[str, int], pool: "ShopPool"
) -> float:
    """`getSaleChance` ＋ `getSalesMultiplier`（`Shop.gd:390-401/774-776`）。

    `chance = (SALE_CHANCE + bonusSaleChance) × 该件 getSalesMultiplier()`
    （`CustomRules SalesChance` 训练语境=0，不建模）。
    """
    chance = SALE_CHANCE + sale_bonus_of(item, inventory, storage, round_num, counters, pool)
    return chance * SALES_MULTIPLIER_OVERRIDES.get(item.identifier, 1.0)


def trade_chance_of(placed, pool: "ShopPool") -> tuple[float, int]:
    """`Sellbox.getTradeChance`（`Sellbox.gd:250-268`）：`(chance, bonusValue)`。

    `placed` 是**棋盘在场件**的扫描序 identifier 序列（`Item.gd:1352-1359`：只收
    `ownerType == PlayerInventory` 的订阅者，储物箱不订阅）。
    """
    chance = 0.0
    bonus = 0
    for name in placed:
        ident = str(name)
        if ident not in TRADE_CHANCE_ITEMS:
            continue
        item = pool.by_name(ident)
        if item is None:
            continue
        chance += item.shop_chance / 100.0
        param = TRADE_BONUS_ITEMS.get(ident)
        if param:
            bonus += int(item.p(param))
    return chance, bonus
