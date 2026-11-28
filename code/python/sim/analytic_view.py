"""sim.analytic_view —— 纯函数解析视图（S5.1186）。

分层口径见 `825/设计-观测面-v8.md §九`：本模块是第二层 `AnalyticView`——输入一层的
`sim/player_state.PlayerState`，输出关系面 20 通道的实例级关系集、逐件逐效果点的
`n`／阈值／差值／`k`／`base`、合成可达（配方号／进度／`ready_to_fuse`／
`available_for_crafting`／两个计数）、价格（件价值／商店槽价与打折价）与概率
（稀有度分布、下一槽打折概率、交易概率）。

**判据全部调用既有单源模块**：

| 解析量 | 单源入口 |
|---|---|
| 星格四通道＋空格＋内容物＋镶嵌＋卡链＋充能两路 | `sim/obs_encode_l2.full_cache`（内部走 `layout/rel_star`／`rel_inside`／`rel_embed`／`rel_charge_recv` 与 `sim/combat_prepare.card_chain_walk`） |
| 合成绑定／全盘作用 | `sim/rel_channels.extra_edges`（判据 `layout/rel_global`） |
| 交易要约边 | `sim/obs_encode_trade.wanted_gid`（判据 `sim/trade.py::matches` 的 gid 面） |
| 效果点逐行 | `sim/obs_encode_points.point_table` |
| 合成可达 | `sim/obs_encode_craft._craft_items`／`craft_options_of`／`recipe_index` |
| 件价值 | `sim/obs_encode_feats.static_face`（CSV `price` 列） |
| 逐件售价 | `sim/prices.sell_price_of`（`getSellPrice` 单源：`ceil(price*0.5)`，Cog 覆写为 0） |
| 概率 | `sim/shop_data`：`rarity_odds_for_round`／`sale_chance_of`／`trade_chance_of`（三项全由公开面重算） |

**纯函数**：不引用引擎对象、不读全局状态、不写盘；同一输入两次调用逐位相同。本模块不
import `run_engine`／`backend`／`shop`——三项概率的判据（稀有度表、打折钩子规则、CSV
`shopChance` 面）已在非引擎单源 `sim/shop_data.py`，可直接调用；下一槽打折概率的钩子
计数由公开面 `meta.hook_counters` 装载。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from layout.item_data_csv import identifier_of

from .classes_data import CLASS_ORDER
from .crafting import recipe_key
from .obs_encode_craft import _craft_items, craft_options_of, recipe_index
from .obs_encode_feats import static_face
from .obs_encode_l2 import L2Cache, full_cache
from .obs_encode_points import PointTable, point_table
from .obs_encode_rows import board_entries, rec_key
from .obs_encode_schema import REL_CHANNELS
from .obs_encode_tokens import craft_flags_of
from .obs_encode_tokens import L2Edge
from .obs_encode_trade import wanted_gid
from .player_state import PlayerState
from .prices import sell_price_of
from .rel_channels import (
    KIND_TRADE,
    _PHASE_BY_KIND,
    channel_ledger,
    channel_values,
    extra_edges,
)
from .shop_data import (
    BAG_PITY_TIMER,
    SALE_CHANCE,
    rarity_odds_for_round,
    sale_chance_of,
    ShopItem,
    ShopPool,
    trade_chance_of,
)


class AnalyticViewError(ValueError):
    """解析视图输入／输出面违反（硬报错，禁静默回落）。"""


# ======================================================================
# 关系面
# ======================================================================
@dataclass(frozen=True)
class RelationRecord:
    """一条实例级关系记录：五段 `(源实例, 通道, 目标实例, count, phase)` ＋ 结构字段。

    `dst_instance = 0` 表示交易要约行的目标（`trade_b` 行无实例号）；`value_channel` 是
    空格面的值面通道名，`via` 是充能接收的驱动路（`cells`／`lightning`）。编码侧的
    `trade_token`（交易行的 token 位次）不进本记录——它是 token 面的内部索引，
    `825/权威/盘面解析面.md §二` 的结构字段清单无此项。
    """

    src_instance: int
    channel: str
    dst_instance: int
    count: int
    phase: str
    columns: tuple[str, ...]
    value_channel: str = ""
    gem_mode: str = ""
    socket_index: int = -1
    step: int = -1
    rank: int = -1
    delivery: str = ""
    via: str = ""
    scale: int = -1

    def face(self) -> tuple:
        """逐字段面（对拍用）。"""
        return (
            int(self.src_instance),
            str(self.channel),
            int(self.dst_instance),
            int(self.count),
            str(self.phase),
            tuple(str(c) for c in self.columns),
            str(self.value_channel),
            str(self.gem_mode),
            int(self.socket_index),
            int(self.step),
            int(self.rank),
            str(self.delivery),
            str(self.via),
            int(self.scale),
        )

    def sort_key(self) -> tuple:
        head = REL_CHANNELS.index(str(self.columns[0]))
        return (
            int(self.src_instance),
            head,
            int(self.dst_instance),
            int(self.step),
            int(self.rank),
            int(self.socket_index),
        )

    def as_edge(self) -> L2Edge:
        """记录 → `L2Edge`（账本统计与通道列换算共用；端点取实例号）。"""
        return L2Edge(
            src=int(self.src_instance),
            dst=int(self.dst_instance),
            kind=str(self.channel),
            count=int(self.count),
            channel=str(self.value_channel or self.via),
            gem_mode=str(self.gem_mode),
            socket_index=int(self.socket_index),
            step=int(self.step),
            rank=int(self.rank),
            delivery=str(self.delivery),
            scale=int(self.scale),
        )


def _instance_of(key: Any) -> int:
    """实例键 `i{instance_id}` → 实例号（解析视图的实例身份，同 raw obs `instance_id`）。"""
    if isinstance(key, int):
        return int(key)
    text = str(key)
    if not text.startswith("i"):
        raise AnalyticViewError("关系边端点不是实例键：%r" % (key,))
    try:
        return int(text[1:])
    except ValueError as exc:
        raise AnalyticViewError("关系边端点实例号不可解析：%r" % (key,)) from exc


def _record_of_edge(edge: L2Edge) -> RelationRecord:
    """`L2Edge`（端点可为实例键字符串）→ 一条关系记录（结构字段按通道另挂）。

    `scale` 只在为正时记（`-1` = 该条无归一分母），与 `sim/rel_channels.rel_records` 同口径；
    无配方件的合成绑定边料数为 0，属于「无分母」。
    """
    kind = str(edge.kind)
    phase = _PHASE_BY_KIND.get(kind)
    if phase is None:
        raise AnalyticViewError("关系边类无 phase 登记：%r" % (kind,))
    cols = tuple(name for name, _value in channel_values(edge))
    scale = int(edge.scale)
    return RelationRecord(
        src_instance=int(_instance_of(edge.src)),
        channel=str(kind),
        dst_instance=int(_instance_of(edge.dst)),
        count=int(edge.count),
        phase=str(phase),
        columns=cols,
        value_channel=(str(edge.channel) if kind == "empty_space" else ""),
        gem_mode=(str(edge.gem_mode) if kind == "embedded" else ""),
        socket_index=(int(edge.socket_index) if kind == "embedded" else -1),
        step=(int(edge.step) if kind == "charge_step" else -1),
        rank=(int(edge.rank) if kind == "card_chain" else -1),
        delivery=(str(edge.delivery) if kind == "AffectsInside" else ""),
        via=(str(edge.channel) if kind == "charge_received" else ""),
        scale=(scale if scale > 0 else -1),
    )


def relation_records(state: PlayerState) -> tuple[RelationRecord, ...]:
    """状态 → 全部实例级关系记录（三路来源：行几何、raw 属性面、交易面）。"""
    raw = state.to_raw()
    cache: L2Cache = full_cache(raw)
    out: list[RelationRecord] = []
    for (
        src,
        dst,
        kind,
        channel,
        gem_mode,
        socket_index,
        step,
        rank,
        delivery,
        scale,
        count,
    ) in cache.key_edges():
        out.append(
            _record_of_edge(
                L2Edge(
                    src=src,
                    dst=dst,
                    kind=str(kind),
                    count=int(count),
                    channel=str(channel),
                    gem_mode=str(gem_mode),
                    socket_index=int(socket_index),
                    step=int(step),
                    rank=int(rank),
                    delivery=str(delivery),
                    scale=int(scale),
                )
            )
        )
    for edge in extra_edges(raw, cache):
        out.append(_record_of_edge(edge))
    gid_want = int(wanted_gid(raw))
    if gid_want >= 0:
        trade_cols = tuple(
            name for name, _v in channel_values(L2Edge(src=0, dst=0, kind=KIND_TRADE))
        )
        for piece in tuple(state.board) + tuple(state.storage):
            if int(piece.gid) == gid_want:
                out.append(
                    RelationRecord(
                        src_instance=int(piece.instance_id),
                        channel=KIND_TRADE,
                        dst_instance=0,
                        count=1,
                        phase=str(_PHASE_BY_KIND[KIND_TRADE]),
                        columns=trade_cols,
                    )
                )
    out.sort(key=RelationRecord.sort_key)
    return tuple(out)


# ======================================================================
# 效果点
# ======================================================================
@dataclass(frozen=True)
class PointView:
    """一件的一个效果点一行（`n`、阈值、差值、`k`、`base` 与缺失分类）。"""

    instance_id: int
    pid: str
    pid_index: int
    term: int
    face: str
    missing: str
    n: float | None
    threshold: float | None
    diff: float | None
    k: float | None
    base: float | None
    n_missing: str

    def face_tuple(self) -> tuple:
        return (
            int(self.instance_id),
            str(self.pid),
            int(self.pid_index),
            int(self.term),
            str(self.face),
            str(self.missing),
            self.n,
            self.threshold,
            self.diff,
            self.k,
            self.base,
            str(self.n_missing),
        )


@dataclass(frozen=True)
class PointViewTable:
    """点表（行 ＋ 账本），与 `sim/obs_encode_points.PointTable` 同形但端点为实例号。"""

    rows: tuple[PointView, ...]
    ledger: Mapping[str, Any]

    @property
    def n_rows(self) -> int:
        return len(self.rows)


def point_views(state: PlayerState) -> PointViewTable:
    """状态 → 点表（判据单源 `sim/obs_encode_points.point_table`）。"""
    raw = state.to_raw()
    table: PointTable = point_table(raw, cache=full_cache(raw))
    key_iid = {rec_key(e): int(e.get("instance_id", 0) or 0) for e in board_entries(raw)}
    out: list[PointView] = []
    for row in table.rows:
        iid = key_iid.get(str(row.key))
        if iid is None:
            raise AnalyticViewError("点表行的实例键不在盘面条目内：%r" % (row.key,))
        out.append(
            PointView(
                instance_id=int(iid),
                pid=str(row.pid),
                pid_index=int(row.pid_index),
                term=int(row.term),
                face=str(row.face),
                missing=str(row.missing),
                n=row.n,
                threshold=row.threshold,
                diff=row.diff,
                k=row.k,
                base=row.base,
                n_missing=str(row.n_missing),
            )
        )
    return PointViewTable(rows=tuple(out), ledger=dict(table.ledger))


# ======================================================================
# 合成可达
# ======================================================================
@dataclass(frozen=True)
class CraftView:
    """一件的合成可达面（配方号／进度／两布尔／两个计数）。"""

    instance_id: int
    gid: int
    recipe_id: int
    progress_num: int
    progress_den: int
    ready_to_fuse: bool
    available_for_crafting: bool
    open_recipes: int
    advance_neighbors: int

    def face(self) -> tuple:
        return (
            int(self.instance_id),
            int(self.gid),
            int(self.recipe_id),
            int(self.progress_num),
            int(self.progress_den),
            bool(self.ready_to_fuse),
            bool(self.available_for_crafting),
            int(self.open_recipes),
            int(self.advance_neighbors),
        )


def craft_views(state: PlayerState) -> tuple[CraftView, ...]:
    """状态 → 逐件合成可达（只盘面段；储物箱件不进合成判定）。"""
    raw = state.to_raw()
    items = _craft_items(raw)
    out: list[CraftView] = []
    for entry in board_entries(raw):
        rec = items[rec_key(entry)]
        attrs = entry.get("attrs") or {}
        flags = craft_flags_of(attrs)
        opts = craft_options_of(rec, items)
        recipe = None if rec.cur_recipe is None else recipe_key(rec.cur_recipe)
        out.append(
            CraftView(
                instance_id=int(entry.get("instance_id", 0) or 0),
                gid=int(rec.gid),
                recipe_id=int(recipe_index(recipe)),
                progress_num=int(flags.progress_num),
                progress_den=int(flags.progress_den),
                ready_to_fuse=bool(flags.ready_to_fuse),
                available_for_crafting=bool(flags.available_for_crafting),
                open_recipes=int(opts.open_recipes),
                advance_neighbors=int(opts.advance_neighbors),
            )
        )
    return tuple(out)


# ======================================================================
# 价格
# ======================================================================
@dataclass(frozen=True)
class PriceRow:
    """一件的价格面（件价值＝CSV `price` 列；逐件售价＝`getSellPrice` 单源）。"""

    instance_id: int
    gid: int
    value: float
    sell: float

    def face(self) -> tuple:
        return (
            int(self.instance_id),
            int(self.gid),
            float(self.value),
            float(self.sell),
        )


@dataclass(frozen=True)
class ShopPriceRow:
    """商店一个槽的价格面（槽价与打折价；`sale_price` 即 `getSellPrice` 的实例值）。"""

    slot: int
    gid: int
    price: int
    sale_price: int
    on_sale: bool

    def face(self) -> tuple:
        return (
            int(self.slot),
            int(self.gid),
            int(self.price),
            int(self.sale_price),
            bool(self.on_sale),
        )


def price_rows(state: PlayerState) -> tuple[PriceRow, ...]:
    """逐件价格（已拥有件：盘面与储物箱合并，`instance_id` 升序）。

    `value` 取 CSV `price` 列（`static_face`），`sell` 取逐件售价单源
    `sim/prices.sell_price_of`（`getSellPrice`，Cog 覆写为 0）——gid → identifier
    走 `layout.item_data_csv.identifier_of` 的权威口径。
    """
    rows: list[tuple[int, int]] = [(int(p.instance_id), int(p.gid)) for p in state.board]
    rows += [(int(s.instance_id), int(s.gid)) for s in state.storage]
    rows.sort()
    return tuple(
        PriceRow(
            instance_id=int(iid),
            gid=int(gid),
            value=float(static_face(gid).get("value", 0.0)),
            sell=float(sell_price_of(identifier_of(int(gid)))),
        )
        for iid, gid in rows
    )


def shop_price_rows(state: PlayerState) -> tuple[ShopPriceRow, ...]:
    """商店 5 槽的价格面（装载面：`sim/obs_board.shop_obs` 由引擎现算导出）。"""
    return tuple(
        ShopPriceRow(
            slot=int(s.slot),
            gid=int(s.gid),
            price=int(s.price),
            sale_price=int(s.sale_price),
            on_sale=bool(s.on_sale),
        )
        for s in state.shop
    )


# ======================================================================
# 概率
# ======================================================================
#: 职业序号 → 职业名（`sim/classes_data.CLASS_ORDER`，`meta.selected_class` 的序）
def _class_name_of(index: int) -> str:
    try:
        return CLASS_ORDER[int(index)]
    except IndexError as exc:
        raise AnalyticViewError("meta.selected_class 越界：%r" % (index,)) from exc


def owned_scan(state: PlayerState) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """公开面 → 持有件扫描序（在场／背包态两份 identifier 序列）。

    序＝引擎 `board.items` 的插入序，按 `instance_id` 升序还原；镶嵌态条目
    （`socketed=True`）不进持有面（与 `ShopSampler._iter_board_items` 同口径）。
    """
    rows: list[tuple[int, bool, str]] = []
    for piece in state.board:
        if piece.socketed:
            continue
        rows.append((int(piece.instance_id), True, identifier_of(int(piece.gid))))
    for entry in state.storage:
        if entry.socketed:
            continue
        rows.append((int(entry.instance_id), False, identifier_of(int(entry.gid))))
    rows.sort()
    inventory = tuple(name for _iid, placed, name in rows if placed)
    storage = tuple(name for _iid, placed, name in rows if not placed)
    return inventory, storage


def _shop_item(pool: ShopPool, identifier: str) -> ShopItem:
    """identifier → 池条目（未知 identifier 硬报错，禁静默回落）。"""
    item = pool.by_name(str(identifier))
    if item is None:
        raise AnalyticViewError("商店槽标识不在池表内：%r" % (identifier,))
    return item


@dataclass(frozen=True)
class ChanceView:
    """概率面（稀有度分布、下一槽打折概率、交易概率：三项都由公开面重算）。"""

    rarity_odds: tuple[float, ...]
    bag_pity: int
    bag_pity_left: int
    next_sale_chance: float
    trade_chance: float
    trade_bonus: int
    trade_active: bool
    trade_want: str
    trade_give: str
    trade_want_place: str
    want_gid: int

    def face(self) -> tuple:
        return (
            tuple(float(v) for v in self.rarity_odds),
            int(self.bag_pity),
            int(self.bag_pity_left),
            float(self.next_sale_chance),
            float(self.trade_chance),
            int(self.trade_bonus),
            bool(self.trade_active),
            str(self.trade_want),
            str(self.trade_give),
            str(self.trade_want_place),
            int(self.want_gid),
        )


def chance_view(
    state: PlayerState,
    *,
    load_exclusive: bool = True,
    inventory: Sequence[str] | None = None,
    storage: Sequence[str] | None = None,
) -> ChanceView:
    """状态 → 概率面（三项重算，判据全在非引擎单源）。

    - 稀有度分布：`sim/shop_data.rarity_odds_for_round(meta.round)`；
    - 下一槽打折概率：`sale_acc ＋ min{未购槽的 getSaleChance}`（无未购槽取
      `SALE_CHANCE`；`Shop.gd:778-786` 的先 flip 后累加次序 ⇒ > 1.3 必出打折）；
    - 交易概率：`Sellbox.getTradeChance` 面（`sim/shop_data.trade_chance_of`）。

    `inventory`／`storage` 给定时替换持有件扫描序（「换一件持有物后的新概率」
    的 what-if 求值面）；缺省取 `owned_scan(state)`。`load_exclusive` 是池构建
    标志（`RunConfig.load_exclusive`；true=全量行，训练路径默认）。
    """
    pool = ShopPool(_class_name_of(int(state.meta.selected_class)),
                    load_exclusive=bool(load_exclusive))
    scan = owned_scan(state)
    inv = scan[0] if inventory is None else tuple(str(n) for n in inventory)
    store = scan[1] if storage is None else tuple(str(n) for n in storage)
    ledger = state.meta.shop_ledger
    round_num = int(state.meta.round)
    counters = {str(k): int(v) for k, v in state.meta.hook_counters}
    sale_chances: list[float] = []
    for slot in state.shop:
        if bool(slot.bought) or int(slot.gid) < 0:
            continue
        sale_chances.append(
            sale_chance_of(_shop_item(pool, slot.name), inv, store, round_num,
                           counters, pool)
        )
    next_sale = float(ledger.sale_acc) + (
        min(sale_chances) if sale_chances else float(SALE_CHANCE))
    trade_chance, trade_bonus = trade_chance_of(inv, pool)
    trade = state.trade
    return ChanceView(
        rarity_odds=tuple(float(v) for v in rarity_odds_for_round(round_num)),
        bag_pity=int(ledger.bag_pity),
        bag_pity_left=int(BAG_PITY_TIMER - int(ledger.bag_pity)),
        next_sale_chance=next_sale,
        trade_chance=float(trade_chance),
        trade_bonus=int(trade_bonus),
        trade_active=bool(trade.active),
        trade_want=str(trade.want_item),
        trade_give=str(trade.give_item),
        trade_want_place=str(trade.want_place),
        want_gid=int(wanted_gid(state.to_raw())),
    )


# ======================================================================
# 解析视图记录
# ======================================================================
@dataclass(frozen=True)
class AnalyticView:
    """一份解析量记录（关系／效果点／合成可达／价格／概率 ＋ 账本）。"""

    relations: tuple[RelationRecord, ...]
    points: PointViewTable
    crafts: tuple[CraftView, ...]
    prices: tuple[PriceRow, ...]
    shop_prices: tuple[ShopPriceRow, ...]
    chances: ChanceView
    ledgers: Mapping[str, Any]

    @classmethod
    def of(cls, state: PlayerState, *, load_exclusive: bool = True) -> "AnalyticView":
        """状态 → 解析视图（同一输入逐位相同；不写盘、不读全局状态）。"""
        if not isinstance(state, PlayerState):
            raise AnalyticViewError("解析视图的输入须为 PlayerState：%r" % (type(state),))
        rels = relation_records(state)
        points = point_views(state)
        crafts = craft_views(state)
        ledger = channel_ledger(tuple(r.as_edge() for r in rels))
        ledger["relations"] = int(len(rels))
        ledger["points"] = int(points.n_rows)
        ledger["crafts"] = int(len(crafts))
        return cls(
            relations=rels,
            points=points,
            crafts=crafts,
            prices=price_rows(state),
            shop_prices=shop_price_rows(state),
            chances=chance_view(state, load_exclusive=load_exclusive),
            ledgers=ledger,
        )

    # ---- 便利投影（对拍用） ----
    def relation_faces(self) -> tuple[tuple, ...]:
        return tuple(r.face() for r in self.relations)

    def point_faces(self) -> tuple[tuple, ...]:
        return tuple(r.face_tuple() for r in self.points.rows)

    def craft_faces(self) -> tuple[tuple, ...]:
        return tuple(c.face() for c in self.crafts)

    def price_faces(self) -> tuple[tuple, ...]:
        return tuple(r.face() for r in self.prices)

    def shop_price_faces(self) -> tuple[tuple, ...]:
        return tuple(r.face() for r in self.shop_prices)

    def chance_face(self) -> tuple:
        return self.chances.face()


__all__ = [
    "AnalyticView",
    "AnalyticViewError",
    "ChanceView",
    "CraftView",
    "PointView",
    "PointViewTable",
    "PriceRow",
    "RelationRecord",
    "ShopPriceRow",
    "chance_view",
    "craft_views",
    "owned_scan",
    "point_views",
    "price_rows",
    "relation_records",
    "shop_price_rows",
]
