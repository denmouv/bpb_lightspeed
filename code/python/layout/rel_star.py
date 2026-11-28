"""layout.rel_star —— 星格四通道关系的解析化判定（S5.1162；入口 E1＋E3）。

判据面（口径 `825/权威/盘面解析面.md §二／§三／§四`）：

* E1 星格四通道：源件该通道星格集 ∩ 目标件占格集非空，且该 (源 gid, 通道, 目标 gid)
  在真值表上为 **T**（判定入口 `layout.l2_graph.truth_of_edge`）。背包类目标不成关系
  （源码受影响件只取 `filledCells`，`Items/Item.gd:1182-1191`）；镶入态宝石不成源件、
  不成目标件。
* E3 去重：源件该通道 `isAffectingDistinct` 为真时（真值表读数
  `layout.star_truth.StarTruthTable.is_affecting_distinct`），同描述符目标件只收格扫描
  序（`Core/Inventory.gd:1070-1075`，先 y 后 x）里首个受影响件，其余剔除
  （`Core/Inventory.gd:326-327`、`:347-351`）。去重是同通道内的筛选，不单独出关系。

记录形态 `(源实例, 通道, 目标实例, count, phase)`：通道取源码枚举符号
`Affected.Primary`／`Secondary`／`Tertiary`／`Lightning`；`count` ＝该通道星格与目标
占格的交集格数（重复格不去重）；去重键 `(源, 通道, 目标)`；规范排序键
`(源实例位次, 通道表序, 目标实例位次)`。判据为假的关系不出现，记录不带真假位。

实例面协议（`star_edges_of` 的目标件访问面，`StarBoard` 与观测编码缓存同形）：

* `gid_of(pos)`、`cells_of(pos)`（占格集）、`stars_of(pos)`（`((通道名, 星格集), …)`，序＝
  `CHANNELS`）、`is_bag_of(pos)`、`host_of(pos)`（镶入宿主位次或 `None`）；
* `at(cell)`：该格的实例位次序列。

行集 → 几何的唯一实现是 `layout.row_geom.row_geoms`（`StarBoard` 直接消费）。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
_PY_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _PY_ROOT):
    if _p not in sys.path:  # pragma: no cover
        sys.path.insert(0, _p)

import gem_anchor as GA  # noqa: E402
import row_geom as RG  # noqa: E402

#: 通道表序（＝源码 `Affected` 枚举的求值顺序；单源 `layout.row_geom.CHANNELS`）
CHANNELS: tuple[str, ...] = RG.CHANNELS

#: 通道 → 源码符号（`Items/Item.gd:189-194`）
CHANNEL_SYMBOL: Mapping[str, str] = {
    "primary": "Affected.Primary",
    "secondary": "Affected.Secondary",
    "tertiary": "Affected.Tertiary",
    "lightning": "Affected.Lightning",
}

#: 记录相位：星格判据在摆放期定值（`prepare` 期只冻结成 `cachedAffectedItems`）
PHASE_LAYOUT = "摆放时"

#: Lightning 通道名（`Items/Item.gd:189-194` 的 `Affected.Lightning`＝7）
LIGHTNING_CHANNEL = CHANNELS[3]

#: Thunder Drake 的 gid（`Items/Exclusive/ThunderDrake.gd`）：其 Lightning 星格直连
#: 送入充能接收面（`onDealtDamage`／`onBuffEnded` 的 `chargeReceived`／`chargeLeft`，
#: `:44-50`、`:56-60`），不再产 lightning 通道关系（用户裁决 D0307；充能接收面单源
#: `layout.rel_charge_recv`）。
THUNDER_DRAKE_GID = 516
#: Thunder Drake 的类名（gid 面自检用；`layout.item_data_csv` 同行）
THUNDER_DRAKE_NAME = "Thunder Drake"

#: 通道符号位次（规范排序键的第二段）
_SYMBOL_ORDER: Mapping[str, int] = {CHANNEL_SYMBOL[ch]: i for i, ch in enumerate(CHANNELS)}


class RelStarError(ValueError):
    """星格关系面输入硬错（行集被剔除等，不静默）。"""


@dataclass(frozen=True, slots=True)
class StarRel:
    """一条星格通道关系记录：`(源实例, 通道, 目标实例, count, phase)`。"""

    src: int
    channel: str
    dst: int
    count: int
    phase: str = PHASE_LAYOUT

    def key(self) -> tuple[int, str, int]:
        """去重键 `(源实例, 通道, 目标实例)`。"""
        return (int(self.src), str(self.channel), int(self.dst))

    def sort_key(self) -> tuple[int, int, int]:
        """规范排序键 `(源实例位次, 通道表序, 目标实例位次)`。"""
        return (int(self.src), int(_SYMBOL_ORDER[str(self.channel)]), int(self.dst))


def _l2():
    """真值判定入口（`layout.l2_graph.truth_of_edge`；惰性导入以避免模块环）。"""
    import l2_graph

    return l2_graph


def _bump(diag: Mapping[str, Any] | None, key: str, n: int = 1) -> None:
    if diag is None:
        return
    diag[str(key)] = int(diag.get(str(key), 0)) + int(n)


class StarBoard:
    """行集 → 星格判定所需的实例面（占格、四通道星格面、镶入态、背包位）。

    实例位次 ＝ 输入行下标。几何单源 `layout.row_geom.row_geoms`；镶嵌态单源
    `layout.gem_anchor.hosts_of`（与 `layout.l2_graph.layout_l2_graph` 同判据）。
    `acorn_ace` 同 `row_geoms` 的受影扩展面开关（缺省按行集自行判定）；
    `from_geoms` 供已有行几何的调用方直接建面。
    """

    __slots__ = ("n", "gid", "cells", "stars", "is_bag", "is_gem", "host", "anchor", "truth", "_at")

    def __init__(
        self, rows: Sequence[Sequence[int]], truth: Any, *, acorn_ace: bool | None = None
    ) -> None:
        self._build(RG.row_geoms(rows, acorn_ace=acorn_ace), truth)

    @classmethod
    def from_geoms(cls, geoms: Sequence[RG.RowGeom], truth: Any) -> "StarBoard":
        """已是行几何的调用方（布局图设施）直接建实例面，不重解析行集。"""
        board = cls.__new__(cls)
        board._build(geoms, truth)
        return board

    def _build(self, geoms: Sequence[RG.RowGeom], truth: Any) -> None:
        bad = [g for g in geoms if not g.ok]
        if bad:
            raise RelStarError(
                "布局行被剔除（%d 行 → %d 件；%s）"
                % (len(geoms), len(geoms) - len(bad), bad[0].problem or "?")
            )
        self.n = len(geoms)
        self.truth = truth
        self.gid = tuple(int(g.gid) for g in geoms)
        self.cells = tuple(frozenset(g.occ) for g in geoms)
        self.stars = tuple(tuple((str(ch), frozenset(cs)) for ch, cs in g.faces()) for g in geoms)
        self.is_bag = tuple(bool(g.is_bag) for g in geoms)
        self.is_gem = tuple(GA.is_gem(int(g.gid)) for g in geoms)
        self.anchor = tuple(GA.anchor_of(self.cells[i]) for i in range(self.n))
        try:
            hosts = GA.hosts_of([GA.anchor_of(c) for c in self.cells], self.gid)
        except GA.GemAnchorError as exc:
            raise RelStarError(str(exc)) from exc
        self.host = tuple((None if int(h) < 0 else int(h)) for h in hosts)
        at: dict[tuple[int, int], list[int]] = {}
        for i, cells in enumerate(self.cells):
            for c in cells:
                at.setdefault(c, []).append(i)
        self._at = {c: tuple(sorted(v)) for c, v in at.items()}

    # ---- 实例面协议 ----
    def positions(self) -> range:
        return range(self.n)

    def gid_of(self, pos: int) -> int:
        return self.gid[int(pos)]

    def cells_of(self, pos: int) -> frozenset:
        return self.cells[int(pos)]

    def stars_of(self, pos: int) -> tuple:
        return self.stars[int(pos)]

    def is_bag_of(self, pos: int) -> bool:
        return self.is_bag[int(pos)]

    def is_gem_of(self, pos: int) -> bool:
        return self.is_gem[int(pos)]

    def host_of(self, pos: int) -> Any:
        return self.host[int(pos)]

    def anchor_of(self, pos: int) -> Any:
        return self.anchor[int(pos)]

    def order_rank_of(self, pos: int) -> Any:
        """实例规范序秩（本面按输入位次；行集已按规范序给定时与规范序一致）。"""
        return int(pos)

    def at(self, cell: tuple[int, int]) -> Sequence[int]:
        return self._at.get(cell, ())


def star_edges_of(
    board: Any,
    src: Any,
    truth: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> list[tuple[int, int, int]]:
    """单源出边（E1＋E3）：`[(目标位次, 通道序号, 命中格数), …]`。

    `board` 为实例面（`StarBoard` 或观测编码缓存的同形适配面）；`truth` 为
    `layout.star_truth.StarTruthTable`。`diag` 记两类不成边的计数
    （`dropped_bag_target`＝星格落在背包上、`dropped_truth`＝真值非 T）。

    Thunder Drake 的 Lightning 星格不产 lightning 通道关系（`diag` 记
    `star_charge_direct`）；该路命中件改由充能接收面记录（`lightning_hits_of` ＋
    `layout.rel_charge_recv`）。
    """
    if board.is_bag_of(src) or board.host_of(src) is not None:
        return []
    L = _l2()
    out: list[tuple[int, int, int]] = []
    src_gid = int(board.gid_of(src))
    charge_direct = src_gid == THUNDER_DRAKE_GID
    for ch_i, (channel, cells) in enumerate(board.stars_of(src)):
        if not cells:
            continue
        if charge_direct and channel == LIGHTNING_CHANNEL:
            got = lightning_hits_of(board, src, truth, diag=diag)
            if got and diag is not None:
                diag["star_charge_direct"] = int(diag.get("star_charge_direct", 0)) + len(got)
            continue
        if truth.is_affecting_distinct(src_gid, channel):
            out.extend(_distinct_edges(board, src, src_gid, cells, ch_i, channel, truth, diag))
            continue
        cand: set = set()
        for c in cells:
            got = board.at(c)
            if got:
                cand.update(got)
        for dst in cand:
            if dst == src or board.host_of(dst) is not None:
                continue
            dcells = board.cells_of(dst)
            if board.is_bag_of(dst):
                if cells & dcells:
                    _bump(diag, "dropped_bag_target")
                continue
            hits = len(cells & dcells)
            if not hits:
                continue
            ok, _code = L.truth_of_edge(
                src_gid, L.EDGE_OCCUPY, channel, int(board.gid_of(dst)), truth=truth
            )
            if not ok:
                _bump(diag, "dropped_truth")
                continue
            out.append((dst, ch_i, int(hits)))
    return out


def lightning_hits_of(
    board: Any,
    src: Any,
    truth: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> list[tuple[int, int, int]]:
    """单源 Lightning 通道边（判据 E1＋E3 同源；Thunder Drake 充能接收面的第二路）。

    与 `star_edges_of` 的 Lightning 分支同一判据（真值门 `Affected.Lightning`、背包
    不成目标、镶入态宝石不成目标、`isAffectingDistinct` 去重），只不做 Thunder Drake
    的通道替换；返回值形态同 `star_edges_of`（`(目标位次, 通道序号, 命中格数)`）。
    """
    if board.is_bag_of(src) or board.host_of(src) is not None:
        return []
    L = _l2()
    src_gid = int(board.gid_of(src))
    for ch_i, (channel, cells) in enumerate(board.stars_of(src)):
        if channel != LIGHTNING_CHANNEL or not cells:
            continue
        if truth.is_affecting_distinct(src_gid, channel):
            return _distinct_edges(board, src, src_gid, cells, ch_i, channel, truth, diag)
        out: list[tuple[int, int, int]] = []
        cand: set = set()
        for c in cells:
            got = board.at(c)
            if got:
                cand.update(got)
        for dst in cand:
            if dst == src or board.host_of(dst) is not None:
                continue
            dcells = board.cells_of(dst)
            if board.is_bag_of(dst):
                if cells & dcells:
                    _bump(diag, "dropped_bag_target")
                continue
            hits = len(cells & dcells)
            if not hits:
                continue
            ok, _code = L.truth_of_edge(
                src_gid, L.EDGE_OCCUPY, channel, int(board.gid_of(dst)), truth=truth
            )
            if not ok:
                _bump(diag, "dropped_truth")
                continue
            out.append((dst, ch_i, int(hits)))
        return out
    return []


def _distinct_edges(
    board: Any,
    src: Any,
    src_gid: int,
    cells: frozenset,
    ch_i: int,
    channel: str,
    truth: Any,
    diag: Mapping[str, Any] | None,
) -> list[tuple[int, int, int]]:
    """按描述符去重的通道扫描（`Core/Inventory.gd:311-351`：先 y 后 x 逐格）。

    受影响性对同一目标件在该通道内恒定（判据只看整通道星格集与目标占格集、真值按
    gid 对），故首个命中格即定性；同名描述符只收首个受影响件。
    """
    L = _l2()
    out: list[tuple[int, int, int]] = []
    seen: set = set()
    first_of_gid: dict[int, Any] = {}
    for c in sorted(cells, key=lambda p: (int(p[1]), int(p[0]))):
        for dst in board.at(c):
            if dst in seen:
                continue
            seen.add(dst)
            if dst == src or board.host_of(dst) is not None:
                continue
            dcells = board.cells_of(dst)
            if board.is_bag_of(dst):
                if cells & dcells:
                    _bump(diag, "dropped_bag_target")
                continue
            hits = len(cells & dcells)
            if not hits:
                continue
            dst_gid = int(board.gid_of(dst))
            ok, _code = L.truth_of_edge(src_gid, L.EDGE_OCCUPY, channel, dst_gid, truth=truth)
            if not ok:
                _bump(diag, "dropped_truth")
                continue
            if dst_gid in first_of_gid:
                continue
            first_of_gid[dst_gid] = dst
            out.append((dst, ch_i, int(hits)))
    return out


def star_relations(
    rows: Sequence[Sequence[int]],
    truth: Any,
    *,
    diag: Mapping[str, Any] | None = None,
    acorn_ace: bool | None = None,
) -> tuple[StarRel, ...]:
    """行集（`[[gid, x, y, rot], …]` 多重集，含宝石行）＋真值表句柄 → 关系记录集。

    判据、`count`、去重键与规范排序键见模块 docstring；判据为假的关系不出现。
    """
    board = StarBoard(rows, truth, acorn_ace=acorn_ace)
    out: list[StarRel] = []
    for src in range(board.n):
        for dst, ch_i, count in star_edges_of(board, src, truth, diag=diag):
            out.append(StarRel(int(src), CHANNEL_SYMBOL[CHANNELS[ch_i]], int(dst), int(count)))
    out.sort(key=StarRel.sort_key)
    return tuple(out)


#: 观测编码侧用的最小适配面（实例键 → 几何记录），判据与本模块同源
class MappingBoard:
    """`{实例位次: 几何记录}` 的只读适配面（观测编码缓存的对外形态）。

    记录须有 `gid`／`cells`／`stars`／`is_bag`／`is_gem`／`host`／`anchor` 七个属性；
    `cell_index` 为 `{格: 位次集合}`；`rank_of` 为实例规范序秩函数（缺省按位次的
    `str` 序，仅用于输出定序）。本类只做属性读取，不含任何判据。
    """

    __slots__ = ("_recs", "_at", "_rank_of")

    def __init__(
        self,
        recs: Mapping[Any, Any],
        cell_index: Mapping[tuple[int, int], Any],
        rank_of: Any = None,
    ) -> None:
        self._recs = recs
        self._at = cell_index
        self._rank_of = rank_of

    @property
    def n(self) -> int:
        return len(self._recs)

    def positions(self) -> tuple[Any, ...]:
        """位次序列（当前行集全部实例键）。"""
        return tuple(self._recs)

    def gid_of(self, pos: Any) -> int:
        return int(self._recs[pos].gid)

    def cells_of(self, pos: Any) -> frozenset:
        return self._recs[pos].cells

    def stars_of(self, pos: Any) -> tuple:
        return self._recs[pos].stars

    def is_bag_of(self, pos: Any) -> bool:
        return bool(self._recs[pos].is_bag)

    def is_gem_of(self, pos: Any) -> bool:
        return bool(self._recs[pos].is_gem)

    def host_of(self, pos: Any) -> Any:
        return self._recs[pos].host

    def anchor_of(self, pos: Any) -> Any:
        return self._recs[pos].anchor

    def order_rank_of(self, pos: Any) -> Any:
        if self._rank_of is None:
            return str(pos)
        return self._rank_of(pos)

    def at(self, cell: tuple[int, int]) -> Any:
        return self._at.get(cell, ())


def positions(board: Any) -> Sequence[Any]:
    """实例面的位次序列（`StarBoard` 与适配面同形：`positions()`）。"""
    positions_of = getattr(board, "positions", None)
    if positions_of is None:
        raise RelStarError("实例面缺 positions 枚举（无法遍历位次）")
    return positions_of()


__all__ = [
    "CHANNELS",
    "CHANNEL_SYMBOL",
    "LIGHTNING_CHANNEL",
    "MappingBoard",
    "PHASE_LAYOUT",
    "RelStarError",
    "StarBoard",
    "StarRel",
    "THUNDER_DRAKE_GID",
    "THUNDER_DRAKE_NAME",
    "lightning_hits_of",
    "positions",
    "star_edges_of",
    "star_relations",
]
