"""sim.player_state —— 盘面／储物箱／商店／全局的纯数据状态（S5.1186）。

分层口径见 `825/设计-观测面-v8.md §九`：本模块是第一层 `PlayerState`——只装 raw obs
**公开面**（`sim/obs.py::project_shop_obs` 的产物去掉 `_internal` 状态面内部面），不读引擎
对象、不 import 模拟器执行面（`run_engine`／`backend`／`shop` 一律不进本模块）。

装载与导出：`PlayerState.from_raw(raw)` 与 `state.to_raw()`。两个方向都在公开面上逐字段
可逆——同一 raw 装载后导出的公开面与原 raw 逐字段相等（空槽、已购残留、镶嵌态宝石、
已绑配料、交易未开等分支都在装载时定型，不靠缺键猜）。

`_internal` 不进状态：它是 `sim/state_face.py` 导出的状态面内部面（随机流、整局级状态、
商店状态与逐件运行态），`sim/obs_encode.py` 与模型输入一律不读（观测面 v8 的导出面清单）。
raw obs 里没有的量（引擎内部相位、内部计数器、钩子累加器）同样不进，逐条记在
`825/报告/S5.1180-5.1189/S5.1186-纯数据状态与解析视图.md §缺口清单`。

键面清单以本模块的 `META_PUBLIC_KEYS`／`BOARD_ITEM_KEYS`／`STORAGE_ENTRY_KEYS`／
`SHOP_SLOT_KEYS`／`TRADE_KEYS`／`HP_KEYS`／`ATTR_ALWAYS_KEYS`／`ATTR_OPTIONAL_KEYS` 为准，
`sim/test_s51186_player_state.py` 与 `sim/obs.py`／`sim/obs_board.py` 的同名键表逐项对拍
（键面漂移即红）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

#: 棋盘宽高（单源 `sim/board_parse` 的 `BOARD_COLS`／`BOARD_ROWS`；本模块不 import 执行面，
#: 值在此固定并由用例对拍）
BOARD_COLS = 9
BOARD_ROWS = 7

#: raw obs 顶层公开键。`mask`／`placable_cells` 是派生面（由盘面与金币算出）、`opponent`
#: 是对手可见面，三者不进本状态——见报告缺口清单。
TOP_KEYS: tuple[str, ...] = (
    "type",
    "seq",
    "ts",
    "meta",
    "shop",
    "board",
    "storage",
    "trade",
    "hp",
)

#: `meta` 公开键（＝`sim/obs.py::META_KEYS` 去掉状态面内部面 `_internal`）
META_PUBLIC_KEYS: tuple[str, ...] = (
    "round",
    "gold",
    "tries",
    "state",
    "in_combat",
    "phase",
    "edit_mode",
    "sell_board",
    "resetting",
    "selected_class",
    "configured_loadout",
    "effective_mode",
    "rerolls_this_round",
    "rerolls_this_run",
    "reroll_cost",
    "reroll_progress",
    "choose_one_shop",
    "treasure_chance",
    "treasure_capacity",
    "treasure_count",
    "combat_stats",
    "opponent_src",
    "opponent_id",
    "wins",
    "survival_mode",
    "survival_prompt",
    "run_over",
    "lobby_result",
    "run_over_label",
    "opponent_count",
    "opponent_names",
    "shop_ledger",
    "hp_max",
    "stamina_max",
    "stamina_usage",
    "gold_next",
    "rating",
    "rarity_odds",
    "hook_counters",
    "trade_face",
    "sale_slots",
    "round_step_budget",
    "round_steps_used",
    "storage_total",
    "storage_exported",
)

#: 盘面条目键（`sim/obs_board.board_obs` 的 `board.items` 单条；`_internal` 不装）
BOARD_ITEM_KEYS: tuple[str, ...] = (
    "name",
    "instance_id",
    "locked",
    "descriptor",
    "x",
    "y",
    "rot",
    "w",
    "h",
    "cells",
    "floating",
    "attrs",
    "socketed",
    "socket_host",
    "gems",
)

#: 储物箱条目键（`sim/obs_board.storage_obs` 单条；`_internal` 不装）
STORAGE_ENTRY_KEYS: tuple[str, ...] = (
    "idx",
    "name",
    "instance_id",
    "locked",
    "descriptor",
    "placed",
    "price",
    "attrs",
    "socketed",
    "socket_host",
    "gems",
)

#: 商店槽键（`sim/obs_board.shop_obs` 单槽）
SHOP_SLOT_KEYS: tuple[str, ...] = (
    "slot",
    "bought",
    "name",
    "instance_id",
    "descriptor",
    "price",
    "sale_price",
    "on_sale",
    "reserved",
    "rarity",
    "pd",
    "restock_from_gid",
)

#: 交易段键（`sim/trade.py::TradeState.as_dict`）
TRADE_KEYS: tuple[str, ...] = (
    "active",
    "want_item",
    "want_price",
    "give_item",
    "give_price",
    "live_chance",
)

#: 血量段键（`sim/obs_board.hp_obs`）
HP_KEYS: tuple[str, ...] = ("player", "opponent")

#: 商店账本键（`sim/obs_global._shop_ledger`）
SHOP_LEDGER_KEYS: tuple[str, ...] = (
    "bag_pity",
    "sale_acc",
    "unique_acc",
    "rolls_this_run",
    "memory_encountered",
    "bag_pity_left",
    "next_sale_chance",
    "sold_before",
)

#: 交易解析量键（`sim/obs_global._trade_face`）
TRADE_FACE_KEYS: tuple[str, ...] = ("chance", "bonus", "want_place", "give_data")

#: 逐件 `attrs` 的**恒发**键（`sim/obs_layout._item_attrs_json` 无条件产出）
ATTR_ALWAYS_KEYS: tuple[str, ...] = (
    "locked",
    "fusing",
    "bonded",
    "base",
    "cur_recipe",
    "recipe_progress",
    "ready_to_fuse",
    "available_for_crafting",
)

#: 逐件 `attrs` 的**按需**键（存在才发；`pd` 对环、`gems` 对宿主、`gem_host` 对宝石、
#: `deck`／`chain_position` 对卡件）
ATTR_OPTIONAL_KEYS: tuple[str, ...] = (
    "pd",
    "gems",
    "gem_host",
    "deck",
    "chain_position",
)


class PlayerStateError(ValueError):
    """状态装载／导出面违反（缺键、类型不符；硬报错，禁静默回落）。"""


def _require(mapping: Mapping[str, Any], keys: Sequence[str], where: str) -> None:
    missing = [str(k) for k in keys if str(k) not in mapping]
    if missing:
        raise PlayerStateError("%s 缺键 %s——公开面不完整，状态不可装载" % (where, missing))


def _as_int(value: Any, where: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise PlayerStateError("%s 不是整数：%r" % (where, value)) from exc


def _as_float(value: Any, where: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise PlayerStateError("%s 不是浮点数：%r" % (where, value)) from exc


def _frozen_json(value: Any, where: str) -> str:
    """嵌套结构（`combat_stats`）→ 稳定文本（键排序；非 JSON 值硬报错）。"""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise PlayerStateError("%s 不可序列化为 JSON 形态：%r" % (where, value)) from exc


def _thaw_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise PlayerStateError("冻结文本不可还原：%r" % (text,)) from exc


def _hook_counters_of(value: Any) -> tuple[tuple[str, int], ...]:
    """`meta.hook_counters` 映射 → 按键升序的 `(键, 计数)` 元组（S5.1206）。"""
    if not isinstance(value, Mapping):
        raise PlayerStateError("meta.hook_counters 须为映射：%r" % (value,))
    return tuple(
        (str(k), _as_int(v, "meta.hook_counters"))
        for k, v in sorted(value.items())
    )


def _sold_before_of(value: Any, where: str) -> tuple[tuple[str, bool], ...]:
    """`shop_ledger.sold_before` 映射 → 按键升序的 `(物品名, 已卖过)` 元组。"""
    if not isinstance(value, Mapping):
        raise PlayerStateError("%s.sold_before 须为映射：%r" % (where, value))
    return tuple((str(k), bool(v)) for k, v in sorted(value.items()))


# ======================================================================
# 逐件属性面
# ======================================================================
@dataclass(frozen=True)
class ItemAttrs:
    """一件物品的属性面（`attrs` 键）的冻结投影。

    `present` 记该条目实际带了哪些按需键——镶嵌态宝石的 `gem_host: None` 与「没有
    `gem_host` 键」是两种状态，往返必须分得开。
    """

    locked: bool
    fusing: bool
    bonded: tuple[int, ...]
    base: int | None
    cur_recipe: str | None
    recipe_progress: tuple[int, int]
    ready_to_fuse: bool
    available_for_crafting: bool
    pd: str = ""
    gems: tuple[str, ...] = ()
    gem_host: int | None = None
    deck: int | None = None
    chain_position: int = -1
    present: frozenset[str] = frozenset()

    @classmethod
    def from_mapping(cls, attrs: Mapping[str, Any], where: str) -> "ItemAttrs":
        if not isinstance(attrs, Mapping):
            raise PlayerStateError("%s 的 attrs 须为映射：%r" % (where, attrs))
        _require(attrs, ATTR_ALWAYS_KEYS, "%s.attrs" % where)
        prog = attrs["recipe_progress"]
        if not (isinstance(prog, (list, tuple)) and len(prog) == 2):
            raise PlayerStateError(
                "%s.attrs.recipe_progress 须为 [已绑料数, 配方料数]：%r" % (where, prog)
            )
        present = frozenset(str(k) for k in ATTR_OPTIONAL_KEYS if str(k) in attrs)
        rec = attrs["cur_recipe"]
        base = attrs["base"]
        gem_host = attrs.get("gem_host")
        deck = attrs.get("deck")
        return cls(
            locked=bool(attrs["locked"]),
            fusing=bool(attrs["fusing"]),
            bonded=tuple(_as_int(v, "%s.attrs.bonded" % where) for v in attrs["bonded"] or ()),
            base=None if base is None else _as_int(base, "%s.attrs.base" % where),
            cur_recipe=None if rec is None else str(rec),
            recipe_progress=(
                _as_int(prog[0], "%s.attrs.recipe_progress" % where),
                _as_int(prog[1], "%s.attrs.recipe_progress" % where),
            ),
            ready_to_fuse=bool(attrs["ready_to_fuse"]),
            available_for_crafting=bool(attrs["available_for_crafting"]),
            pd=str(attrs.get("pd") or ""),
            gems=tuple(str(g) for g in (attrs.get("gems") or ())),
            gem_host=None if gem_host is None else _as_int(gem_host, "%s.attrs.gem_host" % where),
            deck=None if deck is None else _as_int(deck, "%s.attrs.deck" % where),
            chain_position=_as_int(
                attrs.get("chain_position", -1), "%s.attrs.chain_position" % where
            ),
            present=present,
        )

    def to_mapping(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "pd" in self.present:
            out["pd"] = str(self.pd)
        out["locked"] = bool(self.locked)
        out["fusing"] = bool(self.fusing)
        out["bonded"] = [int(v) for v in self.bonded]
        out["base"] = None if self.base is None else int(self.base)
        if "gems" in self.present:
            out["gems"] = [str(g) for g in self.gems]
        if "gem_host" in self.present:
            out["gem_host"] = None if self.gem_host is None else int(self.gem_host)
        if "deck" in self.present:
            out["deck"] = None if self.deck is None else int(self.deck)
        if "chain_position" in self.present:
            out["chain_position"] = int(self.chain_position)
        out["cur_recipe"] = None if self.cur_recipe is None else str(self.cur_recipe)
        out["recipe_progress"] = [int(self.recipe_progress[0]), int(self.recipe_progress[1])]
        out["ready_to_fuse"] = bool(self.ready_to_fuse)
        out["available_for_crafting"] = bool(self.available_for_crafting)
        return out


@dataclass(frozen=True)
class BoardPiece:
    """盘面一件（有行程位姿；镶嵌态宝石条目 `cells` 为空、位姿取宿主锚点）。

    `socketed`／`socket_host`／`gems` 是条目顶层的镶嵌关系三键（S5.1185 起进公开面）：
    `socket_host` 是宿主实例键 `i{instance_id}`（非镶嵌态为空串），`gems` 是宿主侧槽内
    宝石名表（槽位序）。
    """

    instance_id: int
    gid: int
    name: str
    locked: bool
    x: int
    y: int
    rot: int
    w: int
    h: int
    cells: tuple[tuple[int, int], ...]
    floating: bool
    attrs: ItemAttrs
    socketed: bool
    socket_host: str
    gems: tuple[str, ...]

    @classmethod
    def from_entry(cls, entry: Mapping[str, Any]) -> "BoardPiece":
        where = "board.items[%s]" % (entry.get("name"),)
        _require(entry, BOARD_ITEM_KEYS, where)
        return cls(
            instance_id=_as_int(entry["instance_id"], "%s.instance_id" % where),
            gid=_as_int(entry["descriptor"], "%s.descriptor" % where),
            name=str(entry["name"]),
            locked=bool(entry["locked"]),
            x=_as_int(entry["x"], "%s.x" % where),
            y=_as_int(entry["y"], "%s.y" % where),
            rot=_as_int(entry["rot"], "%s.rot" % where),
            w=_as_int(entry["w"], "%s.w" % where),
            h=_as_int(entry["h"], "%s.h" % where),
            cells=tuple(
                (_as_int(c[0], "%s.cells" % where), _as_int(c[1], "%s.cells" % where))
                for c in entry["cells"] or ()
            ),
            floating=bool(entry["floating"]),
            attrs=ItemAttrs.from_mapping(entry["attrs"], where),
            socketed=bool(entry["socketed"]),
            socket_host=str(entry["socket_host"] or ""),
            gems=tuple(str(g) for g in (entry["gems"] or ())),
        )

    def to_entry(self) -> dict[str, Any]:
        return {
            "name": str(self.name),
            "instance_id": int(self.instance_id),
            "locked": bool(self.locked),
            "descriptor": int(self.gid),
            "x": int(self.x),
            "y": int(self.y),
            "rot": int(self.rot),
            "w": int(self.w),
            "h": int(self.h),
            "cells": [[int(c[0]), int(c[1])] for c in self.cells],
            "floating": bool(self.floating),
            "attrs": self.attrs.to_mapping(),
            "socketed": bool(self.socketed),
            "socket_host": str(self.socket_host),
            "gems": [str(g) for g in self.gems],
        }


@dataclass(frozen=True)
class StoragePiece:
    """储物箱一件（无行程位姿；`placed` 恒假，为往返面保留）。

    镶嵌关系三键同 `BoardPiece`（储物箱里的宝石未入槽时 `socketed=False`、
    `socket_host=""`）。
    """

    idx: int
    instance_id: int
    gid: int
    name: str
    locked: bool
    placed: bool
    price: int
    attrs: ItemAttrs
    socketed: bool
    socket_host: str
    gems: tuple[str, ...]

    @classmethod
    def from_entry(cls, entry: Mapping[str, Any]) -> "StoragePiece":
        where = "storage[%s]" % (entry.get("name"),)
        _require(entry, STORAGE_ENTRY_KEYS, where)
        return cls(
            idx=_as_int(entry["idx"], "%s.idx" % where),
            instance_id=_as_int(entry["instance_id"], "%s.instance_id" % where),
            gid=_as_int(entry["descriptor"], "%s.descriptor" % where),
            name=str(entry["name"]),
            locked=bool(entry["locked"]),
            placed=bool(entry["placed"]),
            price=_as_int(entry["price"], "%s.price" % where),
            attrs=ItemAttrs.from_mapping(entry["attrs"], where),
            socketed=bool(entry["socketed"]),
            socket_host=str(entry["socket_host"] or ""),
            gems=tuple(str(g) for g in (entry["gems"] or ())),
        )

    def to_entry(self) -> dict[str, Any]:
        return {
            "idx": int(self.idx),
            "name": str(self.name),
            "instance_id": int(self.instance_id),
            "locked": bool(self.locked),
            "descriptor": int(self.gid),
            "placed": bool(self.placed),
            "price": int(self.price),
            "attrs": self.attrs.to_mapping(),
            "socketed": bool(self.socketed),
            "socket_host": str(self.socket_host),
            "gems": [str(g) for g in self.gems],
        }


@dataclass(frozen=True)
class ShopSlot:
    """商店一个槽（5 槽固定；空槽 `gid=-1`、已购残留 `rarity="?"`）。"""

    slot: int
    bought: bool
    name: str
    instance_id: int
    gid: int
    price: int
    sale_price: int
    on_sale: bool
    reserved: bool
    rarity: str
    pd: str
    restock_from_gid: int

    @classmethod
    def from_entry(cls, entry: Mapping[str, Any]) -> "ShopSlot":
        where = "shop[slot %s]" % (entry.get("slot"),)
        _require(entry, SHOP_SLOT_KEYS, where)
        return cls(
            slot=_as_int(entry["slot"], "%s.slot" % where),
            bought=bool(entry["bought"]),
            name=str(entry["name"]),
            instance_id=_as_int(entry["instance_id"], "%s.instance_id" % where),
            gid=_as_int(entry["descriptor"], "%s.descriptor" % where),
            price=_as_int(entry["price"], "%s.price" % where),
            sale_price=_as_int(entry["sale_price"], "%s.sale_price" % where),
            on_sale=bool(entry["on_sale"]),
            reserved=bool(entry["reserved"]),
            rarity=str(entry["rarity"]),
            pd=str(entry["pd"]),
            restock_from_gid=_as_int(
                entry["restock_from_gid"], "%s.restock_from_gid" % where
            ),
        )

    def to_entry(self) -> dict[str, Any]:
        return {
            "slot": int(self.slot),
            "bought": bool(self.bought),
            "name": str(self.name),
            "instance_id": int(self.instance_id),
            "descriptor": int(self.gid),
            "price": int(self.price),
            "sale_price": int(self.sale_price),
            "on_sale": bool(self.on_sale),
            "reserved": bool(self.reserved),
            "rarity": str(self.rarity),
            "pd": str(self.pd),
            "restock_from_gid": int(self.restock_from_gid),
        }


@dataclass(frozen=True)
class ShopLedger:
    """商店账本（原始四项 ＋ 派生两项，`825/设计-观测面-v8.md §七 G17`）。"""

    bag_pity: int
    sale_acc: float
    unique_acc: float
    rolls_this_run: int
    memory_encountered: tuple[tuple[str, int], ...]
    bag_pity_left: int
    next_sale_chance: float
    sold_before: tuple[tuple[str, bool], ...]

    @classmethod
    def from_mapping(cls, ledger: Mapping[str, Any]) -> "ShopLedger":
        where = "meta.shop_ledger"
        if not isinstance(ledger, Mapping):
            raise PlayerStateError("%s 须为映射：%r" % (where, ledger))
        _require(ledger, SHOP_LEDGER_KEYS, where)
        encountered = ledger["memory_encountered"] or {}
        if not isinstance(encountered, Mapping):
            raise PlayerStateError("%s.memory_encountered 须为映射" % where)
        return cls(
            bag_pity=_as_int(ledger["bag_pity"], "%s.bag_pity" % where),
            sale_acc=_as_float(ledger["sale_acc"], "%s.sale_acc" % where),
            unique_acc=_as_float(ledger["unique_acc"], "%s.unique_acc" % where),
            rolls_this_run=_as_int(ledger["rolls_this_run"], "%s.rolls_this_run" % where),
            memory_encountered=tuple(
                (str(k), _as_int(v, "%s.memory_encountered" % where))
                for k, v in sorted(encountered.items())
            ),
            bag_pity_left=_as_int(ledger["bag_pity_left"], "%s.bag_pity_left" % where),
            next_sale_chance=_as_float(ledger["next_sale_chance"], "%s.next_sale_chance" % where),
            sold_before=_sold_before_of(ledger["sold_before"], where),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "bag_pity": int(self.bag_pity),
            "sale_acc": float(self.sale_acc),
            "unique_acc": float(self.unique_acc),
            "rolls_this_run": int(self.rolls_this_run),
            "memory_encountered": {str(k): int(v) for k, v in self.memory_encountered},
            "bag_pity_left": int(self.bag_pity_left),
            "next_sale_chance": float(self.next_sale_chance),
            "sold_before": {str(k): bool(v) for k, v in self.sold_before},
        }


@dataclass(frozen=True)
class TradeOffer:
    """交易要约（`trade` 段六键 ＋ `meta.trade_face` 四键，同一交易对的两处投影）。"""

    active: bool
    want_item: str
    give_item: str
    want_price: int
    give_price: int
    live_chance: float
    chance: float
    bonus: int
    want_place: str
    give_data: str

    @classmethod
    def from_sections(cls, trade: Mapping[str, Any], face: Mapping[str, Any]) -> "TradeOffer":
        _require(trade, TRADE_KEYS, "trade")
        if not isinstance(face, Mapping):
            raise PlayerStateError("meta.trade_face 须为映射：%r" % (face,))
        _require(face, TRADE_FACE_KEYS, "meta.trade_face")
        data = face["give_data"]
        return cls(
            active=bool(trade["active"]),
            want_item=str(trade["want_item"] or ""),
            give_item=str(trade["give_item"] or ""),
            want_price=_as_int(trade["want_price"], "trade.want_price"),
            give_price=_as_int(trade["give_price"], "trade.give_price"),
            live_chance=_as_float(trade["live_chance"], "trade.live_chance"),
            chance=_as_float(face["chance"], "meta.trade_face.chance"),
            bonus=_as_int(face["bonus"], "meta.trade_face.bonus"),
            want_place=str(face["want_place"] or ""),
            give_data="" if data is None else str(data),
        )

    def to_trade(self) -> dict[str, Any]:
        return {
            "active": bool(self.active),
            "want_item": (str(self.want_item) if self.want_item else None),
            "want_price": int(self.want_price),
            "give_item": (str(self.give_item) if self.give_item else None),
            "give_price": int(self.give_price),
            "live_chance": float(self.live_chance),
        }

    def to_face(self) -> dict[str, Any]:
        return {
            "chance": float(self.chance),
            "bonus": int(self.bonus),
            "want_place": str(self.want_place),
            "give_data": (str(self.give_data) if self.give_data else None),
        }


@dataclass(frozen=True)
class PlayerMeta:
    """全局面（`meta` 公开键逐字段；`combat_stats` 冻结成 JSON 文本）。

    `trade_face` 四键不在此类：它们与 `trade` 段合成同一个 `TradeOffer`，由 `PlayerState`
    持有，避免同一交易对在状态里存两份。
    """

    round: int
    gold: int
    tries: int
    state: int
    in_combat: bool
    phase: int
    edit_mode: int
    sell_board: bool
    resetting: bool
    selected_class: int
    configured_loadout: int
    effective_mode: int
    rerolls_this_round: int
    rerolls_this_run: int
    reroll_cost: int
    reroll_progress: float
    choose_one_shop: bool
    treasure_chance: float
    treasure_capacity: int
    treasure_count: int
    combat_stats: str
    opponent_src: str
    opponent_id: str
    wins: int
    survival_mode: bool
    survival_prompt: bool
    run_over: bool
    lobby_result: bool
    run_over_label: bool
    opponent_count: int
    opponent_names: tuple[str, ...]
    shop_ledger: ShopLedger
    hp_max: int
    stamina_max: float
    stamina_usage: float
    gold_next: int
    rating: float
    rarity_odds: tuple[float, ...]
    hook_counters: tuple[tuple[str, int], ...]
    sale_slots: tuple[int, ...]
    round_step_budget: int
    round_steps_used: int
    storage_total: int
    storage_exported: int

    @classmethod
    def from_mapping(cls, meta: Mapping[str, Any]) -> "PlayerMeta":
        if not isinstance(meta, Mapping):
            raise PlayerStateError("meta 须为映射：%r" % (meta,))
        _require(meta, META_PUBLIC_KEYS, "meta")
        odds = meta["rarity_odds"]
        if not isinstance(odds, Sequence) or isinstance(odds, (str, bytes)):
            raise PlayerStateError("meta.rarity_odds 须为数值序列：%r" % (odds,))
        return cls(
            round=_as_int(meta["round"], "meta.round"),
            gold=_as_int(meta["gold"], "meta.gold"),
            tries=_as_int(meta["tries"], "meta.tries"),
            state=_as_int(meta["state"], "meta.state"),
            in_combat=bool(meta["in_combat"]),
            phase=_as_int(meta["phase"], "meta.phase"),
            edit_mode=_as_int(meta["edit_mode"], "meta.edit_mode"),
            sell_board=bool(meta["sell_board"]),
            resetting=bool(meta["resetting"]),
            selected_class=_as_int(meta["selected_class"], "meta.selected_class"),
            configured_loadout=_as_int(meta["configured_loadout"], "meta.configured_loadout"),
            effective_mode=_as_int(meta["effective_mode"], "meta.effective_mode"),
            rerolls_this_round=_as_int(meta["rerolls_this_round"], "meta.rerolls_this_round"),
            rerolls_this_run=_as_int(meta["rerolls_this_run"], "meta.rerolls_this_run"),
            reroll_cost=_as_int(meta["reroll_cost"], "meta.reroll_cost"),
            reroll_progress=_as_float(meta["reroll_progress"], "meta.reroll_progress"),
            choose_one_shop=bool(meta["choose_one_shop"]),
            treasure_chance=_as_float(meta["treasure_chance"], "meta.treasure_chance"),
            treasure_capacity=_as_int(meta["treasure_capacity"], "meta.treasure_capacity"),
            treasure_count=_as_int(meta["treasure_count"], "meta.treasure_count"),
            combat_stats=_frozen_json(meta["combat_stats"], "meta.combat_stats"),
            opponent_src=str(meta["opponent_src"]),
            opponent_id=str(meta["opponent_id"]),
            wins=_as_int(meta["wins"], "meta.wins"),
            survival_mode=bool(meta["survival_mode"]),
            survival_prompt=bool(meta["survival_prompt"]),
            run_over=bool(meta["run_over"]),
            lobby_result=bool(meta["lobby_result"]),
            run_over_label=bool(meta["run_over_label"]),
            opponent_count=_as_int(meta["opponent_count"], "meta.opponent_count"),
            opponent_names=tuple(str(n) for n in (meta["opponent_names"] or ())),
            shop_ledger=ShopLedger.from_mapping(meta["shop_ledger"]),
            hp_max=_as_int(meta["hp_max"], "meta.hp_max"),
            stamina_max=_as_float(meta["stamina_max"], "meta.stamina_max"),
            stamina_usage=_as_float(meta["stamina_usage"], "meta.stamina_usage"),
            gold_next=_as_int(meta["gold_next"], "meta.gold_next"),
            rating=_as_float(meta["rating"], "meta.rating"),
            rarity_odds=tuple(_as_float(v, "meta.rarity_odds") for v in odds),
            hook_counters=_hook_counters_of(meta["hook_counters"]),
            sale_slots=tuple(_as_int(v, "meta.sale_slots") for v in (meta["sale_slots"] or ())),
            round_step_budget=_as_int(meta["round_step_budget"], "meta.round_step_budget"),
            round_steps_used=_as_int(meta["round_steps_used"], "meta.round_steps_used"),
            storage_total=_as_int(meta["storage_total"], "meta.storage_total"),
            storage_exported=_as_int(meta["storage_exported"], "meta.storage_exported"),
        )

    def to_mapping(self, trade_face: Mapping[str, Any]) -> dict[str, Any]:
        """`meta` 公开面还原（键序同 `META_PUBLIC_KEYS`；`trade_face` 由调用方给）。"""
        return {
            "round": int(self.round),
            "gold": int(self.gold),
            "tries": int(self.tries),
            "state": int(self.state),
            "in_combat": bool(self.in_combat),
            "phase": int(self.phase),
            "edit_mode": int(self.edit_mode),
            "sell_board": bool(self.sell_board),
            "resetting": bool(self.resetting),
            "selected_class": int(self.selected_class),
            "configured_loadout": int(self.configured_loadout),
            "effective_mode": int(self.effective_mode),
            "rerolls_this_round": int(self.rerolls_this_round),
            "rerolls_this_run": int(self.rerolls_this_run),
            "reroll_cost": int(self.reroll_cost),
            "reroll_progress": float(self.reroll_progress),
            "choose_one_shop": bool(self.choose_one_shop),
            "treasure_chance": float(self.treasure_chance),
            "treasure_capacity": int(self.treasure_capacity),
            "treasure_count": int(self.treasure_count),
            "combat_stats": _thaw_json(self.combat_stats),
            "opponent_src": str(self.opponent_src),
            "opponent_id": str(self.opponent_id),
            "wins": int(self.wins),
            "survival_mode": bool(self.survival_mode),
            "survival_prompt": bool(self.survival_prompt),
            "run_over": bool(self.run_over),
            "lobby_result": bool(self.lobby_result),
            "run_over_label": bool(self.run_over_label),
            "opponent_count": int(self.opponent_count),
            "opponent_names": [str(n) for n in self.opponent_names],
            "shop_ledger": self.shop_ledger.to_mapping(),
            "hp_max": int(self.hp_max),
            "stamina_max": float(self.stamina_max),
            "stamina_usage": float(self.stamina_usage),
            "gold_next": int(self.gold_next),
            "rating": float(self.rating),
            "rarity_odds": [float(v) for v in self.rarity_odds],
            "hook_counters": {str(k): int(v) for k, v in self.hook_counters},
            "sale_slots": [int(v) for v in self.sale_slots],
            "trade_face": {
                "chance": float(trade_face["chance"]),
                "bonus": int(trade_face["bonus"]),
                "want_place": str(trade_face["want_place"]),
                "give_data": trade_face["give_data"],
            },
            "round_step_budget": int(self.round_step_budget),
            "round_steps_used": int(self.round_steps_used),
            "storage_total": int(self.storage_total),
            "storage_exported": int(self.storage_exported),
        }


@dataclass(frozen=True)
class PlayerState:
    """一层纯数据：盘面件表、储物箱件表、商店 5 槽、全局资源、商店账本、交易要约。

    `trade` 段与 `meta.trade_face` 合成一个 `TradeOffer`（同一交易对的两处投影），
    `to_raw()` 按两处分别还原。
    """

    seq: int
    ts: int
    meta: PlayerMeta
    board: tuple[BoardPiece, ...]
    storage: tuple[StoragePiece, ...]
    shop: tuple[ShopSlot, ...]
    trade: TradeOffer
    hp_player: int
    hp_opponent: int

    # ---- 装载 ----
    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "PlayerState":
        """raw obs 公开面 → 状态（只读公开键；`_internal` 与派生段不入）。"""
        if not isinstance(raw, Mapping):
            raise PlayerStateError("raw obs 须为映射：%r" % (raw,))
        _require(raw, ("meta", "shop", "board", "storage", "trade", "hp"), "raw obs")
        board = raw["board"]
        if not isinstance(board, Mapping) or "items" not in board:
            raise PlayerStateError("raw obs 的 board 段缺 items：%r" % (board,))
        hp = raw["hp"]
        if not isinstance(hp, Mapping):
            raise PlayerStateError("raw obs 的 hp 段须为映射：%r" % (hp,))
        _require(hp, HP_KEYS, "hp")
        meta = PlayerMeta.from_mapping(raw["meta"])
        trade = TradeOffer.from_sections(raw["trade"], raw["meta"]["trade_face"])
        return cls(
            seq=_as_int(raw.get("seq", -1), "seq"),
            ts=_as_int(raw.get("ts", 0), "ts"),
            meta=meta,
            board=tuple(BoardPiece.from_entry(e) for e in board["items"] or ()),
            storage=tuple(StoragePiece.from_entry(e) for e in raw["storage"] or ()),
            shop=tuple(ShopSlot.from_entry(e) for e in raw["shop"] or ()),
            trade=trade,
            hp_player=_as_int(hp["player"], "hp.player"),
            hp_opponent=_as_int(hp["opponent"], "hp.opponent"),
        )

    # ---- 导出 ----
    def to_raw(self) -> dict[str, Any]:
        """状态 → raw obs 公开面（编码消费面等价；派生段与对手面不产出）。"""
        return {
            "type": "obs",
            "seq": int(self.seq),
            "ts": int(self.ts),
            "meta": self.meta.to_mapping(self.trade.to_face()),
            "shop": [s.to_entry() for s in self.shop],
            "board": {
                "w": int(BOARD_COLS),
                "h": int(BOARD_ROWS),
                "items": [p.to_entry() for p in self.board],
                "filled": int(sum(len(p.cells) for p in self.board)),
            },
            "storage": [s.to_entry() for s in self.storage],
            "trade": self.trade.to_trade(),
            "hp": {"player": int(self.hp_player), "opponent": int(self.hp_opponent)},
        }

    # ---- 便利投影 ----
    def board_keys(self) -> tuple[str, ...]:
        """盘面件实例键（`i{instance_id}`，序同条目序；L2 图与解析视图的实例身份）。"""
        return tuple("i%d" % int(p.instance_id) for p in self.board)

    def owned_keys(self) -> tuple[str, ...]:
        """已拥有件实例键（盘面与储物箱合并，`instance_id` 升序＝获得序）。"""
        rows = [(int(p.instance_id), 0, i) for i, p in enumerate(self.board)]
        rows += [(int(s.instance_id), 1, i) for i, s in enumerate(self.storage)]
        rows.sort()
        return tuple("i%d" % int(iid) for iid, _w, _i in rows)


__all__ = [
    "ATTR_ALWAYS_KEYS",
    "ATTR_OPTIONAL_KEYS",
    "BOARD_COLS",
    "BOARD_ITEM_KEYS",
    "BOARD_ROWS",
    "BoardPiece",
    "HP_KEYS",
    "ItemAttrs",
    "META_PUBLIC_KEYS",
    "PlayerMeta",
    "PlayerState",
    "PlayerStateError",
    "SHOP_LEDGER_KEYS",
    "SHOP_SLOT_KEYS",
    "STORAGE_ENTRY_KEYS",
    "ShopLedger",
    "ShopSlot",
    "StoragePiece",
    "TOP_KEYS",
    "TRADE_FACE_KEYS",
    "TRADE_KEYS",
    "TradeOffer",
]
