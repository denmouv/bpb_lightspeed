"""sim.face_delta —— 单步动作增量（S5.1154 ②：`face_step` 回传本步改了什么）。

面定义：一次三段面动作推进后，被改写的**状态字段**（表驱动，`sim/action_rw.py`）、
**盘面条目变更**、**储物箱条目变更**、**商店段变更**与**全局解析量变更**。用途＝观测编码
按增量打补丁，取消逐件属性面比对与对象表重建。

派生口径：写面字段取 `action_rw.write_fields(op)`（声明式，逐步固定为该动作的写面）；
条目级变更取「本步动作的当事对象 ＋ 事件里显式回报的连带件」（悬空件推箱、背包内容物、
宝石回流、合成重检影响件），不从公共状态反推。`full=True` 表示整面变动（开战、熔断、
交易换物等），编码器按全量路径重取。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from . import action_face as face
from . import action_rw as RW


def uids_of(obs: Mapping[str, Any] | None) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """公开面的条目身份序列 → (盘面段实例号, 储物箱段实例号)。

    增量定位单点（`delta_of` 的 `before_*`／`after_*` 入参就是它的两次取值）：盘面段取
    `board.items[].instance_id`、储物箱段取 `storage[].instance_id`，只读身份号、不做逐件
    属性比对。
    """
    if not obs:
        return (), ()
    board = tuple(
        int(e.get("instance_id", 0) or 0) for e in (obs.get("board") or {}).get("items") or ()
    )
    storage = tuple(int(e.get("instance_id", 0) or 0) for e in obs.get("storage") or ())
    return board, storage


@dataclass(frozen=True)
class FaceDelta:
    """一次动作的增量（段级 ＋ 条目级）。"""

    op: str
    fields: tuple[str, ...]
    board_changed: tuple[int, ...] = ()
    board_removed: tuple[int, ...] = ()
    storage_changed: tuple[int, ...] = ()
    storage_removed: tuple[int, ...] = ()
    shop_slots: tuple[int, ...] = ()
    meta_keys: tuple[str, ...] = ()
    trade: bool = False
    full: bool = False
    detail: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def empty(self) -> bool:
        """本步没有任何字段被改写（编码器可整段复用上一次编码）。"""
        return not self.fields

    def sections(self) -> tuple[str, ...]:
        """写面覆盖的段（`action_rw.SECTIONS` 段序）。"""
        hit = {RW.FIELD_BY_ID[fid].section for fid in self.fields}
        return tuple(sec for sec in RW.SECTIONS if sec in hit)


def _uid_int(uid: str) -> int:
    try:
        return int(str(uid)[1:])
    except (IndexError, ValueError):
        return 0


def _event_uids(event: dict[str, Any] | None) -> tuple[list[int], list[int]]:
    """事件里显式回报的条目变更：盘面件号表与储物箱件号表。

    取值面（`sim/run_engine.py` 与 `sim/action_face.py` 的事件字段）：
      `pushed`（悬空件推箱）／`bag_contents_to_storage`／`gems_to_storage`／
      `uid`（新件或当事件）／`items`（批量连带）。
    """
    ev = event or {}
    moved: list[int] = []
    for key in ("pushed", "bag_contents_to_storage", "gems_to_storage", "items"):
        for uid in ev.get(key) or ():
            iid = _uid_int(uid)
            if iid:
                moved.append(iid)
    return moved, moved


def delta_of(
    op: int,
    obj: face.FaceObject,
    event: dict[str, Any] | None,
    *,
    before_uids: tuple[int, ...] = (),
    after_uids: tuple[int, ...] = (),
    before_storage: tuple[int, ...] = (),
    after_storage: tuple[int, ...] = (),
) -> FaceDelta:
    """一次动作 → 增量（写面取表；条目级取当事件与事件回报的连带件）。

    `before_*`／`after_*` 是调用方（后端）在动作前后取的条目身份序列——只为定位
    新增／移除件的实例号，不做逐件属性比对。
    """
    row = RW.rw_of(op)
    moved, _ = _event_uids(event)
    board_new = tuple(i for i in after_uids if i not in before_uids)
    board_gone = tuple(i for i in before_uids if i not in after_uids)
    storage_new = tuple(i for i in after_storage if i not in before_storage)
    storage_gone = tuple(i for i in before_storage if i not in after_storage)
    obj_iid = int(obj.instance_id)
    full = bool((event or {}).get("type") in ("fight", "reset", "trade"))
    fields = tuple(row.writes)
    return FaceDelta(
        op=row.name,
        fields=fields,
        board_changed=tuple(
            sorted({i for i in (obj_iid,) + tuple(moved) if i > 0} | set(board_new))
        ),
        board_removed=board_gone,
        storage_changed=tuple(sorted(set(storage_new) | set(moved))),
        storage_removed=storage_gone,
        shop_slots=tuple(
            int(obj.slot)
            for _ in (0,)
            if row.name in ("buy", "freeze", "unfreeze") and int(obj.slot) >= 0
        ),
        meta_keys=tuple(
            fid.split(".", 1)[1] for fid in fields if RW.FIELD_BY_ID[fid].section == RW.SEC_META
        ),
        trade=any(RW.FIELD_BY_ID[fid].section == RW.SEC_TRADE for fid in fields),
        full=full,
        detail={"event": (event or {}).get("type", "")},
    )
