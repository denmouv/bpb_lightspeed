"""sim.run_state_io —— 状态面字典 ↔ 运行态的装载与导出（S5.1251）。

装载单点 `load_core_into`／`load_state` 把 `sim/run_face.build_state(raw)` 的状态面
字典落成 `MutableState`（条目表／合成管理／商店状态机／交易面／整局标量）；引擎侧
重建 `sim/state_face.build_engine` 复用同一装载单点。**本模块不 import
`run_engine`／`backend`**。
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, Mapping

from .board_state import EditMode, _is_bag_identifier, _is_gem_identifier, occ_of
from .crafting import BoardItem, BondState, CraftingManager
from .families import PD_RING_NAMES, init_item_state
from .rng import RngApi
from .run_config import RunConfig
from .run_face import CLASS_NAMES, STATE_SCHEMA, StateFaceError, recipe_from_key
from .shop import ShopEngine, ShopPool
from .trade import TradeEngine

if TYPE_CHECKING:  # 仅类型面（避免与 mutable_state 形成环）
    from .mutable_state import MutableState


# ======================================================================
# 装载与导出面（状态面字典 / raw obs ↔ MutableState）
# ======================================================================
def _offer_item(pool: ShopPool, name: str):
    """商店槽物品名 → `ShopItem`（池内无此名即硬错）。"""
    if not name:
        return None
    item = pool.by_name(name)
    if item is None:
        from .run_face import StateFaceError

        raise StateFaceError("商店槽物品不在池内：%r" % (name,))
    return item


def _make_item(rec: Mapping[str, Any]) -> BoardItem:
    """状态面条目记录 → BoardItem（uid／位姿／持久位逐项落定；不走 add_item 以免重掷 pd）。"""
    from .families import PD_RING_NAMES, init_item_state

    from .board_state import _is_bag_identifier, _is_gem_identifier, occ_of

    name = str(rec["name"])
    pd = rec.get("pd")
    if name in PD_RING_NAMES and not pd:
        from .run_face import StateFaceError

        raise StateFaceError("环条目缺 pd（状态面不完整）：%s(%s)" % (name, rec["uid"]))
    item = BoardItem(
        uid=str(rec["uid"]),
        identifier=name,
        x=int(rec["x"]),
        y=int(rec["y"]),
        rot=int(rec["rot"]),
        occ=occ_of(name, int(rec["x"]), int(rec["y"]), int(rec["rot"])),
        is_bag=_is_bag_identifier(name),
        is_gem=_is_gem_identifier(name),
    )
    init_item_state(item)
    _apply_item_record(item, rec)
    return item


def _apply_item_record(item: BoardItem, rec: Mapping[str, Any]) -> None:
    """状态面条目记录 → BoardItem（位姿／持久位／bond／镶嵌面逐项落定）。"""
    from .board_state import occ_of
    from .crafting import BondState
    from .run_face import recipe_from_key

    item.x = int(rec["x"])
    item.y = int(rec["y"])
    item.rot = int(rec["rot"])
    item.occ = occ_of(item.identifier, item.x, item.y, item.rot)
    item.placed = bool(rec["placed"])
    item.pd = rec.get("pd")
    item.locked = bool(rec["locked"])
    item.fusing = bool(rec["fusing"])
    item.gems = [str(g) for g in rec["gems"]]
    item.socket_host = rec.get("socket_host")
    item.socket_slot = int(rec["socket_slot"])
    item.state = copy.deepcopy(dict(rec["state"]))
    bond = rec["bond"]
    cur = bond["cur_recipe"]
    item.bond = BondState(
        cur_recipe=None if cur is None else recipe_from_key(str(cur)),
        bonded=[str(u) for u in bond["bonded"]],
        bound_to=bond["bound_to"],
    )


def _set_bag_pity(shop: ShopEngine, value: int) -> None:
    """`_bag_pity_counter` 是惰性属性（首次 open_shop 才创建）→ 显式落值。"""
    shop._bag_pity_counter = int(value)


def load_core_into(target: "MutableState", state: Mapping[str, Any]) -> None:
    """状态面字典 → 运行态就地装入（`MutableState.load` 与引擎重建共用的单点）。

    `target` 必须已是构造好的实例（随机流按 `state["rng"]` 重建并接管）；装入面＝
    条目表（按 uid 升序）／合成管理／商店状态机／交易面／整局标量／上战聚合缓存。
    历史面（`fight_log`／`round_logs`／`last_fight_*`）不属状态面，一律清空。
    """
    from .run_face import StateFaceError

    if state.get("schema") != STATE_SCHEMA:
        raise StateFaceError("状态面 schema 不是 %s：%r" % (STATE_SCHEMA, state.get("schema")))
    run = state["run"]
    rng_state = state["rng"]
    rng = RngApi(seed=int(rng_state["seed"]), consumed=int(rng_state["consumed"]))
    target.rng = rng
    target.class_name = CLASS_NAMES[int(run["class_name"])]
    target.random_class_index = run.get("random_class_index")
    target._title_hooks_done = bool(run["title_hooks_done"])
    target.edit_mode = EditMode(int(run["edit_mode"]))
    target.run_started = bool(run["run_started"])
    target.finished = bool(run["finished"])
    target.round = int(run["round"])
    target.gold = int(run["gold"])
    target.max_health = int(run["max_health"])
    target.cur_health = int(run["cur_health"])
    target.stamina = int(run["stamina_base"])
    target.wins = int(run["wins"])
    target.losses = int(run["losses"])
    target.tries = int(run["tries"])
    target.survival_mode = bool(run["survival_mode"])
    target.round_results = [int(v) for v in run["round_results"]]
    target.round_steps_used = int(run["round_steps_used"])
    target.bag_carry = {str(k): [str(u) for u in v] for k, v in run["bag_carry"].items()}
    counters = {str(k): int(v) for k, v in run["hook_counters"].items()}

    items: list[BoardItem] = []
    for rec in state["items"]:
        items.append(_make_item(rec))
    for rec in state.get("socket_gems_offboard") or ():
        items.append(_make_item(rec))
    items.sort(key=lambda it: int(it.uid[1:]))
    target.items = items
    target._uid_counter = int(run["uid_counter"])
    target.crafting = CraftingManager(items)
    target.on_item_removed = target.crafting.item_removed

    pool = ShopPool(target.class_name, load_exclusive=bool(target.cfg.load_exclusive))
    target.pool = pool
    target.hook_counters = counters
    shop_state = state["shop"]
    shop = ShopEngine(
        pool,
        rng,
        round_num=int(shop_state["round_num"]),
        board=target,
        skills_enabled=bool(target.cfg.skills_enabled),
        counters=counters,
        host=target,
    )
    shop.rerolls_this_round = int(shop_state["rerolls_this_round"])
    shop.rerolls_this_run = int(shop_state["rerolls_this_run"])
    shop.rolls_this_run = int(shop_state["rolls_this_run"])
    shop.sale_acc = float(shop_state["sale_acc"])
    shop.unique_acc = float(shop_state["unique_acc"])
    shop.choose_one_shop = bool(shop_state["choose_one_shop"])
    shop.memory.encountered = dict(shop_state["memory_encountered"])
    shop.sold_before = dict(shop_state["sold_before"])
    shop._sale_slots = [int(v) for v in shop_state["sale_slots"]]
    shop._stashed = [
        (_offer_item(pool, name) if name else None, bool(sale), str(pd))
        for name, sale, pd in shop_state["stashed"]
    ]
    shop.chance_accumulators = dict(shop_state["chance_accumulators"])
    shop.unidentified_skill_pool = [
        _offer_item(pool, name) for name in shop_state["unidentified_skill_pool"]
    ]
    _set_bag_pity(shop, int(shop_state["bag_pity"]))
    for offer_state in shop_state["offers"]:
        slot = int(offer_state["slot"])
        if not 0 <= slot < len(shop.offers):
            from .run_face import StateFaceError

            raise StateFaceError("商店槽号越界：%r" % (slot,))
        offer = shop.offers[slot]
        offer.slot_index = slot
        offer.item = _offer_item(pool, offer_state["name"]) if offer_state["name"] else None
        offer.bought = bool(offer_state["bought"])
        offer.reserved = bool(offer_state["reserved"])
        offer.on_sale = bool(offer_state["on_sale"])
        offer.sale_mode = int(offer_state["sale_mode"])
        offer.bought_name = str(offer_state["bought_name"])
        offer.pd = str(offer_state["pd"])
        offer.restock_from = int(offer_state["restock_from_gid"])
    target.shop = shop

    trade_state = state["trade"]
    trade = TradeEngine(target, pool)
    trade.state.active = bool(trade_state["active"])
    trade.state.want = trade_state["want"]
    trade.state.give = trade_state["give"]
    trade.state.want_price = int(trade_state["want_price"])
    trade.state.give_price = int(trade_state["give_price"])
    trade.state.live_chance = float(trade_state["live_chance"])
    trade.state.bonus_value = int(trade_state["bonus_value"])
    trade.state.give_data = trade_state["give_data"]
    target.trade = trade
    shop.on_refreshed = target._on_shop_refreshed

    target.last_fight_stats = dict(state["battle_cache"]["combat_stats"])
    target.last_fight_outcome = None
    target.last_fight_result = None
    target.fight_log = []
    target.round_logs = []
    target._cur_round_events = []
    target._cur_round_summary = None


def config_of_state(state: Mapping[str, Any]) -> RunConfig:
    """状态面 → `RunConfig`（随机流位置与全部对局参数）。"""
    run = state["run"]
    rng_state = state["rng"]
    cfg_fields = dict(run["cfg"])
    return RunConfig(
        class_name=CLASS_NAMES[int(run["class_name"])],
        loadout=int(run["loadout"]),
        seed=int(rng_state["seed"]),
        consumed=int(rng_state["consumed"]),
        **cfg_fields,
    )


def load_state(
    state: Mapping[str, Any],
    *,
    cfg: RunConfig | None = None,
    opponent: Any = None,
) -> "MutableState":
    """状态面字典 → 全新 `MutableState`（解析推进的装载入口）。

    注入对手源时按状态面内的对手源标识核对并回填抽取面（两层池版本、抽取种子、匹配流
    位置、上战场次表；单源 `sim.run_face.restore_opponent_face`），版本不符即硬报错。
    """
    from .mutable_state import MutableState  # 局部：装载面与本体互为环（运行期只在此处）
    from .run_face import restore_opponent_face

    conf = cfg if cfg is not None else config_of_state(state)
    ms = MutableState(conf)
    load_core_into(ms, state)
    ms.opponent = opponent
    if opponent is not None:
        restore_opponent_face(opponent, dict(state["run"].get("opponent") or {}))
    return ms
