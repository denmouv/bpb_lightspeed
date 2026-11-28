"""layout.rel_inside —— 背包内容物关系的解析化判定（S5.1166；入口 E4）。

判据面（口径 `825/权威/盘面解析面.md §二／§三／§四`）：

* E4 背包内容物：背包类件的受影响格按 `Bag.getExtensionPoints()` 取格
  （`Core/Inventory.gd:299-303`），逐格查 `filledCells` 得该格上的件，判据只有
  `Bag.canApplyEffect(item)`（`Core/Inventory.gd:322-323`、`Items/Bag.gd:176-187`）。
  基类 `Bag.canApplyEffect` 恒 `false`（`Items/Bag.gd:35-36`），21 条覆写按类型定值
  （`Items/FannyPack.gd` … `Items/Exclusive/VineweaveBasket.gd`）。
* 端点面：背包类件不成内容物（`canApplyEffect` 只对 `filledCells` 里的件求值，背包不在
  `filledCells`，`Core/Inventory.gd:317`）；镶入态宝石不占格、不成内容物。

记录形态 `(源实例, 通道, 目标实例, count, phase)`：通道取源码枚举符号
`AffectedTile.AffectsInside`（`Core/Inventory.gd:22-32`，值 6）；`count` 按件计恒 1
（`Core/Inventory.gd:736` 逐格去件）；`phase` 恒 `摆放时`；去重键 `(源, 通道, 目标)`；
规范排序键 `(源实例位次, 目标实例位次)`。

交付面（`delivery`／`edge_model`）是**消费侧标记**，不进关系定义（用户裁决 D0306）：
`layout.l2_graph.inside_delivery` 按 `(袋 gid, 内容物 gid)` 给出
`sim.delivery.delivery_scope` 的 `edge_model`，消费方按需过滤。

实例面协议（`inside_edges_of` 的访问面，`StarBoard` 与观测编码缓存的适配面同形）：

* `is_bag_of(pos)`、`cells_of(pos)`（占格集）、`host_of(pos)`（镶入宿主位次或 `None`）、
  `gid_of(pos)`；
* `at(cell)`：该格的实例位次序列或集合；
* `order_rank_of(pos)`：实例规范序秩（`(gid, y, x, rot)` 单调，等值按实例号），
  供输出定序使用。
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

#: 通道名（源码枚举符号；`Core/Inventory.gd:22-32` 的 `AffectedTile.AffectsInside`＝6）
CHANNEL_AFFECTS_INSIDE = "AffectedTile.AffectsInside"

#: 记录相位：内容物判据在摆放期定值（`prepare` 期只冻结成 `cachedInsideItems`）
PHASE_LAYOUT = RS.PHASE_LAYOUT

#: `count` 按件计恒 1（`Core/Inventory.gd:736` 逐格去件）
COUNT_PER_ITEM = 1


@dataclass(frozen=True, slots=True)
class InsideRel:
    """一条背包内容物关系记录：`(源实例, 通道, 目标实例, count, phase)`。"""

    src: int
    dst: int
    channel: str = CHANNEL_AFFECTS_INSIDE
    count: int = COUNT_PER_ITEM
    phase: str = PHASE_LAYOUT

    def key(self) -> tuple[int, str, int]:
        """去重键 `(源实例, 通道, 目标实例)`。"""
        return (int(self.src), str(self.channel), int(self.dst))

    def sort_key(self) -> tuple[int, int]:
        """规范排序键 `(源实例位次, 目标实例位次)`。"""
        return (int(self.src), int(self.dst))


def _l2():
    """类型级判据入口（`layout.l2_graph.inside_applicable`；惰性导入以避免模块环）。"""
    import l2_graph

    return l2_graph


def _bump(diag: Mapping[str, Any] | None, key: str, n: int = 1) -> None:
    if diag is None:
        return
    diag[str(key)] = int(diag.get(str(key), 0)) + int(n)


def inside_edges_of(
    board: Any,
    src: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> list[Any]:
    """单源出边（E4）：目标位次序列（按规范序秩升序）。

    `board` 为实例面（`rel_star.StarBoard` 或观测编码缓存的同形适配面）。判据只有
    `Bag.canApplyEffect`；判据为假的内容物不出记录，`diag` 记两类不成边的计数
    （`dropped_inside_cae`＝内容物在包内但 `canApplyEffect` 为假、
    `dropped_inside_endpoint`＝同格件是背包或镶入态宝石）。
    """
    if not board.is_bag_of(src):
        return []
    L = _l2()
    bag_gid = int(board.gid_of(src))
    cells = board.cells_of(src)
    cand: set = set()
    for c in cells:
        got = board.at(c)
        if got:
            cand.update(got)
    kept: list[Any] = []
    for dst in cand:
        if dst == src:
            continue
        if board.is_bag_of(dst) or board.host_of(dst) is not None:
            _bump(diag, "dropped_inside_endpoint")
            continue
        if not (cells & board.cells_of(dst)):
            continue
        if not L.inside_applicable(bag_gid, int(board.gid_of(dst))):
            _bump(diag, "dropped_inside_cae")
            continue
        kept.append(dst)
    kept.sort(key=board.order_rank_of)
    return kept


def inside_relations(
    board: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> tuple[InsideRel, ...]:
    """实例面 → 内容物关系记录集（源件遍历序＝规范序秩）。

    判据、`count`、去重键与排序键见模块 docstring；判据为假的关系不出现，记录不带
    真假位。交付面不进记录（`layout.l2_graph.inside_delivery` 单独查）。
    """
    out: list[InsideRel] = []
    bags = [p for p in RS.positions(board) if board.is_bag_of(p)]
    bags.sort(key=board.order_rank_of)
    for src in bags:
        for dst in inside_edges_of(board, src, diag=diag):
            out.append(InsideRel(int(src), int(dst)))
    out.sort(key=InsideRel.sort_key)
    return tuple(out)


def inside_relations_of_rows(
    rows: Sequence[Sequence[int]],
    *,
    diag: Mapping[str, Any] | None = None,
    acorn_ace: bool | None = None,
) -> tuple[InsideRel, ...]:
    """行集（`[[gid, x, y, rot], …]` 多重集，含宝石行）→ 内容物关系记录集。"""
    return inside_relations(RS.StarBoard(rows, None, acorn_ace=acorn_ace), diag=diag)


__all__ = [
    "CHANNEL_AFFECTS_INSIDE",
    "COUNT_PER_ITEM",
    "InsideRel",
    "PHASE_LAYOUT",
    "inside_edges_of",
    "inside_relations",
    "inside_relations_of_rows",
]
