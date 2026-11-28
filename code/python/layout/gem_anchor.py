# -*- coding: utf-8 -*-
"""layout.gem_anchor —— 宝石锚点判据（镶嵌判据唯一实现，S5.1134）。

口径（L1 `权威/坐标与形状口径.md` §八、`权威/物品族与战斗面机制.md` §一）
------------------------------------------------------------------
* 行格式 `[gid, x, y, rot]`：宝石与一般物品同形，占一行；
* **宿主锚点** = 宿主占格按 `(x, y)` 字典序的最小格（`anchor_of`）；
* **镶嵌判据** = 宝石行 `(x, y)` 等于某宿主锚点且 `rot = ANCHOR_ROT`，并且该锚点上
  的宝石数小于宿主插槽数（`Items/Gem.gd:35-51` 无同型限制、`Items/Item.gd:2979-3045`
  装载面）；
* **插槽数** = 宿主 `GemSocket*` 节点数（`Sheets/ItemBook.gd:965-977`；数据面
  `layout/socket_cells.json`）；
* **槽位指派** = 同锚点宝石按 gid 升序（同 gid 可交换不可分，不区分先后）。

本模块是「宝石行 ↔ 宿主」判据的唯一实现：布局图（`layout/l2_graph.py`）、观测编码
（`sim/obs_encode.py`）、标准阵容翻译（`sim/lineup_std.py`）与桥接折算都调它。

判据的边界：背包类物品无插槽（`socket_cells` 144 件有孔件里无 `Bag`），因此宝石
落在背包格上按平铺态（占格）；宿主无插槽或宝石已满 → 该宝石行不是镶嵌行，若它与
任何占格件撞格，由布局几何校验报错。
"""

from __future__ import annotations

import os
import sys
from typing import Iterable, Mapping, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
_PY_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _PY_ROOT, os.path.join(_PY_ROOT, "sim")):
    if _p not in sys.path:  # pragma: no cover
        sys.path.insert(0, _p)

import socket_cells as SC  # noqa: E402
from item_data_csv import row_by_id  # noqa: E402

#: 宝石行的固定朝向（镶嵌态宝石是宿主子级、无独立朝向；`Gem.gd:187-206`）
ANCHOR_ROT = 0

#: CSV `type` 列的宝石主类（与 `l2_graph` 图鉴静态面同一集合）
GEM_TYPES = frozenset(("Gem", "Gemstone"))

_GEM_GID: dict[int, bool] = {}


class GemAnchorError(ValueError):
    """宝石行与宿主的对应关系不可定（歧义／超容量／几何缺失）。"""


def is_gem(gid: int) -> bool:
    """gid 是否宝石（CSV `type` 列主类；未登记 gid → False）。"""
    key = int(gid)
    got = _GEM_GID.get(key)
    if got is None:
        row = row_by_id(key)
        got = bool(row) and str(row.get("type") or "") in GEM_TYPES
        _GEM_GID[key] = got
    return got


def sockets(gid: int) -> int:
    """gid 的插槽数（`socket_cells.count`；无插槽 → 0）。"""
    return int(SC.count(int(gid)))


def anchor_of(cells: Iterable[Sequence[int]]) -> tuple[int, int] | None:
    """占格集 → 宿主锚点（按 `(x, y)` 字典序的最小格）；空占格 → None。"""
    best: tuple[int, int] | None = None
    for cell in cells or ():
        c = (int(cell[0]), int(cell[1]))
        if best is None or c < best:
            best = c
    return best


def anchor_of_row(
    x: int, y: int, rot: int, cells: Iterable[Sequence[int]]
) -> tuple[int, int] | None:
    """行位姿 → 该行锚点（几何缺失时回落 top-left，与 obs 面同源）。"""
    got = anchor_of(cells)
    return got if got is not None else (int(x), int(y))


def anchor_rows(rows: Sequence[Sequence[int]]) -> tuple[tuple[int, int] | None, ...]:
    """几何四元行集 → 逐行锚点（几何源 = `sim.board_parse.parse_layout`）。

    行被几何校验剔除即硬报错（锚点面须逐行对齐，不静默补位）。
    """
    from sim.board_parse import parse_layout

    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    placed, problems = parse_layout(rows_l)
    if len(placed) != len(rows_l):
        raise GemAnchorError(
            "布局行被剔除（%d 行 → %d 件；%s）" % (len(rows_l), len(placed), (problems or ["?"])[0])
        )
    return tuple(anchor_of_row(p.x, p.y, p.rot, p.occ) for p in placed)


def hosts_of(anchors: Sequence[tuple[int, int] | None], gids: Sequence[int]) -> tuple[int, ...]:
    """逐行镶嵌宿主行位（`-1` = 未镶入）。

    :param anchors: 逐行锚点（宿主与宝石都用同一函数算出的「行锚点」）。
    :param gids: 逐行 gid。
    :returns: 与输入等长的宿主行位元组。

    判据：宝石行的锚点等于某宿主（非宝石、有插槽）锚点，且该锚点上按 gid 升序的前
    `插槽数` 颗才镶入。同一锚点落在多件宿主上属歧义、宝石数超插槽数属超容量——两者
    都硬报错（不猜、不夹取）。
    """
    if len(anchors) != len(gids):
        raise GemAnchorError(
            "锚点面 %d 项 ≠ gid 面 %d 项（须逐行对齐）" % (len(anchors), len(gids))
        )
    n = len(gids)
    host_at: dict[tuple[int, int], list[int]] = {}
    for i in range(n):
        if is_gem(gids[i]):
            continue
        a = anchors[i]
        if a is None or sockets(gids[i]) <= 0:
            continue
        host_at.setdefault((int(a[0]), int(a[1])), []).append(i)
    gems_at: dict[tuple[int, int], list[int]] = {}
    for i in range(n):
        if not is_gem(gids[i]):
            continue
        a = anchors[i]
        if a is None:
            continue
        gems_at.setdefault((int(a[0]), int(a[1])), []).append(i)
    out = [-1] * n
    for a in sorted(gems_at):
        rows = gems_at[a]
        hosts = host_at.get(a) or []
        if not hosts:
            continue  # 平铺态宝石（占格）
        if len(hosts) > 1:
            raise GemAnchorError(
                "镶嵌歧义：锚点 %r 上有 %d 件有孔宿主（行位 %r）" % (a, len(hosts), hosts)
            )
        h = hosts[0]
        cap = sockets(gids[h])
        if len(rows) > cap:
            raise GemAnchorError(
                "宝石超容量：锚点 %r 上 %d 颗宝石 > 宿主（行位 %d，gid=%d）插槽数 %d"
                % (a, len(rows), h, int(gids[h]), cap)
            )
        for i in sorted(rows, key=lambda k: (int(gids[k]), int(k))):
            out[i] = h
    return tuple(out)


def gem_row(anchor: tuple[int, int], gem_gid: int) -> list[int]:
    """锚点 + 宝石 gid → 标准宝石行 `[gid, x, y, ANCHOR_ROT]`。"""
    return [int(gem_gid), int(anchor[0]), int(anchor[1]), int(ANCHOR_ROT)]


def slot_index(existing_gids: Sequence[int], new_gid: int) -> int:
    """新宝石在某宿主上的槽位号（gid 升序，同 gid 排在相等者之后）。"""
    return sum(1 for g in existing_gids if int(g) <= int(new_gid))


def slot_order(gem_gids: Sequence[int]) -> tuple[int, ...]:
    """同锚点宝石 gid 面 → 槽位序的 gid 元组（升序；同 gid 保持输入序）。"""
    return tuple(sorted((int(g) for g in gem_gids)))


def gem_rows_of(
    anchors: Sequence[tuple[int, int] | None], gems_of_row: Mapping[int, Sequence[int]]
) -> list[list[int]]:
    """宿主行锚点 + 「行位 → 槽位宝石 gid 表」→ 宝石行（按行位升序、槽位序追加）。

    行位必须落在 `anchors` 内且锚点非空，否则硬报错（不猜定位）。
    """
    out: list[list[int]] = []
    for k in sorted(int(x) for x in gems_of_row):
        if not 0 <= k < len(anchors):
            raise GemAnchorError("宿主机行位 %d 越界（行集 %d 行）" % (k, len(anchors)))
        a = anchors[k]
        if a is None:
            raise GemAnchorError("第 %d 行宿主无占格（宝石行不可定位）" % (k,))
        for g in gems_of_row[k]:
            out.append(gem_row(a, int(g)))
    return out


__all__ = [
    "ANCHOR_ROT",
    "GEM_TYPES",
    "GemAnchorError",
    "is_gem",
    "sockets",
    "anchor_of",
    "anchor_of_row",
    "anchor_rows",
    "hosts_of",
    "gem_row",
    "slot_index",
    "slot_order",
    "gem_rows_of",
]

#: 同一文件可能以 `gem_anchor`（layout 内部扁平导入）与 `layout.gem_anchor`（sim 侧包
#: 导入）两种名字装载；两处须指向同一模块对象，异常类型与 gid 缓存才是同一份。
_THIS = sys.modules[__name__]
sys.modules.setdefault("gem_anchor", _THIS)
sys.modules.setdefault("layout.gem_anchor", _THIS)
_PARENT = sys.modules.get("layout")
if _PARENT is not None:
    setattr(_PARENT, "gem_anchor", _THIS)
