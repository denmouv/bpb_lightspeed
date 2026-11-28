"""sim.joint_face —— 联合动作面：一次枚举当前决策点的全部合法原子动作（S5.1172）。

口径：`825/端到端训练计划.md §四`（动作面与掩码）、`§五`（规划与探索；Gumbel-Top-m 无放回
抽样要求单一归一化类别分布）。树上一阶一条边＝一个完整原子动作 `(对象, 操作, 位姿)`：本模块
把三段掩码（`sim/action_face.build_masks` 的 `FaceMasks`）展开成该决策点的全部合法原子动作，
并按两层条件因子化给出三层索引结构

    log p(a) = log p(对象) + log p(操作 | 对象) + log p(位姿 | 对象, 操作)

对象层在全部可选对象上归一化一组；操作层按对象分组归一化；位姿层按「对象-操作」分组归一化，
只有「摆放」有位姿层，其余操作第三层概率为 1。原子序＝(对象, 操作, 位姿) 嵌套升序。
`level_logp` 组内归一化三层、`joint_logp` 按索引组装每条动作的联合对数概率、
`normalized_deviation` 把三层概率相乘后在全部合法动作上求和校验。

判据单源：合法集消费 `FaceMasks.ops` 与 `FaceMasks.pose_indices()` 的既有结果；摆放原子的
编译目标与 `sim.action_face.place_dispatch` 同源，宿主锚点表来自 `sim.lineup_std.host_anchors`、
镶嵌判据来自 `layout/gem_anchor.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from . import action_face as face
from .board_parse import BOARD_COLS, BOARD_ROWS

#: 摆放原子的编译目标（与 `sim/action_face.py` 的引擎原语编号同源）
PLACE_TARGET_ITEM = face.TARGET_PLACE_ITEM
PLACE_TARGET_SOCKET = face.TARGET_PLACE_SOCKET
PLACE_TARGET_STORAGE = face.TARGET_UNPLACE
PLACE_TARGET_NAMES = face.TARGET_NAMES

#: 「该原子没有这一层参数」的哨兵（与 `FaceAction.pose = None` 对应）
ABSENT = -1

N_CELLS = BOARD_COLS * BOARD_ROWS


class JointFaceError(ValueError):
    """联合面拒绝：层内分数不可归一、索引与掩码不符（硬报错，不夹取）。"""


# ======================================================================
# 原子表与三层索引
# ======================================================================
@dataclass(frozen=True)
class JointAtoms:
    """当前决策点全部合法原子动作的数组化表示 ＋ 两层条件因子化索引。

    原子轴（长度 N）：`obj`／`op`／`pose` 逐条给出动作三元组，`obj_axis`／`op_slot`／
    `pose_slot` 逐条给出该动作在三层数组里的取数位；`target`／`socket_slot` 给出摆放原子的
    引擎编译目标。组轴：对象层 `obj_ids[M]`（可选对象升序，单组）；操作层按对象分组，对象槽
    `m` 的区间 `[op_start[m], op_stop[m])`，`op_obj[K]` 给出操作轴位所属对象槽；位姿层按
    「对象-操作」分组，操作槽 `k` 的区间 `[pose_start[k], pose_stop[k])`（非摆放为空区间）。
    """

    obj: np.ndarray  # int32[N]  对象序号（掩码行序）
    op: np.ndarray  # int8[N]   操作序号
    pose: np.ndarray  # int32[N] 位姿序号；非摆放 = ABSENT
    is_place: np.ndarray  # bool[N]
    obj_axis: np.ndarray  # int32[N] 对象层轴位
    op_slot: np.ndarray  # int32[N] 操作层轴位
    pose_slot: np.ndarray  # int32[N] 位姿层轴位；非摆放 = ABSENT
    target: np.ndarray  # int8[N]  摆放编译目标；非摆放 = ABSENT
    socket_slot: np.ndarray  # int16[N] 镶嵌槽位号；其余 = ABSENT
    obj_ids: np.ndarray  # int32[M] 对象层轴（可选对象升序）
    op_start: np.ndarray  # int32[M]
    op_stop: np.ndarray  # int32[M]
    op_obj: np.ndarray  # int32[K] 操作轴位 → 对象槽
    pose_start: np.ndarray  # int32[K]
    pose_stop: np.ndarray  # int32[K]
    pose_op: np.ndarray  # int32[P] 位姿轴位 → 操作槽
    pose_ids: np.ndarray  # int32[P] 位姿轴（位姿序号，按操作轴序拼接）

    # ---- 只读派生 ----
    @property
    def n_atoms(self) -> int:
        return int(self.op.size)

    @property
    def n_objects(self) -> int:
        return int(self.obj_ids.size)

    @property
    def n_ops(self) -> int:
        return int(self.op_obj.size)

    @property
    def n_pose_slots(self) -> int:
        return int(self.pose_ids.size)

    def action(self, atom: int) -> face.FaceAction:
        """原子序号 → 三段面动作（`pose = None` 表示非摆放）。"""
        i = int(atom)
        if not 0 <= i < self.n_atoms:
            raise JointFaceError(f"原子序号 {atom} 越界（N={self.n_atoms}）")
        pose = int(self.pose[i])
        return face.FaceAction(int(self.obj[i]), int(self.op[i]), None if pose == ABSENT else pose)

    def tuples(self) -> list[tuple[int, int, int]]:
        """逐条 `(对象, 操作, 位姿)`（位姿以 ABSENT 记非摆放）。"""
        return list(zip(self.obj.tolist(), self.op.tolist(), self.pose.tolist()))

    def op_span(self, obj_slot: int) -> tuple[int, int]:
        """对象层轴位 → 其操作槽区间 `[start, stop)`。"""
        m = int(obj_slot)
        return int(self.op_start[m]), int(self.op_stop[m])

    def pose_span(self, op_slot: int) -> tuple[int, int]:
        """操作层轴位 → 其位姿槽区间 `[start, stop)`（非摆放为空区间）。"""
        k = int(op_slot)
        return int(self.pose_start[k]), int(self.pose_stop[k])


def enumerate_atoms(masks: face.FaceMasks) -> JointAtoms:
    """三段掩码 → 当前决策点的全部合法原子动作（含三层索引与摆放编译目标）。

    合法集＝`FaceMasks.ops` 逐行展开：非摆放操作每「对象-操作」合法对一条、摆放操作每个合法
    位姿一条；宝石位姿集已由 `build_masks` 取「平铺空位 ∪ 自由镶嵌锚点 ∪ 储物箱位姿」，本函数
    按位姿是否落在宿主锚点给出 `place_socket` 分派，按对象类给出购买三条路径与入箱目标。
    """
    ops = masks.ops
    if ops.ndim != 2 or ops.shape[1] != face.N_OP:
        raise JointFaceError(f"掩码形状 {ops.shape} 与操作段宽度 {face.N_OP} 不符")

    sel = np.flatnonzero(ops.any(axis=1)).astype(np.int32)  # 可选对象（升序）
    m = int(sel.size)
    per_obj_ops = [np.flatnonzero(ops[int(o)]).astype(np.int8) for o in sel.tolist()]
    op_counts = np.fromiter((int(a.size) for a in per_obj_ops), dtype=np.int32, count=m)
    k = int(op_counts.sum())
    if k:
        flat_ops = np.concatenate(per_obj_ops)
    else:
        flat_ops = np.empty(0, dtype=np.int8)
    op_obj = np.repeat(np.arange(m, dtype=np.int32), op_counts)
    op_start = np.cumsum(op_counts, dtype=np.int32) - op_counts
    op_stop = np.cumsum(op_counts, dtype=np.int32)

    # ---- 位姿层：按操作槽序拼接（只有摆放有）----
    is_place_slot = flat_ops == face.OP_PLACE
    pose_counts = np.zeros(k, dtype=np.int32)
    pose_chunks: list[np.ndarray] = []
    for slot in np.flatnonzero(is_place_slot).tolist():
        obj = masks.objs[int(sel[int(op_obj[slot])])]
        ids = masks.pose_indices(obj.index)
        if int(ids.size) < 1:
            raise JointFaceError(
                "摆放操作合法但位姿集为空（对象 %d，%s）" % (obj.index, obj.name)
            )
        pose_counts[slot] = int(ids.size)
        pose_chunks.append(ids)
    if pose_chunks:
        pose_ids = pose_chunks[0] if len(pose_chunks) == 1 else np.concatenate(pose_chunks)
        pose_ids = np.asarray(pose_ids, dtype=np.int32)
    else:
        pose_ids = np.empty(0, dtype=np.int32)
    p = int(pose_ids.size)
    pose_op = np.repeat(
        np.flatnonzero(is_place_slot).astype(np.int32), pose_counts[is_place_slot]
    )
    pose_start = np.cumsum(pose_counts, dtype=np.int32) - pose_counts
    pose_stop = np.cumsum(pose_counts, dtype=np.int32)

    # ---- 原子轴：每个操作槽 1 条（非摆放）或位姿数条（摆放）----
    atom_counts = np.where(is_place_slot, pose_counts, np.ones(k, dtype=np.int32)).astype(np.int32)
    atom_op_slot = np.repeat(np.arange(k, dtype=np.int32), atom_counts)
    n_atoms = int(atom_op_slot.size)
    op = flat_ops[atom_op_slot].astype(np.int8)
    obj = sel[op_obj[atom_op_slot]].astype(np.int32)
    obj_axis = op_obj[atom_op_slot].astype(np.int32)

    is_place = is_place_slot[atom_op_slot]
    pose = np.full(n_atoms, ABSENT, dtype=np.int32)
    pose_slot = np.full(n_atoms, ABSENT, dtype=np.int32)
    if p:
        heads = np.cumsum(atom_counts, dtype=np.int32) - atom_counts
        local = np.arange(n_atoms, dtype=np.int32) - heads[atom_op_slot]
        place_atoms = np.flatnonzero(is_place)
        pose[place_atoms] = pose_ids
        pose_slot[place_atoms] = pose_start[atom_op_slot[place_atoms]] + local[place_atoms]

    target = np.full(n_atoms, ABSENT, dtype=np.int8)
    socket_slot = np.full(n_atoms, ABSENT, dtype=np.int16)

    # ---- 摆放编译目标（按操作槽逐段填；宿主锚点表来自掩码）----
    if p:
        anchors = masks.anchors()
        lut = np.full(N_CELLS, ABSENT, dtype=np.int32)
        for j, host in enumerate(anchors):
            lut[int(host.anchor[1]) * BOARD_COLS + int(host.anchor[0])] = j
        for slot in np.flatnonzero(is_place_slot).tolist():
            o = masks.objs[int(sel[int(op_obj[slot])])]
            s, e = int(pose_start[slot]), int(pose_stop[slot])
            seg = slice(int(heads[slot]), int(heads[slot]) + (e - s))
            poses = pose_ids[s:e]
            if o.kind == face.OBJ_SHOP:
                target[seg] = np.int8(face.TARGET_BUY_PLACE)
                host_of = np.full(e - s, ABSENT, dtype=np.int32)
                board_mask = poses < face.N_BOARD_POSES
                if bool(board_mask.any()):
                    host_of[board_mask] = lut[poses[board_mask] // len(face.POSE_ROTS)]
                if o.is_gem and bool((host_of >= 0).any()):
                    picked = np.flatnonzero(host_of >= 0)
                    target[int(heads[slot]) + picked] = np.int8(face.TARGET_BUY_SOCKET)
                    for j in picked.tolist():
                        socket_slot[int(heads[slot]) + j] = np.int16(
                            face.gem_anchor_slot(anchors[int(host_of[j])], o.gid)
                        )
                target[int(heads[slot]) + np.flatnonzero(poses == face.POSE_STORAGE)] = np.int8(
                    face.TARGET_BUY_STORAGE
                )
                continue
            target[seg] = np.int8(face.TARGET_PLACE_ITEM)
            target[int(heads[slot]) + np.flatnonzero(poses == face.POSE_STORAGE)] = np.int8(
                face.TARGET_UNPLACE
            )
            if not o.is_gem:
                continue
            board_mask = poses < face.N_BOARD_POSES
            if not bool(board_mask.any()):
                continue
            host_of = np.full(e - s, ABSENT, dtype=np.int32)
            host_of[board_mask] = lut[poses[board_mask] // len(face.POSE_ROTS)]
            picked = np.flatnonzero(host_of >= 0)
            if not picked.size:
                continue
            target[int(heads[slot]) + picked] = np.int8(face.TARGET_PLACE_SOCKET)
            for j in picked.tolist():
                socket_slot[int(heads[slot]) + j] = np.int16(
                    face.gem_anchor_slot(anchors[int(host_of[j])], o.gid)
                )

    return JointAtoms(
        obj=obj,
        op=op,
        pose=pose,
        is_place=is_place.astype(np.bool_),
        obj_axis=obj_axis,
        op_slot=atom_op_slot,
        pose_slot=pose_slot,
        target=target,
        socket_slot=socket_slot,
        obj_ids=sel,
        op_start=op_start,
        op_stop=op_stop,
        op_obj=op_obj,
        pose_start=pose_start,
        pose_stop=pose_stop,
        pose_op=pose_op,
        pose_ids=pose_ids,
    )


# ======================================================================
# 三层归一化与联合组装
# ======================================================================
def _segment_log_softmax(
    values: np.ndarray, start: np.ndarray, stop: np.ndarray, layer: str
) -> np.ndarray:
    """逐组 log-softmax（组区间 `[start, stop)`，首尾相接且有序；空区间跳过）。"""
    size = int(values.size)
    if size == 0:
        return np.empty(0, dtype=np.float64)
    heads = np.asarray(start, dtype=np.int64)[np.asarray(stop) > np.asarray(start)]
    if heads.size == 0:
        raise JointFaceError(f"{layer}层无有效分组")
    peak = np.maximum.reduceat(values, heads)
    if not bool(np.isfinite(peak).all()):
        raise JointFaceError(f"{layer}层存在非有限分数")
    order = np.searchsorted(heads, np.arange(size, dtype=np.int64), side="right") - 1
    if int(order[0]) < 0:
        raise JointFaceError(f"{layer}层分数区间未覆盖全部组")
    lse = peak + np.log(np.add.reduceat(np.exp(values - peak[order]), heads))
    return values - lse[order]


def level_logp(
    atoms: JointAtoms,
    logits_obj: np.ndarray,
    logits_op: np.ndarray,
    logits_pose: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """三层原始分 → 组内归一化对数概率。

    `logits_obj` 为 `(M,)`（全轴一组）、`logits_op` 为 `(K,)`（按对象分组）、`logits_pose`
    为 `(P,)`（按「对象-操作」分组）。
    """
    m = atoms.n_objects
    k = atoms.n_ops
    p = atoms.n_pose_slots
    for name, arr, want in (
        ("对象", logits_obj, m),
        ("操作", logits_op, k),
        ("位姿", logits_pose, p),
    ):
        got = int(np.asarray(arr).size)
        if got != want:
            raise JointFaceError(f"{name}层分数长度 {got} ≠ 组数 {want}")
    lp_obj = _segment_log_softmax(
        np.asarray(logits_obj, dtype=np.float64),
        np.zeros(1, dtype=np.int32),
        np.array([m], dtype=np.int32),
        "对象",
    )
    lp_op = _segment_log_softmax(
        np.asarray(logits_op, dtype=np.float64), atoms.op_start, atoms.op_stop, "操作"
    )
    lp_pose = _segment_log_softmax(
        np.asarray(logits_pose, dtype=np.float64), atoms.pose_start, atoms.pose_stop, "位姿"
    )
    return lp_obj, lp_op, lp_pose


def joint_logp(
    atoms: JointAtoms,
    lp_obj: np.ndarray,
    lp_op: np.ndarray,
    lp_pose: np.ndarray,
) -> np.ndarray:
    """三层对数概率 → 每条原子动作的联合对数概率 `(N,)`。"""
    out = (
        np.asarray(lp_obj, dtype=np.float64)[atoms.obj_axis]
        + np.asarray(lp_op, dtype=np.float64)[atoms.op_slot]
    )
    place = np.flatnonzero(atoms.is_place)
    if place.size:
        out[place] += np.asarray(lp_pose, dtype=np.float64)[atoms.pose_slot[place]]
    return out


def joint_prob(
    atoms: JointAtoms,
    lp_obj: np.ndarray,
    lp_op: np.ndarray,
    lp_pose: np.ndarray,
) -> np.ndarray:
    """三层对数概率 → 每条原子动作的联合概率 `(N,)`。"""
    return np.exp(joint_logp(atoms, lp_obj, lp_op, lp_pose))


def normalized_deviation(
    atoms: JointAtoms,
    lp_obj: np.ndarray,
    lp_op: np.ndarray,
    lp_pose: np.ndarray,
    tol: float = 1e-9,
) -> float:
    """联合概率在全部合法动作上的和与 1 的偏差（超过 `tol` 即拒绝）。"""
    total = float(joint_prob(atoms, lp_obj, lp_op, lp_pose).sum())
    dev = abs(total - 1.0)
    if dev > float(tol):
        raise JointFaceError(f"联合概率求和 {total!r} 偏离 1 达 {dev!r}（容差 {tol!r}）")
    return dev


def uniform_level_logp(atoms: JointAtoms) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """三层各自组内均匀的对数概率（联合概率恒为 `1 / N` 的参照点）。"""
    lp_obj = np.full(atoms.n_objects, -np.log(max(atoms.n_objects, 1)), dtype=np.float64)
    lp_op = np.zeros(atoms.n_ops, dtype=np.float64)
    for s, e in zip(atoms.op_start.tolist(), atoms.op_stop.tolist()):
        lp_op[int(s) : int(e)] = -np.log(int(e) - int(s))
    lp_pose = np.zeros(atoms.n_pose_slots, dtype=np.float64)
    for s, e in zip(atoms.pose_start.tolist(), atoms.pose_stop.tolist()):
        if int(e) > int(s):
            lp_pose[int(s) : int(e)] = -np.log(int(e) - int(s))
    return lp_obj, lp_op, lp_pose


def sample_level_logits(atoms: JointAtoms, rng: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """三层随机原始分（标准正态；归一化校验的抽样输入）。"""
    gen = rng if hasattr(rng, "standard_normal") else np.random.default_rng(int(rng))
    return (
        gen.standard_normal(atoms.n_objects),
        gen.standard_normal(atoms.n_ops),
        gen.standard_normal(atoms.n_pose_slots),
    )


def atom_index(atoms: JointAtoms, action: face.FaceAction) -> int:
    """动作三元组 → 原子序号（不在联合面内即拒绝）。"""
    pose = ABSENT if action.pose is None else int(action.pose)
    hit = np.flatnonzero(
        (atoms.obj == np.int32(int(action.obj)))
        & (atoms.op == np.int8(int(action.op)))
        & (atoms.pose == np.int32(pose))
    )
    if hit.size == 0:
        raise JointFaceError(
            f"动作 {face.OP_NAMES[int(action.op)]}(对象 {action.obj}, 位姿 {action.pose}) "
            "不在联合面内"
        )
    return int(hit[0])


__all__ = [
    "ABSENT",
    "PLACE_TARGET_ITEM",
    "PLACE_TARGET_NAMES",
    "PLACE_TARGET_SOCKET",
    "PLACE_TARGET_STORAGE",
    "JointAtoms",
    "JointFaceError",
    "atom_index",
    "enumerate_atoms",
    "joint_logp",
    "joint_prob",
    "level_logp",
    "normalized_deviation",
    "sample_level_logits",
    "uniform_level_logp",
]
