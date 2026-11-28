"""sim.crafting —— M6 合成检测（C Part：配方数据面 + bond 状态机 + fuse）。

对照源码（vanilla `825/work/decrypted_src_vanilla_1.1.9b/`，行号实测）：
  - Utility/Recipe.gd：fromString（`A+B*+C>Fused`，`*`=催化剂；成分名可
    identifier 或 Item.Type 键——**类型成分以枚举 int 存储**（Recipe.gd
    init 17-19：`if ingredient in Item.Type: push(Item.Type[ingredient])`
    → int；descriptor 为 String → 多集减法中 int 位永不被扣，恒缺）；
    init 双向挂载（baseItem.recipes / fusedItem.originatingRecipes /
    ingredient.recipesAsIngredient）；checkNeighbor（105-124）：缺料=
    Util.subtractArr(ingredients, bonded descriptors)（Util.gd:525-539
    多集减法）→ missing 任一 fits 邻居即真；fitsIngredient（81-88）；
    getProgress=bonds/ingredients；fuse（124-206 数据子集见模块底）。
  - 配方来源 4 相位（ItemBook.gd _ready 注册序，行号实测；S5.426 审计）：
    相位 1 表循环 recipes 列（1096-1119，released 门控）；相位 2 calcRecipeTrees
    （1121，缓存面，不注册）；相位 3 addCauldronRecipes（1123-1125 门 +
    1273-1284）；相位 4 calcClassAvailability（1126 + 1286-1301，派生面，消费
    相位 1+3）；相位 5 Toolbox 催化替代（1145-1148）；相位 6 护符交叉
    （1152-1163）。相位 5/6 注册在相位 4 之后 → 不进 classes/craftingDepth/
    appropriation（且相互构成配方环）。来源锚点=209+8+10+6=233（实机 dump
    233 条逐条一致，S5.48 探针 + S5.426 审计）。
  - Core/CraftingManager.gd updateRecipes（33-181）：removed 断链 → 被解绑件
    推回 pending（不是移除件时同轮重判）→ cleaned=pending 中 placed 或
    镶嵌态宝石 → 逐 added（pending 序）：已有 curRecipe 且未满 → 邻居逐个
    checkNeighbor 补 bond（同轮内无满额复查——类型位恒缺 → 超 bond 边界与
    源码同构保留）；否则 neighbors 里最优 base（considerAsBond，strict >
    先序）；否则自身 getRecipes 逐配方贪心（catalyst +0.01 / bag ingredient
    −0.02 修正）→ 逐 bond。
  - Item.gd：readyToFuse（3494-3496）；canStartNewRecipe（5841-5842）；
    isAvailableForCrafting（5844-5845，三条判据不含 placed）；considerAsBond
    （5911-5937）；addBondedIngredient+addToBaseItem（5938-5952/6045，无复核
    push）；canCombine（5838-5839；Gem.gd:393-397 覆写）；isPlaced（958-959；
    Gem.gd:66-70 覆写读宿主）；几何=Inventory.getAdjacentItems（712-715，4-邻）
    + getNeighborItemsAndGems（5801-5807，含自身与各邻件 socket 宝石；
    Gem.gd:379-391 覆写）+ getTouchedBags（3061-3065）；
    getCraftingPriority（3478-3485）。
  - Game.startRound（3606-3701）：shopEnter 查 readyToFuse 熔炼链
    （Cog/Badge 持有跳过——Reaper 无 → 自动熔炼开启；动画延迟裁剪）。

**几何口径**：主棋盘 9×7=63 格（L1 §一）；4-邻=实体格上下左右相邻格上
的 placed 物品；背包类物品内容物为棋盘条目（occ 与容器格重叠）→ 4-邻自然含；
touched bags 单独并入（物品占用格上方的 bag 条目）；socket 宝石按
getNeighborItemsAndGems 并入（自身槽内宝石 ＋ 各邻件槽内宝石）。

**v1 注记（spec §M6）**：fuse 时机=每轮 shopEnter（真机 startRound 同）；
放置/移除仅更新 bond 图；动画/延迟裁剪。镶嵌态宝石是合成候选（宿主槽内、
occ 为空、placed 保持镶嵌前的值），经 is_placed 读宿主判其在盘。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from layout.item_data_csv import parse_recipes, row_by_name, rows as csv_rows

# Item.Type 枚举键（成分类型面；CSV 类型成分全表仅 Fire×3）
_TYPE_KEYS = (
    "Bag",
    "Consumable",
    "Food",
    "Pet",
    "Weapon",
    "Shield",
    "Armor",
    "Gloves",
    "Shoes",
    "Helmet",
    "Accessory",
    "Potion",
    "Card",
    "Gem",
    "Scroll",
    "Book",
    "Skill",
    "ChessPiece",
    "Spell",
    "Melee",
    "Ranged",
    "Effect",
    "Holy",
    "Magic",
    "Vampiric",
    "Dark",
    "Nature",
    "Fire",
    "Ice",
    "Musical",
)
_TYPE_SET = frozenset(_TYPE_KEYS)


@dataclass(frozen=True)
class Recipe:
    """Utility/Recipe.gd 直译（不可变数据面）。"""

    base: str  # baseItem identifier（CSV 行物品）
    ingredients: tuple[str, ...]  # identifier 或 Type 键（文本保留，
    # 语义按 Type 键特判=int 位）
    catalyst: tuple[bool, ...]  # 同位催化标记
    fused: str  # fusedItem identifier

    @property
    def n_ingredients(self) -> int:
        return len(self.ingredients)

    def is_type_ingredient(self, idx: int) -> bool:
        return self.ingredients[idx] in _TYPE_SET

    def is_catalyst_recipe(self) -> bool:
        """isCatalystRecipe（141-143）：首料催化剂。"""
        return bool(self.catalyst) and self.catalyst[0]

    def has_bag_ingredient(self) -> bool:
        """hasBagIngredient（89-93）：非类型料含背包类物品。"""
        for i, name in enumerate(self.ingredients):
            if not self.is_type_ingredient(i):
                spec = row_by_name(name)
                if spec is not None and spec["type"] == "Bag":
                    return True
        return False

    def fits(self, identifier: str, item_types: tuple[str, ...]) -> bool:
        """fitsIngredient（81-88）：类型位=item 含 type；实料位=标识符。"""
        for i, name in enumerate(self.ingredients):
            if name in _TYPE_SET:
                if name in item_types:
                    return True
            elif identifier == name:
                return True
        return False

    def catalyst_of(self, identifier: str, item_types: tuple[str, ...]) -> bool:
        """isNeighborCatalyst（145-153）：fits 的首位催化标记。"""
        for i, name in enumerate(self.ingredients):
            if name in _TYPE_SET:
                if name in item_types:
                    return self.catalyst[i]
            elif identifier == name:
                return self.catalyst[i]
        return False


# 配方来源锚点（数量；失配 → 硬报错，不静默回落——S5.426 来源审计实测值）
_N_CSV_RECIPES = 209  # CSV recipes 列（released 门控后）
_N_CAULDRON_RECIPES = 8  # Potion+Cauldron* → Strong X（8 对）
_N_TOOLBOX_RECIPES = 10  # Toolbox 催化位替代 Forging Hammer
_N_COLLAR_CROSS_RECIPES = 6  # 护符交叉（ItemBook.gd:1152-1163）
_N_RECIPES_TOTAL = 233


def _anchor(label: str, got: int, want: int) -> None:
    if got != want:
        raise RuntimeError(
            "配方来源锚点失配：%s=%d（预期 %d）——ItemData_e.csv 或源码已变，"
            "须重跑来源审计（825/报告/S5.420-5.429/S5.426-配方完整性.md）并更新"
            "锚点" % (label, got, want)
        )


def _released(name: str) -> bool:
    """isReleased（ItemDescriptor.gd:349-355）在完整版训练语境
    （FULLVERSION 且 loadExclusiveContent）：ReleaseState.Full / Demo → true；
    Unreleased（CSV demo 列 `nooo`）→ false。未知 identifier → 硬报错（配方
    引用面数据损坏不静默）。"""
    row = row_by_name(name)
    if row is None:
        raise RuntimeError("配方引用未知 identifier：%r" % (name,))
    return (row.get("demo") or "").strip() != "nooo"


def _load_csv_recipes() -> list[Recipe]:
    """相位 1：表循环 recipes 列（ItemBook.gd 1096-1119；行物品=base）。

    released 门控与 Recipe.init 同语义（Recipe.gd:19-52）：base 行未发布 →
    整行不解析；成分/产物未发布 → 该条整条丢弃。"""
    out: list[Recipe] = []
    for row in csv_rows():
        if not _released(row["name"]):
            continue
        for rc in parse_recipes(row):
            ings = tuple(rc["ingredients"])
            if not all(_released(n) for n in ings if n not in _TYPE_SET):
                continue
            if not _released(rc["fused"]):
                continue
            out.append(
                Recipe(
                    base=row["name"],
                    ingredients=ings,
                    catalyst=tuple(bool(c) for c in rc["catalyst"]),
                    fused=rc["fused"],
                )
            )
    _anchor("CSV recipes 列", len(out), _N_CSV_RECIPES)
    return out


def _load_cauldron_recipes() -> list[Recipe]:
    """相位 3：addCauldronRecipes（ItemBook.gd:1123-1125 门 + 1273-1284）。

    遍历全部 type=Potion 行，`Strong <名>` 存在且三者 released →
    Recipe(potion, [Cauldron] 催化 → Strong X)。"""
    names = {r["name"] for r in csv_rows()}
    out: list[Recipe] = []
    for row in csv_rows():
        if row["type"] != "Potion":
            continue
        strong = "Strong " + row["name"]
        if strong not in names:
            continue
        if not (_released(row["name"]) and _released(strong) and _released("Cauldron")):
            continue
        out.append(
            Recipe(base=row["name"], ingredients=("Cauldron",), catalyst=(True,), fused=strong)
        )
    _anchor("Cauldron 强化药水", len(out), _N_CAULDRON_RECIPES)
    return out


_FORGING_HAMMER = "Forging Hammer"
_TOOLBOX = "Toolbox"


def _load_toolbox_recipes(prior: list[Recipe]) -> list[Recipe]:
    """相位 5：Toolbox 催化位替代（ItemBook.gd:1145-1148，无条件）。

    对 `forgingHammerDescriptor.recipesAsIngredient`（=相位 1+3 中含 Forging
    Hammer 的配方）逐条 `Recipe.new().init(recipe.baseItem,[toolboxDescriptor],
    [true],recipe.fusedItem)`——Toolbox 作唯一催化位、产物同原条（原 Forging
    Hammer 配方同时保留）。"""
    out: list[Recipe] = []
    for r in prior:
        if _FORGING_HAMMER not in r.ingredients:
            continue
        out.append(Recipe(base=r.base, ingredients=(_TOOLBOX,), catalyst=(True,), fused=r.fused))
    _anchor("Toolbox 催化替代（ItemBook.gd:1145-1148）", len(out), _N_TOOLBOX_RECIPES)
    return out


# 相位 6 注册序（ItemBook.gd:1152-1163 逐行同序；催化位不消耗）
_COLLAR_CROSS = (
    ("Magic Collar", "Blood Amulet", "Vampiric Collar"),
    ("Holy Collar", "Blood Amulet", "Vampiric Collar"),
    ("Holy Collar", "Mana Orb", "Magic Collar"),
    ("Vampiric Collar", "Mana Orb", "Magic Collar"),
    ("Magic Collar", "Holy Armor", "Holy Collar"),
    ("Vampiric Collar", "Holy Armor", "Holy Collar"),
)


def _load_collar_cross_recipes() -> list[Recipe]:
    """相位 6：护符交叉（ItemBook.gd:1152-1163，无条件；催化位不消耗）。"""
    out: list[Recipe] = []
    for base, ing, fused in _COLLAR_CROSS:
        if not (_released(base) and _released(ing) and _released(fused)):
            continue
        out.append(Recipe(base=base, ingredients=(ing,), catalyst=(True,), fused=fused))
    _anchor("护符交叉（ItemBook.gd:1152-1163）", len(out), _N_COLLAR_CROSS_RECIPES)
    return out


# ---- 相位切面（消费方按 vanilla 相位选面）--------------------------------
# RECIPES_CLASS_AVAIL = 相位 1+3：calcClassAvailability / calcAppropriation /
#   craftingDepth 的输入面（ItemBook.gd:1126 在相位 5/6 之前；相位 5/6 且
#   相互构成护符配方环）——matchmaking.DescriptorDB / trade.ShopPool.classes_of。
# RECIPES = 相位 1+3+5+6：运行时 descriptor.recipes/originatingRecipes/
#   recipesAsIngredient 面（crafting 贪心绑定 / isCraftedItem / 工具提示）。
CSV_RECIPES: list[Recipe] = _load_csv_recipes()
CAULDRON_RECIPES: list[Recipe] = _load_cauldron_recipes()
RECIPES_CLASS_AVAIL: list[Recipe] = [*CSV_RECIPES, *CAULDRON_RECIPES]
TOOLBOX_RECIPES: list[Recipe] = _load_toolbox_recipes(RECIPES_CLASS_AVAIL)
COLLAR_CROSS_RECIPES: list[Recipe] = _load_collar_cross_recipes()
RECIPES: list[Recipe] = [*RECIPES_CLASS_AVAIL, *TOOLBOX_RECIPES, *COLLAR_CROSS_RECIPES]
_anchor("配方总数", len(RECIPES), _N_RECIPES_TOTAL)


# Recombobulator 星环 bond（Recombobulator.gd:14-35 + Item.gd:6522-6541）：
# 合成面无 CSV 配方——findBondsWithAffectedItems 订阅 recipes_updated，对
# 星格（affectedCells）内可开新配方（canStartNewRecipe）的非背包类物品逐个直接
# push 为 bondedIngredients（不设 curRecipe）；readyToFuse=stable: bonded
# 非空 / unstable: 自身非他人原料（bondedBaseItem==null）。
RECOMBOBULATOR_NAMES = ("Unstable Recombobulator", "Stable Recombobulator")

# identifier → 作为 base 的配方（descriptor.recipes）
_BY_BASE: dict[str, list[Recipe]] = {}
# identifier → 作为实料原料的配方（descriptor.recipesAsIngredient）
_BY_INGREDIENT: dict[str, list[Recipe]] = {}
# identifier → 作为产物的配方（originatingRecipes；isCraftedItem 精确面）
_BY_FUSED: dict[str, list[Recipe]] = {}

for _r in RECIPES:
    _BY_BASE.setdefault(_r.base, []).append(_r)
    _BY_FUSED.setdefault(_r.fused, []).append(_r)
    for _i, _name in enumerate(_r.ingredients):
        if not _r.is_type_ingredient(_i):
            _BY_INGREDIENT.setdefault(_name, []).append(_r)

# 相位切面索引（RECIPES_CLASS_AVAIL 的 originatingRecipes；见装配段注记）
_BY_FUSED_CLASS_AVAIL: dict[str, list[Recipe]] = {}
for _r in RECIPES_CLASS_AVAIL:
    _BY_FUSED_CLASS_AVAIL.setdefault(_r.fused, []).append(_r)

_TYPES_CACHE: dict[str, tuple[str, ...]] = {}


def types_of(identifier: str) -> tuple[str, ...]:
    """identifier → CSV type+extraTypes 词（fits 判定；缓存）。"""
    cached = _TYPES_CACHE.get(identifier)
    if cached is not None:
        return cached
    row = row_by_name(identifier)
    if row is None:
        _TYPES_CACHE[identifier] = ()
        return ()
    words = [row["type"]]
    ext = (row.get("extraTypes") or "").strip()
    if ext:
        words.extend(w.strip() for w in ext.split(",") if w.strip())
    words = tuple(words)
    _TYPES_CACHE[identifier] = words
    return words


def is_type_ingredient_name(name: str) -> bool:
    """配方成分名是否类型成分（`Item.Type` 枚举词；`Recipe.isTypeIngredient` 的文本面）。"""
    return str(name) in _TYPE_SET


def recipes_of_base(identifier: str) -> list[Recipe]:
    return _BY_BASE.get(identifier, [])


def recipe_key(recipe: Recipe) -> str:
    """配方串（`Utility/Recipe.gd` fromString 同形：`base+料[*]+料[*]>产物`）。

    催化位以 `*` 标记（`Recipe.isCatalystRecipe` 只读首位；同串可还原四字段）。
    配方身份＝本串（观测面 `attrs.cur_recipe` 与编码配方号共用）。
    """
    parts = [recipe.base]
    for i, name in enumerate(recipe.ingredients):
        parts.append(name + ("*" if bool(recipe.catalyst[i]) else ""))
    return "+".join(parts) + ">" + recipe.fused


def recipes_of_ingredient(identifier: str) -> list[Recipe]:
    return _BY_INGREDIENT.get(identifier, [])


def recipes_of_fused(identifier: str) -> list[Recipe]:
    """originatingRecipes（isCraftedItem 精确面；catalog PRODUCT_NAMES
    为同源近似）。"""
    return _BY_FUSED.get(identifier, [])


def class_avail_recipes_of_fused(identifier: str) -> list[Recipe]:
    """originatingRecipes 的 calcClassAvailability 相位切面（CSV+Cauldron）。

    相位 5/6 的配方在 ItemBook.gd:1126 的 classes/craftingDepth/
    appropriation 计算之后才注册（1145/1152）→ 不进该派生面。"""
    return _BY_FUSED_CLASS_AVAIL.get(identifier, [])


def is_crafted_item(identifier: str) -> bool:
    return identifier in _BY_FUSED


# ======================================================================
# Board 条目 + bond 状态机
# ======================================================================


@dataclass
class BondState:
    """Item.curRecipe/bonded* 数据子集。

    cur_recipe 非空 = 物品为 base（主链）；bound_to 非空 = 已作
    ingredient 挂某 base（isBoundAsIngredient，不再可作 base/料）。
    """

    cur_recipe: Recipe | None = None
    bonded: list[str] = field(default_factory=list)  # ingredient uids
    bound_to: str | None = None  # 挂载的 base uid


class BoardItem:
    """整局面棋盘条目（bag 层与物品层同表——is_bag=True 为容器层）。

    几何：occ=世界格元组（L1 (x, y)，x=列 y=行，y-down）。主棋盘=9×7=63
    格矩形（bag 层互斥；普通物品每格落背包类物品容器格——合法性由 run_engine
    放置动作判定）。gem 条目同普通层（occ 独立）。
    """

    def __init__(
        self,
        uid: str,
        identifier: str,
        x: int,
        y: int,
        rot: int,
        occ: tuple[tuple[int, int], ...],
        is_bag: bool,
        is_gem: bool = False,
    ) -> None:
        self.uid = uid
        self.identifier = identifier
        self.x = x
        self.y = y
        self.rot = rot
        self.occ = occ
        self.is_bag = is_bag
        self.is_gem = is_gem
        self.gems: list[str] = []  # 宿主侧 socket 宝石名（槽位序）
        # 宝石侧镶嵌位（S5.1136）：socket_host = 宿主 uid（None = 未镶嵌）；
        # socket_slot = 槽位号（与 host.gems 下标一一对应）。镶嵌态宝石是宿主
        # 子实例：仍在 board.items 内、uid 不变、occ 为空（不占棋盘格）。
        self.socket_host: str | None = None
        self.socket_slot: int = -1
        self.pd: str | None = None  # persistent data（跨回合面，后置）
        # 跨轮私有持久位（= vanilla Item.getData/setData pd 面；S5.176b）：
        # DragonEgg roundsToHatch / FurciferPrime active / Potion full /
        # Card faceUp / Gem gemPower 等。默认空，由 families.init_item_state
        # 在条目创建时按 identifier 初始化。
        self.state: dict[str, Any] = {}
        self.bond = BondState()
        self.placed = True  # False=storage 挂载区
        self.sold = False
        # 锁合成面（vanilla 两个独立位）：locked=isLocked（Item.gd:455/
        # 5984；右键锁 toggle）；fusing=熔炼进行中（Item.gd:6261；
        # startFusing:3497-3506 自身 + fuse:6301 邻件置位）。两态均使
        # isAvailableForCrafting=False（Item.gd:5838-5846）。
        self.locked = False
        self.fusing = False

    # ------------------------------------------------------------- 几何
    def star_cells(self) -> tuple[tuple[int, int], ...]:
        """星格世界坐标（Item.getAffectedCells → affectedCellsCache 半径面）。

        item_master.stars（相对 shape bbox 左上，(row, col)）+ 旋转/平移，
        判据单源 `layout.row_geom`（含悬空负坐标/越界保留）。无几何
        数据 → ()。局部 import（board_parse 反向引用本品防环）。"""
        row = row_by_name(self.identifier)
        if row is None:
            return ()
        try:
            gid = int(row["id"])
        except (KeyError, TypeError, ValueError):
            return ()
        from layout.item_master import shape as master_shape
        from layout.item_master import stars as master_stars
        from layout.row_geom import rotate_shape, rotate_star_cells

        try:
            shape = master_shape(gid)
            rel = master_stars(gid)
        except KeyError:
            return ()
        if not shape or not rel:
            return ()
        h = len(shape)
        w = len(shape[0]) if shape else 0
        return tuple((self.x + c, self.y + r) for r, c in rotate_star_cells(rel, h, w, self.rot))

    def cell_neighbors(self, others: list["BoardItem"]) -> list["BoardItem"]:
        """Inventory.getAdjacentItems（Inventory.gd:712-715）：4-邻格上
        其它 placed 物品（同格上层不判邻）。"""
        out: list[BoardItem] = []
        for other in others:
            if other is self or not other.placed:
                continue
            if any(
                (x + dx, y + dy) in other.occ
                for (x, y) in self.occ
                for (dx, dy) in ((1, 0), (-1, 0), (0, 1), (0, -1))
            ):
                out.append(other)
        return out

    def touched_bags(self, others: list["BoardItem"]) -> list["BoardItem"]:
        """getTouchedBags（3059-3065）：占用格所在的 bag 条目。"""
        out: list[BoardItem] = []
        for it in others:
            if it is not self and it.is_bag and it.placed and any(c in it.occ for c in self.occ):
                out.append(it)
        return out

    # ------------------------------------------------------------- 状态
    @property
    def is_socketed(self) -> bool:
        """是否镶嵌在宿主 socket 内（宿主子实例；`Items/Item.gd:2979-3045`）。"""
        return self.socket_host is not None

    @property
    def cur_recipe(self) -> Recipe | None:
        return self.bond.cur_recipe

    @property
    def bound_to(self) -> str | None:
        return self.bond.bound_to

    @property
    def is_base(self) -> bool:
        return bool(self.bond.bonded)

    @property
    def is_bound_as_ingredient(self) -> bool:
        return self.bond.bound_to is not None

    def progress(self) -> float:
        if self.cur_recipe is None:
            return 0.0
        return len(self.bond.bonded) / float(self.cur_recipe.n_ingredients)

    def ready_to_fuse(self) -> bool:
        """readyToFuse（Item.gd:3512-3514 / Recombobulator.gd:31-35）：
        有配方 → progress==1（超 bond 时 >1 → 永不 ready——源码同构，超量
        由放置序避免）；Recombobulator 无配方 → stable: bonded 非空 /
        unstable: bondedBaseItem 为空（自身非他人原料，可无 bond 自熔——
        空 bond 值=bonusvalue）。"""
        if self.identifier in RECOMBOBULATOR_NAMES:
            if self.identifier == "Stable Recombobulator":
                return bool(self.bond.bonded)
            return self.bond.bound_to is None
        if self.cur_recipe is None:
            return False
        return self.progress() == 1.0

    def is_available_for_crafting(self) -> bool:
        """isAvailableForCrafting（Items/Item.gd:5844-5845）：非 bonded
        原料 ∧ 未锁 ∧ 非 fusing——三条判据不含 placed。`placed` 与
        「镶嵌态宝石」两支由调用点补：候选集过滤用 `can_combine`，
        作邻件资格用 `CraftingManager._is_placed`（= checkNeighbor 的
        `neighbor.isPlaced()`）。"""
        return not self.is_bound_as_ingredient and not self.locked and not self.fusing

    def can_combine(self) -> bool:
        """canCombine（5838-5839）：placed；Gem.gd:393-397 覆写为「镶嵌态恒真」。"""
        return self.placed or (self.is_gem and self.is_socketed)

    def can_start_new_recipe(self) -> bool:
        """canStartNewRecipe（5841-5842）：非 base ∧ 可合成（无 placed）。"""
        return not self.is_base and self.is_available_for_crafting()


class CraftingManager:
    """updateRecipes 状态机（CraftingManager.gd:75-207 直译）。

    每次棋盘变动（放置/移除）由 run_engine 调 item_added/item_removed；
    bond 图贪心确定性无随机。fuse 不在本模块——run_engine 每轮
    shopEnter 按 ready_to_fuse 结算（startRound 时序）。"""

    def __init__(self, items: list[BoardItem]) -> None:
        self.items = items

    def _index(self) -> dict[str, BoardItem]:
        """动态 uid 索引（board 增删后自愈——构造期快照会陈旧）。"""
        return {it.uid: it for it in self.items}

    # ------------------------------------------------------------ 入口
    def item_added(self, uid: str) -> None:
        self._update([uid], [])

    def item_removed(self, uid: str) -> None:
        self._update([], [uid])

    def reset(self) -> None:
        for it in self.items:
            it.bond = BondState()

    def set_locked(self, uid: str, locked: bool) -> None:
        """锁定/解锁（Item.setLocked→lockCombining/unlockCombining，
        Item.gd:6003-6037）：

        - 锁：先置 locked=true，再若 canCombine() → CraftingManager.itemRemoved
          （lockCombining:6025-6035）→ 断链；被断链的原料/base 回 pending 同轮
          重检（updateRecipes:36-54 推回 itemsAvailablePending → 61-68 同批处理）。
        - 解锁：若 canCombine() → CraftingManager.itemAdded（unlockCombining:
          6013-6021）→ 重新参与配方。
        - 非 canCombine（storage 平铺件）无 CraftingManager 信号；locked 位仍生效。
        """
        item = self._index().get(uid)
        if item is None or item.locked == locked:
            return
        item.locked = locked
        if not item.can_combine():
            return
        if locked:
            self._update(added_uids=[], removed_uids=[uid])
        else:
            self._update(added_uids=[uid], removed_uids=[])

    # ------------------------------------------------------------ 主循环
    def _update(self, added_uids: list[str], removed_uids: list[str]) -> None:
        uid_of = self._index()
        # 1) removed 断链 + 被解绑件推回 pending（CraftingManager.gd:36-54）
        pending = list(added_uids)
        removed_set = set(removed_uids)
        for uid in removed_uids:
            item = uid_of.get(uid)
            if item is None:
                continue
            if item.is_base:
                # base 被移：ingredients 全解绑并回 pending（removeBondedBaseItem
                # + removeAllIngredients，36-46）
                for ing_uid in list(item.bond.bonded):
                    ing = uid_of.get(ing_uid)
                    if ing is not None:
                        ing.bond.bound_to = None
                        if ing_uid not in removed_set:
                            pending.append(ing_uid)
                item.bond.bonded.clear()
                item.bond.cur_recipe = None
            elif item.bound_to is not None:
                # 原料被移：所属 base 摘该料并回 pending（47-54）
                base = uid_of.get(item.bound_to)
                if base is not None and uid in base.bond.bonded:
                    base.bond.bonded.remove(uid)
                    if not base.bond.bonded:
                        base.bond.cur_recipe = None
                    if base.uid not in removed_set:
                        pending.append(base.uid)
                item.bond.bound_to = None
        # 2) cleaned = pending 中 placed 或镶嵌态宝石（CraftingManager.gd:61-68）
        cleaned: list[BoardItem] = []
        seen: set[str] = set()
        for uid in pending:
            if uid in seen:
                continue
            seen.add(uid)
            it = uid_of.get(uid)
            if it is not None and it.can_combine():
                cleaned.append(it)
        # 3) 逐 added（pending 序）
        for item in cleaned:
            if not item.is_available_for_crafting():
                continue
            neighbors = self._craftable_neighbors(item)
            if item.cur_recipe is not None:
                if item.progress() < 1.0:
                    for nb in neighbors:
                        if self._check_neighbor(item, item.cur_recipe, nb):
                            self._add_bond(item, item.cur_recipe, nb)
                continue
            # 邻居作 base 收本物（considerAsBond，strict > 先序）
            best_score = 0.0
            best_recipe: Recipe | None = None
            best_base: BoardItem | None = None
            for nb in neighbors:
                if nb.is_bound_as_ingredient:
                    continue
                found = self._consider_as_bond(item, nb)
                if found is not None and found[1] > best_score:
                    best_score = found[1]
                    best_recipe = found[0]
                    best_base = nb
            if best_recipe is not None and best_base is not None:
                self._add_bond(best_base, best_recipe, item)
                continue
            # 自身作 base：逐配方贪心
            best_score = 0.0
            best_recipe = None
            best_bonds: list[BoardItem] = []
            for recipe in recipes_of_base(item.identifier):
                bonds: list[BoardItem] = []
                for nb in neighbors:
                    if len(bonds) >= recipe.n_ingredients:
                        break
                    if (
                        nb.can_start_new_recipe()
                        and self._is_placed(nb)
                        and recipe.fits(nb.identifier, types_of(nb.identifier))
                        and not self._slot_full(recipe, bonds, nb)
                    ):
                        bonds.append(nb)
                progress = len(bonds) / float(recipe.n_ingredients)
                if recipe.is_catalyst_recipe():
                    progress += 0.01
                if recipe.has_bag_ingredient():
                    progress -= 0.02
                if progress > best_score:
                    best_bonds = bonds
                    best_score = progress
                    best_recipe = recipe
            if best_recipe is not None and best_bonds:
                for ing in best_bonds:
                    self._add_bond(item, best_recipe, ing)
        # 4) 星环 bond（recipes_updated 语义：Recombobulator.gd:19 订阅 →
        #    Item.gd:6522-6541 findBondsWithAffectedItems）：对每个 placed
        #    Recombobulator base，星格内非背包类物品可开新配方物直接挂 bond（不设
        #    cur_recipe——vanilla 只 push bondedIngredients；items 遍历序=
        #    插入序，保持 determinism）。
        for base in self.items:
            if (
                not base.placed
                or base.locked
                or base.fusing
                or base.identifier not in RECOMBOBULATOR_NAMES
                or base.is_bound_as_ingredient
            ):
                continue
            stars = set(base.star_cells())
            if not stars:
                continue
            for item in self.items:
                if (
                    item is base
                    or not item.placed
                    or item.is_bag
                    or not item.can_start_new_recipe()
                ):
                    continue
                if not stars.intersection(item.occ):
                    continue
                if item.uid in base.bond.bonded:
                    continue
                base.bond.bonded.append(item.uid)
                item.bond.bound_to = base.uid

    # ------------------------------------------------------------ 判定面
    def _is_placed(self, item: BoardItem) -> bool:
        """isPlaced（Item.gd:958-959；Gem.gd:66-70 覆写：镶嵌态读宿主）。"""
        if item.is_socketed:
            host = self._index().get(str(item.socket_host))
            return host is not None and bool(host.placed)
        return bool(item.placed)

    def _socket_gems_of(self, host: BoardItem) -> list[BoardItem]:
        """宿主 socket 内宝石实例（槽位序；Item.getGems 逐 socket 取值）。"""
        gems = [it for it in self.items if it.socket_host == host.uid]
        gems.sort(key=lambda g: int(g.socket_slot))
        return gems

    def _neighbor_items_and_gems(self, item: BoardItem) -> list[BoardItem]:
        """getNeighborItemsAndGems（Item.gd:5801-5807；Gem.gd:379-391 覆写）。

        平铺件：4-邻件 ＋ 自身 socket 宝石 ＋ 各邻件的 socket 宝石。
        镶嵌态宝石：宿主 ＋ 宿主的同面邻件（减去自身）；宿主不在盘上 → 空
        （Gem.getNeighborItemsAndGems 的储物箱分支）。"""
        if item.is_socketed:
            host = self._index().get(str(item.socket_host))
            if host is None or not host.placed:
                return []
            out = [host, *self._neighbor_items_and_gems(host)]
        else:
            out = list(item.cell_neighbors(self.items))
            out.extend(self._socket_gems_of(item))
            for nb in list(out):
                out.extend(self._socket_gems_of(nb))
        return [nb for nb in out if nb is not item]

    def _craftable_neighbors(self, item: BoardItem) -> list[BoardItem]:
        """getCraftableNeighbors（Item.gd:5809-5820）：上两者过
        isAvailableForCrafting，再接 touched bags。"""
        out = [nb for nb in self._neighbor_items_and_gems(item) if nb.is_available_for_crafting()]
        for bag in item.touched_bags(self.items):
            if bag.is_available_for_crafting() and bag not in out:
                out.append(bag)
        return out

    def _check_neighbor(self, base: BoardItem, recipe: Recipe, nb: BoardItem) -> bool:
        """Recipe.checkNeighbor（143-159）：nb 可开新配方+已在盘+缺料
        （多集减法，类型位恒缺）中 fits nb。"""
        if not nb.can_start_new_recipe():
            return False
        if not self._is_placed(nb):
            return False
        missing = self._missing_ingredients(recipe, base.bond.bonded)
        for name in missing:
            if name in _TYPE_SET:
                if name in types_of(nb.identifier):
                    return True
            elif nb.identifier == name:
                return True
        return False

    def _missing_ingredients(self, recipe: Recipe, bonded_uids: list[str]) -> list[str]:
        """Util.subtractArr(ingredients, bonded descriptors)（Util.gd:
        525-539 多集减法）直译。类型位（枚举 int）与实料位（String
        descriptor）键空间不相交 → 类型位永不被扣、恒缺。"""
        uid_of = self._index()
        bag: Counter[str] = Counter()
        for uid in bonded_uids:
            ing = uid_of.get(uid)
            if ing is not None:
                bag[ing.identifier] += 1
        missing: list[str] = []
        for name in recipe.ingredients:
            if name in _TYPE_SET:
                missing.append(name)
            elif bag[name] > 0:
                bag[name] -= 1
            else:
                missing.append(name)
        return missing

    def _slot_full(self, recipe: Recipe, bonds: list[BoardItem], nb: BoardItem) -> bool:
        """自身作 base 贪心时的「该位已满」判定：把 bonds（本轮拟新增）
        视作已 bond 后查 nb 是否仍 fits 缺料。类型位恒缺 → 仅需对实料
        位做多集减法；nb 匹配任一 remaining 实料位或类型位 → 不满。"""
        uid_of = self._index()
        cur = list(bonds)
        bag: Counter[str] = Counter()
        for uid in [b.uid for b in cur]:
            ing = uid_of.get(uid)
            if ing is not None:
                bag[ing.identifier] += 1
        # 实料位剩余（bonds 已占位扣减）
        remaining: list[str] = []
        for name in recipe.ingredients:
            if name in _TYPE_SET:
                continue
            if bag[name] > 0:
                bag[name] -= 1
            else:
                remaining.append(name)
        if nb.identifier in remaining:
            return False
        # 类型位：nb 含任意类型料位类型 → 不满（类型位不被实料占）
        for name in recipe.ingredients:
            if name in _TYPE_SET and name in types_of(nb.identifier):
                return False
        return True

    def _consider_as_bond(
        self, item: BoardItem, neighbor: BoardItem
    ) -> tuple[Recipe, float] | None:
        """Item.considerAsBond（5910-5937）：neighbor 作 base 收 item。

        - neighbor.curRecipe 非空未满：checkNeighbor 过 → score=
          progressWithNeighbor+0.1×progressBefore；
        - neighbor 无 recipe：其 recipes 里 checkNeighbor 过者 →
          score=1/n_ingredients（Recombobulator 无 CSV 配方 → 恒 None，
          其 bond 由星环步直接建立）。
        返回 (recipe, score)。"""
        if neighbor.cur_recipe is not None:
            if neighbor.progress() >= 1.0:
                return None
            if self._check_neighbor(neighbor, neighbor.cur_recipe, item):
                score = (len(neighbor.bond.bonded) + 1) / float(
                    neighbor.cur_recipe.n_ingredients
                ) + 0.1 * neighbor.progress()
                return (neighbor.cur_recipe, score)
            return None
        best_score = 0.0
        best_recipe: Recipe | None = None
        for r in recipes_of_base(neighbor.identifier):
            if self._check_neighbor(neighbor, r, item):
                s = 1.0 / r.n_ingredients
                if s > best_score:
                    best_score = s
                    best_recipe = r
        if best_recipe is not None:
            return (best_recipe, best_score)
        return None

    # ------------------------------------------------------------ bond 写
    def _add_bond(self, base: BoardItem, recipe: Recipe, ingredient: BoardItem) -> None:
        """addBondedIngredient+addToBaseItem（5938-5952/6045）：无复核
        push（源码同——调用前已过 checkNeighbor/considerAsBond）。"""
        if base.cur_recipe is None:
            base.bond.cur_recipe = recipe
        if ingredient.uid not in base.bond.bonded:
            base.bond.bonded.append(ingredient.uid)
        if ingredient.bond.bound_to is None:
            ingredient.bond.bound_to = base.uid


# ======================================================================
# fuse 结算（Recipe.fuse 数据子集，Utility/Recipe.gd:185-278）
# ======================================================================


def crafting_priority(base: BoardItem, uid_of: dict[str, BoardItem]) -> int:
    """getCraftingPriority（Item.gd:3478-3485）：自身宝石=3／料含宝石=2／其余=1。

    sim 与源码同序：`Util.sortDict`（Util.gd:1603-1609）以
    `DictSorter.sort`（1649-1650，`dict[k1] > dict[k2]`）排序键，
    输出为降序（宝石先结算，混合次之，非宝石最后）。
    """
    if base.is_gem:
        return 3
    for uid in base.bond.bonded:
        ing = uid_of.get(uid)
        if ing is not None and ing.is_gem:
            return 2
    return 1


def fuse_consumes(
    base: BoardItem, uid_of: dict[str, BoardItem]
) -> tuple[list[BoardItem], list[BoardItem]]:
    """熔炼消耗/保留划分（调用方传动态 uid 索引——构造期快照会随增删陈旧）。

    - 消耗 = base + 非催化 bonded（Recipe.gd:187-201 getCatalystBonds/
      getNonCatalystBonds）；镶嵌态宝石作料时由调用方摘槽后销毁
      （Recipe.gd:193-197 `if item.isGem() and item.socket` 分支）。
    - 催化剂（bonded 中 fits 且首位 catalyst）保留：普通催化剂留棋盘原位、
      bond 清空；催化剂为宿主自身槽内宝石时回储物箱（Recipe.gd:190-191）。
    返回 (consumed, kept_catalyst)。
    """
    recipe = base.cur_recipe
    consumed: list[BoardItem] = [base]
    kept: list[BoardItem] = []
    if recipe is not None:
        for uid in list(base.bond.bonded):
            ing = uid_of.get(uid)
            if ing is None:
                continue
            if recipe.catalyst_of(ing.identifier, types_of(ing.identifier)):
                kept.append(ing)
            else:
                consumed.append(ing)
    else:
        for uid in list(base.bond.bonded):
            ing = uid_of.get(uid)
            if ing is not None:
                consumed.append(ing)
    return consumed, kept


# ======================================================================
# 产物生成判据（Recipe.gd:231-278；Item.gd:6450-6451；Piggybank.gd:28-43）
# ======================================================================

#: Piñata 描述符（Piggybank.gd:6 `ItemBook.getDescriptor("Piggy Pinata")`）
PINATA = "Piggy Pinata"
#: 砸开配方首料（Piggybank.gd:7-8、31-34 的 hammerDescriptor／
#: thorsHammerDescriptor；对应 CSV 配方 `Hammer*>Coins`、`Thors Hammer*>Coins`）
SMASH_HAMMERS = ("Hammer", "Thors Hammer")
#: 覆写 allowGeneratingFusionItem 的物品（Piggybank.gd:40-43 本体；Lucky Piggy 经
#: LuckyPiggy.gd:1 继承同一覆写，自身无配方 ⇒ 熔炼链上不触达该判据）
NO_PRODUCT_OVERRIDE = frozenset(("Piggybank", "Lucky Piggy"))


def is_smash_recipe(recipe: Recipe) -> bool:
    """isSmashRecipe（Items/Piggybank.gd:31-34）：首料为 Hammer 或 Thors Hammer。"""
    return recipe.ingredients[0] in SMASH_HAMMERS


def has_pinata(items: Iterable[BoardItem]) -> bool:
    """hasPinata（Items/Piggybank.gd:28-29 → ItemBook.isItemInInventory:326-335）：
    盘面（PlayerInventory）或 socket 内存在 Piggy Pinata。

    储物箱不计——`isItemInInventory` 只认 `Owner.PlayerInventory` 与
    `Owner.Socket`（Item.gd:17-31 枚举），`Owner.PlayerStorageBox` 归
    `isItemOwned`（ItemBook.gd:361-371）。"""
    return any(it.identifier == PINATA and (it.placed or it.is_socketed) for it in items)


def allow_generating_fusion_item(base: BoardItem, recipe: Recipe, pinata: bool) -> bool:
    """allowGeneratingFusionItem（`Recipe.gd:232`；基类 `Item.gd:6450-6451` 恒真；
    覆写 `Items/Piggybank.gd:40-43`：砸开配方且持 Piñata → 假）。

    只在 `Recipe.fuse` 的 else 支被调用（`Recipe.gd:231-232`）——背包类物品产物
    （`:204`）与槽内宝石作基底（`:216`）两支先命中，不查本判据。"""
    if base.identifier in NO_PRODUCT_OVERRIDE and is_smash_recipe(recipe) and pinata:
        return False
    return True
