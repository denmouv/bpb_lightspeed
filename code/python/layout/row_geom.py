"""layout.row_geom —— 行集 → 逐行几何的单一实现（S5.1164）。

判据面（`825/权威/盘面解析面.md`、`825/权威/坐标与形状口径.md`）：

* 形状旋转：rot0 形状矩阵按 rot 顺时针旋转（0°/90°/180°/270° 四条变换）。
* 星格旋转与平移：主／次级／三级静态星格按同变换旋转后加 topLeft（悬空负坐标保留）。
* 动态 affected：Potion 族朝向选格、Rainbow Potion 朝向选格、Bag of Stones 各占格 UP
  邻格（排除 footprint 与重复），世界系 UP 锚定（`Items/Item.gd:1132-1137` 不施加旋转）。
* 闪电站 cells：`LIGHTNING_CELLS`（tile 11，rot0 topLeft 相对格）按同变换旋转（S5.204）。
* 受影扩展格：同侧（同一行集）存在 Acorn Ace 时并入每件主星格（`AcornAce.gd:34-63`
  → `Items/Item.gd:1285-1288`，S5.222）。

对外两件：`RowGeom`（一件物品的几何）与 `row_geoms(rows)`（行集多重集入，逐行出）。
实例位次＝输入行下标；被剔除的行以 `problem` 字段出（几何字段留空），由调用方决定硬错
或记账。四通道星格面序 = `CHANNELS`（与 `layout.l2_graph.OCCUPY_CHANNELS` 同一元组）。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
_PY_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _PY_ROOT):
    if _p not in sys.path:  # pragma: no cover
        sys.path.insert(0, _p)

from item_data_csv import row_by_id, row_by_name  # noqa: E402
from item_master import shape as master_shape  # noqa: E402
from item_master import stars as master_stars  # noqa: E402
from item_master import stars_extension as master_stars_extension  # noqa: E402
from item_master import stars_secondary as master_stars_secondary  # noqa: E402
from item_master import stars_tertiary as master_stars_tertiary  # noqa: E402

#: 棋盘（9 列 × 7 行 = 63 格；`825/权威/坐标与形状口径.md §一`）
BOARD_COLS = 9
BOARD_ROWS = 7
#: 旋转离散方向（0/90/180/270 度，顺时针）
VALID_ROTS = (0, 90, 180, 270)
#: 实体格值（item_master 形状矩阵只记 1）
ENTITY_VALUE = 1

#: 四通道星格面序号（＝源码 `Affected` 枚举求值序；`Items/Item.gd:189-194`）
CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary", "lightning")

#: 受影扩展格激活触发物（`AcornAce.gd:34-63` → `RangerCollar.activateExtendedAffectedCells`）
ACORN_ACE_IDENTIFIER = "Acorn Ace"

#: 动态 affected 的件族 gid（源码覆写面只有这三处）
DYNAMIC_BAG_GID = 13  # Bag of Stones（BagofStones.gd:10-11）
DYNAMIC_RAINBOW_GID = 346  # Rainbow Potion（Exclusive/RainbowPotion.gd:16-20）

#: 闪电格（tile 11）：gid → topLeft 相对格（rot0，世界轴序 (dx, dy)）
#: 出处：extracted tscn tile_data tile 11 减 body(collision) bbox min；与 catalog f9 值 5
#: 逐件对账一致（S5.204）。消费方：ThunderDrake 受影响件取 Lightning 通道 ＋ 充能路径。
LIGHTNING_CELLS: dict[int, tuple[tuple[int, int], ...]] = {
    442: ((0, -4), (0, -3), (0, -2), (0, -1)),  # Battery
    446: (
        (-3, 1),
        (-3, 2),
        (-2, 2),
        (-1, 0),
        (-1, 1),
        (-1, 2),
        (1, -2),
        (1, -1),
        (1, 0),
        (2, -2),
        (3, -2),
        (3, -1),
    ),  # Charge Splitter
    452: (
        (-3, 0),
        (-2, 0),
        (-1, 0),
        (0, -2),
        (0, -1),
        (0, 1),
        (0, 2),
        (1, 0),
        (2, 0),
        (3, 0),
    ),  # Mana Crystal
    471: ((1, 0), (2, 1), (3, 0), (4, 1), (4, 3), (5, 2)),  # Lightning Staff
    472: ((-1, -3), (-1, -2), (0, -4), (0, -1), (1, -4)),  # Generator
    475: ((0, 2), (1, -1), (1, 3), (2, -2), (2, 2), (3, -1), (3, 0), (3, 2)),  # Con-Trap-Tron
    515: (
        (-3, 0),
        (-2, -1),
        (-2, 1),
        (-1, -2),
        (-1, 2),
        (0, -3),
        (0, -2),
        (0, -1),
        (0, 3),
        (1, 2),
        (2, -1),
        (2, 1),
        (3, 0),
    ),  # Cog Badge
    516: (
        (3, 1),
        (4, 0),
        (4, 1),
        (4, 2),
        (5, -1),
        (5, 0),
        (5, 1),
        (5, 2),
        (5, 3),
        (6, -2),
        (6, -1),
        (6, 0),
        (6, 1),
        (6, 2),
        (6, 3),
        (6, 4),
    ),  # Thunder Drake
}

_ACORN_GID: int | None = None


class RowGeomError(ValueError):
    """行集几何的数据面硬错（数据表缺件等，不静默）。"""


def acorn_ace_gid() -> int:
    """Acorn Ace 的 gid（数据面单源 `item_data_csv`；缺行即硬报错）。"""
    global _ACORN_GID
    if _ACORN_GID is None:
        row = row_by_name(ACORN_ACE_IDENTIFIER)
        if row is None:
            raise RowGeomError(
                "item_data_csv 缺 %r 数据行——受影扩展格的在场判据不可定" % (ACORN_ACE_IDENTIFIER,)
            )
        _ACORN_GID = int(row["id"])
    return _ACORN_GID


# ---------------------------------------------------------------------------
# 旋转与平移
# ---------------------------------------------------------------------------
def rotate_shape(shape, rot: int):
    """形状矩阵顺时针旋转 rot 度（0/90/180/270；0 度原样返回）。"""
    if rot == 0:
        return shape
    h, w = len(shape), len(shape[0]) if shape else 0
    if rot == 90:  # noqa: PLR2004
        return tuple(tuple(shape[h - 1 - r][c] for r in range(h)) for c in range(w))
    if rot == 180:  # noqa: PLR2004
        return tuple(tuple(shape[h - 1 - r][w - 1 - c] for c in range(w)) for r in range(h))
    # 270: (r,c) -> (w-1-c, r)
    return tuple(tuple(shape[r][w - 1 - c] for r in range(h)) for c in range(w))


def rotated_pos(r: int, c: int, h: int, w: int, rot: int) -> tuple[int, int]:
    """本地格 (r,c) → 旋转后矩阵位 (r',c')（同 `rotate_shape` 变换）。"""
    if rot == 90:  # noqa: PLR2004
        return (c, h - 1 - r)
    if rot == 180:  # noqa: PLR2004
        return (h - 1 - r, w - 1 - c)
    if rot == 270:  # noqa: PLR2004
        return (w - 1 - c, r)
    return (r, c)


def rotate_star_cells(star_cells, h: int, w: int, rot: int):
    """星格相对坐标 (r,c) 随形状旋转（含悬空负坐标；0 度原样返回）。"""
    if rot == 0:
        return star_cells
    out = []
    for r, c in star_cells:
        if rot == 90:  # noqa: PLR2004
            out.append((c, h - 1 - r))
        elif rot == 180:  # noqa: PLR2004
            out.append((h - 1 - r, w - 1 - c))
        else:
            out.append((w - 1 - c, r))
    return tuple(out)


def rotate_rel_cells(rel_cells, h: int, w: int, rot: int):
    """topLeft 相对格 (dx,dy) 随形状旋转（世界轴序入出；`rotate_star_cells` 同一变换）。

    h/w = rot0 形状行/列数；充能路径与闪电格共本条变换。
    """
    if not rot or not rel_cells:
        return tuple((int(dx), int(dy)) for dx, dy in rel_cells)
    out = []
    for dx, dy in rel_cells:
        r2, c2 = rotated_pos(int(dy), int(dx), h, w, rot)
        out.append((c2, r2))
    return tuple(out)


# ---------------------------------------------------------------------------
# 动态 affected 与受影扩展格
# ---------------------------------------------------------------------------
def dynamic_affected_offsets(
    item_type: str, gid: int, shape, rot: int
) -> tuple[tuple[int, int], ...]:
    """动态 affected 格相对 tl 偏移（世界系 UP 锚定；S5.195 §4.1 表）。

    - Potion 族（CSV type=Potion，17 件竖 1×2）：faceDirection==DOWN（rot180）→
      本地 index1，否则 index0（Potion.gd:101-106）；
    - Rainbow Potion（gid 346 横 2×1）：faceDirection==LEFT（rot270）→ index1，
      否则 index0（RainbowPotion.gd:16-20）；
    - Bag of Stones：各占用格 UP 邻格、排除 ∈footprint 与重复
      （getCellsInLine，Inventory.gd:686-697）；
    参考格顺序 = 引擎 Map 序（(y,x) 升序）= shape (r,c) 枚举序（S5195-1）。
    """
    if item_type != "Potion" and gid != DYNAMIC_BAG_GID:
        return ()
    h = len(shape)
    w = len(shape[0]) if shape else 0
    local = [
        (r, c) for r, line in enumerate(shape) for c, v in enumerate(line) if v == ENTITY_VALUE
    ]
    if not local:
        return ()
    if gid == DYNAMIC_BAG_GID:
        out: list[tuple[int, int]] = []
        rotated = rotate_shape(shape, rot)
        footprint = {
            (c, r)
            for r, line in enumerate(rotated)
            for c, v in enumerate(line)
            if v == ENTITY_VALUE
        }
        for r, c in local:
            rr, cc = rotated_pos(r, c, h, w, rot)
            off = (cc, rr - 1)  # +Vector2.UP
            if off not in footprint and off not in out:
                out.append(off)
        return tuple(out)
    if gid == DYNAMIC_RAINBOW_GID:
        ref = 1 if rot == 270 else 0  # noqa: PLR2004
    else:
        ref = 1 if rot == 180 else 0  # noqa: PLR2004
    r, c = local[ref] if ref < len(local) else local[0]
    rr, cc = rotated_pos(r, c, h, w, rot)
    return ((cc, rr - 1),)


def extended_affected_cells(gid: int, x: int, y: int, rot: int) -> tuple[tuple[int, int], ...]:
    """受影扩展格（tile8）世界坐标（纯几何；Acorn Ace 在场判定由调用方）。

    `master_stars_extension(gid)` 非空 → 世界格 `(x+c, y+r)` ←
    `rotate_star_cells(rel_ext, h, w, rot)`。无扩展几何 → ()。
    """
    rel_ext = master_stars_extension(int(gid))
    if not rel_ext:
        return ()
    shape = master_shape(int(gid))
    h = len(shape)
    w = len(shape[0]) if shape else 0
    return tuple((int(x) + c, int(y) + r) for r, c in rotate_star_cells(rel_ext, h, w, int(rot)))


# ---------------------------------------------------------------------------
# 行几何
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RowGeom:
    """一件物品的行几何：占格、四通道星格世界格、背包位与数据面字段。

    `problem` 非空 = 该行被剔除（几何字段为空）；越界 topLeft 的行保留几何并带 problem
    （数据层忠实）。`index` = 输入行位次。
    """

    index: int
    problem: str | None = None
    gid: int = -1
    identifier: str = ""
    x: int = 0
    y: int = 0
    rot: int = 0
    occ: tuple[tuple[int, int], ...] = ()
    stars: tuple[tuple[int, int], ...] = ()
    stars_secondary: tuple[tuple[int, int], ...] = ()
    stars_tertiary: tuple[tuple[int, int], ...] = ()
    stars_lightning: tuple[tuple[int, int], ...] = ()
    is_bag: bool = False
    can_activate: bool = True

    @property
    def ok(self) -> bool:
        """该行是否出了几何（越界行仍为真；被剔除行为假）。"""
        return self.gid >= 0

    @property
    def tl(self) -> tuple[int, int]:
        return (self.x, self.y)

    def faces(self) -> tuple[tuple[str, tuple[tuple[int, int], ...]], ...]:
        """四通道星格世界格（序 = `CHANNELS`）。"""
        return (
            ("primary", self.stars),
            ("secondary", self.stars_secondary),
            ("tertiary", self.stars_tertiary),
            ("lightning", self.stars_lightning),
        )


def _can_activate(row: dict[str, str]) -> bool:
    """CSV canActivate：空（默认 true）/no（42 商店展示物）。"""
    return (row.get("canActivate") or "").strip().lower() not in ("no", "false")


def _one_row(index: int, row) -> RowGeom:
    """单行 → 行几何（不含受影扩展；剔除行只带 problem）。"""
    try:
        gid, x, y, rot = (int(row[0]), int(row[1]), int(row[2]), int(row[3]))
    except (TypeError, ValueError, IndexError):
        return RowGeom(index=index, problem="row %d: 行格式非法: %r" % (index, row))
    if rot not in VALID_ROTS:
        return RowGeom(
            index=index, problem="row %d: rot=%d 非法（允许 %s）" % (index, rot, VALID_ROTS)
        )
    try:
        shape = master_shape(gid)
        rel_stars = master_stars(gid)
        rel_sec = master_stars_secondary(gid)
        rel_ter = master_stars_tertiary(gid)
    except KeyError:
        return RowGeom(
            index=index,
            problem="row %d: gid=%d 无 item_master 几何（未实装/无场景，不入棋盘）" % (index, gid),
        )
    dr = row_by_id(gid)
    if dr is None:
        return RowGeom(index=index, problem="row %d: gid=%d 无 ItemData 数据行" % (index, gid))
    problem = None
    if not (0 <= x < BOARD_COLS and 0 <= y < BOARD_ROWS):
        problem = "row %d: %s tl=(%d,%d) 越出 %dx%d 棋盘（数据层忠实保留）" % (
            index,
            dr["name"],
            x,
            y,
            BOARD_COLS,
            BOARD_ROWS,
        )
    h = len(shape)
    w = len(shape[0]) if shape else 0
    occ = tuple(
        (x + c, y + r)
        for r, line in enumerate(rotate_shape(shape, rot))
        for c, v in enumerate(line)
        if v == ENTITY_VALUE
    )
    stars = tuple((x + c, y + r) for r, c in rotate_star_cells(rel_stars, h, w, rot))
    stars_secondary = tuple((x + c, y + r) for r, c in rotate_star_cells(rel_sec, h, w, rot))
    stars_tertiary = tuple((x + c, y + r) for r, c in rotate_star_cells(rel_ter, h, w, rot))
    dyn = dynamic_affected_offsets(dr["type"], gid, shape, rot)
    if dyn:
        # 静态星 + 动态 affected 合并去重（保序，S5.195 §4.5 建议 3）
        stars = tuple(dict.fromkeys(stars + tuple((x + dx, y + dy) for dx, dy in dyn)))
    stars_lightning = tuple(
        (x + dx, y + dy) for dx, dy in rotate_rel_cells(LIGHTNING_CELLS.get(gid, ()), h, w, rot)
    )
    return RowGeom(
        index=index,
        problem=problem,
        gid=gid,
        identifier=dr["name"],
        x=x,
        y=y,
        rot=rot,
        occ=occ,
        stars=stars,
        stars_secondary=stars_secondary,
        stars_tertiary=stars_tertiary,
        stars_lightning=stars_lightning,
        is_bag=(dr["type"] == "Bag"),
        can_activate=_can_activate(dr),
    )


def _with_extension(geom: RowGeom) -> RowGeom:
    """受影扩展格并入主星格（保序去重；只对出了几何的行生效）。"""
    if not geom.ok:
        return geom
    cells = extended_affected_cells(geom.gid, geom.x, geom.y, geom.rot)
    if not cells:
        return geom
    merged = tuple(dict.fromkeys(geom.stars + cells))
    return RowGeom(
        index=geom.index,
        problem=geom.problem,
        gid=geom.gid,
        identifier=geom.identifier,
        x=geom.x,
        y=geom.y,
        rot=geom.rot,
        occ=geom.occ,
        stars=merged,
        stars_secondary=geom.stars_secondary,
        stars_tertiary=geom.stars_tertiary,
        stars_lightning=geom.stars_lightning,
        is_bag=geom.is_bag,
        can_activate=geom.can_activate,
    )


def row_geoms(
    rows: Sequence[Sequence[int]], *, acorn_ace: bool | None = None
) -> tuple[RowGeom, ...]:
    """行集（`[[gid, x, y, rot], …]` 多重集）→ 逐行几何（位次 = 输入行下标）。

    `acorn_ace`：缺省（`None`）按行集自行判定同侧是否有 Acorn Ace；显式布尔值强制
    受影扩展面开／关（观测编码的增量缓存按整盘在场状态给定）。
    """
    geoms = tuple(_one_row(i, row) for i, row in enumerate(rows))
    if acorn_ace is None:
        want = any(g.ok and g.identifier == ACORN_ACE_IDENTIFIER for g in geoms)
    else:
        want = bool(acorn_ace)
    if not want:
        return geoms
    return tuple(_with_extension(g) for g in geoms)


def faces_of_placed(placed: Any) -> tuple[tuple[str, tuple[tuple[int, int], ...]], ...]:
    """`PlacedItem` 形（gid／x／y／rot／stars／stars_secondary／stars_tertiary）→ 四通道世界格。

    primary/secondary/tertiary 取该件的星格面（受影扩展面已由 `row_geoms` 并入）；
    lightning 由 `LIGHTNING_CELLS` 按 rot 旋转后平移到 tl。
    """
    gid = int(placed.gid)
    shape = master_shape(gid)
    h = len(shape)
    w = len(shape[0]) if shape else 0
    return (
        ("primary", tuple(getattr(placed, "stars") or ())),
        ("secondary", tuple(getattr(placed, "stars_secondary") or ())),
        ("tertiary", tuple(getattr(placed, "stars_tertiary") or ())),
        (
            "lightning",
            tuple(
                (int(placed.x) + dx, int(placed.y) + dy)
                for dx, dy in rotate_rel_cells(LIGHTNING_CELLS.get(gid, ()), h, w, int(placed.rot))
            ),
        ),
    )


__all__ = [
    "ACORN_ACE_IDENTIFIER",
    "BOARD_COLS",
    "BOARD_ROWS",
    "CHANNELS",
    "DYNAMIC_BAG_GID",
    "DYNAMIC_RAINBOW_GID",
    "ENTITY_VALUE",
    "LIGHTNING_CELLS",
    "RowGeom",
    "RowGeomError",
    "VALID_ROTS",
    "acorn_ace_gid",
    "dynamic_affected_offsets",
    "extended_affected_cells",
    "faces_of_placed",
    "rotate_rel_cells",
    "rotate_shape",
    "rotate_star_cells",
    "rotated_pos",
    "row_geoms",
]
