"""sim.rel_channels —— 关系面通道张量（`bpb.obs.rel.v1`，S5.1180）。

单源面：实例级关系记录 → 模型输入的 `[N, N, 19]` 关系张量与结构面记录行。
通道表＝`sim/obs_encode_schema.REL_CHANNELS`（口径 `825/权威/盘面解析面.md §三`）。

**取值面与结构面分开**（同篇 §二）：取值面只放通道数值；空格的值面通道名、镶嵌的
`socket_index`、充能接收的 `via` 等结构字段进记录行（`rel_records`），不进张量。

**逐列语义**（`REL_VALUE_KIND`／`REL_AGG` 同序）：

| 列 | 取值 | 聚合 |
|---|---|---|
| 1–4 星格四通道 | 命中格数（重复格不去重） | 累加 |
| 5 空格 | 落在接收背包空格上的格数 | 累加 |
| 6 背包内容物 | 存在位 1 | 取位 |
| 7–11 镶嵌 | 存在位 ＋ `GemMode` 四值 one-hot | 取位 |
| 12–13 卡链 | 存在位 ＋ `rank / max_rank` 定点 | 取位／取大 |
| 14 全盘作用 | 存在位 1 | 取位 |
| 15–16 合成绑定 | 存在位 ＋ `已绑 / 配方料数` 定点 | 取位／取大 |
| 17–18 充能弹道 | 命中格数累加 ＋ `步 / (路径格数−1)` 定点 | 累加／取小（首达） |
| 19 充能接收 | 存在位 1 | 取位 |
| 20 交易要约 | 存在位 1（结构面给 `trade_b` 行 token 位次） | 取位 |

归一面按 `REL_SCALE`（1000）定点成整数，模型侧除以该常数；定点只做一次整数舍入
（四舍五入），不引入浮点。

**新增两路关系的出边**（本模块 `extra_edges`）：决策态关系里不属于行几何的两类——
合成绑定（判据 `curRecipe`／`bondedIngredients`，进 `attrs` 的 `cur_recipe`／
`recipe_progress`／`bonded`）与全盘作用（判据 `canAffect_global`，走
`layout/rel_global.py` 的谓词引擎）。两类的源数据都在 raw obs 的逐件 `attrs` 上，
故不进 `L2Cache`（该缓存只由行几何驱动），由本模块按 raw＋缓存现算。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from layout import rel_global as RG
from layout.rel_charge_recv import MappingChargeBoard
from layout.rel_embed import GEM_MODE_ARMOR, GEM_MODE_INACTIVE, GEM_MODE_INVENTORY, GEM_MODE_WEAPON

from .obs_encode_schema import (
    N_REL,
    REL_CHANNELS,
    REL_INDEX,
    REL_MAX,
    REL_SCALE,
    ObsEncodeError,
)
from .obs_encode_tokens import L2Edge

#: 边类 → 归属源（`L2Cache` 行几何面／raw 属性面／交易面／配方面）
KIND_BOND = "bond"
KIND_GLOBAL = RG.GLOBAL_CHANNEL
KIND_TRADE = "trade_offer"
KIND_CRAFT_BASE = "craft_base"
KIND_CRAFT_ACTIVE = "craft_active"
KIND_CRAFT_INGREDIENT = "craft_ingredient"
KIND_CRAFT_BOUND = "craft_bound"

#: 逐列取值种类（`count` 格数或条数／`flag` 存在位与 one-hot／`norm` 定点归一）
REL_VALUE_KIND: tuple[str, ...] = (
    "count",
    "count",
    "count",
    "count",  # 1–4 星格
    "count",  # 5 空格
    "flag",  # 6 内容物
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",  # 7–11 镶嵌
    "flag",
    "norm",  # 12–13 卡链
    "flag",  # 14 全盘作用
    "flag",
    "norm",  # 15–16 合成绑定
    "count",
    "norm",  # 17–18 充能弹道
    "flag",  # 19 充能接收
    "flag",  # 20 交易要约
    "flag",  # 21 配方参与（基底角色）
    "flag",  # 22 配方参与（原料角色）
    "flag",  # 23 配方激活
    "flag",  # 24 配方到位
)

#: 同一 (源, 目标) 多记录时的聚合：`sum` 累加／`flag` 取位／`max` 取大／`min` 取小
REL_AGG: tuple[str, ...] = (
    "sum",
    "sum",
    "sum",
    "sum",
    "sum",
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",
    "max",
    "flag",
    "flag",
    "max",
    "sum",
    "min",
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",
    "flag",
)

#: 记录五段的 `phase` 取值（`摆放时`／`prepare`／`战斗期`；同篇 §二）
_PHASE_BY_KIND: Mapping[str, str] = {
    "primary": "摆放时",
    "secondary": "摆放时",
    "tertiary": "摆放时",
    "lightning": "摆放时",
    "empty_space": "摆放时",
    "embedded": "摆放时",
    "card_chain": "摆放时",
    KIND_BOND: "摆放时",
    "AffectsInside": "prepare",
    KIND_GLOBAL: "prepare",
    "charge_step": "战斗期",
    "charge_received": "战斗期",
    KIND_TRADE: "摆放时",
    KIND_CRAFT_BASE: "摆放时",
    KIND_CRAFT_ACTIVE: "摆放时",
    KIND_CRAFT_INGREDIENT: "摆放时",
    KIND_CRAFT_BOUND: "摆放时",
}

#: 星格四通道 kind → 列名
_STAR_COLUMN: Mapping[str, str] = {
    "primary": "star_primary",
    "secondary": "star_secondary",
    "tertiary": "star_tertiary",
    "lightning": "star_lightning",
}

#: `GemMode` 四值 → 列名
_GEM_COLUMN: Mapping[str, str] = {
    GEM_MODE_WEAPON: "embed_weapon",
    GEM_MODE_ARMOR: "embed_armor",
    GEM_MODE_INVENTORY: "embed_inventory",
    GEM_MODE_INACTIVE: "embed_inactive",
}


def _l2():
    from layout import l2_graph

    return l2_graph


def _norm(value: int, denom: int) -> int:
    """定点归一（四舍五入；分母 ≤ 0 视为 0）。"""
    d = int(denom)
    if d <= 0:
        return 0
    return int((REL_SCALE * int(value) * 2 + d) // (2 * d))


def channel_values(edge: L2Edge) -> tuple[tuple[str, int], ...]:
    """一条实例级关系记录 → `[(列名, 取值), …]`（结构字段不进本函数）。"""
    L = _l2()
    kind = str(edge.kind)
    if kind in _STAR_COLUMN:
        return ((_STAR_COLUMN[kind], int(edge.count)),)
    if kind == L.LAYOUT_INSIDE:
        return (("inside", 1),)
    if kind == L.LAYOUT_EMBEDDED:
        mode = str(edge.gem_mode)
        col = _GEM_COLUMN.get(mode)
        if col is None:
            raise ObsEncodeError(
                "镶嵌边宝石模式不在 `GemMode` 四值内：%r（源 %d）" % (mode, int(edge.src))
            )
        return (("embed_present", 1), (col, 1))
    if kind == L.LAYOUT_EMPTY_SPACE:
        return (("empty_space", int(edge.count)),)
    if kind == L.LAYOUT_CARD_CHAIN:
        span = int(edge.scale)
        if span <= 0:
            raise ObsEncodeError("卡链边缺链长（src=%d）——链位归一不可定" % (int(edge.src),))
        return (
            ("card_chain_present", 1),
            ("card_chain_rank", _norm(int(edge.rank), span - 1)),
        )
    if kind == KIND_GLOBAL:
        return (("global_affect", 1),)
    if kind == KIND_BOND:
        denom = int(edge.scale)
        if denom <= 0:
            # 无配方的 bonded（料数 0）：进度不可定，只记存在位
            return (("bond_present", 1),)
        return (("bond_present", 1), ("bond_progress", _norm(int(edge.count), denom)))
    if kind == L.LAYOUT_CHARGE_STEP:
        span = int(edge.scale)
        if span <= 0:
            raise ObsEncodeError(
                "充能弹道边缺路径格数（src=%d）——步号归一不可定" % (int(edge.src),)
            )
        return (
            ("charge_path", int(edge.count)),
            ("charge_step", _norm(int(edge.step), span - 1)),
        )
    if kind == L.LAYOUT_CHARGE_RECV:
        return (("charge_recv", 1),)
    if kind == KIND_TRADE:
        return (("trade_offer", 1),)
    if kind == KIND_CRAFT_BASE:
        return (("craft_base", 1),)
    if kind == KIND_CRAFT_ACTIVE:
        return (("craft_active", 1),)
    if kind == KIND_CRAFT_INGREDIENT:
        return (("craft_ingredient", 1),)
    if kind == KIND_CRAFT_BOUND:
        return (("craft_bound", 1),)
    raise ObsEncodeError("关系边类未登记到通道表：%r" % (kind,))


# ======================================================================
# 张量装配
# ======================================================================
def _accumulate(out: np.ndarray, src: int, dst: int, col: int, value: int) -> int:
    """按该列聚合规则写入一格；返回溢出条数（计数列超 `REL_MAX`）。"""
    op = REL_AGG[col]
    cur = int(out[src, dst, col])
    v = int(value)
    if op == "sum":
        new = cur + v
        overflow = 1 if new > REL_MAX else 0
        out[src, dst, col] = min(new, REL_MAX)
        return overflow
    if op == "flag":
        out[src, dst, col] = 1
        return 0
    if op == "max":
        if v > cur:
            out[src, dst, col] = v
        return 0
    if op == "min":
        if cur == 0 or v < cur:
            out[src, dst, col] = v
        return 0
    raise ObsEncodeError("通道聚合规则未登记：%r（列 %d）" % (op, col))


def rel_tensor(
    edges: Sequence[L2Edge], n_tokens: int, *, overflow: Mapping[str, int] | None = None
) -> np.ndarray:
    """边表 → `(N, N, N_REL)` 关系张量（`int16`；超界计数累到 `overflow` 映射）。"""
    out = np.zeros((int(n_tokens), int(n_tokens), N_REL), dtype=np.int16)
    for edge in edges:
        s, d = int(edge.src), int(edge.dst)
        if not (0 <= s < n_tokens and 0 <= d < n_tokens):
            raise ObsEncodeError("关系边端点越界：%d→%d（token 数 %d）" % (s, d, n_tokens))
        for col_name, value in channel_values(edge):
            col = REL_INDEX[col_name]
            hit = _accumulate(out, s, d, col, value)
            if hit and overflow is not None:
                key = str(col_name)
                overflow[key] = int(overflow.get(key, 0)) + int(hit)  # type: ignore[index]
    return out


def rel_rows(
    edges: Sequence[L2Edge],
    n_tokens: int,
    rows: Sequence[int],
    *,
    overflow: Mapping[str, int] | None = None,
) -> np.ndarray:
    """只算给定源行（增量路径的子集）→ `(len(rows), N, N_REL)`。"""
    want = {int(r): i for i, r in enumerate(rows)}
    out = np.zeros((len(want), int(n_tokens), N_REL), dtype=np.int16)
    for edge in edges:
        row = want.get(int(edge.src))
        if row is None:
            continue
        d = int(edge.dst)
        if not (0 <= d < n_tokens):
            raise ObsEncodeError(
                "关系边端点越界：%d→%d（token 数 %d）" % (int(edge.src), d, n_tokens)
            )
        for col_name, value in channel_values(edge):
            col = REL_INDEX[col_name]
            hit = _accumulate(out, row, d, col, value)
            if hit and overflow is not None:
                key = str(col_name)
                overflow[key] = int(overflow.get(key, 0)) + int(hit)  # type: ignore[index]
    return out


# ======================================================================
# 结构面记录行（五段 ＋ 逐通道结构字段）
# ======================================================================
def rel_records(edges: Sequence[L2Edge], instance_ids: Sequence[int]) -> tuple[dict[str, Any], ...]:
    """边表 → 五段记录行（`825/权威/盘面解析面.md §二`）。

    `instance_ids[token]` 给实例号；记录里 `dst_instance = 0` 表示「空格面」（无目标件的
    空格关系不落记录：空格关系的目标恒为接收背包实例，逐格集合由几何面可复算）。
    结构字段按通道另挂：`channel`（空格值面通道名／充能接收的 `via`）、`socket_index`、
    `step`、`rank`、`gem_mode`、`delivery`、`scale`（归一分母）。
    """
    out: list[dict[str, Any]] = []
    for edge in edges:
        kind = str(edge.kind)
        phase = _PHASE_BY_KIND.get(kind)
        if phase is None:
            raise ObsEncodeError("关系边类无 phase 登记：%r" % (kind,))
        s, d = int(edge.src), int(edge.dst)
        doc: dict[str, Any] = {
            "src_instance": int(instance_ids[s]),
            "channel": str(kind),
            "dst_instance": int(instance_ids[d]),
            "count": int(edge.count),
            "phase": phase,
        }
        if kind == _l2().LAYOUT_EMPTY_SPACE:
            doc["value_channel"] = str(edge.channel)
        if kind == _l2().LAYOUT_EMBEDDED:
            doc["gem_mode"] = str(edge.gem_mode)
            doc["socket_index"] = int(edge.socket_index)
        if kind == _l2().LAYOUT_CHARGE_STEP:
            doc["step"] = int(edge.step)
        if kind == _l2().LAYOUT_CHARGE_RECV:
            doc["via"] = str(edge.channel)
        if kind == _l2().LAYOUT_CARD_CHAIN:
            doc["rank"] = int(edge.rank)
        if kind == _l2().LAYOUT_INSIDE:
            doc["delivery"] = str(edge.delivery)
        if kind == KIND_TRADE:
            doc["trade_token"] = int(edge.dst)
        if kind in (
            KIND_CRAFT_BASE,
            KIND_CRAFT_ACTIVE,
            KIND_CRAFT_INGREDIENT,
            KIND_CRAFT_BOUND,
        ):
            doc["recipe_token"] = int(edge.dst)
        if int(edge.scale) > 0:
            doc["scale"] = int(edge.scale)
        doc["columns"] = [name for name, _v in channel_values(edge)]
        out.append(doc)
    out.sort(
        key=lambda r: (
            int(r["src_instance"]),
            REL_CHANNELS.index(str(r["columns"][0])),
            int(r["dst_instance"]),
            int(r.get("step", -1)),
            int(r.get("rank", -1)),
            int(r.get("socket_index", -1)),
        )
    )
    return tuple(out)


def channel_ledger(
    edges: Sequence[L2Edge],
    *,
    undecided: Mapping[str, int] | None = None,
    overflow: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """关系面账本：边数、逐通道边数、归一通道的取值分布面、未决与溢出计数。"""
    per_kind: dict[str, int] = {}
    per_channel: dict[str, int] = {name: 0 for name in REL_CHANNELS}
    bond_no_recipe = 0
    for edge in edges:
        per_kind[str(edge.kind)] = per_kind.get(str(edge.kind), 0) + 1
        if str(edge.kind) == KIND_BOND and int(edge.scale) <= 0:
            bond_no_recipe += 1
        for col_name, _value in channel_values(edge):
            per_channel[col_name] += 1
    return {
        "schema": "bpb.obs.rel.ledger.v1",
        "edges": int(len(edges)),
        "edges_by_kind": per_kind,
        "edges_by_channel": per_channel,
        "bond_no_recipe": int(bond_no_recipe),
        "undecided": dict(undecided or {}),
        "overflow": dict(overflow or {}),
    }


# ======================================================================
# 决策态里不属于行几何的两路出边（合成绑定／全盘作用）
# ======================================================================
def extra_edges(raw: Mapping[str, Any], cache: Any) -> tuple[L2Edge, ...]:
    """raw 属性面 → 合成绑定与全盘作用出边（端点 = 缓存实例键）。

    合成绑定：`attrs.cur_recipe` 非空件的每个 `attrs.bonded` 配料出记录，`count`＝已绑
    料数、`scale`＝配方料数（`recipe_progress` 的第二项）。
    全盘作用：`layout/rel_global.global_edges_of` 判 T 的对；未决（U）计数与首因进
    `cache.rel_undecided` 账本。
    """
    from .obs_encode_rows import board_entries, rec_key

    L = _l2()
    board = cache.star_board
    truth = cache.truth
    keys = {rec_key(e) for e in board_entries(raw)}
    entries = {rec_key(e): e for e in board_entries(raw)}
    out: list[L2Edge] = []
    # ---- 合成绑定 ----
    for key in sorted(keys):
        entry = entries[key]
        attrs = entry.get("attrs") or {}
        bonded = attrs.get("bonded") or ()
        if not bonded:
            continue
        prog = attrs.get("recipe_progress") or (0, 0)
        num, den = int(prog[0]), int(prog[1])
        for iid in bonded:
            dst = "i%d" % int(iid)
            if dst not in keys:
                raise ObsEncodeError("合成绑定的配料实例 %s 不在盘面条目内（源 %s）" % (dst, key))
            # 无配方件的 bonded 非空（Recombobulator 一类）：料数为 0，进度归一列留 0
            # （`Recipe.getProgress` 无从取值），只记存在位；条数进 `channel_ledger`
            # 的 `bond_no_recipe`。
            out.append(L2Edge(src=key, dst=dst, count=int(num), kind=KIND_BOND, scale=int(den)))
    # ---- 全盘作用 ----
    why: dict[str, int] = {}
    diag: dict[str, Any] = {"global_undecided": 0}
    for key in sorted(keys):
        for dst in RG.global_edges_of(board, key, truth, diag=diag, why=why):
            out.append(L2Edge(src=key, dst=dst, count=1, kind=KIND_GLOBAL))
    cache.note_undecided(why, int(diag["global_undecided"]))
    return tuple(out)


def craft_edges(
    raw: Mapping[str, Any],
    tokens: Sequence[Any],
    recipes: Sequence[Any] | None = None,
    *,
    skipped: dict[str, int] | None = None,
) -> tuple[L2Edge, ...]:
    """配方 token 段的三类关系边（v12）：参与（基底／原料角色）、激活、到位。

    端点：源＝已拥有物品 token（基底／原料／已绑料件）或商店槽 token（原料参与），
    目标＝配方 token。折叠件（超已拥有物品容量、无 token 行）的关系无法落边，计入
    `skipped["craft_folded"]` 后跳过（账本可见，不静默）。
    """
    from .obs_encode_craft import recipe_rows
    from .obs_encode_schema import K_OWNED, K_RECIPE, K_SHOP

    rows = recipe_rows(raw) if recipes is None else recipes
    if not rows:
        return ()
    by_key = {
        "i%d" % int(t.instance_id): i for i, t in enumerate(tokens) if int(t.kind) == int(K_OWNED)
    }
    recipe_pos = {
        int(t.recipe_id): i for i, t in enumerate(tokens) if int(t.kind) == int(K_RECIPE)
    }
    shop_pos = [i for i, t in enumerate(tokens) if int(t.kind) == int(K_SHOP)]
    out: list[L2Edge] = []

    def _emit(src_key: str, dst: int, kind: str) -> None:
        src = by_key.get(str(src_key))
        if src is None:
            if skipped is not None:
                skipped["craft_folded"] = int(skipped.get("craft_folded", 0)) + 1
            return
        out.append(L2Edge(src=int(src), dst=int(dst), count=1, kind=kind))

    for row in rows:
        dst = recipe_pos.get(int(row.recipe_index))
        if dst is None:
            continue
        for key in row.base_keys:
            _emit(key, dst, KIND_CRAFT_BASE)
        for key in row.active_keys:
            _emit(key, dst, KIND_CRAFT_ACTIVE)
        for key in row.ingredient_keys:
            _emit(key, dst, KIND_CRAFT_INGREDIENT)
        for key in row.bound_keys:
            _emit(key, dst, KIND_CRAFT_BOUND)
        for slot in row.shop_slots:
            if 0 <= int(slot) < len(shop_pos):
                out.append(
                    L2Edge(src=int(shop_pos[int(slot)]), dst=int(dst), count=1,
                           kind=KIND_CRAFT_INGREDIENT)
                )
    return tuple(out)


# ======================================================================
# 全部关系记录（编码与补丁两条路径的唯一装配口）
# ======================================================================
def all_edges(
    raw: Mapping[str, Any],
    cache: Any,
    tokens: Sequence[Any],
    recipes: Sequence[Any] | None = None,
    *,
    skipped: dict[str, int] | None = None,
) -> tuple[L2Edge, ...]:
    """raw ＋ 缓存 ＋ token 表 → 全部关系记录（token 端点）。

    四路来源：行几何面（`L2Cache.key_edges`，星格／空格／内容物／镶嵌／卡链／充能两路）、
    raw 属性面（合成绑定／全盘作用，`extra_edges`）、交易面（`KIND_TRADE`：类匹配的
    已拥有物品实例 → `trade_b` 行，判据同 `sim/trade.py::matches`＝在位且描述符相等）、
    配方面（`craft_edges`：物品 → 配方 token 的参与／激活／到位）。
    """
    from .obs_encode_geom import cache_edges_as_tokens, key_edges_as_tokens
    from .obs_encode_schema import K_OWNED, K_TRADE_B
    from .obs_encode_trade import wanted_gid

    out: list[L2Edge] = list(cache_edges_as_tokens(cache, raw))
    out.extend(key_edges_as_tokens(extra_edges(raw, cache), raw))
    trade_b = None
    for i, tok in enumerate(tokens):
        if int(tok.kind) == int(K_TRADE_B):
            trade_b = i
    gid_want = int(wanted_gid(raw))
    if trade_b is not None and gid_want >= 0:
        for i, tok in enumerate(tokens):
            if int(tok.kind) == int(K_OWNED) and int(tok.gid) == gid_want:
                out.append(L2Edge(src=i, dst=trade_b, count=1, kind=KIND_TRADE))
    out.extend(craft_edges(raw, tokens, recipes, skipped=skipped))
    out.sort(key=L2Edge.sort_key)
    return tuple(out)


__all__ = [
    "KIND_BOND",
    "KIND_CRAFT_ACTIVE",
    "KIND_CRAFT_BASE",
    "KIND_CRAFT_BOUND",
    "KIND_CRAFT_INGREDIENT",
    "KIND_GLOBAL",
    "KIND_TRADE",
    "REL_AGG",
    "REL_VALUE_KIND",
    "all_edges",
    "channel_ledger",
    "channel_values",
    "craft_edges",
    "extra_edges",
    "rel_records",
    "rel_rows",
    "rel_tensor",
]
