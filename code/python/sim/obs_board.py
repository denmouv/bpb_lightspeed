"""sim.obs_board —— raw obs 的段投影：盘面／储物箱／商店／可放置域／掩码／血量（S5.1151）。

单源面：sim 引擎状态 → 与真机 `AIBridge._collect_obs` 逐键同构的段（board／storage／shop／
placable_cells／mask／hp），键集与取值口径见 `sim/obs.py` 模块 docstring 与
`825/设计-观测面-v8.md`。对手可见面见 `sim/obs_opponent.py`，meta 与终局分支见 `sim/obs.py`。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .board_parse import BOARD_COLS, BOARD_ROWS
from .board_state import gid_of
from .obs_layout import _bbox, _card_chains, _cells_sorted, _item_attrs_json, _uid_int
if TYPE_CHECKING:  # 仅类型面（S5.1251 投影面去引擎）
    from .run_engine import RunEngine


def _item_socket_json(it) -> dict[str, Any]:
    """条目镶嵌关系三键（公开面：掩码重算与回放校验单靠它们复原镶嵌关系）。

    `socketed` = 该条目是镶嵌态宝石（宿主子实例、不占格）；`socket_host` = 宿主实例键
    `i{instance_id}`（非镶嵌态空串）；`gems` = 宿主侧槽内宝石名表（槽位序；非宿主空表）。
    三键随条目录进回放公开状态（`bpb.e2e.replay.v6`），重算侧按同键读回宿主与名表，
    不再靠「宝石坐标落在哪个锚点」反推——同一锚点上有多件带插槽物品时几何反推不唯一。
    """
    host = getattr(it, "socket_host", None)
    return {
        "socketed": bool(getattr(it, "is_socketed", False)),
        "socket_host": "" if host is None else str(host),
        "gems": [str(name) for name in (getattr(it, "gems", ()) or ())],
    }


def _item_runtime(it) -> dict[str, Any]:
    """条目状态面内部面（S5.1159；观测编码不读，模型输入不含本键）。

    `x`／`y`／`rot`：储物箱段不导出行程位姿；`placed`：镶嵌态宝石的盘面/挂载位在段落里
    看不出来；`state`：跨轮私有持久位（DragonEgg roundsToHatch 等）；`socket_slot`：宿主
    `gems` 名表下标。

    镶嵌关系本身（是否镶嵌态、宿主实例键、宿主侧名表）属公开面，走条目顶层三键
    （`_item_socket_json`）；本内部面只留槽位下标，不重复承载关系。
    """
    return {
        "x": int(it.x),
        "y": int(it.y),
        "rot": int(it.rot),
        "placed": bool(it.placed),
        "state": dict(it.state),
        "socket_slot": int(it.socket_slot),
    }


def board_obs(
    eng: RunEngine, locks: dict[str, bool] | None = None, *, in_combat: bool = False
) -> dict[str, Any]:
    """sim 棋盘 → raw obs board（真机 board 段：w/h/items/filled）。

    商店期全量；战斗期真机=占位空板（S5.67 战斗最小 obs——战斗观测量
    由 hp/combat_stats/opponent 承担，board 消费面在商店期）。"""
    locks = locks or {}
    out: dict[str, Any] = {"w": BOARD_COLS, "h": BOARD_ROWS, "items": [], "filled": 0}
    if in_combat:
        return out
    placed = list(eng.board.placed_items())
    socketed = eng.board.socketed_items_on_board()
    chains = _card_chains(placed)
    filled = 0
    for it in placed:
        gid = gid_of(it.identifier)
        w, h = _bbox(it.occ)
        cells = _cells_sorted(it.occ)
        filled += len(cells)
        out["items"].append(
            {
                "name": it.identifier,
                "instance_id": _uid_int(it.uid),
                "locked": bool(locks.get(it.uid, False)),
                "descriptor": gid,
                "x": it.x,
                "y": it.y,
                "rot": it.rot,
                "w": w,
                "h": h,
                "cells": cells,
                "floating": bool(eng.board.is_floating(it)),
                "attrs": _item_attrs_json(it, chain=chains.get(it.uid)),
                **_item_socket_json(it),
                "_internal": _item_runtime(it),
            }
        )
    # 镶嵌态宝石条目（S5.1136）：宿主子实例、不占格 —— 真机面 `cells=[]` 且
    # 无位置；sim 面位置取宿主锚点（标准阵容表示 `(宿主锚点, rot=0)` 同源，
    # 折算单源 `lineup_std.board_rows_of_obs`）。
    from layout import gem_anchor as _GA

    occ_of = {it.uid: it.occ for it in placed}
    for it in socketed:
        anchor = _GA.anchor_of(occ_of.get(str(it.socket_host), ()))
        if anchor is None:
            raise ValueError(
                "镶嵌态宝石 %s(%s) 的宿主 %r 占格为空" % (it.identifier, it.uid, it.socket_host)
            )
        out["items"].append(
            {
                "name": it.identifier,
                "instance_id": _uid_int(it.uid),
                "locked": False,
                "descriptor": gid_of(it.identifier),
                "x": int(anchor[0]),
                "y": int(anchor[1]),
                "rot": 0,
                "w": 0,
                "h": 0,
                "cells": [],
                "floating": False,
                "attrs": _item_attrs_json(it),
                **_item_socket_json(it),
                "_internal": _item_runtime(it),
            }
        )
    out["filled"] = filled
    return out


STORAGE_EXPORT_TRUNCATED: dict[str, int] = {"events": 0, "items": 0}


def storage_export_stats(*, reset: bool = False) -> dict[str, int]:
    """储物箱导出截断读数（显式 `limit` 生效时累加；可查询／可清零）。"""
    out = dict(STORAGE_EXPORT_TRUNCATED)
    if reset:
        STORAGE_EXPORT_TRUNCATED["events"] = 0
        STORAGE_EXPORT_TRUNCATED["items"] = 0
    return out


def storage_obs(
    eng: RunEngine,
    locks: dict[str, bool] | None = None,
    *,
    in_combat: bool = False,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """sim storage（placed=False）→ raw obs storage（真机 `_storage_face_visible`
    判据面=sim placed 语义直映）。

    **全量导出**（S5.1123）：真机 `AIBridgeTrain.gd:4828-4856` 逐可见件入段、无条数
    上限；旧实现的 `[:16]` 是旧动作面 sell 段 16 槽的遗留。给 `limit` 才截断，且逐条
    记入 `STORAGE_EXPORT_TRUNCATED`（禁静默）。`meta.storage_total`（真值条数）与
    `meta.storage_exported`（本段长度）由 `project_shop_obs` 登记，缺口可当场对账。
    """
    locks = locks or {}
    if in_combat:
        return []  # 战斗最小 obs 同真机
    items = list(eng.board.storage_items())
    if limit is not None and len(items) > int(limit):
        dropped = len(items) - int(limit)
        STORAGE_EXPORT_TRUNCATED["events"] += 1
        STORAGE_EXPORT_TRUNCATED["items"] += dropped
        items = items[: int(limit)]
    out = []
    for sidx, it in enumerate(items):
        out.append(
            {
                "idx": sidx,
                "name": it.identifier,
                "instance_id": _uid_int(it.uid),
                "locked": bool(locks.get(it.uid, False)),
                "descriptor": gid_of(it.identifier),
                "placed": False,  # S5.324 批 4：挂载区显式绑定
                "price": int(eng.shop.sold_before.get(it.identifier, False) and 0)
                or _storage_price(it.identifier),
                "attrs": _item_attrs_json(it),
                **_item_socket_json(it),
                "_internal": _item_runtime(it),
            }
        )
    return out


def _storage_price(identifier: str) -> int:
    """storage 条目 price：真机=item.getPrice()（原价）。"""
    from layout.item_data_csv import row_by_name

    row = row_by_name(identifier)
    return int(float(row["price"])) if row is not None else 0


def shop_obs(eng: RunEngine) -> list[dict[str, Any]]:
    """sim ShopOffer 5 槽 → raw obs shop（v2.7 固定 5 槽权威）。

    空槽 {name:"",descriptor:-1,...}；已购残留（bought=true）同真机
    （descriptor=-1、rarity="?"——env buy 掩码排除面，S5.66/坑 92）。
    `pd` 是槽位报价实例的持久位（环 randEffects；S5.1251 起进公开面）——购买时
    随报价带入实例，故属槽位状态的必填项。`restock_from_gid` 是购买触发补货时的
    触发件 gid（`Shop.onItemBought` 替换分支写入；S5.1363 起进公开面）。"""
    assert eng.shop is not None
    out = []
    for offer in eng.shop.offers:
        entry: dict[str, Any] = {
            "slot": offer.slot_index,
            "bought": bool(offer.bought),
            "name": "",
            "instance_id": 0,
            "descriptor": -1,
            "price": 0,
            "sale_price": 0,
            "on_sale": False,
            "reserved": bool(offer.reserved),
            "rarity": "",
            "pd": str(offer.pd or ""),
            "restock_from_gid": int(offer.restock_from),
        }
        it = offer.item
        if it is None:
            if offer.bought and offer.bought_name:
                # 已购残留（真机 offer 残留 item 引用读名；sim 用 buy 记录）
                entry["name"] = offer.bought_name
                entry["rarity"] = "?"
            out.append(entry)
            continue
        entry["name"] = it.identifier
        entry["descriptor"] = gid_of(it.identifier)
        entry["price"] = int(it.price)
        entry["sale_price"] = int(offer.price)
        entry["on_sale"] = bool(offer.on_sale)
        entry["rarity"] = str(int(it.rarity))
        out.append(entry)
    return out


def placable_cells_obs(eng: RunEngine) -> list[list[int]]:
    """可放置域（S5.81 obs.placable_cells → solve allowed_cells 输入）。

    sim 等价面 = 棋盘全格 − 普通物品实体占用格（L1 两层模型：普通物品
    实体格不可再放；bag 占用格=容器格可放普通物品、不可放背包类物品——allowed
    输入近似为「物品层空位 ∪ bag 容器格」两用面；占用过滤与 solve 输出
    逐格 place 校验（can_place）双保险——裁剪注记：真机 getPlacableCells
    模式面（ItemLayer/Inside）在 AIBridge 调用时点判定，模拟器取保守并集。"""
    cells: set[tuple[int, int]] = set()
    for bag in eng.board.bag_items():
        cells.update(bag.occ)  # bag 容器格（普通物品落点）
    occupied = set()
    for it in eng.board.placed_items():
        if not it.is_bag:
            occupied.update(it.occ)
    out = []
    for y in range(BOARD_ROWS):
        for x in range(BOARD_COLS):
            if (x, y) in cells or (x, y) not in occupied:
                out.append([x, y])
    return out


def _eff_price(eng: RunEngine, slot: int) -> int:
    """buy 有效价（mask.buy 用；sale 槽=折扣价——真机 _get_effective_price
    同构）。"""
    offer = eng.shop.offers[slot]
    if offer.item is None:
        return -1
    return int(offer.price)


def mask_obs(eng: RunEngine, *, in_combat: bool = False, run_over: bool = False) -> dict[str, Any]:
    """raw obs mask（真机字段全集：buy 5/can_reroll/can_combat/can_skip/place）。

    place=_place_legal_positions 语义：storage slot0 物品的合法 topLeft 集
    （storage 空 → []）；战斗/终局 → []。can_combat=商店态且未终局。
    can_skip：真机 in_combat 且 phase>=2（战斗后期可跳过）——sim 战斗 obs
    恒 True（战斗同步已结束，skip 即回商店）。

    v4.0（S5.256）：`storage_placeable` 键随 from_storage 动作删除（对偶 place
    由求解器落位，不做可放性预筛）。
    """
    m: dict[str, Any] = {
        "buy": [False] * 5,
        "can_reroll": False,
        "can_combat": False,
        "can_skip": False,
        "place": [],
    }
    if in_combat or run_over or eng.shop is None:
        if in_combat:
            m["can_skip"] = True
        return m
    gold = eng.gold
    for i, offer in enumerate(eng.shop.offers):
        if offer.item is None or offer.bought:
            continue
        p = _eff_price(eng, i)
        m["buy"][i] = p >= 0 and gold >= p
    m["can_reroll"] = gold >= eng.shop.reroll_cost()
    m["can_combat"] = not eng.finished
    # place 合法位（storage slot0 手持；含背包类物品可放棋盘空位与普通物品容器面）
    # 判据与 can_place 同源（`PlayerBoard.place_scan` 共用 `_place_ok`），逐格只做
    # 集合成员判定——本项曾是单次观测投影的最大单项（逐格重算几何与两层占格集）。
    st = eng.board.storage_items()
    if st:
        it0 = st[0]
        m["place"] = eng.board.place_scan(it0.identifier, (0,) if it0.is_bag else (0, 90))
    return m


def hp_obs(eng: RunEngine, *, in_combat: bool = False) -> dict[str, Any]:
    """hp：商店期 player=回合间保留 HP（战斗终态修正后 cur_health）、
    opponent=-1（真机商店期无对手 Character → _get_hp 返回 -1）；
    战斗期双终值（胜方 max(1,hp)/负方 0——combatEndDeferred 修正面，
    env._reward_and_done hp 双判据消费）。"""
    if in_combat:
        o = eng.last_fight_outcome or {}
        return {
            "player": int(o.get("player_hp", 0) or 0),
            "opponent": int(o.get("opponent_hp", 0) or 0),
        }
    return {"player": int(eng.cur_health), "opponent": -1}
