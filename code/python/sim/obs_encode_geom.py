"""sim.obs_encode_geom —— 观测编码的单实例几何与全量 L2 建图（S5.1151）。

单源面：一个盘面实例的几何缓存（占格、星格面、充能步格集、背包类／宝石位、镶嵌宿主、
锚点、插槽数），以及 `layout/l2_graph.layout_l2_graph` 全量建图的入口折算
（布局行 → L2 边、缓存边 → token 序号端点）。几何判据单源 `layout/row_geom.py`，
其余判据取自 `layout/l2_graph.py` 与 `layout/gem_anchor.py`，本模块只做实例缓存与端点换算。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from layout import gem_anchor as GA
from layout.row_geom import row_geoms

from .obs_encode_rows import board_entries, rec_key
from .obs_encode_schema import OWNED_CAPACITY, ObsEncodeError
from .obs_encode_tokens import L2Edge


def _l2():
    from layout import l2_graph

    return l2_graph


# ======================================================================
# 单实例几何（`layout.row_geom` 行几何 + 设施星格面/充能路径）
# ======================================================================
@dataclass
class _Rec:
    """一个盘面实例的几何与镶嵌状态缓存。"""

    key: str
    row: tuple[int, int, int, int]
    gid: int
    x: int
    y: int
    rot: int
    cells: frozenset
    stars: tuple  # ((通道, 格集), ...)
    step_cells: tuple  # ((步号, 格集), ...)
    is_bag: bool
    is_gem: bool
    host: str | None = None
    pos: int = 0  # 当前行集内的位次（规范序等值时的稳定断点，同 layout 的输入行下标）

    @property
    def active_cells(self) -> frozenset:
        return frozenset() if self.host is not None else self.cells

    @property
    def anchor(self) -> tuple[int, int]:
        """宿主锚点（占格按 (x, y) 字典序的最小格；无占格回落 top-left）。"""
        got = GA.anchor_of(self.cells)
        return got if got is not None else (int(self.x), int(self.y))

    @property
    def sockets(self) -> int:
        """插槽数（`layout/socket_cells`；无孔 → 0）。"""
        return int(GA.sockets(self.gid))


def make_rec(key: str, row: Sequence[int], *, acorn_ace: bool = False) -> _Rec:
    """布局行 + 实例键 + 整盘受影扩展开关 → 几何缓存记录（几何单源 `layout.row_geom`）。"""
    gid, x, y, rot = (int(v) for v in row)
    geom = row_geoms([[gid, x, y, rot]], acorn_ace=acorn_ace)[0]
    if not geom.ok:
        raise ObsEncodeError(
            "布局行 (%d,%d,%d,%d) 被 row_geoms 剔除（%s）"
            % (gid, x, y, rot, geom.problem or "?")
        )
    L = _l2()
    node = L.node_of(gid)
    return _Rec(
        key=str(key),
        row=(gid, x, y, rot),
        gid=gid,
        x=x,
        y=y,
        rot=rot,
        cells=frozenset(geom.occ),
        stars=tuple((ch, frozenset(cells)) for ch, cells in geom.faces()),
        step_cells=_step_cells_of(gid, x, y, rot),
        is_bag=bool(node.is_bag),
        is_gem=bool(node.is_gem),
    )


def _step_cells_of(gid: int, x: int, y: int, rot: int) -> tuple:
    """gid + 位姿 → 充能步格集（单源 `layout.rel_charge_recv.step_cells_of`）。"""
    from layout import rel_charge_recv as RC

    return RC.step_cells_of(gid, x, y, rot)


def full_l2_edges(rows: Sequence[Sequence[int]]) -> tuple[L2Edge, ...]:
    """`layout_l2_graph` 全量建图 → 输入行下标面的边（`order` 换算后索引；对拍基准）。"""
    L = _l2()
    graph = L.layout_l2_graph([[int(v) for v in r] for r in rows])
    order = tuple(int(i) for i in graph.order)
    out = [
        L2Edge(
            src=order[int(e.src)],
            dst=order[int(e.dst)],
            count=int(e.count),
            kind=str(e.kind),
            channel=str(e.channel),
            gem_mode=str(e.gem_mode),
            socket_index=int(e.socket_index),
            step=int(e.step),
            rank=int(e.rank),
            delivery=str(e.delivery),
            scale=int(e.scale),
        )
        for e in graph.edges
    ]
    out.sort(key=L2Edge.sort_key)
    return tuple(out)


def _key_token_map(raw: Mapping[str, Any]) -> tuple[set, dict]:
    """盘面实例键集与「实例键 → token 位次」（超容量件不在表内）。"""
    from . import lineup_std as LS

    board_keys = {rec_key(e) for e in board_entries(raw)}
    held = {
        "i%d" % item.instance_id: i
        for i, item in enumerate(LS.owned_entries(raw)[: int(OWNED_CAPACITY)])
    }
    return board_keys, {k: held[k] for k in board_keys if k in held}


def key_edges_as_tokens(edges: Sequence[L2Edge], raw: Mapping[str, Any]) -> tuple[L2Edge, ...]:
    """实例键端点的关系记录 → token 序号端点（已拥有物品段获得序）。

    超容量件不进 token 表（件数由 `n_folded` 记账），其关系记录不进张量。
    """
    board_keys, key_token = _key_token_map(raw)
    out = []
    for edge in edges:
        src, dst = str(edge.src), str(edge.dst)
        if src not in board_keys or dst not in board_keys:
            raise ObsEncodeError("关系边端点不在当前盘面 token 表内（%r→%r）" % (src, dst))
        s, d = key_token.get(src), key_token.get(dst)
        if s is None or d is None:
            continue
        out.append(
            L2Edge(
                src=s,
                dst=d,
                count=int(edge.count),
                kind=str(edge.kind),
                channel=str(edge.channel),
                gem_mode=str(edge.gem_mode),
                socket_index=int(edge.socket_index),
                step=int(edge.step),
                rank=int(edge.rank),
                delivery=str(edge.delivery),
                scale=int(edge.scale),
            )
        )
    out.sort(key=L2Edge.sort_key)
    return tuple(out)


def cache_edges_as_tokens(cache: "L2Cache", raw: Mapping[str, Any]) -> tuple[L2Edge, ...]:
    """缓存边（实例键端点）→ token 序号端点。"""
    edges = []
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
        edges.append(
            L2Edge(
                src=src,
                dst=dst,
                count=int(count),
                kind=str(kind),
                channel=str(channel),
                gem_mode=str(gem_mode),
                socket_index=int(socket_index),
                step=int(step),
                rank=int(rank),
                delivery=str(delivery),
                scale=int(scale),
            )
        )
    return key_edges_as_tokens(edges, raw)
