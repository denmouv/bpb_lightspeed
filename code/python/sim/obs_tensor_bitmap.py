"""sim.obs_tensor_bitmap —— 观测编码的位图张量装配与逐态增量维护（S5.1147／S5.1246）。

拆自 `sim/obs_tensor.py`（该模块保留几何矩阵与参考前向，并再导出本模块的对外名）。

面：`board_counts`（两层占格）／`boardmap_bits`（盘面两层占格位图）／`bitmap_channels`（通道序）／
`BitmapTensor`（多位图张量的产物类型）／`bitmap_tensor`（全量装配：每件一组几何平面）／
`BitmapPatch`（逐态增量装配：只重画受影响件的平面）／`shared_conv_forward`（共享卷积参考前向）。

**位图支张量口径（S5.1147；v10 件轴改获得序、去摘要槽，S5.1179）**：每件物品一组**几何**平面，
卷积权重在件与件之间共享、件数不进通道；件轴＝**已拥有物品实例轴**（盘面与储物箱合并、按
`instance_id` 升序，与 token 轴逐件同序），批内按容量 padding＋存在位，容量 `BITMAP_CAPACITY`＝
`SEGMENT_CAPACITY[K_OWNED]`，超容量件不进张量，件数由全局 token `n_folded` 与 `meta.n_folded` 记账。
通道序（固定）：实体格／容器格／四类星格（primary／secondary／tertiary／lightning）／镶嵌位／
空格值面，共 8 路。储物箱件不占格，平面全零而存在位为 1（身份与静态属性由 token 段表达）。

**平面 dtype（S5.1376）**：通道取值只有 0／1，平面按 `BITMAP_PLANES_DTYPE`（`uint8`）导出；
批装配（`train/e2e_model.BATCH_TENSOR_SPECS`）、两条载荷字段表（`e2e_ppo_packet`／
`e2e_ppo_cross`）与共享块都取这一条声明，前向入口按 `.float()` 升回 float32，取值逐位不变。

**增量装配（S5.1246）**：`BitmapPatch.step` 按「逐槽布局行比对」定受影响件——行变的槽与新增槽整槽
重画，容器格集变的步只重量容器通道，占格集变的步只重量相交槽的空格值面通道；其余槽由
`planes[新槽] = 旧平面[旧槽]` 一次索引搬运。两条路径的标记逻辑共用 `_fill_slot_planes`，逐态平面
逐字节相同由 `sim/test_s51246_incremental_patch.py` 与
`825/报告/S5.1240-5.1249/evidence/s51246/incremental_equality.json` 对拍。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from .obs_encode_schema import OWNED_CAPACITY


def board_counts(raw: Any) -> tuple[frozenset, frozenset, int]:
    """盘面两层占格（容器层 / 物品层）与实体占格总数。"""
    from . import action_face as face
    from .obs_encode import board_entries, entry_gid

    bag: set = set()
    item: set = set()
    for e in board_entries(raw):
        gid = entry_gid(e)
        cells = {(int(c[0]), int(c[1])) for c in (e.get("cells") or ())}
        if gid >= 0 and face.gid_is_bag(gid):
            bag |= cells
        else:
            item |= cells
    filled = int((raw.get("board") or {}).get("filled", 0) or 0)
    return frozenset(bag), frozenset(item), filled


def boardmap_bits(
    bag_cells: Iterable[tuple[int, int]], item_cells: Iterable[tuple[int, int]]
) -> np.ndarray:
    """盘面两层占格位图（63 格 ×2 层，序 = `y*COLS+x`；位图支摘要面的成分量）。"""
    from .board_parse import BOARD_COLS, BOARD_ROWS
    from .obs_encode import N_BOARD_CELLS

    bits = np.zeros(N_BOARD_CELLS * 2, dtype=np.int8)
    for layer, cells in ((0, bag_cells), (1, item_cells)):
        for c in cells:
            if 0 <= c[0] < BOARD_COLS and 0 <= c[1] < BOARD_ROWS:
                bits[layer * N_BOARD_CELLS + c[1] * BOARD_COLS + c[0]] = 1
    return bits


# ======================================================================
# 多位图张量装配（S5.1147；件轴改获得序、去摘要槽，S5.1179）
# ======================================================================
BITMAP_SCHEMA = "bpb.obs.bitmap.v4"

#: 批内件数容量（与 `SEGMENT_CAPACITY[K_OWNED]` 同值；token 段与件轴同一截断口径）
BITMAP_CAPACITY = OWNED_CAPACITY

#: 位图平面导出 dtype（S5.1376）：通道取值只有 0／1，平面按本 dtype 导出。批装配与两条载荷
#: 字段表都取这一条声明；前向入口按 `.float()` 升回 float32，取值逐位不变。
BITMAP_PLANES_DTYPE = np.uint8

#: 星格四通道（序同 `layout.l2_graph` 的 `OCCUPY_CHANNELS`）
STAR_CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary", "lightning")


def bitmap_channels() -> tuple[str, ...]:
    """通道序（固定，只留几何面）：实体格／容器格／四类星格／镶嵌位／空格值面。"""
    return (
        "own",
        "container",
        *("star_" + ch for ch in STAR_CHANNELS),
        "socket",
        "empty_value",
    )


@dataclass(frozen=True)
class BitmapTensor:
    """已拥有物品多位图张量：每件一组多通道平面，卷积权重在件之间共享。

    `planes[slot, ch, y, x]`：槽位 = 件序（已拥有物品轴：盘面件与储物箱件按获得序混排）；
    槽数＝容量，超容量件不进张量。`present[slot]`＝该槽是否有件（padding 位）；
    `writeback[slot]`＝该槽可否把池化向量残差写回对应 item token（逐件槽恒真）。
    """

    planes: np.ndarray
    present: np.ndarray
    channels: tuple[str, ...]
    capacity: int
    ledger: Mapping[str, Any]
    writeback: np.ndarray

    @property
    def shape(self) -> tuple[int, int, int, int]:
        return tuple(int(s) for s in self.planes.shape)  # type: ignore[return-value]

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    @property
    def n_bytes(self) -> int:
        return int(self.planes.nbytes + self.present.nbytes + self.writeback.nbytes)

    def channel_index(self, name: str) -> int:
        try:
            return self.channels.index(str(name))
        except ValueError as exc:
            raise ObsTensorError(
                "未知通道 %r（词表：%s）" % (name, "、".join(self.channels))
            ) from exc

    def slot_planes(self, slot: int) -> np.ndarray:
        return self.planes[int(slot)]

    def channel_planes(self, name: str) -> np.ndarray:
        """该通道逐槽平面 `(槽, 7, 9)`。"""
        return self.planes[:, self.channel_index(name), :, :]


class ObsTensorError(ValueError):
    """位图张量装配面错误（形状/词表/容量不符即硬错，不静默回落）。"""


def _socket_cells_of(gid: int, x: int, y: int, rot: int) -> frozenset:
    """gid + 位姿 → 插槽格世界坐标（`layout/socket_cells` 静态面 ＋ 形状旋转变换）。"""
    from layout import socket_cells as SC
    from layout.row_geom import rotate_rel_cells

    rel = SC.cells(int(gid))
    if not rel:
        return frozenset()
    from layout import l2_graph as L2

    h, w = L2._shape_hw(int(gid))
    rel_dxdy = tuple((int(c), int(r)) for r, c in rel)
    return frozenset(
        (int(x) + int(dx), int(y) + int(dy))
        for dx, dy in rotate_rel_cells(rel_dxdy, h, w, int(rot))
    )


def _empty_value_cells(gid: int, stars: Sequence[tuple[str, Iterable]]) -> frozenset:
    """该件的空星格（空位价值面）：星主+通道在价值面表内时，星格中未被任何件占用的格。"""
    from layout import l2_graph as L2

    pairs = {ch for g, ch in L2.EMPTY_SPACE_VALUE_PAIRS if int(g) == int(gid)}
    if not pairs:
        return frozenset()
    out: set = set()
    for ch, cells in stars:
        if ch in pairs:
            out.update(cells)
    return frozenset(out)


def _channel_index() -> dict[str, int]:
    """通道名 → 平面下标（序由 `bitmap_channels` 单源给出）。"""
    return {name: i for i, name in enumerate(bitmap_channels())}


def _mark_cell(planes: np.ndarray, slot: int, channel: int, cell: tuple[int, int]) -> None:
    """置该槽该通道的一格（越界格忽略，与全量装配同口径）。"""
    from .board_parse import BOARD_COLS, BOARD_ROWS

    cx, cy = int(cell[0]), int(cell[1])
    if 0 <= cx < BOARD_COLS and 0 <= cy < BOARD_ROWS:
        planes[int(slot), int(channel), cy, cx] = 1


def _fill_slot_planes(
    planes: np.ndarray,
    slot: int,
    rec: Any,
    bag_cells: frozenset,
    occ_all: frozenset,
    index: Mapping[str, int],
) -> None:
    """把一个盘面件的几何面写进该槽（实体格／容器格／四类星格／镶嵌位／空格值面）。

    单源：全量装配与增量装配共用本函数，通道序与占用过滤口径只此一处。
    """
    for cell in rec.cells:
        _mark_cell(planes, slot, index["own"], cell)
    for cell in bag_cells:
        _mark_cell(planes, slot, index["container"], cell)
    for ch, cells in rec.stars:
        name = "star_" + str(ch)
        if name in index:
            for cell in cells:
                _mark_cell(planes, slot, index[name], cell)
    for cell in _socket_cells_of(rec.gid, rec.x, rec.y, rec.rot):
        _mark_cell(planes, slot, index["socket"], cell)
    for cell in _empty_value_cells(rec.gid, rec.stars):
        if cell not in occ_all:
            _mark_cell(planes, slot, index["empty_value"], cell)


def _bitmap_ledger(
    *,
    cap: int,
    channels: tuple[str, ...],
    n_items: int,
    n_board: int,
    n_storage: int,
    axis_iids: Sequence[int],
    planes: np.ndarray,
    present: np.ndarray,
    writeback: np.ndarray,
    filled: int,
) -> dict[str, Any]:
    """位图张量的账本（全量装配与增量装配同一份字段面）。"""
    return {
        "schema": BITMAP_SCHEMA,
        "capacity": int(cap),
        "n_slots": int(cap),
        "channels": channels,
        "n_channels": len(channels),
        "n_items": int(n_items),
        "n_items_board": int(n_board),
        "n_items_storage": int(n_storage),
        "instance_ids": tuple(int(i) for i in axis_iids),
        "n_folded": int(n_items) - len(axis_iids),
        "slots_used": int(np.asarray(present).sum()),
        "writeback_slots": int(np.asarray(writeback).sum()),
        "board_filled": int(filled),
        "bytes": int(
            np.asarray(planes).nbytes + np.asarray(present).nbytes + np.asarray(writeback).nbytes
        ),
    }


def bitmap_tensor(raw: Any, *, capacity: int = BITMAP_CAPACITY) -> BitmapTensor:
    """raw obs → 多位图张量（每件一组几何平面 ＋ 存在位 ＋ 回写位）。

    件轴＝已拥有物品实例轴：盘面条目与储物箱条目合并后按 `instance_id` 升序（单源
    `lineup_std.owned_entries`），与 token 轴逐件同序（件级 FiLM 靠这一对应）；件数超过
    `capacity` 时超出的件不进张量（件数由 `meta.n_folded` 与全局 token 同名列记账）。
    通道只承载几何（实体格／容器格／四类星格／镶嵌位／空格值面）：锁定与 gid 静态属性
    对每件是常量，由 token 段 A1–A7 表达（`825/设计-观测面-v8.md §六`）。储物箱件不占格，
    平面全零、存在位为 1。
    """
    from . import lineup_std as LS
    from .board_parse import BOARD_COLS, BOARD_ROWS
    from .obs_encode import board_entries, board_rows, make_rec, rec_key

    cap = int(capacity)
    if cap <= 0:
        raise ObsTensorError("容量须为正整数（实得 %r）" % (capacity,))
    channels = bitmap_channels()
    index = _channel_index()
    entries = board_entries(raw)
    rows = board_rows(raw)
    if len(entries) != len(rows):
        raise ObsTensorError(
            "盘面条目 %d 条 ≠ 几何行 %d 行（口径须逐条对齐）" % (len(entries), len(rows))
        )
    bag_cells, _item_cells, filled = board_counts(raw)
    rec_of_key = {
        rec_key(entry): make_rec(rec_key(entry), rows[i]) for i, entry in enumerate(entries)
    }
    owned = LS.owned_entries(raw)
    held = owned[:cap]
    axis: list[Any] = []
    axis_iids: list[int] = []
    for item in held:
        iid = item.instance_id
        axis_iids.append(iid)
        if item.where == LS.OWNED_WHERE_BOARD:
            axis.append(rec_of_key["i%d" % iid])
        else:
            axis.append(None)
    occ_all: set = set()
    for rec in axis:
        if rec is not None:
            occ_all |= set(rec.cells)
    occ_frozen = frozenset(occ_all)
    planes = np.zeros(
        (cap, len(channels), BOARD_ROWS, BOARD_COLS), dtype=BITMAP_PLANES_DTYPE
    )
    present = np.zeros(cap, dtype=np.bool_)
    writeback = np.zeros(cap, dtype=np.bool_)
    for pos, rec in enumerate(axis):
        present[pos] = True
        writeback[pos] = True
        if rec is None:
            continue  # 储物箱件：不占格，平面全零
        _fill_slot_planes(planes, pos, rec, bag_cells, occ_frozen, index)
    ledger = _bitmap_ledger(
        cap=cap,
        channels=channels,
        n_items=len(owned),
        n_board=len(entries),
        n_storage=len(list(raw.get("storage") or ())),
        axis_iids=axis_iids,
        planes=planes,
        present=present,
        writeback=writeback,
        filled=filled,
    )
    return BitmapTensor(
        planes=planes,
        present=present,
        channels=channels,
        capacity=cap,
        ledger=ledger,
        writeback=writeback,
    )


@dataclass
class _BitmapSlot:
    """位图件轴上一槽的缓存（平面只依赖布局行；储物箱件无行，平面全零）。"""

    iid: int
    where: int
    row: tuple[int, int, int, int] | None
    cells: frozenset
    empty_candidates: frozenset

    @property
    def on_board(self) -> bool:
        return self.row is not None


class BitmapPatch:
    """一张位图张量的逐态增量维护（S5.1246）：只重画受影响件的平面，其余槽按件序搬运。

    受影响判据（逐槽算，与全量装配同口径）：

      * 布局行 `(gid, x, y, rot)` 变了的槽与件轴新增的槽 → 整槽重画（实体格／容器格／
        四类星格／镶嵌位／空格值面）。已镶入宿主的宝石行取宿主锚点，宿主移动随该槽一并刷新。
      * 容器格集变了（背包件移动或增删）→ 各盘面槽的容器通道重量。
      * 占格集变了 → 空星格候选与变化格相交的槽，只重画空格值面通道。

    件轴按 `instance_id` 升序（单源 `lineup_std.owned_entries`）：插入或删除件只是槽位挪用，
    行走 `planes[新槽] = 旧平面[旧槽]` 的一次索引搬运，不重画。

    每步返回的 `planes` 都是新数组（旧张量不被改写），调用方可长期持有。
    """

    __slots__ = (
        "capacity",
        "channels",
        "encoding",
        "_index",
        "_planes",
        "_present",
        "_writeback",
        "_slots",
        "_bag",
        "_occ",
        "stats",
    )

    def __init__(self, raw: Any, *, capacity: int = BITMAP_CAPACITY) -> None:
        cap = int(capacity)
        tensor = bitmap_tensor(raw, capacity=cap)
        self.capacity = cap
        self.channels = tuple(tensor.channels)
        self.encoding = tensor
        self._index = _channel_index()
        # 种子取全量张量的独立副本：每步都产出新数组，种子张量保持可读
        self._planes = np.array(tensor.planes, dtype=BITMAP_PLANES_DTYPE, copy=True)
        self._present = np.array(tensor.present, dtype=np.bool_, copy=True)
        self._writeback = np.array(tensor.writeback, dtype=np.bool_, copy=True)
        iids, rows, _n_board, _n_owned = self._axis(raw)
        self._slots = self._seed_slots(iids, rows)
        bag_flat, _item_cells, _filled = board_counts(raw)
        self._bag = frozenset((int(c[0]), int(c[1])) for c in bag_flat)
        self._occ = frozenset(c for slot in self._slots for c in slot.cells)
        self.stats = {"steps": 0, "rebuilt_slots": 0, "moved_slots": 0}

    # ---- 取面 ----
    def _axis(self, raw: Any) -> tuple[list[int], list[tuple[int, int, int, int] | None], int, int]:
        """当前态件轴、逐槽布局行、盘面条目数与已拥有物品总数（一次取面）。"""
        from . import lineup_std as LS
        from .obs_encode import board_entries, board_rows

        entries = board_entries(raw)
        rows = board_rows(raw)
        if len(entries) != len(rows):
            raise ObsTensorError(
                "盘面条目 %d 条 ≠ 几何行 %d 行（口径须逐条对齐）" % (len(entries), len(rows))
            )
        row_by_iid = {int(e.get("instance_id", 0) or 0): rows[i] for i, e in enumerate(entries)}
        owned = LS.owned_entries(raw)
        held = owned[: self.capacity]
        iids: list[int] = [int(item.instance_id) for item in held]
        axis_rows: list[tuple[int, int, int, int] | None] = []
        for item in held:
            iid = int(item.instance_id)
            if int(item.where) != LS.OWNED_WHERE_BOARD:
                axis_rows.append(None)
                continue
            row = row_by_iid.get(iid)
            if row is None:
                raise ObsTensorError("盘面件实例 %d（在盘面）无布局行" % iid)
            axis_rows.append((int(row[0]), int(row[1]), int(row[2]), int(row[3])))
        return iids, axis_rows, len(entries), len(owned)

    def _seed_slots(
        self, iids: Sequence[int], rows: Sequence[tuple[int, int, int, int] | None]
    ) -> list[_BitmapSlot]:
        """种子逐槽缓存（几何面取单源 `make_rec` 与 `_empty_value_cells`）。"""
        from .obs_encode import make_rec

        out: list[_BitmapSlot] = []
        for iid, row in zip(iids, rows):
            if row is None:
                out.append(_BitmapSlot(int(iid), 1, None, frozenset(), frozenset()))
                continue
            rec = make_rec("i%d" % int(iid), row)
            out.append(
                _BitmapSlot(
                    int(iid),
                    0,
                    row,
                    frozenset(rec.cells),
                    _empty_value_cells(rec.gid, rec.stars),
                )
            )
        return out

    # ---- 增量 ----
    def step(self, raw: Any) -> BitmapTensor:
        """推进一态：重画受影响件的平面、其余槽按件序搬运，返回新张量。"""
        from .board_parse import BOARD_COLS, BOARD_ROWS
        from .obs_encode import make_rec

        iids, axis_rows, n_board, n_owned = self._axis(raw)
        bag_flat, _item_cells, filled = board_counts(raw)
        bag_cells = frozenset((int(c[0]), int(c[1])) for c in bag_flat)
        old_slots = self._slots
        old_pos = {slot.iid: i for i, slot in enumerate(old_slots)}
        index = self._index
        cap = self.capacity
        slots: list[_BitmapSlot | None] = [None] * len(iids)
        recs: dict[int, Any] = {}
        copy_new: list[int] = []
        copy_old: list[int] = []
        rebuilt: list[int] = []
        for pos, (iid, row) in enumerate(zip(iids, axis_rows)):
            at = old_pos.get(int(iid))
            if at is not None and old_slots[at].row == row:
                slots[pos] = old_slots[at]
                copy_new.append(pos)
                copy_old.append(at)
                continue
            rebuilt.append(pos)
            if row is None:
                slots[pos] = _BitmapSlot(int(iid), 1, None, frozenset(), frozenset())
                continue
            rec = make_rec("i%d" % int(iid), row)
            slots[pos] = _BitmapSlot(
                int(iid), 0, row, frozenset(rec.cells), _empty_value_cells(rec.gid, rec.stars)
            )
            recs[pos] = rec
        occ_new = frozenset(c for slot in slots if slot is not None for c in slot.cells)
        planes = np.zeros(
            (cap, len(self.channels), BOARD_ROWS, BOARD_COLS), dtype=BITMAP_PLANES_DTYPE
        )
        if copy_new:
            planes[np.asarray(copy_new, dtype=np.intp)] = self._planes[
                np.asarray(copy_old, dtype=np.intp)
            ]
        present = np.zeros(cap, dtype=np.bool_)
        writeback = np.zeros(cap, dtype=np.bool_)
        present[: len(iids)] = True
        writeback[: len(iids)] = True
        for pos in rebuilt:
            rec = recs.get(pos)
            if rec is not None:
                _fill_slot_planes(planes, pos, rec, bag_cells, occ_new, index)
        if bag_cells != self._bag:
            ch = index["container"]
            hit = [pos for pos in copy_new if slots[pos] is not None and slots[pos].on_board]
            if hit:
                planes[np.asarray(hit, dtype=np.intp), ch] = 0
                for pos in hit:
                    for cell in bag_cells:
                        _mark_cell(planes, pos, ch, cell)
        occ_delta = self._occ ^ occ_new
        if occ_delta:
            ch = index["empty_value"]
            hit = [
                pos
                for pos in copy_new
                if slots[pos] is not None
                and slots[pos].on_board
                and (slots[pos].empty_candidates & occ_delta)
            ]
            if hit:
                planes[np.asarray(hit, dtype=np.intp), ch] = 0
                for pos in hit:
                    for cell in slots[pos].empty_candidates:
                        if cell not in occ_new:
                            _mark_cell(planes, pos, ch, cell)
        ledger = _bitmap_ledger(
            cap=cap,
            channels=self.channels,
            n_items=n_owned,
            n_board=n_board,
            n_storage=len(list(raw.get("storage") or ())),
            axis_iids=iids,
            planes=planes,
            present=present,
            writeback=writeback,
            filled=filled,
        )
        self._planes = planes
        self._present = present
        self._writeback = writeback
        self._slots = [slot for slot in slots if slot is not None]
        self._bag = bag_cells
        self._occ = occ_new
        self.stats = {
            "steps": self.stats["steps"] + 1,
            "rebuilt_slots": len(rebuilt),
            "moved_slots": len(copy_new),
        }
        self.encoding = BitmapTensor(
            planes=planes,
            present=present,
            channels=self.channels,
            capacity=cap,
            ledger=ledger,
            writeback=writeback,
        )
        return self.encoding


def shared_conv_forward(
    tensor: BitmapTensor, *, seed: int = 0, d_out: int = 8, d_embed: int = 16
) -> dict[str, Any]:
    """共享卷积参考前向：3×3 卷积（权重在件之间共享）+ ReLU + 掩码均值池化 + 线性投影。

    只为判据服务（同张量两次前向逐值相同；形状与通道序由 `bitmap_channels` 单源）。
    参数量 = 卷积核 `d_out×C×3×3` ＋ 偏置 `d_out` ＋ 投影 `d_out×d_embed`。
    """
    planes = np.asarray(tensor.planes, dtype=np.float64)
    n_slots, n_ch, rows, cols = planes.shape
    rng = np.random.default_rng(int(seed))
    kernel = rng.normal(0.0, 1.0 / np.sqrt(n_ch * 9), size=(int(d_out), n_ch, 3, 3))
    bias = rng.normal(0.0, 0.0, size=(int(d_out),))
    proj = rng.normal(0.0, 1.0 / np.sqrt(d_out), size=(int(d_out), int(d_embed)))
    padded = np.zeros((n_slots, n_ch, rows + 2, cols + 2), dtype=np.float64)
    padded[:, :, 1 : rows + 1, 1 : cols + 1] = planes
    conv = np.zeros((n_slots, int(d_out), rows, cols), dtype=np.float64)
    for dy in range(3):
        for dx in range(3):
            patch = padded[:, :, dy : dy + rows, dx : dx + cols]
            conv += np.einsum("schw,oc->sohw", patch, kernel[:, :, dy, dx])
    conv += bias.reshape(1, -1, 1, 1)
    act = np.maximum(conv, 0.0)
    mask = tensor.present.astype(np.float64).reshape(-1, 1, 1, 1)
    counts = np.maximum(mask * float(rows * cols), 1.0)
    pooled = (act * mask).sum(axis=(2, 3)) / counts.reshape(-1, 1)
    embed = pooled @ proj
    return {
        "conv_shape": tuple(int(s) for s in conv.shape),
        "embed": embed,
        "embed_shape": tuple(int(s) for s in embed.shape),
        "present": tensor.present,
        "channels": tensor.channels,
        "params_total": int(kernel.size + bias.size + proj.size),
        "input_elems": int(planes.size),
        "checksum": float(np.round(embed.sum(), 12)),
    }
