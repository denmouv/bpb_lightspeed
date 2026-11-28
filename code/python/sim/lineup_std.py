# -*- coding: utf-8 -*-
"""sim.lineup_std —— 标准阵容表示与引擎双向翻译（S5.1134）。

口径（L1 `权威/坐标与形状口径.md` §八）
------------------------------------
标准阵容 = **盘面**的实例多重集，一条记录一件（含宝石）：

    StdRec = (gid, x, y, rot, locked, pd)

* `gid`：物品图鉴号（`data/catalogs/ItemData_e.csv` 的 `id`）；
* `(x, y, rot)`：位姿，与 L1 棋盘坐标系同源（x=列、y=行、y-down；rot ∈ {0,90,180,270}）；
* `locked`：锁态实例位（右键锁 toggle，`Items/Item.gd:455/5984`）；
* `pd`：跨轮持久位（环 `Magic Ring` 族；无 → `None`）；
* 宝石与一般物品同形：镶嵌态宝石占自己的一行，`(x, y)` = **宿主锚点**、`rot = 0`
  （判据与「宿主锚点」定义见 `layout/gem_anchor.py`，本模块只调它）；
* 同一宿主上的同 gid 宝石可交换不可分：排序键相同 ⇒ 多重集里并列，翻译回游戏面时按
  gid 升序指派槽位号；
* 排序键 `sort_key`：背包类物品在前、其余物品居中、宝石在后，类内 `(gid, y, x, rot,
  locked, pd)` 升序（`canonical`）。行序即引擎装配序，也是逐字节比较序；
* 储物箱与商店槽不属阵容（动作面的对象段另有对应段），冻结位属商店面。

引擎面（`RunEngine`）的宝石是宿主**子实例**（`BoardItem` 仍在 `board.items` 内、`uid`
镶嵌前后不变、`socket_host`／`socket_slot` 定型、不占格；宿主 `BoardItem.gems` 名表与
实例表逐槽一致）；桥接面（语料 `g` 列表 / 真机 obs 的 `gems` 段）是「宿主 + 逐槽名表」。
本模块提供这两张面与标准阵容之间的双向翻译：

* `from_parallel`／`to_parallel`：平行面（宿主行 + 逐行槽位名表）↔ 标准阵容；
* `to_engine`／`from_engine`：引擎 ↔ 标准阵容（`place_socket` 槽位指派、镶嵌态宝石行
  生成、宿主父子关系）；
* `from_obs`：raw obs（`sim/obs.py` 投影面与真机 obs 同 schema）→ 标准阵容。

同一输入两次翻译逐字节相同：`dump(canonical(...))` 是唯一比较面。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from layout import gem_anchor as GA
from layout.item_data_csv import row_by_id, row_by_name

#: 标准阵容文本 schema（`dump`／`load` 的唯一版本面）
SCHEMA = "bpb.lineup.v1"

#: 文本首行（逐字节比较面的一部分）
LINE_TAG = "# " + SCHEMA

#: 文本里「无持久位」的写法
NONE_PD = "-"

#: 会话引擎标识：`BoardItem` 的属性面锚（本模块只读这几项）
_ENGINE_ROW_ATTRS = ("identifier", "x", "y", "rot", "occ", "placed", "locked", "pd", "gems")


class LineupStdError(ValueError):
    """标准阵容非法（行格式／宝石锚点／宿主容量／实例位）。"""


# ======================================================================
# 记录与规范序
# ======================================================================
@dataclass(frozen=True)
class StdRec:
    """标准阵容的一条记录（一件实例，含镶嵌态宝石）。"""

    gid: int
    x: int
    y: int
    rot: int
    locked: bool = False
    pd: str | None = None

    @property
    def pose(self) -> tuple[int, int, int]:
        return (int(self.x), int(self.y), int(self.rot))

    def as_row(self) -> list[int]:
        """几何四元行 `[gid, x, y, rot]`（布局设施与 L2 图的输入面）。"""
        return [int(self.gid), int(self.x), int(self.y), int(self.rot)]


def is_bag(gid: int) -> bool:
    """gid 是否背包类物品（CSV `type` 列；容器层判据）。"""
    row = row_by_id(int(gid))
    return bool(row) and str(row.get("type") or "") == "Bag"


def kind_rank(gid: int) -> int:
    """排序键的类序：0=背包类物品、1=一般物品、2=宝石。"""
    if GA.is_gem(gid):
        return 2
    return 0 if is_bag(gid) else 1


def sort_key(rec: StdRec) -> tuple:
    """规范序键（类序 → gid → y → x → rot → 锁态 → 持久位）。"""
    return (
        kind_rank(rec.gid),
        int(rec.gid),
        int(rec.y),
        int(rec.x),
        int(rec.rot),
        int(bool(rec.locked)),
        rec.pd or "",
    )


def canonical(recs: Iterable[StdRec]) -> tuple[StdRec, ...]:
    """记录多重集 → 规范序元组（逐字节比较的唯一入口）。"""
    return tuple(sorted(recs, key=sort_key))


def rows_of(recs: Sequence[StdRec]) -> list[list[int]]:
    """标准阵容 → 几何四元行（保输入序）。"""
    return [r.as_row() for r in recs]


def recs_of_rows(
    rows: Sequence[Sequence[int]],
    *,
    locked: Sequence[bool] | None = None,
    pd: Sequence[str | None] | None = None,
) -> list[StdRec]:
    """几何四元行（+ 可选实例位平行面）→ 记录（不排序）。"""
    out: list[StdRec] = []
    for i, row in enumerate(rows):
        if len(row) != 4:
            raise LineupStdError("行 %d 不是 [gid, x, y, rot] 四元：%r" % (i, list(row)))
        if not 0 <= int(row[3]) < 360 or int(row[3]) % 90:
            raise LineupStdError("行 %d 的 rot=%r 非法（0/90/180/270）" % (i, row[3]))
        out.append(
            StdRec(
                gid=int(row[0]) if int(row[0]) >= 0 else int(row[0]),
                x=int(row[1]),
                y=int(row[2]),
                rot=int(row[3]),
                locked=bool(locked[i]) if locked is not None else False,
                pd=(None if pd is None or pd[i] in (None, "") else str(pd[i])),
            )
        )
    return out


# ======================================================================
# 文本面（逐字节比较）
# ======================================================================
def dump(recs: Iterable[StdRec]) -> str:
    """规范序记录 → 标准文本（首行 schema，其后一行一条，制表符分隔）。"""
    canon = canonical(recs)
    lines = [LINE_TAG]
    for r in canon:
        lines.append(
            "\t".join(
                (
                    str(int(r.gid)),
                    str(int(r.x)),
                    str(int(r.y)),
                    str(int(r.rot)),
                    "1" if r.locked else "0",
                    r.pd or NONE_PD,
                )
            )
        )
    return "\n".join(lines) + "\n"


def load(text: str) -> tuple[StdRec, ...]:
    """标准文本 → 规范序记录；schema 不符或行格式坏即硬报错。"""
    lines = [ln for ln in str(text).splitlines() if ln.strip()]
    if not lines or lines[0].strip() != LINE_TAG:
        raise LineupStdError(
            "标准阵容首行须为 %r（实测 %r）" % (LINE_TAG, lines[0] if lines else "")
        )
    recs: list[StdRec] = []
    for k, ln in enumerate(lines[1:], start=2):
        parts = ln.split("\t")
        if len(parts) != 6:
            raise LineupStdError("第 %d 行须 6 列（实测 %d）：%r" % (k, len(parts), ln))
        try:
            gid, x, y, rot = (int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]))
        except ValueError as exc:
            raise LineupStdError("第 %d 行数值列非法：%r" % (k, ln)) from exc
        if parts[4] not in ("0", "1"):
            raise LineupStdError("第 %d 行锁态列非 0/1：%r" % (k, parts[4]))
        recs.append(
            StdRec(
                gid=gid,
                x=x,
                y=y,
                rot=rot,
                locked=parts[4] == "1",
                pd=None if parts[5] == NONE_PD else parts[5],
            )
        )
    return canonical(recs)


# ======================================================================
# 宿主面（锚点与槽位）
# ======================================================================
def anchors_of(rows: Sequence[Sequence[int]]) -> tuple[tuple[int, int] | None, ...]:
    """几何四元行 → 逐行锚点（宿主锚点 = 占格按 (x, y) 字典序的最小格）。"""
    try:
        return GA.anchor_rows(rows)
    except GA.GemAnchorError as exc:
        raise LineupStdError(str(exc)) from exc


def gem_rows_appended(
    rows: Sequence[Sequence[int]],
    sockets: Sequence[Sequence[Any]] | None,
    *,
    gid_of_socket: Any = None,
) -> list[list[int]]:
    """几何四元行 + 插槽名面 → 行集（宝石行按「宿主序 × 槽位序」追加在行尾）。

    行序保持输入序（宿主行的下标不变），供需要「行下标 = 实例下标」的消费面
    （L2 契约、桥接对拍、数据集）使用；槽位序按 gid 升序。
    """
    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    if sockets is None:
        return rows_l
    if len(sockets) != len(rows_l):
        raise LineupStdError(
            "插槽面 %d 项 ≠ 布局行 %d 行（须逐行对齐）" % (len(sockets), len(rows_l))
        )
    conv = gid_of_socket or (lambda v: int(v))
    gems_of_row: dict[int, list[int]] = {}
    for i, names in enumerate(sockets):
        if names:
            gems_of_row[i] = [int(conv(v)) for v in names]
    if not gems_of_row:
        return rows_l
    out = list(rows_l)
    out.extend(GA.gem_rows_of(anchors_of(rows_l), gems_of_row))
    return out


def hosts_of(recs: Sequence[StdRec]) -> tuple[int, ...]:
    """标准阵容 → 逐记录镶嵌宿主记录位（`-1` = 非镶嵌态）。"""
    rows = rows_of(recs)
    anchors = anchors_of(rows)
    try:
        return GA.hosts_of(anchors, [int(r.gid) for r in recs])
    except GA.GemAnchorError as exc:
        raise LineupStdError(str(exc)) from exc


def uid_of(instance_id: int) -> str:
    """实例号 → 引擎／动作面实例键（`i{instance_id}`；与 `RunEngine` uid 同形）。"""
    return "i%d" % int(instance_id)


def socket_groups(recs: Sequence[StdRec]) -> tuple[dict[int, list[int]], tuple[int, ...]]:
    """标准阵容 → （宿主记录位 → 槽位序宝石 gid 列表, 逐记录宿主位）。"""
    host_of = hosts_of(recs)
    groups: dict[int, list[int]] = {}
    for i, rec in enumerate(recs):
        h = int(host_of[i])
        if h < 0:
            continue
        groups.setdefault(h, []).append(int(rec.gid))
    return ({h: list(GA.slot_order(g)) for h, g in groups.items()}, host_of)


# ======================================================================
# 平行面（宿主行 + 逐行槽位名表）↔ 标准阵容
# ======================================================================
def gid_of(name: str) -> int:
    """物品名 → gid（未登记硬报错）。"""
    row = row_by_name(str(name))
    if row is None:
        raise LineupStdError("未知物品名 %r（ItemData 无此行）" % (str(name),))
    return int(row["id"])


def name_of(gid: int) -> str:
    """gid → 物品名（未登记硬报错）。"""
    row = row_by_id(int(gid))
    if row is None:
        raise LineupStdError("未知 gid %r（ItemData 无此行）" % (gid,))
    return str(row.get("name") or "")


def from_parallel(
    rows: Sequence[Sequence[int]],
    sockets: Sequence[Sequence[Any]] | None = None,
    *,
    pd: Sequence[str | None] | None = None,
    locked: Sequence[bool] | None = None,
    gid_of_socket: Any = None,
) -> tuple[StdRec, ...]:
    """平行面 → 标准阵容（规范序）。

    :param rows: 盘面件几何四元行（不含镶嵌态宝石；平铺态宝石在其内）。
    :param sockets: 与 `rows` 逐项对齐的槽位名表（None = 整面未记录）。
    :param gid_of_socket: 槽位项 → gid 的换算（缺省按整数 gid；给物品名面时传
        `gid_of`）。
    :param pd／locked: 与 `rows` 逐项对齐的实例位平行面（None = 全空）。
    """
    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    if sockets is not None and len(sockets) != len(rows_l):
        raise LineupStdError(
            "插槽面 %d 项 ≠ 布局行 %d 行（须逐行对齐）" % (len(sockets), len(rows_l))
        )
    recs = recs_of_rows(rows_l, locked=locked, pd=pd)
    if sockets is None:
        return canonical(recs)
    conv = gid_of_socket or (lambda v: int(v))
    gems_of_row: dict[int, list[int]] = {}
    for i, names in enumerate(sockets):
        if names:
            gems_of_row[i] = [int(conv(v)) for v in names]
    if not gems_of_row:
        return canonical(recs)
    anchors = anchors_of(rows_l)
    try:
        gem_rows = GA.gem_rows_of(anchors, gems_of_row)
    except GA.GemAnchorError as exc:
        raise LineupStdError(str(exc)) from exc
    return canonical(tuple(recs) + tuple(recs_of_rows(gem_rows)))


def to_parallel(
    recs: Sequence[StdRec],
) -> tuple[list[list[int]], list[list[int]], list[str | None]]:
    """标准阵容 → （盘面件行, 逐行槽位 gid 表, 逐行持久位）；行序 = 规范序。"""
    canon = canonical(recs)
    groups, host_of = socket_groups(canon)
    rows: list[list[int]] = []
    pd: list[str | None] = []
    row_of_rec: dict[int, int] = {}
    for i, rec in enumerate(canon):
        if int(host_of[i]) >= 0:
            continue
        row_of_rec[i] = len(rows)
        rows.append(rec.as_row())
        pd.append(rec.pd)
    sockets: list[list[int]] = [[] for _ in rows]
    for h, gids in sorted(groups.items()):
        sockets[row_of_rec[int(h)]] = list(gids)
    return rows, sockets, pd


# ======================================================================
# 引擎面
# ======================================================================
def _require_engine(eng: Any) -> Any:
    """引擎面校验（`RunEngine` 或同面对象；缺面硬报错）。"""
    board = getattr(eng, "board", None)
    if board is None or not hasattr(board, "items"):
        raise LineupStdError("引擎缺 board.items（须 RunEngine 同面）")
    for name in ("place_item", "place_socket"):
        if not callable(getattr(eng, name, None)):
            raise LineupStdError("引擎缺 %s 原语（须 RunEngine 同面）" % (name,))
    return board


def from_engine(eng: Any, *, anchor_of: Any = None) -> tuple[StdRec, ...]:
    """引擎盘面 → 标准阵容（规范序）。

    镶嵌态宝石按宿主 socket 内的**实例**槽位序生成行，位姿 = 宿主锚点 + `rot = 0`。
    宿主 `gems` 名表与实例表不一致即硬报错（不猜、不补）。
    """
    board = _require_engine(eng)
    gems_by_host: dict[str, list[Any]] = {}
    for it in board.items:
        if bool(getattr(it, "is_socketed", False)):
            gems_by_host.setdefault(str(it.socket_host), []).append(it)
    for host_uid, gems in gems_by_host.items():
        gems.sort(key=lambda g: int(getattr(g, "socket_slot", -1)))
    recs: list[StdRec] = []
    for it in board.items:
        if not bool(getattr(it, "placed", False)):
            continue
        gid = gid_of(str(it.identifier))
        recs.append(
            StdRec(
                gid,
                int(it.x),
                int(it.y),
                int(it.rot),
                bool(getattr(it, "locked", False)),
                getattr(it, "pd", None),
            )
        )
        names = [str(g) for g in (getattr(it, "gems", None) or ())]
        gems = gems_by_host.get(str(it.uid), [])
        if len(gems) != len(names):
            raise LineupStdError(
                "宿主 %s(%s) 名表 %d 项 ≠ 宝石实例 %d 个（镶嵌面不一致）"
                % (it.identifier, it.uid, len(names), len(gems))
            )
        if not gems:
            continue
        a = (anchor_of or GA.anchor_of)(it.occ)
        if a is None:
            raise LineupStdError("宿主 %s 占格为空（镶嵌态宝石行不可定位）" % (it.identifier,))
        for gem in gems:
            recs.append(
                StdRec(gid_of(str(gem.identifier)), int(a[0]), int(a[1]), GA.ANCHOR_ROT)
            )
    return canonical(recs)


def to_engine(eng: Any, recs: Sequence[StdRec], *, clear: bool = True) -> dict[str, Any]:
    """标准阵容 → 引擎盘面（先清盘，再逐件落位，最后 `place_socket` 指派槽位）。

    返回统计 `{items, gems, locked}`。任一步引擎拒绝即硬报错（不夹取、不重试）。
    """
    board = _require_engine(eng)
    canon = canonical(recs)
    groups, host_of = socket_groups(canon)
    if clear:
        for it in list(board.items):
            board.remove_item(it.uid)
    uid_of_row: dict[int, str] = {}
    n_items = n_locked = 0
    for i, rec in enumerate(canon):
        if int(host_of[i]) >= 0:
            continue
        if rec.pd is None and _is_ring(rec.gid):
            raise LineupStdError(
                "记录 %d：环 gid=%d（%s）缺持久位——环 pd 须由调用方给出，"
                "禁止由引擎随机擩定" % (i, rec.gid, name_of(rec.gid))
            )
        it = board.add_item(name_of(rec.gid), 0, 0, 0, to_storage=True, pd=rec.pd)
        ev = eng.place_item(it.uid, int(rec.x), int(rec.y), int(rec.rot))
        if ev.get("type") != "place":
            raise LineupStdError(
                "落位被拒（gid=%d (%d,%d,%d)）：%s"
                % (rec.gid, rec.x, rec.y, rec.rot, ev.get("detail") or ev.get("reason"))
            )
        uid_of_row[i] = it.uid
        n_items += 1
        if rec.locked:
            eng.set_item_locked(it.uid, True)
            n_locked += 1
    n_gems = 0
    for h in sorted(groups):
        host_uid = uid_of_row[int(h)]
        for k, gid in enumerate(groups[h]):
            gem = board.add_item(name_of(gid), 0, 0, 0, to_storage=True)
            ev = eng.place_socket(gem.uid, host_uid, int(k))
            if ev.get("type") != "place_socket":
                raise LineupStdError(
                    "镶嵌被拒（宿主 gid=%d 槽 %d，宝石 gid=%d）：%s"
                    % (int(canon[int(h)].gid), k, gid, ev.get("reason") or ev.get("detail"))
                )
            n_gems += 1
    return {"items": n_items, "gems": n_gems, "locked": n_locked}


# ======================================================================
# raw obs 面（`sim/obs.py` 投影面与真机 obs 同 schema）
# ======================================================================
#: 已拥有物品条目的所在处（值同 `sim/action_face.WHERE_BOARD`／`WHERE_STORAGE`）
OWNED_WHERE_BOARD = 0
OWNED_WHERE_STORAGE = 1


@dataclass(frozen=True)
class OwnedEntry:
    """已拥有物品的一条条目（所在处 ＋ 该所在处集合内序 ＋ 原始条目）。"""

    where: int
    entry_index: int
    entry: Mapping[str, Any]

    @property
    def instance_id(self) -> int:
        return int(self.entry.get("instance_id", 0) or 0)


def owned_entries(raw: Mapping[str, Any]) -> tuple[OwnedEntry, ...]:
    """raw obs → 已拥有物品条目表（盘面与储物箱合并，**获得序**＝`instance_id` 升序）。

    `instance_id` 是 `RunEngine.new_uid()` 的单调计数（`i1, i2, …`），因此升序即
    「先获得的在前」。镶嵌态宝石有自己的 `instance_id`，按自身号参与排序，不借宿主锚点。
    """
    board = list((raw.get("board") or {}).get("items") or ())
    storage = list(raw.get("storage") or ())
    rows: list[tuple[int, int, Mapping[str, Any]]] = [
        (OWNED_WHERE_BOARD, i, e) for i, e in enumerate(board)
    ] + [(OWNED_WHERE_STORAGE, i, e) for i, e in enumerate(storage)]
    rows.sort(
        key=lambda t: (int(t[2].get("instance_id", 0) or 0), int(t[0]), int(t[1]))
    )
    return tuple(OwnedEntry(int(w), int(i), e) for w, i, e in rows)


def board_entry_order(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """raw obs 已拥有物品条目 → 对象表序（盘面与储物箱合并，`instance_id` 升序）。

    **对象序单源**：三段面对象表（`sim/action_face.objects`）、观测 token 序
    （`sim/obs_encode`）与桥接盘面条目三处共用本函数。
    """
    return [e.entry for e in owned_entries(raw)]


def board_entries_of(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """raw obs 盘面条目（只盘面、不含储物箱），序 = `instance_id` 升序。

    布局行集、位图平面与 L2 图的取面用它；对象表用 `board_entry_order`（含储物箱）。
    """
    return [e.entry for e in owned_entries(raw) if e.where == OWNED_WHERE_BOARD]


def _board_entries(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """raw obs 盘面条目（单源 `board_entries_of`）。"""
    return board_entries_of(raw)


def _entry_gid(entry: Mapping[str, Any]) -> int:
    d = entry.get("descriptor", -1)
    try:
        return int(d)
    except (TypeError, ValueError):
        return -1


def _entry_attrs(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    attrs = entry.get("attrs")
    return attrs if isinstance(attrs, Mapping) else {}


def _entry_cells(entry: Mapping[str, Any]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for cell in entry.get("cells") or ():
        out.append((int(cell[0]), int(cell[1])))
    return out


def uid_instance_id(uid: str) -> int:
    """实例键 `i{instance_id}` → instance_id（非该形态 → 0）。"""
    text = str(uid or "")
    if not text.startswith("i") or len(text) < 2:
        return 0
    try:
        return int(text[1:])
    except ValueError:
        return 0


def socket_host_id_of(entry: Mapping[str, Any]) -> int:
    """条目镶嵌宿主 instance_id（0 = 非镶嵌态）。

    取数面是公开面三键的 `socket_host`（`sim/obs_board` 导出、回放公开状态原样入盘）；
    真机 obs 无该键时取 `attrs.gem_host`（宿主 instance_id 整数面）。
    """
    if "socket_host" in entry:
        return uid_instance_id(str(entry.get("socket_host") or ""))
    host = _entry_attrs(entry).get("gem_host")
    return 0 if host is None else int(host)


def gem_names_of(entry: Mapping[str, Any]) -> list[str]:
    """宿主侧槽内宝石名表（槽位序；非宿主空表）。

    取数面是公开面三键的 `gems`；真机 obs 无该键时取 `attrs.gems`。
    """
    raw = entry.get("gems")
    if raw is None:
        raw = _entry_attrs(entry).get("gems")
    return [str(name) for name in (raw or ())]


def socketed_of(entry: Mapping[str, Any]) -> bool:
    """条目是否镶嵌态宝石。

    取数面是公开面三键的 `socketed`（sim obs 与回放公开状态都带该键）；真机 obs 无该键
    时按 `attrs.gem_host` 判，再退到「无占格且位置未知」的几何判据。
    """
    if "socketed" in entry:
        return bool(entry.get("socketed"))
    if not GA.is_gem(_entry_gid(entry)):
        return False
    attrs = _entry_attrs(entry)
    if "gem_host" in attrs:
        return attrs.get("gem_host") is not None
    return not _entry_cells(entry) and entry.get("x") is None and entry.get("y") is None


@dataclass(frozen=True)
class HostAnchor:
    """盘面宿主锚点条目（动作面与观测面共用的镶嵌候选表一行）。"""

    uid: str
    instance_id: int
    gid: int
    anchor: tuple[int, int]
    sockets: int
    gem_gids: tuple[int, ...] = ()

    @property
    def filled(self) -> int:
        return len(self.gem_gids)

    @property
    def free(self) -> int:
        return max(0, int(self.sockets) - int(self.filled))


def host_anchors(raw: Mapping[str, Any]) -> tuple[HostAnchor, ...]:
    """raw obs 盘面 → 宿主锚点表（按 (y, x) 升序，确定性）。

    `gem_gids` = 该宿主上已镶入的宝石 gid（槽位序；宿主条目的槽内名表优先，缺省取
    指向本件的宝石条目）。`free` = 插槽数 − 已镶数。
    """
    entries = list((raw.get("board") or {}).get("items") or [])
    anchor_of_iid: dict[int, tuple[int, int]] = {}
    for e in entries:
        gid = _entry_gid(e)
        if gid < 0 or GA.is_gem(gid) or GA.sockets(gid) <= 0:
            continue
        a = GA.anchor_of(_entry_cells(e)) or (int(e.get("x", 0) or 0), int(e.get("y", 0) or 0))
        anchor_of_iid[int(e.get("instance_id", 0) or 0)] = a
    gem_entries_at: dict[int, list[int]] = {}
    for e in entries:
        if not socketed_of(e):
            continue
        host = socket_host_id_of(e)
        if host <= 0:
            continue
        gem_entries_at.setdefault(host, []).append(int(_entry_gid(e)))
    out: list[HostAnchor] = []
    for e in entries:
        gid = _entry_gid(e)
        iid = int(e.get("instance_id", 0) or 0)
        if iid not in anchor_of_iid:
            continue
        names = gem_names_of(e)
        gids = [gid_of(n) for n in names] if names else list(gem_entries_at.get(iid, ()))
        out.append(
            HostAnchor(
                uid=(str(e.get("uid")) if e.get("uid") else uid_of(iid)),
                instance_id=iid,
                gid=int(gid),
                anchor=anchor_of_iid[iid],
                sockets=GA.sockets(int(gid)),
                gem_gids=GA.slot_order(gids),
            )
        )
    out.sort(key=lambda h: (h.anchor[1], h.anchor[0], h.instance_id))
    return tuple(out)


def from_obs(raw: Mapping[str, Any]) -> tuple[StdRec, ...]:
    """raw obs 盘面 → 标准阵容（规范序）。

    盘面条目逐条成行；已镶入宿主的宝石条目（`socketed` 为真，或真机 obs 的
    `attrs.gem_host` 非空／位置未知且无占格）不单独成行——由宿主槽内名表（或指向
    它的宝石条目）在宿主锚点上生成宝石行，两者不重复计。
    """
    entries = _board_entries(raw)
    recs: list[StdRec] = []
    for e in entries:
        gid = _entry_gid(e)
        if gid < 0 or socketed_of(e):
            continue
        attrs = _entry_attrs(e)
        pd = attrs.get("pd")
        recs.append(
            StdRec(
                gid=int(gid),
                x=int(e.get("x", 0) or 0),
                y=int(e.get("y", 0) or 0),
                rot=int(e.get("rot", 0) or 0),
                locked=bool(attrs["locked"]) if "locked" in attrs else bool(e.get("locked", False)),
                pd=(str(pd) if isinstance(pd, str) and pd else None),
            )
        )
    by_iid = {int(e.get("instance_id", 0) or 0): e for e in entries}
    for h in host_anchors(raw):
        entry = by_iid.get(h.instance_id) or {}
        names = gem_names_of(entry)
        row_gids = [gid_of(n) for n in names] if names else list(h.gem_gids)
        for gid in GA.slot_order(row_gids):
            recs.append(StdRec(int(gid), int(h.anchor[0]), int(h.anchor[1]), GA.ANCHOR_ROT))
    return canonical(recs)


def board_rows_of_obs(raw: Mapping[str, Any]) -> list[tuple[int, int, int, int]]:
    """raw obs 盘面条目 → 逐条几何行（与条目 1:1 对齐）。

    已镶入宿主的宝石条目用**宿主锚点**位姿（`rot = 0`）；其余条目直读 `(x, y, rot)`。
    宿主不可定时硬报错（不写哨兵坐标）。
    """
    entries = _board_entries(raw)
    anchor_of_iid = {h.instance_id: h.anchor for h in host_anchors(raw)}
    out: list[tuple[int, int, int, int]] = []
    for e in entries:
        gid = _entry_gid(e)
        if gid < 0:
            raise LineupStdError(
                "盘面条目无 descriptor（name=%r）——行集要求逐行可解析" % (str(e.get("name") or ""),)
            )
        if socketed_of(e):
            hi = socket_host_id_of(e)
            a = anchor_of_iid.get(hi)
            if a is None:
                raise LineupStdError(
                    "镶嵌态宝石条目（gid=%d）宿主不可定（instance_id=%r）" % (int(gid), hi)
                )
            out.append((int(gid), int(a[0]), int(a[1]), int(GA.ANCHOR_ROT)))
            continue
        out.append(
            (int(gid), int(e.get("x", 0) or 0), int(e.get("y", 0) or 0), int(e.get("rot", 0) or 0))
        )
    return out


# ======================================================================
# 校验
# ======================================================================
def validate(recs: Sequence[StdRec], *, allow_locked_gem: bool = False) -> list[str]:
    """标准阵容自校验 → 问题清单（空表 = 合法）。"""
    problems: list[str] = []
    for i, r in enumerate(recs):
        if GA.is_gem(r.gid):
            if int(r.rot) != GA.ANCHOR_ROT:
                problems.append(
                    "记录 %d：宝石 gid=%d rot=%d（镶嵌/平铺宝石 rot 须 0）" % (i, r.gid, r.rot)
                )
            if r.pd is not None:
                problems.append(
                    "记录 %d：宝石 gid=%d 携带持久位 %r（宝石无环持久位）" % (i, r.gid, r.pd)
                )
            if r.locked and not allow_locked_gem:
                problems.append("记录 %d：宝石 gid=%d 标记锁态（镶嵌态宝石不可锁）" % (i, r.gid))
        elif r.pd is not None and not _is_ring(r.gid):
            problems.append("记录 %d：非环物品 gid=%d 携带持久位 %r" % (i, r.gid, r.pd))
        elif r.pd is None and _is_ring(r.gid):
            problems.append("记录 %d：环 gid=%d（%s）缺持久位" % (i, r.gid, name_of(r.gid)))
    if not problems:
        try:
            socket_groups(canonical(recs))
        except GA.GemAnchorError as exc:
            problems.append(str(exc))
    return problems


def _is_ring(gid: int) -> bool:
    from .families import PD_RING_NAMES

    return name_of(int(gid)) in PD_RING_NAMES


__all__ = [
    "SCHEMA",
    "LINE_TAG",
    "NONE_PD",
    "OWNED_WHERE_BOARD",
    "OWNED_WHERE_STORAGE",
    "LineupStdError",
    "StdRec",
    "HostAnchor",
    "is_bag",
    "kind_rank",
    "sort_key",
    "canonical",
    "rows_of",
    "recs_of_rows",
    "dump",
    "load",
    "anchors_of",
    "hosts_of",
    "socket_groups",
    "gid_of",
    "name_of",
    "uid_of",
    "from_parallel",
    "to_parallel",
    "gem_rows_appended",
    "from_engine",
    "to_engine",
    "from_obs",
    "host_anchors",
    "OwnedEntry",
    "owned_entries",
    "board_entry_order",
    "board_entries_of",
    "board_rows_of_obs",
    "validate",
]
