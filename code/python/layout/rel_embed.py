"""layout.rel_embed —— 镶嵌关系的解析化判定（S5.1166；入口 E5）。

判据面（口径 `825/权威/盘面解析面.md §二／§三／§四`）：

* E5 镶嵌：宝石行与宿主的对应由 `layout.gem_anchor.hosts_of` 单源判定（插槽数
  `Sheets/ItemBook.gd:965-977`、槽位序＝同锚点宝石 gid 升序，`Items/Gem.gd:35-51`、
  `Items/Item.gd:2979-3045` 装载面）。
* 模式取值 `Gem.getGemMode`（`Items/Gems/Gem.gd:78-88`）四值：

  - `GemMode.Weapon`／`GemMode.Armor`：已镶入宿主，按宿主是否武器分档；
  - `GemMode.Inventory`：未镶入但在盘（平铺态占格）；
  - `GemMode.Inactive`：未上盘（储物箱或背包外持有），盘面行集内不可达。

  四值全留。

记录形态 `(宝石实例, GemMode 值, 宿主实例, count=1, phase=摆放时)`；结构字段
`socket_index` ＝该宝石在宿主上的槽位号（0 起，同锚点 gid 升序；未镶入为 `-1`）。
源码无方向概念（`Socket.gem` 与 `Gem.socket` 双向可达），记录方向取宝石 → 宿主。
去重键 `(源实例, 通道, 目标实例, socket_index)`；规范排序键
`(源实例位次, 目标实例位次, socket_index)`。

实例面协议（`embed_of` 的访问面）：

* `gid_of(pos)`、`is_gem_of(pos)`、`host_of(pos)`（镶入宿主位次或 `None`）、
  `anchor_of(pos)`（行锚点，镶入槽位序用）；
* `order_rank_of(pos)`：实例规范序秩，供输出定序使用。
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

#: `GemMode` 四值（源码符号；`Items/Gems/Gem.gd:16-21`）
GEM_MODE_WEAPON = "GemMode.Weapon"
GEM_MODE_ARMOR = "GemMode.Armor"
GEM_MODE_INVENTORY = "GemMode.Inventory"
GEM_MODE_INACTIVE = "GemMode.Inactive"
GEM_MODES: tuple[str, ...] = (
    GEM_MODE_WEAPON,
    GEM_MODE_ARMOR,
    GEM_MODE_INVENTORY,
    GEM_MODE_INACTIVE,
)

#: 记录相位：镶嵌在摆放期定值（`onDropGem` 写入 `socket`）
PHASE_LAYOUT = RS.PHASE_LAYOUT

#: `count` 恒 1（按件计，同宿主多颗宝石出多条记录）
COUNT_PER_GEM = 1


@dataclass(frozen=True, slots=True)
class EmbedRel:
    """一条镶嵌关系记录：`(宝石实例, GemMode, 宿主实例, count, phase)`。"""

    src: int
    gem_mode: str
    host: int | None = None
    count: int = COUNT_PER_GEM
    phase: str = PHASE_LAYOUT
    socket_index: int = -1

    def key(self) -> tuple[int, str, int, int]:
        """去重键 `(源实例, 通道, 目标实例, socket_index)`。"""
        return (
            int(self.src),
            str(self.gem_mode),
            -1 if self.host is None else int(self.host),
            int(self.socket_index),
        )

    def sort_key(self) -> tuple[int, int, int]:
        """规范排序键 `(源实例位次, 目标实例位次, socket_index)`。"""
        return (
            int(self.src),
            -1 if self.host is None else int(self.host),
            int(self.socket_index),
        )


def _l2():
    """宿主武器面入口（`layout.l2_graph.host_is_weapon`；惰性导入以避免模块环）。"""
    import l2_graph

    return l2_graph


def gem_mode_of(
    gem_gid: int,
    host_gid: int | None = None,
    *,
    placed: bool = True,
) -> str:
    """`Gem.getGemMode`（`Items/Gems/Gem.gd:78-88`）→ 四值之一。

    `host_gid` 非空＝已镶入（按宿主是否武器分 `Weapon`／`Armor`）；`host_gid` 为空且
    `placed=True` → `Inventory`；`placed=False` → `Inactive`。
    """
    if host_gid is not None:
        return GEM_MODE_WEAPON if _l2().host_is_weapon(int(host_gid)) else GEM_MODE_ARMOR
    return GEM_MODE_INVENTORY if placed else GEM_MODE_INACTIVE


def _socket_index(board: Any, gems: Sequence[Any], pos: Any) -> int:
    """该宝石在宿主上的槽位号（同锚点 gid 升序位次；未镶入 `-1`）。"""
    anchor = board.anchor_of(pos)
    if anchor is None:
        return -1
    same = [g for g in gems if board.anchor_of(g) == anchor]
    same.sort(key=lambda g: (int(board.gid_of(g)), board.order_rank_of(g)))
    for i, g in enumerate(same):
        if g == pos:
            return int(i)
    return -1


def embed_of(
    board: Any,
    src: Any,
    *,
    gems: Sequence[Any] | None = None,
) -> tuple[str, Any, int]:
    """单源（E5）：`(GemMode 值, 宿主位次或 None, socket_index)`。

    非宝石 → `("", None, -1)`；未镶入的在盘宝石是 `GemMode.Inventory`（宿主 `None`）。
    `gems` 为同位次集合里宝石位次序列（给定时不重扫实例面）。
    """
    if not board.is_gem_of(src):
        return ("", None, -1)
    host = board.host_of(src)
    if host is None:
        return (GEM_MODE_INVENTORY, None, -1)
    host_gid = int(board.gid_of(host))
    mode = gem_mode_of(int(board.gid_of(src)), host_gid)
    if gems is None:
        gems = [p for p in RS.positions(board) if board.is_gem_of(p)]
    return (mode, host, _socket_index(board, gems, src))


def embed_relations(
    board: Any,
    *,
    diag: Mapping[str, Any] | None = None,
) -> tuple[EmbedRel, ...]:
    """实例面 → 镶嵌关系记录集（源件遍历序＝规范序秩，输出按排序键）。

    已镶入宝石出 `Weapon`／`Armor` 记录并带槽位号；平铺态宝石出 `Inventory` 记录
    （宿主 `None`、槽位号 `-1`）。`Inactive` 在盘面行集内不可达，由
    `gem_mode_of(placed=False)` 供未上盘面使用。
    """
    gems = sorted((p for p in RS.positions(board) if board.is_gem_of(p)), key=board.order_rank_of)
    out: list[EmbedRel] = []
    for src in gems:
        host = board.host_of(src)
        if host is None:
            if diag is not None:
                diag["inventory_gems"] = int(diag.get("inventory_gems", 0)) + 1
            out.append(EmbedRel(int(src), GEM_MODE_INVENTORY))
            continue
        host_gid = int(board.gid_of(host))
        mode = gem_mode_of(int(board.gid_of(src)), host_gid)
        idx = _socket_index(board, gems, src)
        out.append(EmbedRel(int(src), mode, int(host), socket_index=idx))
        if diag is not None:
            key = "embedded_weapon" if mode == GEM_MODE_WEAPON else "embedded_armor"
            diag[key] = int(diag.get(key, 0)) + 1
    out.sort(key=EmbedRel.sort_key)
    return tuple(out)


def embed_relations_of_rows(
    rows: Sequence[Sequence[int]],
    *,
    diag: Mapping[str, Any] | None = None,
    acorn_ace: bool | None = None,
) -> tuple[EmbedRel, ...]:
    """行集（`[[gid, x, y, rot], …]` 多重集，含宝石行）→ 镶嵌关系记录集。"""
    return embed_relations(RS.StarBoard(rows, None, acorn_ace=acorn_ace), diag=diag)


__all__ = [
    "COUNT_PER_GEM",
    "EmbedRel",
    "GEM_MODES",
    "GEM_MODE_ARMOR",
    "GEM_MODE_INACTIVE",
    "GEM_MODE_INVENTORY",
    "GEM_MODE_WEAPON",
    "PHASE_LAYOUT",
    "embed_of",
    "embed_relations",
    "embed_relations_of_rows",
    "gem_mode_of",
]
