"""sim.obs_tensor —— 观测编码的张量装配面与参考前向（S5.1123／S5.1147／S5.1149）。

拆自 `sim/obs_encode.py`（职责：把 token 表装配成模型输入阵 + 一次最小自注意力前向）；
常量与记录类型仍取 `sim.obs_encode`（本模块由该模块在装配阶段调用，延迟导入避免导入环）。

面：`geom_matrices`（几何相对位置码与 4-邻接阵，只覆盖已拥有物品里在盘面的件）／
`rel_counts_matrix`／`rel_rows_matrix`（关系张量整表与按行子集）／`reference_forward`（参考前向）；
位图支（`board_counts`／`bitmap_channels`／`BitmapTensor`／`bitmap_tensor`／`BitmapPatch`／
`shared_conv_forward`）在 `sim/obs_tensor_bitmap.py`（S5.1246 拆出，本模块按原名再导出）；
平面 dtype 单源同在该模块（`BITMAP_PLANES_DTYPE`，本模块按原名再导出）；token 特征面导出 dtype
`FEAT_DTYPE` 单源在 `sim/obs_encode_schema`，本模块同样按原名再导出（训练侧只从本模块取声明）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Sequence

import numpy as np

if TYPE_CHECKING:  # pragma: no cover
    from .obs_encode import ObsEncoding, Token


def geom_matrices(tokens: Sequence[Token]) -> tuple[np.ndarray, np.ndarray]:
    """几何相对位置偏置码与 4-邻接矩阵（token 间；无位姿的 token 取 `GEO_NONE`）。

    只覆盖已拥有物品里**在盘面**的件（储物箱件无位姿）。向量化实现（S5.1147）：
    相对位置码按外层差一次算出，4-邻接走「格 → token」索引面。
    """
    from .obs_encode import GEO_NONE, GEO_CODES, K_OWNED

    from .board_parse import BOARD_COLS, BOARD_ROWS

    n = len(tokens)
    bias = np.zeros((n, n), dtype=np.int16)
    adj = np.zeros((n, n), dtype=np.bool_)
    items = [(i, t) for i, t in enumerate(tokens) if t.kind == K_OWNED and t.on_board]
    if not items:
        return bias, adj
    idx = np.array([i for i, _ in items], dtype=np.int64)
    xs = np.array([int(t.x) for _, t in items], dtype=np.int64)
    ys = np.array([int(t.y) for _, t in items], dtype=np.int64)
    off_x = BOARD_COLS - 1
    off_y = BOARD_ROWS - 1
    dx = xs[None, :] - xs[:, None]
    dy = ys[None, :] - ys[:, None]
    code = 1 + (dy + off_y) * (2 * off_x + 1) + (dx + off_x)
    if int(code.max(initial=0)) >= GEO_CODES:
        raise ObsTensorError("相对位置码越界（%d ≥ %d）" % (int(code.max()), GEO_CODES))
    bias[np.ix_(idx, idx)] = code.astype(np.int16)
    owner = np.full((BOARD_ROWS, BOARD_COLS), -1, dtype=np.int64)
    for i, t in items:
        for cell in t.cells:
            cx, cy = int(cell[0]), int(cell[1])
            if 0 <= cx < BOARD_COLS and 0 <= cy < BOARD_ROWS:
                owner[cy, cx] = int(i)
    for dxs, dys in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        sy0, sy1 = max(0, -dys), BOARD_ROWS - max(0, dys)
        sx0, sx1 = max(0, -dxs), BOARD_COLS - max(0, dxs)
        src = owner[sy0:sy1, sx0:sx1]
        dst = owner[sy0 + dys : sy1 + dys, sx0 + dxs : sx1 + dxs]
        hit = (src >= 0) & (dst >= 0) & (src != dst)
        if bool(hit.any()):
            adj[src[hit], dst[hit]] = True
    return bias, adj


def rel_counts_matrix(
    n_tokens: int, edges: Sequence[Any], *, overflow: dict | None = None
) -> np.ndarray:
    """关系张量 `(N, N, N_REL)`（单源 `sim/rel_channels.py::rel_tensor`）。"""
    from . import rel_channels as rel_ch

    return rel_ch.rel_tensor(edges, n_tokens, overflow=overflow)


def rel_rows_matrix(
    n_tokens: int, edges: Sequence[Any], rows: Sequence[int], *, overflow: dict | None = None
) -> np.ndarray:
    """只重算给定源行（增量子集）的关系张量 `(len(rows), N, N_REL)`。"""
    from . import rel_channels as rel_ch

    return rel_ch.rel_rows(edges, n_tokens, rows, overflow=overflow)


# ======================================================================
# 位图面再导出（S5.1246 拆出 `sim/obs_tensor_bitmap.py`；对外名不变）
# ======================================================================
from .obs_tensor_bitmap import (  # noqa: E402
    BITMAP_CAPACITY,
    BITMAP_PLANES_DTYPE,
    BITMAP_SCHEMA,
    STAR_CHANNELS,
    BitmapPatch,
    BitmapTensor,
    ObsTensorError,
    bitmap_channels,
    bitmap_tensor,
    shared_conv_forward,
)

# token 特征面导出 dtype 再导出（S5.1377；单源 `sim/obs_encode_schema`）
from .obs_encode_schema import FEAT_DTYPE  # noqa: E402


def reference_forward(
    enc: ObsEncoding, *, d_head: int = 16, seed: int = 0, l2_scale: float = 1.0
) -> dict[str, Any]:
    """最小自注意力前向：token 嵌入 + 几何相对位置偏置 + L2 关系通道偏置。

    只为判据服务（L2 通道开关两档都能跑通前向并给出维度与参数量差）；模型本体
    （表示函数 h 的结构与规模）不在本卡范围。权重由固定 seed 生成 ⇒ 同编码逐值相同。
    """
    from .obs_encode import GEO_CODES, TOKEN_KIND_NAMES, ObsEncodeError
    from .obs_encode_schema import N_REL

    n = enc.n_tokens
    if n == 0:
        raise ObsEncodeError("空 token 表无法前向")
    rng = np.random.default_rng(int(seed))
    f_dim = int(enc.feats.shape[1])
    d_in = f_dim + len(TOKEN_KIND_NAMES)
    x = np.zeros((n, d_in), dtype=np.float64)
    x[:, :f_dim] = enc.feats
    for i, t in enumerate(enc.tokens):
        x[i, f_dim + t.kind] = 1.0
    w_q = rng.normal(0.0, 1.0 / np.sqrt(d_in), size=(d_in, d_head))
    w_k = rng.normal(0.0, 1.0 / np.sqrt(d_in), size=(d_in, d_head))
    w_v = rng.normal(0.0, 1.0 / np.sqrt(d_in), size=(d_in, d_head))
    q, k, v = x @ w_q, x @ w_k, x @ w_v
    scores = q @ k.T / np.sqrt(float(d_head))
    geom_table = rng.normal(0.0, 0.1, size=(GEO_CODES,))
    scores = scores + geom_table[enc.geom_bias]
    l2_params = 0
    w_rel = None
    if enc.rel_counts is not None:
        w_rel = rng.normal(0.0, 1.0, size=(N_REL,))
        scores = scores + float(l2_scale) * np.einsum(
            "ijr,r->ij", enc.rel_counts.astype(np.float64), w_rel
        )
        l2_params = N_REL
    scores = scores - scores.max(axis=1, keepdims=True)
    att = np.exp(scores)
    att = att / att.sum(axis=1, keepdims=True)
    out = att @ v
    return {
        "out": out,
        "out_shape": tuple(int(s) for s in out.shape),
        "attention_shape": tuple(int(s) for s in att.shape),
        "l2_channels": bool(enc.rel_counts is not None),
        "params_total": int(
            w_q.size + w_k.size + w_v.size + geom_table.size + (0 if w_rel is None else w_rel.size)
        ),
        "params_l2_channel": int(l2_params),
        "input_elems": int(enc.dims()["total"]),
        "bias_elems": int(enc.dims()["geom_bias"] + enc.dims()["rel_counts"]),
    }
