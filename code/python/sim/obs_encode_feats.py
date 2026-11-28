"""sim.obs_encode_feats —— 观测编码的逐段数值面（S5.1151）。

单源面：一个 token 的全表数值行（只写自己那一段，段外列全零）——已拥有物品段 A1–A16
（盘面与储物箱合并，A16 为所在处两维）、商店槽段 C1–C8、全局段 G1–G19、空对象段 E1、
全部盘面物品段（沿用空对象字段表 E1）；静态段六字段（职业／类型／额外类型／稀有度／价值／占格数）
由 CSV 与几何表直读并缓存，`pd` 按 `fightlib` 位宽表按位展开。字段表与列号在
`sim/obs_encode_schema.py`，取值口径
`825/设计-观测面-v8.md §一·五／§二`。
"""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np

from layout import gem_anchor as GA

from . import action_face as face
from .obs_encode_schema import (
    K_BOARD,
    K_EMPTY,
    K_GLOBAL,
    K_OWNED,
    K_RECIPE,
    K_SHOP,
    K_TRADE_A,
    K_TRADE_B,
    N_CLASS,
    N_POINT_SLOTS,
    N_RARITY_ODDS,
    N_RECIPE_SLOTS,
    N_SHOP_SLOTS,
    PD_MAX_BITS,
    POINT_SLOT_FIELDS,
    RARITY_WORDS,
    SEGMENT_SLICE,
    _SEG_IDX,
    _zero_feats,
    ObsEncodeError,
    type_words,
)
from .obs_encode_tokens import Token

# ======================================================================
# 逐段数值面（v8 分段布局）
# ======================================================================
_STATIC_CACHE: dict[int, dict[str, float]] = {}
_PD_BITS: dict[int, int] | None = None
_CELLS_N_CACHE: dict[int, int] = {}


def static_face(gid: int) -> dict[str, float]:
    """gid → 静态段取值（职业位／类型位／额外类型位／稀有度序数／价值；缓存）。

    口径：职业位＝`ShopPool._classes_of`（CSV `shop` 列解析，7 职业位）；类型位＝
    CSV `type` 词表命中；额外类型位＝CSV `extraTypes` 词表命中；稀有度＝CSV `rarity`
    在 `RARITY_WORDS` 的序号（v12 起 1 维序数，整数值可直接比较）；价值＝CSV `price` 列。
    """
    key = int(gid)
    got = _STATIC_CACHE.get(key)
    if got is not None:
        return got
    from layout.item_data_csv import row_by_id

    from .shop import ShopPool

    out: dict[str, float] = {}
    row = row_by_id(key)
    if row is not None:
        shop = str(row.get("shop") or "")
        mask = int(ShopPool._classes_of(row, shop))
        for i in range(N_CLASS):
            if mask & (1 << i):
                out["class_%d" % i] = 1.0
        words = set()
        type_word = str(row.get("type") or "").strip()
        if type_word:
            words.add(type_word)
        for extra in str(row.get("extraTypes") or "").split(","):
            extra = extra.strip()
            if extra:
                words.add(extra)
        order = type_words()
        for i, word in enumerate(order):
            if word in words:
                out["type_%d" % i] = 1.0
        extra_words = {e.strip() for e in str(row.get("extraTypes") or "").split(",") if e.strip()}
        for i, word in enumerate(order):
            if word in extra_words:
                out["extra_type_%d" % i] = 1.0
        rarity = str(row.get("rarity") or "").strip()
        if rarity in RARITY_WORDS:
            out["rarity"] = float(RARITY_WORDS.index(rarity))
        out["value"] = float(row.get("price") or 0)
    _STATIC_CACHE[key] = out
    return out


def _cells_n_of(gid: int) -> int:
    """gid → 占格数（几何表实体格数；盘面件与储物箱件同值）。

    取值不走 raw obs 条目：储物箱段不导出行集几何、镶嵌态宝石条目 `cells=[]`，
    按条目计会把同一件物品的静态段算成 0。拓扑源 `layout.row_geom` 的
    `master_shape`（item_master 形状矩阵，1 即实体格）。
    """
    key = int(gid)
    got = _CELLS_N_CACHE.get(key)
    if got is None:
        from layout.row_geom import master_shape

        shape = master_shape(key)
        got = 0 if not shape else sum(1 for row in shape for v in row if int(v) == 1)
        _CELLS_N_CACHE[key] = got
    return got


def _fill_static(row: np.ndarray, kind: int, gid: int, cells_n: int) -> None:
    """写入静态段六字段（职业／类型／额外类型／稀有度／价值／占格数）。"""
    if int(gid) < 0:
        return
    idx = _SEG_IDX[int(kind)]
    for name, value in static_face(int(gid)).items():
        col = idx.get(name)
        if col is not None:
            row[col] = float(value)
    col = idx.get("cells_n")
    if col is not None:
        row[col] = float(cells_n)


def _pd_bits(pd: str | None, gid: int) -> tuple[int, ...] | None:
    """`pd` 持久位串 → 按位展开（宽取 `fightlib` 位宽表；缺位宽 → None）。"""
    if not pd:
        return None
    global _PD_BITS
    if _PD_BITS is None:
        from .fightlib import default_codec_tables

        _PD_BITS = {int(k): int(v) for k, v in default_codec_tables()[2].items()}
    width = int(_PD_BITS.get(int(gid), 0))
    if width <= 0:
        return None
    from .fightlib import godot_string_to_bits

    bits = int(godot_string_to_bits(str(pd), width))
    return tuple((bits >> i) & 1 for i in range(min(width, PD_MAX_BITS)))


def _fill_pd(row: np.ndarray, kind: int, tok: Token) -> None:
    """写入 `pd` 字面值（按位展开＋存在位）。"""
    idx = _SEG_IDX[int(kind)]
    bits = _pd_bits(tok.pd, tok.gid)
    if bits is None:
        return
    row[idx["pd_present"]] = 1.0
    for i, bit in enumerate(bits):
        row[idx["pd_bit_%d" % i]] = float(bit)


def _fill_points(row: np.ndarray, kind: int, points: Any) -> None:
    """写入点级行（A13）：每槽 6 列，槽数上限 8，末列溢出点数。

    `points` 是该件在 `PointTable` 里的行块（储物箱件为空块 ⇒ 点列全零、
    溢出 0）。格级缺失按 0 落值、该槽存在位记 0（缺失分类另记在点表账本，
    不补零冒充存在）。
    """
    idx = _SEG_IDX[int(kind)]
    rows = tuple(points or ())
    for slot in range(min(len(rows), N_POINT_SLOTS)):
        r = rows[slot]
        for name, value in (
            ("n", r.n),
            ("threshold", r.threshold),
            ("n_minus_threshold", r.diff),
            ("k", r.k),
            ("base", r.base),
        ):
            if value is not None:
                row[idx["point%d_%s" % (slot, name)]] = float(value)
        for name in POINT_SLOT_FIELDS:
            if name == "present":
                row[idx["point%d_present" % slot]] = 1.0 if r.present else 0.0
    row[idx["point_overflow"]] = float(max(0, len(rows) - N_POINT_SLOTS))


def _owned_feats(tok: Token, points: Any = ()) -> np.ndarray:
    """已拥有物品 token 数值面（A1–A16；盘面与储物箱合并成一段）。

    所在处取 A16 两维；位姿（A8 `x`／`y`、A9 `rot`）与合成面（A12）只在盘面时有值，
    储物箱件按零值填（储物箱不进合成判定，见 `825/设计-观测面-v8.md §一·五`）。
    点级行（A13）按该件的点表行块填，第 9 点起只记溢出点数。
    """
    row = _zero_feats()
    idx = _SEG_IDX[K_OWNED]
    on_board = tok.where == face.WHERE_BOARD
    _fill_static(row, K_OWNED, tok.gid, _cells_n_of(tok.gid))
    row[idx["place_board"]] = 1.0 if on_board else 0.0
    row[idx["place_storage"]] = 0.0 if on_board else 1.0
    attrs = tok.attrs
    socketed = attrs.get("gem_host") is not None
    if socketed:
        row[idx["layer_gem"]] = 1.0
    elif tok.gid >= 0 and face.gid_is_bag(tok.gid):
        row[idx["layer_bag"]] = 1.0
    else:
        row[idx["layer_general"]] = 1.0
    row[idx["locked"]] = float(bool(attrs.get("locked", False)))
    if on_board:
        row[idx["x"]] = float(tok.x)
        row[idx["y"]] = float(tok.y)
        rot = int(tok.rot)
        if rot not in (0, 90, 180, 270):
            raise ObsEncodeError("盘面件朝向 rot=%r 非法（允许 0／90／180／270）" % (tok.rot,))
        row[idx["rot_%d" % rot]] = 1.0
        row[idx["craft_available"]] = float(tok.craft.available_for_crafting)
    if tok.gid >= 0:
        row[idx["socket_n"]] = float(int(GA.sockets(tok.gid)))
    row[idx["socket_used"]] = float(len(attrs.get("gems") or ()))
    _fill_pd(row, K_OWNED, tok)
    _fill_points(row, K_OWNED, points)
    return row


def _trade_feats(tok: Token, trade: Any) -> np.ndarray:
    """交易行数值面（T2／T3）：复用已拥有物品段列布局，写该行的静态段／所在处／`pd`。

    行在位即段存在位（交易未开时 `TradeTable` 两行全零，`gid` 走整数通道的空位号），
    T1 两标量写在全局 token 的 G19，不占交易行。
    """
    row = _zero_feats()
    if trade is None:
        return row
    start, end = SEGMENT_SLICE[K_OWNED]
    src = trade.values_a if int(tok.kind) == K_TRADE_A else trade.values_b
    row[start:end] = np.asarray(src, dtype=np.float32)
    return row


def _shop_feats(tok: Token, special_shop: bool, slot: int) -> np.ndarray:
    """商店槽 token 数值面（C1–C10；`slot`＝槽位＝段内位次）。

    v12 起无 `has_item`：空槽由 `gid` 通道 −1 与静态段全零判定；已购未补（`bought`）与
    购买补货（`bought=0` 且 `gid` 非 −1、补货触发件 gid 走 `restock_from` id 通道）两态由
    `bought` 列与 `gid` 通道区分。`pd` 按位展开（同 A15），供环族报价实例读。
    """
    row = _zero_feats()
    idx = _SEG_IDX[K_SHOP]
    if 0 <= int(slot) < N_SHOP_SLOTS:
        row[idx["slot_%d" % int(slot)]] = 1.0
    row[idx["bought"]] = float(bool(tok.bought))
    if int(tok.gid) < 0:
        return row
    _fill_static(row, K_SHOP, tok.gid, _cells_n_of(tok.gid))
    row[idx["price"]] = float(tok.price)
    row[idx["on_sale"]] = float(tok.on_sale)
    row[idx["reservable"]] = 0.0 if special_shop else 1.0
    row[idx["reserved"]] = float(tok.reserved)
    _fill_pd(row, K_SHOP, tok)
    return row


def _recipe_feats(tok: Token) -> np.ndarray:
    """配方 token 数值面（R1–R5；身份面在 `recipe`／`gid`／`recipe_slots` id 通道）。"""
    row = _zero_feats()
    idx = _SEG_IDX[K_RECIPE]
    for i in range(N_RECIPE_SLOTS):
        row[idx["slot_ready_%d" % i]] = float(tok.slot_ready[i])
        row[idx["slot_missing_%d" % i]] = float(tok.slot_missing[i])
    row[idx["slot_n"]] = float(int(tok.slot_n))
    row[idx["bound_n"]] = float(int(tok.bound_n))
    row[idx["ready"]] = 1.0 if tok.ready else 0.0
    return row


def _global_feats(
    raw: Mapping[str, Any], ledger: Mapping[str, Any], *, n_folded: int = 0, trade: Any = None
) -> np.ndarray:
    """全局 token 数值面（G1–G19；G18 溢出件数、G19 交易两标量）。"""
    row = _zero_feats()
    idx = _SEG_IDX[K_GLOBAL]
    meta = raw.get("meta") or {}
    row[idx["round"]] = float(meta.get("round", 0) or 0)
    row[idx["gold"]] = float(meta.get("gold", 0) or 0)
    row[idx["hp_max"]] = float(meta.get("hp_max", 0) or 0)
    row[idx["stamina_max"]] = float(meta.get("stamina_max", 0.0) or 0.0)
    row[idx["stamina_usage"]] = float(meta.get("stamina_usage", 0.0) or 0.0)
    row[idx["gold_next"]] = float(meta.get("gold_next", 0) or 0)
    row[idx["wins"]] = float(meta.get("wins", 0) or 0)
    row[idx["tries"]] = float(meta.get("tries", 0) or 0)
    row[idx["rating"]] = float(meta.get("rating", 0.0) or 0.0)
    cls = int(meta.get("selected_class", -1) or -1)
    if 0 <= cls < N_CLASS:
        row[idx["class_%d" % cls]] = 1.0
    odds = meta.get("rarity_odds")
    if not isinstance(odds, (list, tuple)) or len(odds) != N_RARITY_ODDS:
        raise ObsEncodeError(
            "raw obs 缺 meta.rarity_odds（须为 %d 维商店稀有度分布；实得 %r）"
            % (N_RARITY_ODDS, odds)
        )
    for i, prob in enumerate(odds):
        row[idx["rarity_odds_%d" % i]] = float(prob)
    row[idx["treasure_cap"]] = float(meta.get("treasure_capacity", 0) or 0)
    row[idx["treasure_n"]] = float(meta.get("treasure_count", 0) or 0)
    row[idx["rerolls_this_round"]] = float(meta.get("rerolls_this_round", 0) or 0)
    row[idx["special_shop"]] = float(bool(meta.get("choose_one_shop", False)))
    row[idx["reroll_cost"]] = float(meta.get("reroll_cost", 0) or 0)
    row[idx["bag_pity"]] = float(ledger["bag_pity"])
    row[idx["sale_acc"]] = float(ledger["sale_acc"])
    row[idx["unique_acc"]] = float(ledger["unique_acc"])
    encountered = ledger["memory_encountered"]
    row[idx["memory_n"]] = float(len(encountered))
    row[idx["memory_sum"]] = float(sum(int(v) for v in encountered.values()))
    row[idx["memory_rolls"]] = float(ledger["rolls_this_run"])
    row[idx["bag_pity_left"]] = float(ledger["bag_pity_left"])
    row[idx["next_sale_chance"]] = float(ledger["next_sale_chance"])
    row[idx["n_folded"]] = float(int(n_folded))
    if trade is not None:
        row[idx["trade_chance"]] = float(trade.params["trade_chance"])
        row[idx["trade_active"]] = float(trade.params["trade_active"])
    return row


def _empty_feats() -> np.ndarray:
    """空对象 token 数值面（E1：对齐位恒 1）。"""
    row = _zero_feats()
    row[_SEG_IDX[K_EMPTY]["present"]] = 1.0
    return row


def _board_feats() -> np.ndarray:
    """全部盘面物品 token 数值面（沿用空对象字段表：E1 对齐位恒 1）。"""
    row = _zero_feats()
    row[_SEG_IDX[K_BOARD]["present"]] = 1.0
    return row


def _feats_of_token(
    tok: Token,
    raw: Mapping[str, Any],
    ledger: Mapping[str, Any],
    slot: int = 0,
    *,
    points: Any = (),
    n_folded: int = 0,
    trade: Any = None,
) -> np.ndarray:
    """token → 全表数值行（只写自己那一段，段外列全零；`slot` 只对商店槽段有效）。

    交易两行复用已拥有物品段的列区间，`kind` 区分行身份。
    """
    if tok.kind == K_OWNED:
        return _owned_feats(tok, points)
    if tok.kind == K_SHOP:
        meta = raw.get("meta") or {}
        return _shop_feats(tok, bool(meta.get("choose_one_shop", False)), slot)
    if tok.kind in (K_TRADE_A, K_TRADE_B):
        return _trade_feats(tok, trade)
    if tok.kind == K_GLOBAL:
        return _global_feats(raw, ledger, n_folded=n_folded, trade=trade)
    if tok.kind == K_BOARD:
        return _board_feats()
    if tok.kind == K_RECIPE:
        return _recipe_feats(tok)
    return _empty_feats()
