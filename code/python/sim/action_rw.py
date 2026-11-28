"""sim.action_rw —— 八类原子动作的状态读写面表（S5.1154；S5.1181 增「交换」）。

三处共用本表：①增量编码（`ObsEncoder` 按写面判断哪些行要重算）；②状态拷贝裁剪（树节点
只拷读面覆盖的字段）；③后续拆分（按读写面切模块边界）。

**状态字段口径**＝公共状态（`sim/obs.py::project_shop_obs` 的 raw obs）的**源字段**：
逐条目字段（盘面／储物箱／商店槽）与全局面源字段（`meta`／`trade`／`hp`）。派生投影
（`mask`／`placable_cells`／`board.filled`／`reroll_cost`／`gold_next`／`rarity_odds`／
`stamina_max`／`stamina_usage`／`bag_pity_left`／`next_sale_chance`／`trade_face`／
逐件 `ready_to_fuse`／`available_for_crafting`／`craft_options`）不入表：它们由源字段
与静态表算出，改动源字段即按行重算。

**写面**＝该动作改写到的源字段（条目增删与段内序由 `board.items`／`storage.items` 承载，
逐条目字段只记「同一实例的值被改写」）。**读面**分两层：
  * `DECISION_READS`＝三段面掩码与对象表对本步公共状态的读（全体决策共用一份）；
  * `ActionRW.reads`＝引擎原语执行链读到的源字段（逐动作一份，反事实探针可证）。
两层都由 `retain/verify_action_rw.py` 与 `sim/test_s51154_action_rw.py` 在真实对局上核对：
写面逐步差分双侧零差异，读面「决策层访问追踪」与「引擎层逐字段反事实」双侧零差异。

动作代号序同 `sim/action_face.OP_*`（对象三类／操作八名的三段面；出售与交换在交易态二选一）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

# ======================================================================
# 段
# ======================================================================
SEC_BOARD = "board"
SEC_STORAGE = "storage"
SEC_SHOP = "shop"
SEC_META = "meta"
SEC_TRADE = "trade"
SEC_HP = "hp"
SECTIONS = (SEC_BOARD, SEC_STORAGE, SEC_SHOP, SEC_META, SEC_TRADE, SEC_HP)

#: 逐条目属性键（`sim/obs_layout.py::_item_attrs_json` 的源字段；派生两键不在内）
ATTR_KEYS = (
    "pd",
    "locked",
    "fusing",
    "bonded",
    "base",
    "gems",
    "gem_host",
    "deck",
    "chain_position",
    "cur_recipe",
    "recipe_progress",
)


@dataclass(frozen=True)
class FieldSpec:
    """一个状态字段（`fid` = `段.字段`；逐条目字段的值为 `{条目键: 取值}` 映射）。"""

    fid: str
    section: str
    per_entry: bool
    note: str = ""


def _entry_field(section: str, name: str, note: str = "") -> FieldSpec:
    return FieldSpec("%s.%s" % (section, name), section, True, note)


def _flat_field(fid: str, section: str, note: str = "") -> FieldSpec:
    return FieldSpec(fid, section, False, note)


FIELDS: tuple[FieldSpec, ...] = (
    # ---- 盘面（条目序 = 对象表序 = token 序）----
    _flat_field("board.items", SEC_BOARD, "盘面条目身份序列（含序；增删即变）"),
    _entry_field(SEC_BOARD, "name"),
    _entry_field(SEC_BOARD, "descriptor"),
    _entry_field(SEC_BOARD, "x"),
    _entry_field(SEC_BOARD, "y"),
    _entry_field(SEC_BOARD, "rot"),
    _entry_field(SEC_BOARD, "cells"),
    *(_entry_field(SEC_BOARD, key) for key in ATTR_KEYS),
    # ---- 储物箱（条目序 = raw obs 段序）----
    _flat_field("storage.items", SEC_STORAGE, "储物箱条目身份序列（含序）"),
    _entry_field(SEC_STORAGE, "name"),
    _entry_field(SEC_STORAGE, "descriptor"),
    _entry_field(SEC_STORAGE, "price"),
    _entry_field(SEC_STORAGE, "locked"),
    *(_entry_field(SEC_STORAGE, key) for key in ATTR_KEYS if key != "locked"),
    # ---- 商店槽（定长 5；条目键 = 槽号）----
    _entry_field(SEC_SHOP, "name"),
    _entry_field(SEC_SHOP, "descriptor"),
    _entry_field(SEC_SHOP, "price"),
    _entry_field(SEC_SHOP, "sale_price"),
    _entry_field(SEC_SHOP, "on_sale"),
    _entry_field(SEC_SHOP, "reserved"),
    _entry_field(SEC_SHOP, "bought"),
    _entry_field(SEC_SHOP, "rarity"),
    _entry_field(SEC_SHOP, "pd", "报价实例持久位（环 randEffects；S5.1251 进公开面）"),
    # ---- 全局源字段 ----
    _flat_field("meta.gold", SEC_META),
    _flat_field("meta.round", SEC_META),
    _flat_field("meta.tries", SEC_META),
    _flat_field("meta.wins", SEC_META),
    _flat_field("meta.rerolls_this_round", SEC_META),
    _flat_field("meta.rerolls_this_run", SEC_META),
    _flat_field("meta.choose_one_shop", SEC_META),
    _flat_field("meta.state", SEC_META),
    _flat_field("meta.in_combat", SEC_META),
    _flat_field("meta.run_over", SEC_META),
    _flat_field("meta.edit_mode", SEC_META),
    _flat_field("meta.hp_max", SEC_META),
    _flat_field("meta.sale_slots", SEC_META, "首店强制打折槽（S5.1251 进公开面）"),
    _flat_field("meta.shop_ledger.bag_pity", SEC_META),
    _flat_field("meta.shop_ledger.sale_acc", SEC_META),
    _flat_field("meta.shop_ledger.unique_acc", SEC_META),
    _flat_field("meta.shop_ledger.rolls_this_run", SEC_META),
    _flat_field("meta.shop_ledger.memory_encountered", SEC_META),
    # ---- 交易面 ----
    _flat_field("trade.active", SEC_TRADE),
    _flat_field("trade.want_item", SEC_TRADE),
    _flat_field("trade.want_price", SEC_TRADE),
    _flat_field("trade.give_item", SEC_TRADE),
    _flat_field("trade.give_price", SEC_TRADE),
    _flat_field("trade.live_chance", SEC_TRADE),
    # ---- 血量 ----
    _flat_field("hp.player", SEC_HP),
    _flat_field("hp.opponent", SEC_HP),
)

FIELD_IDS: tuple[str, ...] = tuple(f.fid for f in FIELDS)
FIELD_BY_ID: dict[str, FieldSpec] = {f.fid: f for f in FIELDS}


# ======================================================================
# 状态面展开与差分
# ======================================================================
def _attrs(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    got = entry.get("attrs")
    return got if isinstance(got, Mapping) else {}


def _entry_value(section: str, name: str, entry: Mapping[str, Any]) -> Any:
    """逐条目字段取值（盘面／储物箱共用属性键；商店槽取段内键）。"""
    if section == SEC_SHOP:
        return entry.get(name)
    if name in ("name", "descriptor", "x", "y", "rot", "cells", "price"):
        got = entry.get(name)
        if isinstance(got, list):
            return tuple(tuple(c) for c in got)
        return got
    if name == "locked":
        attrs = _attrs(entry)
        return attrs.get("locked", entry.get("locked"))
    got = _attrs(entry).get(name)
    if isinstance(got, list):
        return tuple(got)
    return got


def _entries(section: str, raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if section == SEC_BOARD:
        from . import lineup_std as LS

        return list(LS.board_entry_order(raw))
    if section == SEC_STORAGE:
        return list(raw.get("storage") or [])
    if section == SEC_SHOP:
        return list(raw.get("shop") or [])
    raise KeyError(section)


def _entry_key(entry: Mapping[str, Any], idx: int, section: str = "") -> Any:
    """条目身份键：商店槽取槽号（定长段，跨改写稳定）；其余取实例号。"""
    if section == SEC_SHOP:
        return int(entry.get("slot", idx) or idx)
    iid = int(entry.get("instance_id", 0) or 0)
    if iid > 0:
        return iid
    name = str(entry.get("name") or "")
    return ("slot%d" % idx) if not name else ("%s@%d" % (name, idx))


_META_GETTERS: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], Any]] = {}


def _meta_field(fid: str, getter: Callable[[Mapping[str, Any], Mapping[str, Any]], Any]) -> None:
    _META_GETTERS[fid] = getter


def _ledger(name: str) -> Callable[[Mapping[str, Any], Mapping[str, Any]], Any]:
    return lambda m, raw: (m.get("shop_ledger") or {}).get(name)


_meta_field("meta.gold", lambda m, raw: m.get("gold"))
_meta_field("meta.round", lambda m, raw: m.get("round"))
_meta_field("meta.tries", lambda m, raw: m.get("tries"))
_meta_field("meta.wins", lambda m, raw: m.get("wins"))
_meta_field("meta.rerolls_this_round", lambda m, raw: m.get("rerolls_this_round"))
_meta_field("meta.rerolls_this_run", lambda m, raw: m.get("rerolls_this_run"))
_meta_field("meta.choose_one_shop", lambda m, raw: m.get("choose_one_shop"))
_meta_field("meta.state", lambda m, raw: m.get("state"))
_meta_field("meta.in_combat", lambda m, raw: m.get("in_combat"))
_meta_field("meta.run_over", lambda m, raw: m.get("run_over"))
_meta_field("meta.edit_mode", lambda m, raw: m.get("edit_mode"))
_meta_field("meta.hp_max", lambda m, raw: m.get("hp_max"))
_meta_field("meta.sale_slots", lambda m, raw: tuple(m.get("sale_slots") or ()))
_meta_field("meta.shop_ledger.bag_pity", _ledger("bag_pity"))
_meta_field("meta.shop_ledger.sale_acc", _ledger("sale_acc"))
_meta_field("meta.shop_ledger.unique_acc", _ledger("unique_acc"))
_meta_field("meta.shop_ledger.rolls_this_run", _ledger("rolls_this_run"))
_meta_field(
    "meta.shop_ledger.memory_encountered",
    lambda m, raw: tuple(
        sorted(((m.get("shop_ledger") or {}).get("memory_encountered") or {}).items())
    ),
)
_TRADE_KEYS = ("active", "want_item", "want_price", "give_item", "give_price", "live_chance")
_HP_KEYS = ("player", "opponent")


def state_face(raw: Mapping[str, Any]) -> dict[str, Any]:
    """raw obs → 状态面（`fid` → 取值；逐条目字段按段内条目序给 `{条目键: 值}` 映射）。

    取值只走公共状态（不回读引擎）；用途＝写面差分（`diff_face`）与读写面核对。
    """
    meta = raw.get("meta") or {}
    trade = raw.get("trade") or {}
    hp = raw.get("hp") or {}
    out: dict[str, Any] = {}
    for fid, getter in _META_GETTERS.items():
        out[fid] = getter(meta, raw)
    for key in _TRADE_KEYS:
        out["trade." + key] = trade.get(key)
    for key in _HP_KEYS:
        out["hp." + key] = hp.get(key)
    for section in (SEC_BOARD, SEC_STORAGE, SEC_SHOP):
        entries = _entries(section, raw)
        if section == SEC_BOARD:
            out["board.items"] = tuple(_entry_key(e, i, section) for i, e in enumerate(entries))
        elif section == SEC_STORAGE:
            out["storage.items"] = tuple(_entry_key(e, i, section) for i, e in enumerate(entries))
        for spec in FIELDS:
            if spec.section != section or not spec.per_entry:
                continue
            name = spec.fid.split(".", 1)[1]
            out[spec.fid] = {
                _entry_key(e, i, section): _entry_value(section, name, e)
                for i, e in enumerate(entries)
            }
    return out


def changed_rows(before: Mapping[str, Any], after: Mapping[str, Any], fid: str) -> tuple[Any, ...]:
    """逐条目字段的变更条目键（同一实例的值变化；条目增删由 `*.items` 记）。"""
    if not FIELD_BY_ID[fid].per_entry:
        raise KeyError("字段 %s 不是逐条目字段" % fid)
    old = before.get(fid) or {}
    new = after.get(fid) or {}
    if not isinstance(old, Mapping) or not isinstance(new, Mapping):
        raise KeyError("字段 %s 的值不是映射" % fid)
    return tuple(sorted((k for k in old if k in new and old[k] != new[k]), key=str))


def diff_face(before: Mapping[str, Any], after: Mapping[str, Any]) -> tuple[str, ...]:
    """状态面差分 → 变了的字段 id（升序；字段集合为表内全集）。

    逐条目字段按**同一实例**的值比较——条目增删由该段的 `*.items` 字段承载，
    故新增件的属性不冒充「属性被改写」。
    """
    out = []
    for fid in FIELD_IDS:
        if FIELD_BY_ID[fid].per_entry:
            if changed_rows(before, after, fid):
                out.append(fid)
        elif before.get(fid) != after.get(fid):
            out.append(fid)
    return tuple(out)


# ======================================================================
# 决策层读面（三段面掩码与对象表；全体决策共用一份）
# ======================================================================
#: 掩码判定链读到的源字段（`face.objects` ＋ `face.build_masks` ＋ `face.check_action`）。
#: 逐条由 `sim/test_s51154_action_rw.py::traced_fields` 的访问路径追踪给出，双侧核对。
DECISION_READS: tuple[str, ...] = (
    "board.items",
    "board.name",
    "board.descriptor",
    "board.x",
    "board.y",
    "board.rot",
    "board.cells",
    "board.locked",
    "board.gems",
    "board.gem_host",
    "storage.items",
    "storage.name",
    "storage.descriptor",
    "storage.locked",
    "shop.name",
    "shop.descriptor",
    "shop.sale_price",
    "shop.bought",
    "shop.reserved",
    "meta.gold",
    "meta.choose_one_shop",
    "meta.in_combat",
    "meta.run_over",
    "trade.active",
    "trade.want_item",
)


# ======================================================================
# 动作 → 读写面
# ======================================================================
@dataclass(frozen=True)
class ActionRW:
    """一类原子动作的读写面（`op` 序同 `sim/action_face.OP_*`）。"""

    op: int
    name: str
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    note: str = ""

    def missing(self) -> tuple[str, ...]:
        """表内自检：读写面里未登记的字段 id。"""
        return tuple(fid for fid in self.reads + self.writes if fid not in FIELD_BY_ID)


_LEDGER_WRITES = (
    "meta.shop_ledger.bag_pity",
    "meta.shop_ledger.sale_acc",
    "meta.shop_ledger.unique_acc",
    "meta.shop_ledger.rolls_this_run",
    "meta.shop_ledger.memory_encountered",
)
_SHOP_WRITES = (
    "shop.name",
    "shop.descriptor",
    "shop.price",
    "shop.sale_price",
    "shop.on_sale",
    "shop.reserved",
    "shop.bought",
    "shop.rarity",
)
_TRADE_WRITES = (
    "trade.active",
    "trade.want_item",
    "trade.want_price",
    "trade.give_item",
    "trade.give_price",
    "trade.live_chance",
)

ACTION_RW: tuple[ActionRW, ...] = (
    ActionRW(
        op=0,
        name="place",
        reads=(
            "board.locked",
            "board.fusing",
            "meta.gold",
            "meta.choose_one_shop",
            "meta.shop_ledger.memory_encountered",
            "shop.price",
            "shop.sale_price",
            "shop.on_sale",
            "shop.bought",
        ),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
            "meta.gold",
            "meta.choose_one_shop",
            *_LEDGER_WRITES,
            "trade.live_chance",
            *_SHOP_WRITES,
            "shop.pd",
        ),
        note=(
            "已拥有物品三条编译路径（落板／入箱／锚点镶嵌；盘面件重摆先收后落）；"
            "商店槽上是购买即落板／入箱／镶嵌（含 onBought 生成与替换件、选一轮买一重掷）"
        ),
    ),
    ActionRW(
        op=1,
        name="lock",
        reads=("board.locked",),
        writes=("board.locked", "storage.locked"),
        note="幂等 toggle；锁经 CraftingManager 断链/解锁重检（合成语料下另改 bond 字段）",
    ),
    ActionRW(
        op=2,
        name="sell",
        reads=(),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.gems",
            "board.gem_host",
            "storage.items",
            "meta.gold",
        ),
        note="半价回款并走 onItemSold 面；背包内容物与槽内宝石回流储物箱；不改交易面（换物走「交换」）",
    ),
    ActionRW(
        op=3,
        name="freeze",
        reads=("meta.choose_one_shop", "shop.reserved", "shop.bought"),
        writes=("shop.reserved",),
        note="选一商店（技能轮/子类轮）一律拒绝",
    ),
    ActionRW(
        op=4,
        name="unfreeze",
        reads=("meta.choose_one_shop", "shop.reserved", "shop.bought"),
        writes=("shop.reserved",),
        note="同 freeze（reserved toggle 的反向）",
    ),
    ActionRW(
        op=5,
        name="reroll",
        reads=(
            "meta.gold",
            "meta.choose_one_shop",
            "meta.shop_ledger.bag_pity",
            "meta.shop_ledger.sale_acc",
            "meta.shop_ledger.rolls_this_run",
            "meta.shop_ledger.memory_encountered",
            "shop.price",
            "shop.sale_price",
            "shop.on_sale",
            "shop.bought",
            "shop.reserved",
        ),
        writes=(
            "meta.gold",
            "meta.rerolls_this_round",
            "meta.rerolls_this_run",
            "meta.choose_one_shop",
            *_LEDGER_WRITES,
            "meta.sale_slots",
            "shop.name",
            "shop.descriptor",
            "shop.price",
            "shop.sale_price",
            "shop.on_sale",
            "shop.bought",
            "shop.rarity",
            "shop.pd",
        ),
        note="技能轮/子类轮 reroll＝放弃选择并重掷；刷新后重掷交易邀约（写面含账本与槽位）",
    ),
    ActionRW(
        op=6,
        name="combat",
        reads=(
            "meta.round",
            "meta.gold",
            "meta.wins",
            "meta.hp_max",
            "hp.player",
            *_LEDGER_WRITES,
            "shop.price",
            "shop.sale_price",
            "shop.on_sale",
            "shop.bought",
            "shop.reserved",
            "trade.live_chance",
        ),
        writes=(
            "meta.round",
            "meta.wins",
            "meta.state",
            "meta.in_combat",
            "meta.run_over",
            "meta.hp_max",
            "meta.choose_one_shop",
            "meta.gold",
            "meta.rerolls_this_round",
            *_LEDGER_WRITES,
            "hp.player",
            "board.items",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "storage.items",
            *_SHOP_WRITES,
            "shop.pd",
            "meta.sale_slots",
            *_TRADE_WRITES,
        ),
        note="整场战斗后推进下一轮商店：轮次/胜败/血量＋熔炼结算＋轮金＋商店重开＋交易重掷",
    ),
    ActionRW(
        op=7,
        name="exchange",
        reads=(
            "trade.active",
            "trade.want_item",
            "trade.give_item",
        ),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.gems",
            "board.gem_host",
            "storage.items",
            "trade.active",
            "trade.want_item",
            "trade.want_price",
            "trade.give_item",
            "trade.give_price",
        ),
        note=(
            "接受交易：want 件离盘（自身镶嵌态先摘槽、宿主槽内宝石回落储物箱）、"
            "give 件入储物箱、金币不变、不走 onItemSold、交易对清空"
        ),
    ),
    ActionRW(
        op=8,
        name="unplace_all",
        reads=("meta.gold",),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
        ),
        note=(
            "宏动作（全部盘面物品）：盘面件逐件 unplace_item（实例序、不连带背包内容）；"
            "宿主离板时槽内宝石按 PD-013 回落储物箱，不写金币与商店面"
        ),
    ),
    ActionRW(
        op=9,
        name="shift_up",
        reads=("meta.gold",),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
        ),
        note="宏动作（全部盘面物品）：整盘上移一格 = 逐件离板后逐件落回 (x, y−1)（朝向不变）",
    ),
    ActionRW(
        op=10,
        name="shift_down",
        reads=("meta.gold",),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
        ),
        note="宏动作（全部盘面物品）：整盘下移一格 = 逐件离板后逐件落回 (x, y+1)（朝向不变）",
    ),
    ActionRW(
        op=11,
        name="shift_left",
        reads=("meta.gold",),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
        ),
        note="宏动作（全部盘面物品）：整盘左移一格 = 逐件离板后逐件落回 (x−1, y)（朝向不变）",
    ),
    ActionRW(
        op=12,
        name="shift_right",
        reads=("meta.gold",),
        writes=(
            "board.items",
            "board.x",
            "board.y",
            "board.rot",
            "board.cells",
            "board.bonded",
            "board.base",
            "board.cur_recipe",
            "board.recipe_progress",
            "board.gems",
            "board.gem_host",
            "storage.items",
        ),
        note="宏动作（全部盘面物品）：整盘右移一格 = 逐件离板后逐件落回 (x+1, y)（朝向不变）",
    ),
)

RW_BY_OP: dict[int, ActionRW] = {row.op: row for row in ACTION_RW}
RW_BY_NAME: dict[str, ActionRW] = {row.name: row for row in ACTION_RW}


def rw_of(op: int) -> ActionRW:
    """操作号 → 读写面（表外即拒绝，不猜）。"""
    got = RW_BY_OP.get(int(op))
    if got is None:
        raise KeyError("动作读写面表无操作号 %r" % (op,))
    return got


def write_fields(op: int) -> tuple[str, ...]:
    """该动作的写面字段 id（增量编码按此判哪些段要重算）。"""
    return rw_of(op).writes


def read_fields(op: int) -> tuple[str, ...]:
    """该动作的完整读面（决策层共用读面 ∪ 执行层读面；状态拷贝裁剪按此取）。"""
    row = rw_of(op)
    out = list(DECISION_READS)
    for fid in row.reads:
        if fid not in out:
            out.append(fid)
    return tuple(out)


def sections_written(op: int) -> tuple[str, ...]:
    """写面覆盖的段（`SECTIONS` 段序）。"""
    hit = {FIELD_BY_ID[fid].section for fid in write_fields(op)}
    return tuple(sec for sec in SECTIONS if sec in hit)
