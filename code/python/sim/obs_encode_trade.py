"""sim.obs_encode_trade —— 观测编码的交易面与动作面对位判据（S5.1151）。

单源面：交易两行表（T2 A 行／T3 B 行：gid、静态段、所在处或 `pd` 字面值；两行复用已拥有
物品段的列区间）与表级两标量 T1（当期解析概率与非负加成，写全局 token）；以及编码 ↔ 三段面
对象表的同源同序校验 `check_action_face`。口径 `825/设计-观测面-v8.md §八`、
`825/权威/交易机制.md §九`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from . import action_face as face
from .obs_encode_craft import _gid_of_name
from .obs_encode_feats import _pd_bits, static_face
from .obs_encode_schema import (
    K_BOARD,
    K_EMPTY,
    K_OWNED,
    K_SHOP,
    SEGMENT_FEAT_NAMES,
    TRADE_PARAM_NAMES,
    ObsEncodeError,
    object_token_index,
)
from .obs_encode_tokens import Token


@dataclass(frozen=True)
class TradeTable:
    """交易面两行表（A／B）＋ 两个表级标量。

    口径：同时只存在一个交易对（`ChestnutTrade.gd:12-14`），两行在位同取 `active`，
    为零时两行字段全零；概率取**当期解析值**（`getTradeChance()`），与
    `trade.live_chance`（上次掷骰缓存）分开。两行数值宽度＝已拥有物品段列宽（复用其
    列布局），T1 两标量不落这两行。
    """

    values_a: np.ndarray  # T2 行数值（已拥有物品段列序）
    values_b: np.ndarray  # T3 行数值（已拥有物品段列序）
    present: np.ndarray  # (2,) bool：A／B 在位
    gid: np.ndarray  # (2,) int：A／B 的 descriptor
    params: Mapping[str, float]
    names: tuple[str, str] = ("", "")

    @property
    def active(self) -> bool:
        return bool(self.present[0])

    @property
    def values(self) -> np.ndarray:
        """两行数值拼成的拼接数组（`dims` 与指纹用）。"""
        return np.concatenate(
            [
                np.ascontiguousarray(self.values_a, dtype=np.float32),
                np.ascontiguousarray(self.values_b, dtype=np.float32),
            ]
        )

    def face(self) -> tuple:
        return (
            tuple(bool(v) for v in self.present.tolist()),
            tuple(int(v) for v in self.gid.tolist()),
            tuple(float(self.params[k]) for k in TRADE_PARAM_NAMES),
        )


def trade_table(raw: Mapping[str, Any]) -> TradeTable:
    """raw obs → 交易面两行表（T1–T3）。

    A 行（T2）代表**描述符类别**：gid＋静态段，`value` 列写该类件的描述符价，不带所在处；
    B 行（T3）代表**具体实例**：gid＋静态段＋`pd` 按位展开（`value` 列同写描述符价，实例价
    与描述符价同源）。两行数值写进已拥有物品段的列序（同一列区间，`kind` 区分行）。
    T1 两项：`trade_chance`（当期解析概率）与 `trade_active`（在位位）；加成量＝B 价减
    A 价，由两行 `value` 列解析得出（`825/权威/交易机制.md §三／§五`）。
    """
    from .obs_encode_schema import _SEG_IDX

    trade = raw.get("trade") or {}
    meta = raw.get("meta") or {}
    face_map = meta.get("trade_face")
    if not isinstance(face_map, Mapping):
        raise ObsEncodeError(
            "raw obs 缺 meta.trade_face（交易解析概率／B 的 pd 数据）"
            "——观测面 v10 交易行要求解析值入状态"
        )
    active = bool(trade.get("active", False))
    idx = _SEG_IDX[K_OWNED]
    width = len(SEGMENT_FEAT_NAMES[K_OWNED])
    values_a = np.zeros(width, dtype=np.float32)
    values_b = np.zeros(width, dtype=np.float32)
    gid = np.array([-1, -1], dtype=np.int32)
    present = np.array([active, active], dtype=np.bool_)
    if active:
        want = str(trade.get("want_item") or "")
        give = str(trade.get("give_item") or "")
        if not want or not give:
            raise ObsEncodeError(
                "交易 active 但 A／B 缺失（want=%r give=%r）——交易对状态不完整" % (want, give)
            )
        gid_want = _gid_of_name(want)
        gid_give = _gid_of_name(give)
        if gid_want < 0 or gid_give < 0:
            raise ObsEncodeError("交易物品未登录物品表：%r／%r" % (want, give))
        gid[0], gid[1] = gid_want, gid_give
        face_a = static_face(gid_want)
        for name, value in face_a.items():
            col = idx.get(name)
            if col is not None:
                values_a[col] = float(value)
        face_b = static_face(gid_give)
        for name, value in face_b.items():
            col = idx.get(name)
            if col is not None:
                values_b[col] = float(value)
        data = face_map.get("give_data")
        bits = _pd_bits(str(data) if data else None, gid_give)
        if bits is not None:
            values_b[idx["pd_present"]] = 1.0
            for i, bit in enumerate(bits):
                values_b[idx["pd_bit_%d" % i]] = float(bit)
    params = {
        "trade_chance": float(face_map.get("chance", 0.0) or 0.0),
        "trade_active": 1.0 if active else 0.0,
    }
    return TradeTable(
        values_a=values_a,
        values_b=values_b,
        present=present,
        gid=gid,
        params=params,
        names=(str(trade.get("want_item") or ""), str(trade.get("give_item") or "")),
    )


def wanted_gid(raw: Mapping[str, Any]) -> int:
    """交易 A 侧描述符 gid（未开交易或名字未登录 → -1）。"""
    trade = raw.get("trade") or {}
    if not bool(trade.get("active", False)):
        return -1
    name = str(trade.get("want_item") or "")
    return _gid_of_name(name) if name else -1


def trade_tokens(table: TradeTable) -> tuple[Token, Token]:
    """交易两行 → token 表尾两行（`trade_a`／`trade_b`，段序在空对象之后、全局之前）。"""
    from .obs_encode_schema import K_TRADE_A, K_TRADE_B
    from .obs_encode_tokens import _NO_CRAFT

    out: list[Token] = []
    for kind, i in ((K_TRADE_A, 0), (K_TRADE_B, 1)):
        out.append(
            Token(
                kind=int(kind),
                where=face.WHERE_NONE,
                name=str(table.names[i]),
                gid=int(table.gid[i]),
                instance_id=0,
                x=-1,
                y=-1,
                rot=-1,
                cells=(),
                attrs=(),
                craft=_NO_CRAFT,
            )
        )
    return out[0], out[1]


def check_action_face(
    tokens: Sequence[Token],
    masks: face.FaceMasks,
    *,
    n_owned: int,
    n_held: int,
    n_shop: int,
) -> None:
    """编码 ↔ 三段面对象表一致性判据（同源、同序、同字段）。

    对象表的已拥有物品段按容量截断：前 `n_held` 件有 token（序位与对象序相同），
    其余对象只有掩码行、没有 token。段身份按对象类映射（已拥有物品含盘面与储物箱两处
    所在，合并成一段），所在处另比 `Token.where`。
    """
    if len(masks.objs) != int(n_owned) + int(n_shop) + 2:
        raise ObsEncodeError(
            "对象表长度不一致：掩码 %d vs 编码对象 %d"
            % (len(masks.objs), int(n_owned) + int(n_shop) + 2)
        )
    for obj in masks.objs:
        tok_i = object_token_index(obj.index, n_owned=n_owned, n_held=n_held, n_shop=n_shop)
        if tok_i < 0:
            continue  # 超容量件只有掩码行
        if tok_i >= len(tokens):
            raise ObsEncodeError(
                "对象 %d 的 token 序位 %d 越界（表长 %d）" % (obj.index, tok_i, len(tokens))
            )
        tok = tokens[tok_i]
        want = {
            face.OBJ_ITEM: K_OWNED,
            face.OBJ_SHOP: K_SHOP,
            face.OBJ_EMPTY: K_EMPTY,
            face.OBJ_BOARD: K_BOARD,
        }[obj.kind]
        if tok.kind != want:
            raise ObsEncodeError(
                "对象 %d 段位不一致：掩码 (%s,#%d) vs 编码 (%s)"
                % (obj.index, obj.where_name, obj.entry_index, tok.kind_name)
            )
        if obj.kind == face.OBJ_ITEM and int(tok.where) != int(obj.where):
            raise ObsEncodeError(
                "对象 %d 所在处不一致：掩码 %s vs 编码 %s"
                % (obj.index, obj.where_name, face.WHERE_NAMES[int(tok.where)])
            )
        if tok.is_item and (tok.instance_id != obj.instance_id or tok.gid != obj.gid):
            raise ObsEncodeError(
                "对象 %d 实例身份不一致（%s vs %s）" % (obj.index, obj.name, tok.name)
            )
