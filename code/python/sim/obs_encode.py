"""sim.obs_encode —— 端到端策略的观测编码（S5.1123）：token 表、几何相对位置偏置、L2 关系通道偏置、合成派生标志。

口径锚点（`825/端到端训练计划.md §三`）：表示函数 h 的输入面＝局面 token 化——已拥有物品每件一个
token（盘面与储物箱合并成一段，所在处 A16 两维）、商店每槽一个 token、空对象一位、「全部盘面物品」
一位（宏动作对象，字段同空对象段）、全局一个 token（回合、血量、金币、职业、胜场、tries 与商店账本）；
token 间注意力带几何相对位置偏置与 L2 关系通道偏置，通道可开关（供「含与不含」的收敛消融）。

**唯一公开状态**：本模块只读 raw obs（`sim/obs.py::project_shop_obs` 的产物），不回读引擎内部结构；
对象段 token 与三段动作面**同序同一表**——`sim/action_face.objects(raw)` 是对象表的唯一来源，
`encode()` 复用它并逐条校验（本模块不另造对象序，也不另算掩码）。

**L2 图单源**：`layout/l2_graph.py::layout_l2_graph`（L1 `几何关系图建模口径.md §一·5`）是布局 → L2 图的
唯一设施。本模块不重写边判据：真值 `truth_of_edge`、星格四通道关系 `layout/rel_star.py`、行几何
`layout/row_geom.py`、充能路径 `_charge_paths`、镶嵌宿主 `_embedded_hosts`、卡链
`sim/combat_prepare.card_chain_walk` 全部取自既有单源；增量维护（`L2Cache`）只把配对循环的作用域从
「全部源件」收窄到「受本次行集变化影响的源件」，`sim/test_s51123_obs_encode.py` 逐板与全量建图对拍
（边三元组、结构字段与 `count` 全等）。

**合成派生标志**：`attrs` 在 `locked`／`fusing`／`bonded`／`base` 之外再导出四个派生量
（`cur_recipe`／`recipe_progress`／`ready_to_fuse`／`available_for_crafting`，见 `sim/obs.py`）。
取导出而非反推：bond 图的贪心绑定依赖放置序（`CraftingManager` 的 pending 序），公开状态里不含该历史；
Recombobulator 两件无 CSV 配方却可 `readyToFuse`（`bonded` 非空／自身非他人原料），反推必错。
四键缺任一 → `ObsEncodeError`（真机 raw obs 尚无这四键，缺口登记见
`825/报告/S5.1120-5.1129/S5.1123-观测编码.md`）。

**储物箱边界**：raw obs 的 storage 段全量导出（真机 AIBridge 无条数上限，`AIBridgeTrain.gd:4828-4856`
逐件入段）；旧 16 条截断是旧动作面（sell 段 16 槽）的遗留。截断若在导出侧发生（`storage_obs(limit=…)`），
`meta.storage_total` 与段长度之差即缺口，编码把它记进 `STORAGE_TRUNCATED` 与 `meta`，不静默丢弃。

**两条路径（S5.1157）**：本模块的 `encode()` 是**全量路径**（一次从 raw obs 重建全部段，用作初值与
对拍基准）；逐步增量由 `sim/obs_encode_patch.py::ObsPatch` 按 `FaceDelta` 只重算受影响件，
`sim/obs_encode_incremental.py::ObsEncoder` 是它的对外薄壳。两条路径逐态指纹全等由回归与
`retain/bench_patch.py` 对拍。

**模块边界（S5.1151）**：本模块只留对外入口 `encode`，其余按职责拆出——`obs_encode_schema.py`
（字段表与契约）、`obs_encode_rows.py`（raw obs 取面与账本对账）、`obs_encode_tokens.py`（token 面与
编码产物）、`obs_encode_craft.py`（合成派生面）、`obs_encode_geom.py`（单实例几何与全量建图）、
`obs_encode_l2.py`（L2 图增量维护）、`obs_encode_feats.py`（逐段数值面）、`obs_encode_trade.py`
（交易面与动作面对位判据）、`obs_encode_points.py`（点级特征位）、`obs_encode_patch.py`（增量补丁器）、
`obs_encode_incremental.py`（逐步编码器 `ObsEncoder`）。下列导入即对外契约面：`sim/obs_tensor.py`、
验收档与训练侧按模块属性取用。
"""

from __future__ import annotations

import itertools
from typing import Any, Mapping

import numpy as np

from . import action_face as face
from . import rel_channels as rel_ch
from .obs_encode_craft import _craft_items, craft_options_of, recipe_index, recipe_rows
from .obs_encode_feats import _feats_of_token
from .obs_encode_geom import full_l2_edges, make_rec
from .obs_encode_incremental import ObsEncoder
from .obs_encode_l2 import L2Cache, full_cache
from .obs_encode_points import point_table, point_tables, threshold_of
from .obs_encode_rows import (
    _ledger_of,
    _storage_accounting,
    board_entries,
    board_rows,
    entry_gid,
    rec_key,
    storage_truncation_stats,
)
from .obs_encode_schema import (
    _SEG_IDX,
    BOARD_FIELDS,
    EMPTY_FIELDS,
    FEAT_DIM,
    FEAT_DTYPE,
    FEAT_NAMES,
    GEO_CODES,
    GEO_NONE,
    GLOBAL_FIELDS,
    K_BOARD,
    K_EMPTY,
    K_GLOBAL,
    K_OWNED,
    K_RECIPE,
    K_SHOP,
    K_TRADE_A,
    K_TRADE_B,
    MAX_TOKENS,
    N_BOARD_CELLS,
    N_CLASS,
    N_POINT_SLOTS,
    N_RECIPE_SLOTS,
    N_REL,
    N_RARITY,
    N_RARITY_ODDS,
    REL_CHANNELS,
    N_SHOP_SLOTS,
    OWNED_CAPACITY,
    OWNED_FIELDS,
    PD_MAX_BITS,
    POINT_CLASS_PATH,
    POINT_FEAT_NAMES,
    POINT_FLAG_NAMES,
    POINT_SCHEMA,
    POINT_SLOT_FIELDS,
    POINT_TABLE_PATH,
    RARITY_WORDS,
    RECIPE_CAPACITY,
    RECIPE_FIELDS,
    REL_CHANNELS,
    REL_SCALE,
    REL_SCHEMA,
    SEGMENT_CAPACITY,
    SEGMENT_FEAT_NAMES,
    SEGMENT_FIELDS,
    SEGMENT_SLICE,
    SHOP_FIELDS,
    TOKEN_KIND_NAMES,
    TRADE_A_FEAT_NAMES,
    TRADE_A_FIELDS,
    TRADE_B_FEAT_NAMES,
    TRADE_B_FIELDS,
    TRADE_PARAM_NAMES,
    ObsEncodeError,
    feat_index,
    normalize_attrs,
)
from .obs_encode_tokens import (
    _check_entry_against_object,
    _NO_CRAFT,
    _recipe_token,
    _token_of_object,
    craft_flags_of,
    ObsEncoding,
    Token,
)
from .obs_encode_trade import check_action_face, trade_table, trade_tokens
from .obs_tensor import geom_matrices, reference_forward


# ======================================================================
# 编码主入口（全量路径）
# ======================================================================
def encode(
    raw: Mapping[str, Any],
    *,
    l2_channels: bool = True,
    masks: face.FaceMasks | None = None,
    points: bool = True,
    l2: L2Cache | None = None,
) -> ObsEncoding:
    """raw obs → 模型输入（分段 token 表 + 几何偏置 + L2 通道偏置 + 点级列 + 交易两行）。

    `masks`：给定三段面掩码时逐条校验对象表同源（对象序＝已拥有物品段 token 序）。
    `l2_channels`：L2 关系通道偏置开关（消融两档）。
    `points`：点级列开关（进已拥有物品段的 A13；独立点表另行产出）。
    `l2`：外部维护的 L2 缓存（增量编码器用；缺省按当前行集全量建）。
    """
    from . import lineup_std as LS

    objs = face.objects(raw)
    ledger = _ledger_of(raw)
    storage_acct = _storage_accounting(raw)
    b_entries = board_entries(raw)
    s_entries = list(raw.get("storage") or [])
    sh_entries = list(raw.get("shop") or [])
    owned = LS.owned_entries(raw)
    n_owned_total = len(owned)
    held = owned[: int(OWNED_CAPACITY)]
    n_folded = n_owned_total - len(held)
    n_owned = len(held)
    craft_items = _craft_items(raw)

    cache = l2 if l2 is not None else full_cache(raw)
    trade = trade_table(raw)
    pts = point_table(raw, cache=cache) if points else None
    blocks: dict[int, tuple] = {}
    if pts is not None:
        for tok_i, group in itertools.groupby(
            zip(pts.tokens, pts.rows), key=lambda p: int(p[0])
        ):
            blocks[int(tok_i)] = tuple(row for _t, row in group)

    tokens: list[Token] = []
    for i, item in enumerate(held):
        obj = objs[i]
        entry = item.entry
        _check_entry_against_object(entry, obj)
        tokens.append(_token_of_object(obj, entry, ledger))
    for slot, e in enumerate(sh_entries):
        tokens.append(_token_of_object(objs[n_owned_total + slot], e, ledger))
    tokens.append(_token_of_object(objs[n_owned_total + len(sh_entries)], None, ledger))
    tokens.append(_token_of_object(objs[n_owned_total + len(sh_entries) + 1], None, ledger))
    tokens.extend(trade_tokens(trade))
    recipe_stats: dict[str, int] = {}
    recipes = recipe_rows(raw, craft_items, stats=recipe_stats)
    tokens.extend(_recipe_token(row) for row in recipes)
    tokens.append(
        Token(
            kind=K_GLOBAL,
            where=face.WHERE_NONE,
            name="global",
            gid=-1,
            instance_id=0,
            x=-1,
            y=-1,
            rot=-1,
            cells=(),
            attrs=(),
            craft=_NO_CRAFT,
        )
    )
    n_obj = n_owned_total + len(sh_entries) + 2
    n_tokens = len(tokens)

    edges: tuple[L2Edge, ...] = ()
    rel_counts = None
    rel_records: tuple[dict, ...] = ()
    rel_ledger: dict[str, Any] = {}
    if l2_channels:
        skipped: dict[str, int] = {}
        edges = rel_ch.all_edges(raw, cache, tokens, recipes, skipped=skipped)
        overflow: dict[str, int] = {}
        rel_counts = rel_ch.rel_tensor(edges, n_tokens, overflow=overflow)
        rel_ledger = rel_ch.channel_ledger(
            edges, undecided=cache.rel_undecided, overflow=overflow
        )
        rel_ledger["undecided_n"] = int(cache.rel_undecided_n)
        rel_ledger["craft_folded"] = int(skipped.get("craft_folded", 0))
        rel_records = rel_ch.rel_records(edges, [t.instance_id for t in tokens])
    shop_start = n_owned
    feat_rows = [
        _feats_of_token(
            t,
            raw,
            ledger,
            (i - shop_start) if t.kind == K_SHOP else 0,
            points=blocks.get(i, ()),
            n_folded=n_folded,
            trade=trade,
        )
        for i, t in enumerate(tokens)
    ]
    feats = np.stack(feat_rows).astype(FEAT_DTYPE)
    geom_bias, geom_adj = geom_matrices(tokens)
    seg_counts = tuple(sum(1 for t in tokens if t.kind == k) for k in range(len(TOKEN_KIND_NAMES)))
    n_owned_board = sum(1 for t in tokens if t.on_board)
    meta: dict[str, Any] = {
        "schema": "bpb.obs.encode.v4",
        "l2_channels": bool(l2_channels),
        "rel_schema": REL_SCHEMA,
        "rel_channels": REL_CHANNELS,
        "rel_scale": int(REL_SCALE),
        "n_tokens": n_tokens,
        "n_objects": n_obj,
        "n_owned": n_owned_total,
        "n_owned_tokens": n_owned,
        "n_owned_board": int(n_owned_board),
        "n_owned_storage": int(seg_counts[K_OWNED] - n_owned_board),
        "n_shop": len(sh_entries),
        "n_trade": 2,
        "n_recipe": int(seg_counts[K_RECIPE]),
        "recipe_candidates": int(recipe_stats.get("candidates", 0)),
        "n_global": seg_counts[K_GLOBAL],
        "n_folded": int(n_folded),
        "segments": {
            TOKEN_KIND_NAMES[k]: {
                "capacity": int(SEGMENT_CAPACITY[k]),
                "count": int(seg_counts[k]),
                "feat_slice": list(SEGMENT_SLICE[k]),
                "feat_dim": len(SEGMENT_FEAT_NAMES[k]),
            }
            for k in range(len(TOKEN_KIND_NAMES))
        },
        "overflow": {
            TOKEN_KIND_NAMES[k]: max(0, int(seg_counts[k]) - int(SEGMENT_CAPACITY[k]))
            for k in range(len(TOKEN_KIND_NAMES))
        }
        | {
            TOKEN_KIND_NAMES[K_OWNED]: int(n_folded),
            TOKEN_KIND_NAMES[K_RECIPE]: max(
                0, int(recipe_stats.get("candidates", 0)) - int(seg_counts[K_RECIPE])
            ),
        },
        "feat_dim": len(FEAT_NAMES),
        "geom_codes": GEO_CODES,
        "n_rel_edges": len(edges),
        "rel_ledger": rel_ledger if l2_channels else None,
        "ledger_missing": ("subclass", "level"),
        "seq": int(raw.get("seq", -1) or -1),
        "trade_active": trade.active,
        "storage_policy": (
            "full"
            if not storage_acct["storage_truncated"]
            else "truncate@%d" % storage_acct["storage_exported"]
        ),
    }
    meta.update(storage_acct)
    if masks is not None:
        check_action_face(tokens, masks, n_owned=n_owned_total, n_held=n_owned, n_shop=len(sh_entries))
        meta["action_face_checked"] = True
    if pts is not None:
        meta["points"] = dict(pts.ledger)
        meta["point_rows"] = int(pts.n_rows)
    return ObsEncoding(
        tokens=tuple(tokens),
        kind=np.array([t.kind for t in tokens], dtype=np.int16),
        gid=np.array([t.gid for t in tokens], dtype=np.int32),
        instance_id=np.array([t.instance_id for t in tokens], dtype=np.int64),
        feats=feats,
        feat_names=FEAT_NAMES,
        geom_bias=geom_bias,
        geom_adj=geom_adj,
        rel_counts=rel_counts,
        rel_edges=edges,
        rel_records=rel_records,
        rel_ledger=rel_ledger,
        ledger=ledger,
        meta=meta,
        points=pts,
        trade=trade,
    )
