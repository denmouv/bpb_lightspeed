"""sim.obs_encode_craft —— 观测编码的合成派生面（S5.1151／S5.1157／S5.1363）。

单源面：配方号表（`recipe_index`）与配方 token 段（`recipe_rows`：按配方号去重的配方候选、
逐槽到位／缺料、产物 gid 与原料槽 gid），以及合成判定的纯函数面——`craft_item_of` 建单件记录、
`craft_neighbors_of` 取候选邻件、`open_recipes_of` 出可开配方、`craft_options_of` 出两个计数
（分析面用，观测 token 不再承载）。
口径 `825/权威/合成机制.md §二、§三、§六` 与 `825/端到端训练计划.md §三「配方 token 面（v12）」`；
判定所需的 `CraftFlags` 由 `sim/obs_encode_tokens.py` 从 raw attrs 解出（本模块只消费）。

**增量面（S5.1157）**：判定只依赖本件与候选邻件的状态，故静态部分全部按名／按配方缓存
（配方料表、类型词、背包类判据、「本件能否作某配方的料」），单件重算只剩候选邻件扫描；
增量编码器只对 `FaceDelta` 受影响的件调本模块，配方段每步按当前盘面与商店重建。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .obs_encode_rows import board_entries, entry_gid, rec_key, _row_is_socketed_gem
from .obs_encode_schema import N_RECIPE_SLOTS, RECIPE_CAPACITY, ObsEncodeError
from .obs_encode_tokens import craft_flags_of

_RECIPE_INDEX: dict[str, int] = {}


def _recipe_index_map() -> dict[str, int]:
    """配方串 → 稳定配方号（表按配方串排序，跨进程稳定；0 留给「无配方」）。"""
    if not _RECIPE_INDEX:
        from .crafting import RECIPES, recipe_key

        for r in sorted(recipe_key(r) for r in RECIPES):
            _RECIPE_INDEX.setdefault(r, len(_RECIPE_INDEX) + 1)
    return _RECIPE_INDEX


def recipe_index(key: str | None) -> int:
    """配方串 → 稳定配方号（0 = 无配方；表按配方串排序，跨进程稳定）。"""
    if key is None:
        return 0
    got = _recipe_index_map().get(key)
    if got is None:
        raise ObsEncodeError("配方串未登记：%r（当前盘面出现配方表外的配方）" % (key,))
    return got


def recipe_count() -> int:
    """配方总数（id 通道 embedding 表的行数；单源 `crafting.RECIPES`）。"""
    return len(_recipe_index_map())


# ======================================================================
# 合成面（A12 五字段；口径 `825/权威/合成机制.md §二、§三、§六`）
# ======================================================================
@dataclass(frozen=True)
class CraftOptions:
    """A12 后两项（可激活面）：本件作 base 的可开配方条数 ／ 作料可推进的邻件数。"""

    open_recipes: int
    advance_neighbors: int


@dataclass(frozen=True)
class _CraftItem:
    """合成判定用的逐件记录（盘面段；储物箱件不进判定）。"""

    key: str
    gid: int
    name: str
    cells: frozenset
    placed: bool
    socketed: bool
    locked: bool
    fusing: bool
    available: bool
    bonded_ids: tuple[str, ...]
    bound: bool
    cur_recipe: Any
    progress_num: int
    progress_den: int
    gems: tuple[str, ...]

    @property
    def is_base(self) -> bool:
        """`isBaseItem()`：`bondedIngredients` 非空。"""
        return bool(self.bonded_ids)

    @property
    def can_start_new_recipe(self) -> bool:
        """`canStartNewRecipe()`：非 base ∧ `isAvailableForCrafting()`。"""
        return not self.is_base and self.available

    @property
    def recipe_finished(self) -> bool:
        """`isRecipeFinished()`：进度 == 1。"""
        return self.progress_den > 0 and self.progress_num == self.progress_den


class CraftItems(dict):
    """盘面合成记录表（键 = `rec_key`，序 = 对象表盘面段序；附按名索引）。

    按名索引只收 socket 宝石（候选邻件构成里的「自家与邻件的 socket 宝石」一项），
    由 `reindex()` 在一次扫描内重建（逐件扫描是 O(件数)，与判定本身同阶）。
    """

    by_name: dict[str, list[_CraftItem]]

    def __init__(self) -> None:
        super().__init__()
        self.by_name = {}

    def reindex(self) -> "CraftItems":
        """重建按名索引（socket 宝石 → 记录）。"""
        self.by_name = {}
        for rec in self.values():
            if rec.socketed:
                self.by_name.setdefault(rec.name, []).append(rec)
        return self


def craft_item_of(entry: Mapping[str, Any]) -> _CraftItem:
    """单条盘面条目 → 合成判定记录（增量与全量共用同一实现）。"""
    attrs = entry.get("attrs") or {}
    if not isinstance(attrs, Mapping):
        raise ObsEncodeError("条目 attrs 须为映射（name=%r）" % (entry.get("name"),))
    flags = craft_flags_of(attrs)
    recipe = None
    if flags.cur_recipe is not None:
        recipe = _recipe_by_key().get(flags.cur_recipe)
        if recipe is None:
            raise ObsEncodeError("配方串未登录配方表：%r" % (flags.cur_recipe,))
    socketed = bool(_row_is_socketed_gem(entry))
    return _CraftItem(
        key=rec_key(entry),
        gid=entry_gid(entry),
        name=str(entry.get("name") or ""),
        cells=frozenset((int(c[0]), int(c[1])) for c in (entry.get("cells") or ())),
        placed=not socketed,
        socketed=socketed,
        locked=bool(attrs.get("locked", False)),
        fusing=bool(attrs.get("fusing", False)),
        available=flags.available_for_crafting,
        bonded_ids=tuple("i%d" % int(u) for u in (attrs.get("bonded") or ())),
        bound=attrs.get("base") is not None,
        cur_recipe=recipe,
        progress_num=flags.progress_num,
        progress_den=flags.progress_den,
        gems=tuple(str(g) for g in (attrs.get("gems") or ())),
    )


def _craft_items(raw: Mapping[str, Any]) -> CraftItems:
    """盘面段 → 合成判定记录表（键 = `rec_key`，序 = 对象表盘面段序）。"""
    out = CraftItems()
    for entry in board_entries(raw):
        rec = craft_item_of(entry)
        out[rec.key] = rec
    return out.reindex()


_RECIPE_BY_KEY: dict[str, Any] | None = None
_GID_BY_NAME: dict[str, int] = {}
_INGREDIENTS: dict[int, tuple] = {}
_FIT_MEMO: dict[tuple[str, int], bool] = {}


def _recipe_by_key() -> dict[str, Any]:
    """配方串 → `crafting.Recipe`（跨进程稳定；缓存）。"""
    global _RECIPE_BY_KEY
    if _RECIPE_BY_KEY is None:
        from .crafting import RECIPES, recipe_key

        _RECIPE_BY_KEY = {recipe_key(r): r for r in RECIPES}
    return _RECIPE_BY_KEY


def _ingredients_of(recipe: Any) -> tuple:
    """配方的料项表（`Recipe.ingredients` 快照；配方对象是模块级常量，按 `id` 缓存）。"""
    got = _INGREDIENTS.get(id(recipe))
    if got is None:
        got = tuple(str(i) for i in recipe.ingredients)
        _INGREDIENTS[id(recipe)] = got
    return got


def _gid_of_name(identifier: str) -> int:
    got = _GID_BY_NAME.get(str(identifier))
    if got is None:
        from layout.item_data_csv import row_by_name

        row = row_by_name(str(identifier))
        got = int(row["id"]) if row is not None else -1
        _GID_BY_NAME[str(identifier)] = got
    return got


def _fits_ingredient(item: _CraftItem, ingredient: str) -> bool:
    """`fitsIngredient`：类型成分看词表命中，实料成分看 gid 相等。"""
    from .crafting import is_type_ingredient_name, types_of

    if is_type_ingredient_name(str(ingredient)):
        return str(ingredient) in types_of(str(item.name))
    return _gid_of_name(str(ingredient)) == int(item.gid)


def _recipe_fits(recipe: Any, bonds: Sequence[_CraftItem], neighbor: _CraftItem) -> bool:
    """`Recipe.checkNeighbor(curBonds, neighbor)`（`Recipe.gd:143-159`）。

    无已绑料（最常见档）走按 (邻件名, 配方) 的记忆表；有已绑料时按多集减法现算。
    """
    if not neighbor.can_start_new_recipe or not neighbor.placed:
        return False
    if bonds:
        return any(_fits_ingredient(neighbor, ing) for ing in _missing(recipe, bonds))
    key = (neighbor.name, id(recipe))
    got = _FIT_MEMO.get(key)
    if got is None:
        got = any(_fits_ingredient(neighbor, ing) for ing in _ingredients_of(recipe))
        _FIT_MEMO[key] = got
    return got


def _missing(recipe: Any, bonds: Sequence[_CraftItem]) -> tuple[str, ...]:
    """`Util.subtractArr(ingredients, 已绑料描述符)`（多集减法；类型料永不扣减）。"""
    from collections import Counter as _Counter

    bag = _Counter()
    for bond in bonds:
        bag[str(bond.name)] += 1
    out: list[str] = []
    for ingredient in _ingredients_of(recipe):
        if bag.get(str(ingredient), 0) > 0:
            bag[str(ingredient)] -= 1
            continue
        out.append(str(ingredient))
    return tuple(out)


def craft_neighbors_of(item: _CraftItem, items: CraftItems) -> tuple[_CraftItem, ...]:
    """`getCraftableNeighbors()`（`Item.gd:5801-5820`）。

    构成（`825/权威/合成机制.md §二·3`）：4-邻格上的已放置件 ＋ 自身 socket 宝石 ＋
    各邻件的 socket 宝石 ＋ 触碰到的背包类物品；逐件过 `isAvailableForCrafting()`。
    """
    out: list[_CraftItem] = []
    seen: set[str] = set()

    def _push(rec: _CraftItem | None) -> None:
        if rec is None or rec.key == item.key or rec.key in seen:
            return
        if not rec.available:
            return
        seen.add(rec.key)
        out.append(rec)

    adjacent: list[_CraftItem] = []
    if item.cells and not item.socketed:
        near: set[tuple[int, int]] = set()
        for cx, cy in item.cells:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                cell = (int(cx) + dx, int(cy) + dy)
                if cell not in item.cells:
                    near.add(cell)
        for other in items.values():
            if other.key == item.key or other.socketed or not other.cells:
                continue
            if other.cells & near:
                adjacent.append(other)
    for host in [item, *adjacent]:
        for name in host.gems:
            for other in items.by_name.get(str(name), ()):
                _push(other)
    for other in adjacent:
        _push(other)
    if not item.socketed and not item_is_bag_name(item.name) and item.cells:
        for other in items.values():
            if other.key == item.key or not other.cells:
                continue
            if not item_is_bag_name(other.name):
                continue
            if other.cells & item.cells:
                _push(other)
    return tuple(out)


_BAG_NAME: dict[str, bool] = {}


def item_is_bag_name(identifier: str) -> bool:
    """identifier 是否背包类物品（CSV `type` 列 ＝ `Bag`；容器层判据）。"""
    got = _BAG_NAME.get(str(identifier))
    if got is None:
        from layout.item_data_csv import row_by_name

        row = row_by_name(str(identifier))
        got = bool(row) and str(row.get("type") or "") == "Bag"
        _BAG_NAME[str(identifier)] = got
    return got


def open_recipes_of(item: _CraftItem, items: CraftItems) -> tuple[Any, ...]:
    """本件作基底的可开配方（`descriptor.recipes` 里存在候选邻件命中的那些，逐配方去重）。"""
    from .crafting import recipes_of_base

    neighbors = craft_neighbors_of(item, items)
    return tuple(
        recipe
        for recipe in recipes_of_base(item.name)
        if any(_recipe_fits(recipe, (), nb) for nb in neighbors)
    )


def advance_neighbors_of(item: _CraftItem, items: CraftItems) -> tuple[_CraftItem, ...]:
    """本件作原料可推进的邻件（`nb.considerAsBond(本件)` 非空，`合成机制.md §二·3`）。"""
    from .crafting import recipes_of_base

    out: list[_CraftItem] = []
    for nb in craft_neighbors_of(item, items):
        if nb.cur_recipe is not None:
            if nb.recipe_finished:
                continue
            if _recipe_fits(nb.cur_recipe, _bonds_of(nb, items), item):
                out.append(nb)
            continue
        if any(_recipe_fits(recipe, (), item) for recipe in recipes_of_base(nb.name)):
            out.append(nb)
    return tuple(out)


def craft_options_of(item: _CraftItem, items: CraftItems) -> CraftOptions:
    """可激活面两计数：`[可开配方条数, 可推进邻件数]`（分析面用，观测 token v12 不承载）。"""
    return CraftOptions(
        open_recipes=len(open_recipes_of(item, items)),
        advance_neighbors=len(advance_neighbors_of(item, items)),
    )


def _bonds_of(item: _CraftItem, items: CraftItems) -> tuple[_CraftItem, ...]:
    """本件的已绑料记录（`attrs.bonded` 的实例号 → 盘面记录；缺件即拒绝）。"""
    missing = [uid for uid in item.bonded_ids if uid not in items]
    if missing:
        raise ObsEncodeError(
            "盘面件 %s(%s) 的已绑料 %r 不在盘面段——已绑料描述符不可定"
            % (item.name, item.key, missing)
        )
    return tuple(items[uid] for uid in item.bonded_ids)


# ======================================================================
# 配方 token 段（v12；口径 `825/端到端训练计划.md §三「配方 token 面（v12）」`）
# ======================================================================
#: 配方来源优先级（激活 ＞ 可开 ＞ 商店参与；超容量按此序取前 `RECIPE_CAPACITY` 条）
PRIORITY_ACTIVE = 0
PRIORITY_OPEN = 1
PRIORITY_SHOP = 2


@dataclass(frozen=True)
class RecipeRow:
    """一条配方 token 的取值面（按配方号去重）。

    `slots` 是 `N_RECIPE_SLOTS` 个原料槽 gid：已到位槽取已绑料件 gid，未到位槽取该槽要求
    的原料 gid（类型料与空槽记 −1）。`slot_ready`／`slot_missing` 逐槽给位，`slot_n` 是
    配方料数（`Recipe.ingredients` 长度）、`bound_n` 是已到位数、`ready` 是全槽到位位
    （＝`readyToFuse`，观测面 v12 用它取代原 A12 的 `craft_ready` 列）。

    多方参与记录：`base_keys`（作基底可开此配方的件）、`active_keys`（已激活此配方的基底件）、
    `bound_keys`（已绑料件，到位）、`ingredient_keys`（作原料命中的已拥有件）、`shop_slots`
    （作原料命中的商店槽）。槽位面取实例序最小的已激活基底（`active_keys[0]`）的绑定状态。
    """

    recipe_key: str
    recipe_index: int
    product_gid: int
    slots: tuple[int, ...]
    slot_ready: tuple[int, ...]
    slot_missing: tuple[int, ...]
    slot_n: int
    bound_n: int
    ready: bool
    base_keys: tuple[str, ...] = ()
    active_keys: tuple[str, ...] = ()
    bound_keys: tuple[str, ...] = ()
    ingredient_keys: tuple[str, ...] = ()
    shop_slots: tuple[int, ...] = ()

    @property
    def active(self) -> bool:
        return bool(self.active_keys)

    @property
    def priority(self) -> int:
        """候选来源优先级（激活／可开／仅商店参与）。"""
        if self.active_keys:
            return PRIORITY_ACTIVE
        if self.base_keys:
            return PRIORITY_OPEN
        return PRIORITY_SHOP


_ITEM_RECIPES: dict[str, tuple[Any, ...]] = {}
_PRODUCT_GID: dict[int, int] = {}
_SLOT_GIDS: dict[int, tuple[int, ...]] = {}


def recipes_of_item(name: str) -> tuple[Any, ...]:
    """某物品名可参与的配方（配方料位命中，含类型料；按名缓存）。"""
    got = _ITEM_RECIPES.get(str(name))
    if got is None:
        from .crafting import RECIPES, types_of

        types = types_of(str(name))
        got = tuple(r for r in RECIPES if r.fits(str(name), types))
        _ITEM_RECIPES[str(name)] = got
    return got


def _product_gid_of(recipe: Any) -> int:
    got = _PRODUCT_GID.get(id(recipe))
    if got is None:
        got = int(_gid_of_name(recipe.fused))
        _PRODUCT_GID[id(recipe)] = got
    return got


def recipe_slot_gids(recipe: Any) -> tuple[int, ...]:
    """配方原料槽的要求 gid（类型料与空槽记 −1；长度固定 `N_RECIPE_SLOTS`）。"""
    got = _SLOT_GIDS.get(id(recipe))
    if got is None:
        gids = [_gid_of_name(str(ing)) for ing in _ingredients_of(recipe)]
        got = tuple(gids[:N_RECIPE_SLOTS]) + (-1,) * max(0, N_RECIPE_SLOTS - len(gids))
        _SLOT_GIDS[id(recipe)] = got
    return got


def _slot_state(
    bound: Sequence[_CraftItem], n_ing: int
) -> tuple[tuple[int, ...], tuple[int, ...], int, bool]:
    """已绑料序列 → （到位位, 缺料位, 已到位数, 全槽到位位）。"""
    n = int(n_ing)
    ready = [0] * N_RECIPE_SLOTS
    missing = [0] * N_RECIPE_SLOTS
    for i in range(min(n, N_RECIPE_SLOTS)):
        if i < len(bound):
            ready[i] = 1
        else:
            missing[i] = 1
    return (
        tuple(ready),
        tuple(missing),
        min(len(bound), n),
        bool(n) and len(bound) >= n,
    )


def recipe_rows(
    raw: Mapping[str, Any],
    items: CraftItems | None = None,
    *,
    stats: dict[str, int] | None = None,
) -> tuple[RecipeRow, ...]:
    """当前公开面 → 配方 token 候选（按配方号去重，序 = 来源优先级 → 配方号）。

    三个来源：①盘面件的激活配方（`curRecipe`）；②盘面件作基底的可开配方（存在候选邻件命中
    `checkNeighbor([], nb)`）；③商店件的参与配方（该件名称／类型命中某配方料位）。三类都只收
    **未完成**的配方：完成后的基底件已被产物替换、`curRecipe` 置空，自然不在候选内。
    `stats` 给定时写入候选数与截断数（`candidates`／`kept`）。
    """
    from .crafting import recipe_key

    items = _craft_items(raw) if items is None else items
    board = board_entries(raw)
    order = sorted(
        (rec_key(e) for e in board), key=lambda k: int(str(k)[1:])
    )
    active_bonds: dict[str, tuple[_CraftItem, ...]] = {}
    base_keys: dict[str, list[str]] = {}
    active_keys: dict[str, list[str]] = {}
    shop_slots: dict[str, list[int]] = {}

    def _add(recipe: Any, *, base: str | None, slot: int | None) -> str:
        key = recipe_key(recipe)
        if slot is not None:
            shop_slots.setdefault(key, []).append(int(slot))
        elif base is not None:
            base_keys.setdefault(key, []).append(base)
        return key

    for key in order:
        rec = items.get(key)
        if rec is None:
            continue
        if rec.cur_recipe is not None:
            rkey = _add(rec.cur_recipe, base=key, slot=None)
            active_keys.setdefault(rkey, []).append(key)
            active_bonds.setdefault(rkey, _bonds_of(rec, items))
        for recipe in open_recipes_of(rec, items):
            _add(recipe, base=key, slot=None)
    for slot, entry in enumerate(raw.get("shop") or ()):
        name = str(entry.get("name") or "")
        if not name or int(entry_gid(entry)) < 0 or bool(entry.get("bought", False)):
            continue
        for recipe in recipes_of_item(name):
            _add(recipe, base=None, slot=slot)

    from .crafting import RECIPES, recipe_key as _rk

    by_key = {_rk(r): r for r in RECIPES}
    rows: list[tuple[int, int, RecipeRow]] = []
    for rkey in sorted({*base_keys, *active_keys, *shop_slots}, key=lambda k: recipe_index(k)):
        recipe = by_key.get(rkey)
        if recipe is None:
            raise ObsEncodeError("配方串未登录配方表：%r" % (rkey,))
        n_ing = len(_ingredients_of(recipe))
        bound = active_bonds.get(rkey, ())
        slot_ready, slot_missing, bound_n, ready = _slot_state(bound, n_ing)
        required = recipe_slot_gids(recipe)
        slots = tuple(
            (int(bound[i].gid) if i < len(bound) else int(required[i]))
            for i in range(N_RECIPE_SLOTS)
        )
        row = RecipeRow(
            recipe_key=rkey,
            recipe_index=recipe_index(rkey),
            product_gid=_product_gid_of(recipe),
            slots=slots,
            slot_ready=slot_ready,
            slot_missing=slot_missing,
            slot_n=int(n_ing),
            bound_n=int(bound_n),
            ready=bool(ready),
            base_keys=tuple(base_keys.get(rkey, ())),
            active_keys=tuple(active_keys.get(rkey, ())),
            bound_keys=tuple(r.key for r in bound),
            ingredient_keys=(),
            shop_slots=tuple(sorted(set(shop_slots.get(rkey, ())))),
        )
        rows.append((row.priority, row.recipe_index, row))
    rows.sort(key=lambda t: (t[0], t[1]))
    kept = rows[: int(RECIPE_CAPACITY)]
    if stats is not None:
        stats["candidates"] = len(rows)
        stats["kept"] = len(kept)
    out: list[RecipeRow] = []
    for _prio, _idx, row in kept:
        hits = [
            rec_key(entry)
            for entry in board
            if _fits_recipe_ingredient(row.recipe_key, str(entry.get("name") or ""),
                                       int(entry_gid(entry)))
        ]
        out.append(
            RecipeRow(
                **{
                    **row.__dict__,
                    "ingredient_keys": tuple(dict.fromkeys(hits)),
                }
            )
        )
    return tuple(out)


def _fits_recipe_ingredient(recipe_key: str, name: str, gid: int) -> bool:
    """某物品是否命中该配方的某个料位（类型料看词表命中，实料看 gid 相等）。"""
    from .crafting import is_type_ingredient_name, types_of

    recipe = _recipe_by_key().get(str(recipe_key))
    if recipe is None:
        raise ObsEncodeError("配方串未登录配方表：%r" % (recipe_key,))
    types = types_of(str(name))
    for ingredient in _ingredients_of(recipe):
        if is_type_ingredient_name(str(ingredient)):
            if str(ingredient) in types:
                return True
            continue
        if int(_gid_of_name(str(ingredient))) == int(gid):
            return True
    return False
