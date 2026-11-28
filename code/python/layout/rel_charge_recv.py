"""layout.rel_charge_recv —— 充能接收面的解析化判定（S5.1166；入口 E4·充能接收）。

判据面（口径 `825/权威/盘面解析面.md §二／§三／§四`；用户裁决 D0307）：

接收入口＝`Item.chargeReceived`／`Item.chargeLeft`（`Items/Item.gd:5139-5147`）：两条入口
无条件把 `numCharges` 加减一，脚本链有对应方法才回调（`:5140`／`:5145` 的
`hasOnChargeReceivedEffect`／`hasOnChargeLeftEffect`）；该对标志即 `reactsToCharges`
（`:5149-5150`），是接收面的准入判据（`Items/Item.gd:5149-5150` 定义，调用点
`Items/ElectricalCharge.gd:229`、`Items/Exclusive/ThunderDrake.gd:44-50`）。

两路驱动并列（`D0307`）：

* `via="cells"`：弹道路径逐格进入（`cells` 索引 `cellIndex`，`Items/ElectricalCharge.gd:211-233`），
  该步落格上的件即被调用接收入口；本面无步号（步号属弹道边 `charge_step`）。
* `via="lightning"`：`ThunderDrake.onPrepare` 取 `Affected.Lightning` 命中件
  （`Items/Exclusive/ThunderDrake.gd:20`），`onDealtDamage`／`onBuffEnded` 逐个送
  `chargeReceived`／`chargeLeft`（`:44-50`、`:56-60`）。该星格不再产 lightning 通道
  关系（`layout.rel_star.star_edges_of` 的替换面）。

记录形态 `(源实例, 通道, 目标实例, count, phase)`：通道取源码入口名
`Item.chargeReceived`；`count` 恒 1；`phase` 恒 `战斗期`；不带步号。结构字段
`via` 记驱动路（`cells`／`lightning`）。去重键 `(源实例, 通道, 目标实例)`；
规范排序键 `(源实例位次, 目标实例位次, via 序)`。

格主裁决（弹道路径的目标件）＝该格上**规范序最末**的在位件（背包与镶入态宝石不占格、
不参选）：源码落格只看该格 `filledCells` 里的件，重叠布局下与装配面同口径。

实例面协议（`charge_received_edges_of` 的访问面，`ChargeBoard` 或观测编码缓存的
同形适配面）：`gid_of`／`cells_of`／`stars_of`／`is_bag_of`／`host_of`／`at`／
`positions()`／`order_rank_of`（星格关系面协议）＋ `steps_of(pos)`（`((步号, 格集), …)`）。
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

import rel_star as RS  # noqa: E402
import row_geom as RG  # noqa: E402

#: 通道名（源码入口名；`Items/Item.gd:5139-5147`）
CHANNEL_CHARGE_RECEIVED = "Item.chargeReceived"

#: 记录相位：接收入口在战斗推进中现算（`Items/ElectricalCharge.gd:211-233`）
PHASE_COMBAT = "战斗期"

#: 驱动路（结构字段 `via`）：弹道路径逐格进入／星格直连
VIA_CELLS = "cells"
VIA_LIGHTNING = "lightning"
VIA_ORDER: Mapping[str, int] = {VIA_CELLS: 0, VIA_LIGHTNING: 1}

#: `count` 恒 1（按件计，不带步号）
COUNT_PER_RECEIVER = 1


@dataclass(frozen=True, slots=True)
class ChargeRecvRel:
    """一条充能接收关系记录：`(源实例, 通道, 目标实例, count, phase)`。"""

    src: int
    dst: int
    channel: str = CHANNEL_CHARGE_RECEIVED
    count: int = COUNT_PER_RECEIVER
    phase: str = PHASE_COMBAT
    via: str = VIA_CELLS

    def key(self) -> tuple[int, str, int]:
        """去重键 `(源实例, 通道, 目标实例)`。"""
        return (int(self.src), str(self.channel), int(self.dst))

    def sort_key(self) -> tuple[int, int, int]:
        """规范排序键 `(源实例位次, 目标实例位次, via 序)`。"""
        return (int(self.src), int(self.dst), int(VIA_ORDER[str(self.via)]))


def _l2():
    """类型级判据入口（`layout.l2_graph.reacts_to_charges` 与充能路径表；惰性导入）。"""
    import l2_graph

    return l2_graph


def _bump(diag: Mapping[str, Any] | None, key: str, n: int = 1) -> None:
    if diag is None:
        return
    diag[str(key)] = int(diag.get(str(key), 0)) + int(n)


def step_cells_of(gid: int, x: int, y: int, rot: int) -> tuple:
    """gid + 位姿 → 充能步格集 `((步号, 格集), …)`（gid 无路径 → 空）。

    单源：路径表 `layout.l2_graph._charge_paths`（族类 `CHARGE_PATHS`）＋
    `layout.row_geom.rotate_rel_cells`（相对格旋转）。
    """
    L = _l2()
    paths = L._charge_paths(int(gid))
    if not paths:
        return ()
    h, w = L._shape_hw(int(gid))
    acc: dict[int, set] = {}
    for path in paths:
        for si, (dx, dy) in enumerate(RG.rotate_rel_cells(path, h, w, int(rot))):
            acc.setdefault(int(si), set()).add((int(x) + int(dx), int(y) + int(dy)))
    return tuple((si, frozenset(cells)) for si, cells in sorted(acc.items()))


def owner_of(board: Any, cell: tuple[int, int]) -> Any:
    """格主：该格上规范序最末的在位件（背包与镶入态宝石不参选）；无件 → `None`。"""
    best: Any = None
    best_key: Any = None
    for pos in board.at(cell):
        if board.is_bag_of(pos) or board.host_of(pos) is not None:
            continue
        key = board.order_rank_of(pos)
        if best_key is None or key > best_key:
            best_key = key
            best = pos
    return best


def charge_received_edges_of(
    board: Any,
    src: Any,
    truth: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> list[tuple[Any, str]]:
    """单源出边：`[(目标位次, via), …]`（按目标规范序秩升序）。

    Thunder Drake 的源件走星格直连路（`via="lightning"`，命中件＝Lightning 星格真值
    T 位件，判据单源 `layout.rel_star.lightning_hits_of`）；其余发射体走弹道路
    （`via="cells"`，落格件须 `reactsToCharges` 为真）。
    """
    if board.is_bag_of(src) or board.host_of(src) is not None:
        return []
    L = _l2()
    src_gid = int(board.gid_of(src))
    out: list[tuple[Any, str]] = []
    if src_gid == RS.THUNDER_DRAKE_GID:
        for dst, _ch_i, _hits in RS.lightning_hits_of(board, src, truth, diag=diag):
            out.append((dst, VIA_LIGHTNING))
        out.sort(key=lambda pair: board.order_rank_of(pair[0]))
        return out
    steps = board.steps_of(src)
    if not steps:
        return []
    seen: set = set()
    for _si, cells in steps:
        for c in cells:
            dst = owner_of(board, c)
            if dst is None or dst == src or dst in seen:
                continue
            if not L.reacts_to_charges(int(board.gid_of(dst))):
                _bump(diag, "dropped_charge_no_effect")
                continue
            seen.add(dst)
            out.append((dst, VIA_CELLS))
    out.sort(key=lambda pair: board.order_rank_of(pair[0]))
    return out


def charge_received_relations(
    board: Any,
    truth: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> tuple[ChargeRecvRel, ...]:
    """实例面 → 充能接收关系记录集（源件遍历序＝规范序秩，输出按排序键）。"""
    out: list[ChargeRecvRel] = []
    sources = sorted(RS.positions(board), key=board.order_rank_of)
    for src in sources:
        for dst, via in charge_received_edges_of(board, src, truth, diag=diag):
            out.append(ChargeRecvRel(int(src), int(dst), via=via))
    out.sort(key=ChargeRecvRel.sort_key)
    return tuple(out)


class ChargeBoard:
    """星格实例面 ＋ 充能步格集（行集 → 充能接收面）。

    几何单源 `layout.row_geom.row_geoms`（经 `rel_star.StarBoard`）；步格集单源本模块
    `step_cells_of`；格主裁决单源本模块 `owner_of`（秩取行位次，调用方按规范序给行）。
    """

    __slots__ = ("_b", "_rows", "_steps")

    def __init__(
        self,
        rows: Sequence[Sequence[int]],
        truth: Any,
        *,
        acorn_ace: bool | None = None,
    ) -> None:
        self._rows = tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in rows)
        self._b = RS.StarBoard(rows, truth, acorn_ace=acorn_ace)
        self._steps = tuple(step_cells_of(*row) for row in self._rows)

    @classmethod
    def from_board(cls, board: Any, rows: Sequence[Sequence[int]]) -> "ChargeBoard":
        """已有星格实例面的调用方直接建面（不重解析行集）。"""
        got = cls.__new__(cls)
        got._rows = tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in rows)
        got._b = board
        got._steps = tuple(step_cells_of(*row) for row in got._rows)
        return got

    def __getattr__(self, name: str) -> Any:
        return getattr(self._b, name)

    def steps_of(self, pos: int) -> tuple:
        return self._steps[int(pos)]


class MappingChargeBoard(RS.MappingBoard):
    """观测编码缓存的充能接收面（步格集由记录直读，秩由缓存给）。"""

    __slots__ = ()

    def steps_of(self, pos: Any) -> tuple:
        return self._recs[pos].step_cells


__all__ = [
    "CHANNEL_CHARGE_RECEIVED",
    "COUNT_PER_RECEIVER",
    "ChargeBoard",
    "ChargeRecvRel",
    "MappingChargeBoard",
    "PHASE_COMBAT",
    "VIA_CELLS",
    "VIA_LIGHTNING",
    "charge_received_edges_of",
    "charge_received_relations",
    "owner_of",
    "step_cells_of",
]
