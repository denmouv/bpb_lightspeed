"""sim.obs_encode_patch_face —— 增量补丁的逐段装配件（S5.1157）。

单源面：`sim/obs_encode_patch.py::ObsPatch` 逐段补丁用到的纯装配——
按需构造三段面对象（不重建整张对象表）、token → 数值行分派、边表 → 通道偏置矩阵、
盘面区几何面整表重量、点级特征位的按件块装配与 `meta` 重算。

判据面（哪些件受影响）在 `ObsPatch`；本模块只做「给定受影响件与序位，装配出新表」。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np

from . import action_face as face
from .obs_encode_feats import _feats_of_token
from .obs_encode_points import PointRow, point_arrays, point_tables
from .obs_encode_schema import (
    K_GLOBAL,
    K_OWNED,
    K_RECIPE,
    K_SHOP,
    MISSING_NONE,
    SEGMENT_CAPACITY,
    SEGMENT_FEAT_NAMES,
    SEGMENT_SLICE,
    TOKEN_KIND_NAMES,
)
from .obs_encode_tokens import L2Edge, Token

_N_SEG = len(TOKEN_KIND_NAMES)
_SEG_STATIC = {
    TOKEN_KIND_NAMES[k]: {
        "capacity": int(SEGMENT_CAPACITY[k]),
        "feat_slice": list(SEGMENT_SLICE[k]),
        "feat_dim": len(SEGMENT_FEAT_NAMES[k]),
    }
    for k in range(_N_SEG)
}


def object_of(where: int, entry_index: int, iid: int, name: Any, gid: int) -> face.FaceObject:
    """按需构造三段面对象（只填 token 构造用到的字段；不重建整张对象表）。"""
    return face.FaceObject(
        index=0,
        kind=(
            face.OBJ_ITEM if int(where) in (face.WHERE_BOARD, face.WHERE_STORAGE) else face.OBJ_SHOP
        ),
        where=int(where),
        entry_index=int(entry_index),
        uid="",
        instance_id=int(iid),
        name=str(name or ""),
        gid=int(gid),
    )


def feat_of(
    tok: Token,
    raw: Mapping[str, Any],
    ledger: Mapping[str, Any],
    slot: int = 0,
    *,
    points: Any = (),
    n_folded: int = 0,
    trade: Any = None,
) -> np.ndarray:
    """token → 全表数值行（与 `sim/obs_encode_feats.py::_feats_of_token` 同段分派）。"""
    return _feats_of_token(
        tok, raw, ledger, slot, points=points, n_folded=n_folded, trade=trade
    )


def edge_matrix(
    edges: Sequence[L2Edge], n_tokens: int, *, overflow: dict | None = None
) -> np.ndarray:
    """关系记录 → `(N, N, N_REL)` 关系张量（单源 `sim/rel_channels.py::rel_tensor`）。"""
    from . import rel_channels as rel_ch

    return rel_ch.rel_tensor(edges, n_tokens, overflow=overflow)


def edge_counts(edges: Sequence[L2Edge], n_nodes: int) -> dict[str, Any]:
    """边表账（`meta.rel_ledger`）：节点数／边数／逐类边数／逐通道边数。"""
    from layout import l2_graph as L

    per: dict[str, int] = {}
    for e in edges:
        per[str(e.kind)] = per.get(str(e.kind), 0) + 1
    out: dict[str, Any] = {"nodes": int(n_nodes), "edges": len(edges)}
    for kind in L.LAYOUT_KINDS:
        out["edges_" + kind] = per.get(kind, 0)
    return out


def board_geom(
    xs: Sequence[int],
    ys: Sequence[int],
    cells: Sequence,
    n_tokens: int,
    token_index: Sequence[int],
) -> tuple[np.ndarray, np.ndarray]:
    """盘面令牌位次 → （相对位置码偏置, 4-邻接阵）。

    `xs`／`ys`／`cells` 与 `token_index` 逐项对齐：`token_index[i]` 是第 i 件盘面件的 token
    位次（件轴按获得序混排，盘面件不连续）。占格重复时后件覆盖「格 → 件」归属
    （同 `obs_tensor.geom_matrices` 的写入次序）。
    """
    from .board_parse import BOARD_COLS, BOARD_ROWS

    bias = np.zeros((n_tokens, n_tokens), dtype=np.int16)
    adj = np.zeros((n_tokens, n_tokens), dtype=np.bool_)
    idx = [int(i) for i in token_index]
    if not idx:
        return bias, adj
    off_x, off_y = BOARD_COLS - 1, BOARD_ROWS - 1
    xa = np.array([int(v) for v in xs], dtype=np.int64)
    ya = np.array([int(v) for v in ys], dtype=np.int64)
    dx = xa[None, :] - xa[:, None]
    dy = ya[None, :] - ya[:, None]
    code = 1 + (dy + off_y) * (2 * off_x + 1) + (dx + off_x)
    bias[np.ix_(idx, idx)] = code.astype(np.int16)
    owner: dict[tuple[int, int], int] = {}
    for i, cs in enumerate(cells):
        for c in cs:
            owner[(int(c[0]), int(c[1]))] = int(i)
    for (cx, cy), i in owner.items():
        for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            j = owner.get((cx + ddx, cy + ddy))
            if j is not None and j != i:
                adj[idx[i], idx[j]] = True
    return bias, adj


def rows_of_keys(
    order_keys: Sequence[str],
    token_index: Sequence[int],
    fresh: Mapping[str, tuple],
    old_rows: Mapping[str, tuple],
    old_span: Mapping[str, tuple[int, int]],
    old_table: Any,
    n_feat: int,
    n_flag: int,
) -> tuple[tuple, tuple[int, ...], Any, Any]:
    """点级行按件块装配 → （行表, 行所属 token 位次, 数值阵, 存在位阵）。

    `token_index[i]` 是 `order_keys[i]` 在 token 表里的位次（件轴按获得序混排）。
    """
    row_perm: list[int] = []
    new_at: list[tuple[int, str]] = []
    for key in order_keys:
        block = fresh.get(key)
        if block is not None:
            new_at.append((len(row_perm), key))
            row_perm.extend([0] * len(block))
            continue
        span = old_span.get(key)
        if span is not None:
            row_perm.extend(range(span[0], span[0] + span[1]))
    n_old = 0 if old_table is None else int(old_table.values.shape[0])
    if row_perm and n_old:
        # 重算块的占位下标（0）随后由 `point_arrays` 覆盖，夹到旧表内即可
        idx = np.array([i if i < n_old else 0 for i in row_perm], dtype=np.intp)
        values = old_table.values[idx]
        flags = old_table.flags[idx]
    else:
        values = np.zeros((len(row_perm), n_feat), dtype=np.float32)
        flags = np.zeros((len(row_perm), n_flag), dtype=np.int8)
    blocks: list[tuple] = []
    tokens: list[int] = []
    for pos, key in enumerate(order_keys):
        block = fresh.get(key)
        if block is None:
            block = old_rows.get(key, ())
        blocks.extend(block)
        tokens.extend([int(token_index[pos])] * len(block))
    for start, key in new_at:
        value_arr, flag_arr = point_arrays(fresh[key])
        values[start : start + len(fresh[key])] = value_arr
        flags[start : start + len(fresh[key])] = flag_arr
    return tuple(blocks), tuple(tokens), values, flags


def points_ledger(rows: Sequence[PointRow], n_items: int, base: Mapping[str, Any]) -> dict:
    """点表账本（行数／有行件数／缺失分类计数）。"""
    by_missing: dict[str, int] = {}
    for r in rows:
        code = r.missing or MISSING_NONE
        by_missing[code] = by_missing.get(code, 0) + 1
    out = dict(base)
    out["n_rows"] = len(rows)
    out["n_items_with_points"] = int(n_items)
    out["by_missing"] = by_missing
    return out


def meta_of(
    prev: Mapping[str, Any],
    raw: Mapping[str, Any],
    acct: Mapping[str, int],
    counts: Mapping[str, int],
    n_tokens: int,
    n_edges: int,
    l2_off: Any,
    trade_active: bool,
    points_row_n: int,
    points_ledger_doc: Mapping[str, Any] | None,
    l2_step: Mapping[str, Any],
) -> dict[str, Any]:
    """`meta` 重算（段计数、溢出、边数、账本与逐步统计；不重算全局静态项）。

    `counts` 给四处：`owned`（已拥有物品全量件数）、`owned_tokens`（进 token 表的件数）、
    `owned_board`／`owned_storage`（进 token 表的件按所在处拆分）、`shop`、`recipe`（配方段
    条数）与 `recipe_candidates`（候选配方数，用于溢出记账）；空对象、全部盘面物品、交易两行
    与全局各按其段容量记账。
    """
    n_owned = int(counts["owned"])
    n_held = int(counts["owned_tokens"])
    n_recipe = int(counts.get("recipe", 0))
    seg_counts = (n_held, int(counts["shop"]), 1, 1, 1, 1, n_recipe, 1)
    meta = dict(prev)
    meta["seq"] = int(raw.get("seq", -1) or -1)
    meta["n_tokens"] = int(n_tokens)
    meta["n_objects"] = n_owned + int(counts["shop"]) + 2
    meta["n_owned"] = n_owned
    meta["n_owned_tokens"] = n_held
    meta["n_owned_board"] = int(counts["owned_board"])
    meta["n_owned_storage"] = int(counts["owned_storage"])
    meta["n_shop"] = int(counts["shop"])
    meta["n_trade"] = 2
    meta["n_recipe"] = n_recipe
    meta["recipe_candidates"] = int(counts.get("recipe_candidates", n_recipe))
    meta["n_global"] = 1
    meta["n_folded"] = max(0, n_owned - n_held)
    meta["n_rel_edges"] = int(n_edges)
    meta["rel_ledger"] = l2_off
    meta["trade_active"] = bool(trade_active)
    meta["segments"] = {
        name: dict(static, count=int(c))
        for (name, static), c in zip(_SEG_STATIC.items(), seg_counts)
    }
    meta["overflow"] = {
        name: max(0, int(c) - int(SEGMENT_CAPACITY[k]))
        for k, (name, c) in enumerate(zip(TOKEN_KIND_NAMES, seg_counts))
    } | {
        TOKEN_KIND_NAMES[K_OWNED]: int(meta["n_folded"]),
        TOKEN_KIND_NAMES[K_RECIPE]: max(
            0, int(meta["recipe_candidates"]) - int(n_recipe)
        ),
    }
    meta["point_rows"] = int(points_row_n)
    if points_ledger_doc is not None:
        meta["points"] = dict(points_ledger_doc)
    meta.update(acct)
    meta["storage_policy"] = (
        "full" if not acct["storage_truncated"] else "truncate@%d" % acct["storage_exported"]
    )
    meta["l2_step"] = dict(l2_step)
    return meta
