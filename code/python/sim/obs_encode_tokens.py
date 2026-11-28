"""sim.obs_encode_tokens —— 观测编码的 token 面与编码产物（S5.1151）。

单源面：一个 token 的记录（对象段四类＋全局）、编码侧实例级 L2 边、一张模型输入的
产物类型（`ObsEncoding`：数组、边、账本、meta、点级行、交易两行）；以及逐件属性面到
token 的构造（合成派生标志、条目 ↔ 对象表逐字段校验）。

段落构造的口径：四个对象段 token 与三段面对象段同号同序（对象序号即 token 序号；已拥有物品的
盘面件在前、储物箱件在后，以 `where` 区分所在处），全局 token 恒在表尾；数值面由
`sim/obs_encode_feats.py` 填。**序位即身份**：token 不存
自身序号——存一份会让「插入一件、其后全部移位」变成逐条改写记录，增量路径无法只动
受影响件。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from . import action_face as face
from .obs_encode_rows import entry_gid
from .obs_encode_schema import (
    CRAFT_KEYS,
    K_BOARD,
    K_EMPTY,
    K_OWNED,
    K_RECIPE,
    K_SHOP,
    N_RECIPE_SLOTS,
    N_REL,
    SEGMENT_SLICE,
    TOKEN_KIND_NAMES,
    ObsEncodeError,
    attr_get,
    normalize_attrs,
)


# ======================================================================
# 逐件属性面与合成派生标志
# ======================================================================
@dataclass(frozen=True)
class CraftFlags:
    """合成派生标志（逐件）。"""

    cur_recipe: str | None
    progress_num: int
    progress_den: int
    ready_to_fuse: bool
    available_for_crafting: bool


def craft_flags_of(attrs: Mapping[str, Any]) -> CraftFlags:
    """attrs → 合成派生标志（四键缺任一即拒绝）。"""
    missing = [k for k in CRAFT_KEYS if k not in attrs]
    if missing:
        raise ObsEncodeError(
            "attrs 缺合成派生键 %s——raw obs 未导出 curRecipe／配方进度／readyToFuse／"
            "isAvailableForCrafting（sim 1.34 起导出；真机 AIBridge 面待补）" % (missing,)
        )
    rec = attrs["cur_recipe"]
    prog = attrs["recipe_progress"]
    if rec is not None and not isinstance(rec, str):
        raise ObsEncodeError("attrs.cur_recipe 须为配方串或 null：%r" % (rec,))
    if not (isinstance(prog, (list, tuple)) and len(prog) == 2):
        raise ObsEncodeError("attrs.recipe_progress 须为 [已绑, 配方料数]：%r" % (prog,))
    return CraftFlags(
        cur_recipe=(None if rec is None else str(rec)),
        progress_num=int(prog[0]),
        progress_den=int(prog[1]),
        ready_to_fuse=bool(attrs["ready_to_fuse"]),
        available_for_crafting=bool(attrs["available_for_crafting"]),
    )


# ======================================================================
# token 与编码产物
# ======================================================================
@dataclass(frozen=True)
class Token:
    """一个 token（对象段四类 ＋ 交易两行 ＋ 配方 ＋ 全局；盘面位图走独立的位图支张量）。

    序号与段内序都取元组位次（本记录不存序号与段内序）；已拥有物品的所在处取 `where`
    （`face.WHERE_BOARD`／`face.WHERE_STORAGE`），段身份取 `kind`（已拥有物品合并成一段）。

    身份面通道三路：`gid`（物品 embedding 表；配方 token 记产物 gid）、`recipe_id`（配方
    embedding 表；非配方 token 记 0）、`recipe_slots`（原料槽 gid 四路；非配方 token 全 −1），
    以及商店槽的 `restock_from`（补货触发件 gid，非商店槽记 −1）。
    """

    kind: int
    where: int
    name: str
    gid: int
    instance_id: int
    x: int
    y: int
    rot: int
    cells: tuple[tuple[int, int], ...]
    attrs: Any  # 原始属性面映射（规范化只在指纹与比对时现算，逐件不预付成本）
    craft: CraftFlags
    price: int = 0
    reserved: bool = False
    bought: bool = False
    on_sale: bool = False
    pd: str | None = None
    restock_from: int = -1
    recipe_id: int = 0
    recipe_slots: tuple[int, ...] = (-1,) * N_RECIPE_SLOTS
    slot_ready: tuple[int, ...] = (0,) * N_RECIPE_SLOTS
    slot_missing: tuple[int, ...] = (0,) * N_RECIPE_SLOTS
    slot_n: int = 0
    bound_n: int = 0
    ready: bool = False

    @property
    def kind_name(self) -> str:
        return TOKEN_KIND_NAMES[self.kind]

    @property
    def is_item(self) -> bool:
        return self.kind == K_OWNED

    @property
    def on_board(self) -> bool:
        return self.kind == K_OWNED and self.where == face.WHERE_BOARD

@dataclass(frozen=True)
class L2Edge:
    """编码侧实例级关系记录（端点 = token 序号；结构字段保留以便与解析模块对拍）。

    `count` 面：星位四通道与 `empty_space` = 命中格数（重复格不去重）；
    `charge_step` = 该步落格命中数；`AffectsInside`／`embedded`／`charge_received`／
    `card_chain`／`can_affect_global` = 1；`bond` = 已绑料数。
    `scale` 是归一分母（卡链链长／配方料数／路径格数），由 `sim/rel_channels.py`
    折成定点通道值；`socket_index` 是镶嵌槽位号，`delivery` 是内容物边的交付面标记。
    """

    src: int
    dst: int
    kind: str
    count: int = 1
    channel: str = ""
    gem_mode: str = ""
    socket_index: int = -1
    step: int = -1
    rank: int = -1
    delivery: str = ""
    scale: int = -1

    def columns(self) -> tuple[str, ...]:
        """本记录占用的关系通道列名（序同 `sim.obs_encode_schema.REL_CHANNELS`）。"""
        from .rel_channels import channel_values

        return tuple(name for name, _value in channel_values(self))

    def sort_key(self) -> tuple:
        """排序键（源, 目标, 通道表序, 边类, 结构字段）。"""
        from .obs_encode_schema import REL_CHANNELS

        cols = self.columns()
        head = REL_CHANNELS.index(cols[0])
        return (
            int(self.src),
            int(self.dst),
            head,
            str(self.kind),
            str(self.channel),
            int(self.step),
            int(self.rank),
            int(self.socket_index),
        )

    def face(self) -> tuple:
        """逐字段面（对拍用；含 `count` 与归一分母）。"""
        return (
            int(self.src),
            int(self.dst),
            str(self.kind),
            str(self.channel),
            str(self.gem_mode),
            int(self.socket_index),
            int(self.step),
            int(self.rank),
            str(self.delivery),
            int(self.count),
            int(self.scale),
        )


@dataclass(frozen=True)
class ObsEncoding:
    """一张模型输入（同一局面两次编码逐值相同）。"""

    tokens: tuple[Token, ...]
    kind: np.ndarray
    gid: np.ndarray
    instance_id: np.ndarray
    feats: np.ndarray
    feat_names: tuple[str, ...]
    geom_bias: np.ndarray
    geom_adj: np.ndarray
    rel_counts: np.ndarray | None
    rel_edges: tuple[L2Edge, ...]
    rel_records: tuple[dict, ...]
    rel_ledger: Mapping[str, Any]
    ledger: Mapping[str, Any]
    meta: Mapping[str, Any]
    recipe_id: np.ndarray = None  # type: ignore[assignment]  # [n] 配方号（0＝无）
    recipe_slots: np.ndarray = None  # type: ignore[assignment]  # [n, 4] 原料槽 gid
    restock_from: np.ndarray = None  # type: ignore[assignment]  # [n] 商店补货触发件 gid
    points: PointTable | None = None
    trade: TradeTable | None = None

    def __post_init__(self) -> None:
        """三路身份通道缺省按 token 数补齐（构造点少写时与 token 记录同源）。"""
        n = len(self.tokens)
        if self.recipe_id is None:
            object.__setattr__(
                self, "recipe_id", np.array([t.recipe_id for t in self.tokens], dtype=np.int32)
            )
        if self.recipe_slots is None:
            object.__setattr__(
                self,
                "recipe_slots",
                np.array([t.recipe_slots for t in self.tokens], dtype=np.int32).reshape(
                    n, N_RECIPE_SLOTS
                ),
            )
        if self.restock_from is None:
            object.__setattr__(
                self,
                "restock_from",
                np.array([t.restock_from for t in self.tokens], dtype=np.int32),
            )

    @property
    def n_tokens(self) -> int:
        return len(self.tokens)

    @property
    def n_objects(self) -> int:
        """三段面对象数（对象序＝已拥有物品段 token 序，超容量件无 token）。"""
        return int(self.meta["n_objects"])

    def token_of_object(self, obj: int) -> int:
        """对象序号 → token 序号（已拥有物品段按容量截断；超容量件即拒绝）。"""
        from .obs_encode_schema import object_token_index

        i = object_token_index(
            int(obj),
            n_owned=int(self.meta["n_owned"]),
            n_held=int(self.meta["n_owned_tokens"]),
            n_shop=int(self.meta["n_shop"]),
        )
        if i < 0:
            raise ObsEncodeError(
                "对象序号 %d 无 token（已拥有物品段容量 %d，本态已拥有 %d 件）"
                % (int(obj), int(self.meta["n_owned_tokens"]), int(self.meta["n_owned"]))
            )
        return i

    def object_token_index(self) -> tuple[int, ...]:
        """有 token 的对象序号（超容量件不在表内）。"""
        return tuple(
            o
            for o in range(self.n_objects)
            if (
                o < int(self.meta["n_owned_tokens"])
                or int(self.meta["n_owned"]) <= o < self.n_objects
            )
        )

    def dims(self) -> dict[str, int]:
        """输入面元素数账（token 特征 / 几何偏置 / 关系通道张量 / 点级特征位 / 交易两行 / 身份通道）。"""
        n = self.n_tokens
        f = len(self.feat_names)
        rel = 0 if self.rel_counts is None else int(n * n * N_REL)
        pv = 0 if self.points is None else int(self.points.values.size)
        pf = 0 if self.points is None else int(self.points.flags.size)
        tv = 0 if self.trade is None else int(self.trade.values.size)
        ids = int(2 * n + n * N_RECIPE_SLOTS)
        return {
            "tokens": n,
            "token_feats": int(n * f),
            "feat_dim": int(f),
            "geom_bias": int(n * n),
            "geom_adj": int(n * n),
            "rel_counts": rel,
            "point_values": pv,
            "point_flags": pf,
            "point_rows": 0 if self.points is None else int(self.points.n_rows),
            "trade_values": tv,
            "id_channels": ids,
            "total": int(n * f + 2 * n * n + rel + pv + pf + tv + ids),
        }

    def fingerprint(self) -> str:
        """逐值指纹（数组字节 + token 记录 + 账本 + 关系记录 + 交易两行；同局面两次编码恒等）。

        段内序由序位现算（`kind` 计数即段内位次）：token 记录不存冗余序号字段。
        """
        h = hashlib.sha256()
        for name in (
            "kind",
            "gid",
            "instance_id",
            "feats",
            "geom_bias",
            "geom_adj",
            "recipe_id",
            "recipe_slots",
            "restock_from",
        ):
            arr = getattr(self, name)
            h.update(name.encode("ascii"))
            h.update(np.ascontiguousarray(arr).tobytes())
        h.update(b"|rel|")
        if self.rel_counts is not None:
            h.update(np.ascontiguousarray(self.rel_counts).tobytes())
        h.update(repr(tuple(e.face() for e in self.rel_edges)).encode("utf-8"))
        h.update(repr(self.rel_records).encode("utf-8"))
        h.update(repr(sorted(self.rel_ledger.items())).encode("utf-8"))
        seg: list[int] = []
        tally = [0] * len(TOKEN_KIND_NAMES)
        for t in self.tokens:
            seg.append(tally[t.kind])
            tally[t.kind] += 1
        h.update(
            repr(
                tuple(
                    (
                        i,
                        t.kind,
                        t.where,
                        k,
                        t.name,
                        t.gid,
                        t.instance_id,
                        t.x,
                        t.y,
                        t.rot,
                        t.cells,
                        normalize_attrs(t.attrs),
                        (
                            t.craft.cur_recipe,
                            t.craft.progress_num,
                            t.craft.progress_den,
                            t.craft.ready_to_fuse,
                            t.craft.available_for_crafting,
                        ),
                        t.price,
                        t.reserved,
                        t.bought,
                        t.on_sale,
                        t.pd,
                        t.restock_from,
                        t.recipe_id,
                        t.recipe_slots,
                    )
                    for i, (t, k) in enumerate(zip(self.tokens, seg))
                )
            ).encode("utf-8")
        )
        h.update(repr(normalize_attrs(self.ledger)).encode("utf-8"))
        if self.trade is not None:
            h.update(b"|trade|")
            h.update(np.ascontiguousarray(self.trade.values).tobytes())
            h.update(np.ascontiguousarray(self.trade.present).tobytes())
            h.update(repr(self.trade.face()).encode("utf-8"))
        if self.points is not None:
            h.update(b"|points|")
            h.update(np.ascontiguousarray(self.points.values).tobytes())
            h.update(np.ascontiguousarray(self.points.flags).tobytes())
            pair = tuple(r.as_tuple(t) for r, t in zip(self.points.rows, self.points.tokens))
            h.update(repr(pair).encode("utf-8"))
        return h.hexdigest()


# ======================================================================
# 对象 → token 构造
# ======================================================================
_NO_CRAFT = CraftFlags(None, 0, 0, False, False)


def _check_entry_against_object(entry: Mapping[str, Any], obj: face.FaceObject) -> None:
    """条目 ↔ 三段面对象逐字段校验（对象序与条目序同源，防两处各算一套）。"""
    eid = int(entry.get("instance_id", 0) or 0)
    if eid != int(obj.instance_id):
        raise ObsEncodeError(
            "对象表与 raw 条目实例号不一致：对象 %d（%s）vs 条目 %d" % (obj.index, obj.name, eid)
        )
    if entry_gid(entry) != int(obj.gid):
        raise ObsEncodeError("对象表与 raw 条目 gid 不一致：对象 %d（%s）" % (obj.index, obj.name))
    if str(entry.get("name") or "") != obj.name:
        raise ObsEncodeError("对象表与 raw 条目 name 不一致：对象 %d" % (obj.index,))


def _token_of_object(
    obj: face.FaceObject,
    entry: Mapping[str, Any] | None,
    ledger: Mapping[str, Any],
) -> Token:
    if obj.kind == face.OBJ_EMPTY:
        return Token(
            kind=K_EMPTY,
            where=face.WHERE_NONE,
            name="",
            gid=-1,
            instance_id=0,
            x=-1,
            y=-1,
            rot=-1,
            cells=(),
            attrs=(),
            craft=_NO_CRAFT,
        )
    if obj.kind == face.OBJ_BOARD:
        return Token(
            kind=K_BOARD,
            where=face.WHERE_NONE,
            name="",
            gid=-1,
            instance_id=0,
            x=-1,
            y=-1,
            rot=-1,
            cells=(),
            attrs=(),
            craft=_NO_CRAFT,
        )
    if obj.kind == face.OBJ_SHOP:
        e = entry or {}
        name = str(e.get("name") or "")
        return Token(
            kind=K_SHOP,
            where=face.WHERE_SHOP,
            name=name,
            gid=entry_gid(e),
            instance_id=int(e.get("instance_id", 0) or 0),
            x=-1,
            y=-1,
            rot=-1,
            cells=(),
            attrs=(),
            craft=_NO_CRAFT,
            price=int(e.get("sale_price", 0) or 0),
            reserved=bool(e.get("reserved", False)),
            bought=bool(e.get("bought", False)),
            on_sale=bool(e.get("on_sale", False)),
            pd=(str(e.get("pd")) if e.get("pd") else None),
            restock_from=int(e.get("restock_from_gid", -1) or -1),
        )
    e = entry or {}
    attrs = e.get("attrs") or {}
    if not isinstance(attrs, Mapping):
        raise ObsEncodeError("条目 attrs 须为映射（name=%r）" % (obj.name,))
    is_board = obj.where == face.WHERE_BOARD
    pd = attrs.get("pd")
    return Token(
        kind=K_OWNED,
        where=int(obj.where),
        name=obj.name,
        gid=entry_gid(e),
        instance_id=int(e.get("instance_id", 0) or 0),
        x=int(e.get("x", 0) or 0) if is_board else -1,
        y=int(e.get("y", 0) or 0) if is_board else -1,
        rot=int(e.get("rot", 0) or 0) if is_board else -1,
        cells=tuple((int(c[0]), int(c[1])) for c in (e.get("cells") or ())),
        attrs=attrs,
        craft=craft_flags_of(attrs),
        price=int(e.get("price", 0) or 0),
        pd=(str(pd) if isinstance(pd, str) and pd else None),
    )


def _recipe_token(row: Any) -> Token:
    """配方行 → 配方 token（`gid` 记产物、`recipe_id` 记配方号、`recipe_slots` 记原料槽）。"""
    return Token(
        kind=K_RECIPE,
        where=face.WHERE_NONE,
        name=str(row.recipe_key),
        gid=int(row.product_gid),
        instance_id=0,
        x=-1,
        y=-1,
        rot=-1,
        cells=(),
        attrs=(),
        craft=_NO_CRAFT,
        recipe_id=int(row.recipe_index),
        recipe_slots=tuple(int(v) for v in row.slots),
        slot_ready=tuple(int(v) for v in row.slot_ready),
        slot_missing=tuple(int(v) for v in row.slot_missing),
        slot_n=int(row.slot_n),
        bound_n=int(row.bound_n),
        ready=bool(row.ready),
    )
