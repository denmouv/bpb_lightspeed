# -*- coding: utf-8 -*-
"""S5.516 摆放器阶段 2a：评分驱动目标图生成 v0（IR v4 图词汇表加权关系挖掘）。

定位（设计：`825/设计-摆放器学习-v1.md` §四 / `825/设计-摆放器图落地-v1.md`
§3.0–3.1）：物品集 S + 上下文 c 固定（**节点=物品，不做自由子图挖掘——退箱只
作落地层最后手段**），在关系面上最大化

    max Σθ(件) + Σφ(边/星格覆盖) + ΣI(元对)

其中 Σθ（bodies）与 body_body 元对在 S 固定时是常数；真正的搜索面 =
**边集合**（primary/secondary/tertiary/lightning 的星格覆盖关系）与由其激活的
body_edge/edge_edge 元对。输出 **K 个多样候选目标图**（贪心 + 随机抖动 +
结构扰动），供落地层（`layout/land_v1.py`）转几何。

口径（与评测面一致，出处见 `825/报告/S5.510-5.519/S5.512-测量面刷新.md`）：

* θ = `825/work/eval/s5497/bodies509/bodies_table.jsonl`（510 行，acting 面）；
* φ = `825/work/eval/s5491/a_tier/edges_table.jsonl`（1,743 行；kind ∈
  primary/secondary/tertiary/lightning）——按 (src_gid, dst_gid, kind) 直连；
* I = `825/work/eval/s5497/meta509/meta_pairs_table.jsonl`（460 行；族
  body_body / body_edge / edge_edge）。
* **表外项分档登记，不静默**：物品不在 θ 表 / 边不在 φ 表 / 元对元素不全 →
  逐条记入 `registrations`（计数 + 明细样本），候选价值按「仅表内项」计。
* 边价值口径 = 单条边的多重集计数（与 `eval/s5510/s5510_lib.board_feats` 的
  Σφ 同口径：逐 `enumerate_edges` 命中行累加）。元对价值只在**元素齐备**时计
  （body_body：两 body 在 S；body_edge：body 在 S ∧ 边被选中；edge_edge：两条
  边都被选中）——`meta_potential` 是候选选择时的边际参考，落地后按实际盘面重算。

星格覆盖面（关系可落地性）：主星 `item.star_cells`（sv 权威，含旋转）+ 次级/
三级星（`layout.item_master.stars_secondary/tertiary`）+ 动态 affected 扩展格
（`layout.row_geom.dynamic_affected_offsets`，S5.195）+ 闪电格
（`layout.row_geom.LIGHTNING_CELLS`，S5.204，按 rot 旋转）。Acorn Ace 受影扩展
（S5.222，整侧激活）不在 v0 生成面内 —— 登记为 `acorn_extension` 受限项。

环排除（S5.578，用户 2026-10-05 裁决 B「边 + θ」）：Magic Ring(505) /
Superior Ring(506) 排除出评分/压缩图——生成面（`_wish_star`/`_wish_new`）与
评分面（`v2_api.score_rows`）均过滤环相关边（`RING_GIDS`；source/dst 任一），
且环本体 θ 不计（节点级登记 `n_theta_excluded`）；φ 表 222 行保留 +
`excluded="ring"` 标记（`load_tables` 双向硬校验）。IR/学习图（`sim/layout_ir`）
不动；board/deck 维持现状。

依赖：`score_v1`（Item/旋转）、`item_master`（次级/三级星）、`sim.board_parse`
（动态格/闪电格；只读）。落地/评测面不依赖本模块以外的新机制。
"""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Sequence

import score_v1 as sv

ROOT = os.environ.get("BPB_ROOT", "D:/denmouv/backpack")
BODIES_TBL = os.path.join(ROOT, "825", "work", "eval", "s5497", "bodies509",
                          "bodies_table.jsonl")
EDGES_TBL = os.path.join(ROOT, "825", "work", "eval", "s5491", "a_tier",
                         "edges_table.jsonl")
META_TBL = os.path.join(ROOT, "825", "work", "eval", "s5497", "meta509",
                        "meta_pairs_table.jsonl")
#: 类键表（S5.579 合并边；生产默认装载在 `v2_api.load_tables`——`load_tables`
#: 本函数缺省仍 classes=None，直接调用方（大量单测）不受影响）。
CLASSES_TBL = os.path.join(ROOT, "825", "work", "eval", "s5491", "a_tier",
                           "edges_class.jsonl")

SCHEMA = "bpb.layout_gen.v1"
#: 星格类（4 类；`greedy_v2.KINDS` 等求解器面引用此常量——结构类接线在 L4，
#: L3 批不动）。
STAR_KINDS = ("primary", "secondary", "tertiary", "lightning")
REL_KINDS = STAR_KINDS
#: 结构键 kind（S5.547 L3；schema 单一源 = `sim.edge_lab.STRUCT_FIELDS`，
#: 值同名常量由单测核对）。
CONTAINS_KIND = "contains"
EMBEDDED_KIND = "embedded"
CARD_CHAIN_KIND = "card_chain"
CHARGE_STEP_KIND = "charge_step"
#: 四新类（目标生成实现语义：contains=容器格包含；embedded=精确结构键
#: (socket_index, gem_mode)；card_chain=链位 rank；charge_step=(path, step)）。
NEW_KINDS = (CONTAINS_KIND, EMBEDDED_KIND, CARD_CHAIN_KIND, CHARGE_STEP_KIND)
#: 结构类 = 键含结构字段（精确键查询；不得三元组静默命中）。
STRUCT_REL_KINDS = (EMBEDDED_KIND, CARD_CHAIN_KIND, CHARGE_STEP_KIND)
#: 目标生成 8 类（`build_wishlist`/`generate_targets` **缺省**；L4b S5.547 起
#: 求解器实现语义 8 类已接线 → 默认生成 8 类目标；4 类对照 = 显式
#: `kinds=STAR_KINDS`（REL_KINDS 为其别名））。
GEN_KINDS = STAR_KINDS + NEW_KINDS
#: 真值门口径登记（L3；contains 门 S5.575 接入）：星格类走 `star_truth` 谓词表
#: （F → 剔除）；`contains` 走**交付面门**（`sim.delivery` possible 口径，
#: `contains_delivery`）；其余三新类**显式无门控**（无表——不静默套用星格表）。
TRUTH_GATE = {k: ("star_char" if k in STAR_KINDS
                  else ("contains_delivery" if k == CONTAINS_KIND
                        else "none"))
              for k in GEN_KINDS}
#: 戒指排除（S5.578；用户 2026-10-05 裁决 B「边 + θ」）：Magic Ring(505) /
#: Superior Ring(506) **排除出评分/压缩图**——生成/评分双面过滤环相关边
#: （环为 src 或 dst；S5.577 核定 ring-src=0），且环本体 θ 同步排除（节点级）；
#: φ 表内 222 行**保留** + `excluded="ring"` 标记（`load_tables` 硬校验——
#: 删行会经 tier 估计回填注入假优势，S5.577 §1.4 实证）；IR/学习图不动。
RING_GIDS = (505, 506)
RING_EXCLUDED = "ring"
BOARD = (7, 9)          # (rows, cols) —— 与 layout.cpsat_v1/greedy_v1 同口径
#: 消费出口软收缩（S5.616；用户 2026-10-11 裁决「表侧·软收缩」）：后验均值
#: 收缩 `v' = v·τ²/(τ²+se²)`（**保符号、不归零**），落点=**装载出口**（本模块
#: `load_tables`）——φ/类键两表统一；θ 生产档 = 收缩到**表均值 μ**
#: （`v' = μ+(v−μ)·τ²/(τ²+se²)`；S5.616 duel 门选型）。I/元对**不收缩**
#: （负=协同非违反）。表文件保留全量测量值（含噪声），收缩只作用于消费面；
#: 表统计量（`phi_kind_median`/`dst_theta_median` 估计锚）保持**原始实测面**
#: 不变（锚不是逐键值）。
#:
#: τ² = 逐表经验贝叶斯估计 `max(TAU2_FLOOR, Var(v) − mean(se²))`
#: （`var` 口径 = ddof `SHRINK_VAR_DDOF`=0 的总体方差；不跨表合并）；
#: `TAU2_FLOOR` = 退化保护（生产三表 τ²_raw 均 > floor，未触发；触发情形
#: 在 `tables["shrink"]` 读数显式登记 `floor_applied`/`degenerate`）。
SHRINK_MODE = "soft_posterior_mean"
SHRINK_VAR_DDOF = 0
TAU2_FLOOR = 1e-6
#: θ 装载出口目标（生产档 = 后验均值收缩到**表均值 μ**——S5.616 duel 门
#: 名义选型，读数见报告 §二；零档（同 φ/类键：收缩到 0）为实验变体
#: `runtime/variants/soft_a`，不在生产树，无生产开关）。
SHRINK_THETA_TARGET = "mean"


def shrink_kappa(se: float, tau2: float) -> float:
    """收缩系数 κ = τ²/(τ²+se²)：`se=0` → 1.0（原值）；τ²>0 → κ ∈ (0, 1]。"""
    t2 = float(tau2)
    s = float(se)
    den = t2 + s * s
    return t2 / den if den > 0.0 else 1.0


def soft_shrink(value: float, se: float, tau2: float) -> float:
    """后验均值软收缩到 0：`v·τ²/(τ²+se²)`（S5.616）。

    语义：与 0 不可区分的测量值**按噪声打折**（保符号、不归零）；`se=0`
    （无方差估计）→ 原值（κ=1）。se 缺失/非法 → 上游 `_se_of` 硬错（不走
    本函数）。
    """
    return float(value) * shrink_kappa(se, tau2)


def shrink_theta(value: float, se: float, tau2: float, mu: float) -> float:
    """θ 装载出口（生产档 = 后验均值收缩到**表均值 μ**）：`μ + (v−μ)·κ`。

    `mu` = θ 表原始值均值（`load_tables` 计算并写入 `shrink.theta.mu`）。
    """
    k = shrink_kappa(se, tau2)
    return float(mu) + (float(value) - float(mu)) * k


def eb_tau2(values: Sequence[float], ses: Sequence[float], *,
            floor: float = TAU2_FLOOR) -> dict[str, Any]:
    """逐表经验贝叶斯 τ² 估计读数：`max(floor, Var(v) − mean(se²))`。

    返回 {n, var, mean_se2, tau2_raw, tau2, floor, floor_applied,
    degenerate}；`degenerate` = τ²_raw ≤ floor（表内方差不超过噪声水平）。
    空表 → τ²=floor、`degenerate=True`（显式登记，不静默）。
    """
    n = len(values)
    if n == 0:
        return {"n": 0, "var": 0.0, "mean_se2": 0.0, "tau2_raw": 0.0,
                "tau2": float(floor), "floor": float(floor),
                "floor_applied": True, "degenerate": True}
    mean = sum(float(v) for v in values) / n
    var = sum((float(v) - mean) ** 2 for v in values) / n
    mean_se2 = sum(float(s) ** 2 for s in ses) / n
    raw = var - mean_se2
    return {"n": int(n), "var": float(var), "mean_se2": float(mean_se2),
            "tau2_raw": float(raw), "tau2": max(float(floor), float(raw)),
            "floor": float(floor), "floor_applied": bool(raw < float(floor)),
            "degenerate": bool(raw <= float(floor))}


def _se_of(row: Mapping[str, Any], *, ctx: str) -> float:
    """表行标准误读取（硬校验，不静默）：缺失/非有限/负 → `GenError`。

    S5.601 起 θ/φ 表行**必须**携带 `se`（消费出口收缩的唯一输入）；旧表
    缺 se 不静默回落。
    """
    if "se" not in row:
        raise GenError("%s 缺 se 字段（S5.601 消费出口收缩需要；不静默）"
                       % (ctx,))
    s = row["se"]
    if isinstance(s, bool) or not isinstance(s, (int, float)):
        raise GenError("%s 的 se 非数（%r；不静默）" % (ctx, s))
    s = float(s)
    if not (s == s) or s in (float("inf"), float("-inf")) or s < 0.0:
        raise GenError("%s 的 se 非法（须为有限非负数；实际 %r）" % (ctx, s))
    return s


def _shrink_stats(pairs: Sequence[tuple[float, float]], *, tau2: float,
                  target: str = "zero", mu: float | None = None
                  ) -> dict[str, Any]:
    """软收缩行级读数（每表）：κ 分布（min/median/max）、`sum|Δ|`/`max|Δ|`、
    `n_zeroed`（v≠0 且 v'==0）/`n_sign_flip`、负值保号计数
    （`n_neg_raw`/`n_neg_kept`）；不变量**硬错**暴露（不静默）：

    * `target="zero"`（φ/类键）：不归零、不翻号、负值全保（κ>0 应成立）；
    * `target="mean"`（θ 生产档）：收缩朝 μ —— `|v'−μ| ≤ |v−μ|`；
      `n_zeroed`/`n_sign_flip` 只登记（μ≠0 时保号非公式保证）。

    `pairs` = [(原始值 v, se), ...]；消费值 v' = 对应档位的装载出口变换。
    """
    tgt = str(target)
    if tgt == "mean" and mu is None:
        raise GenError("shrink target=mean 但 mu 缺失（不静默）")
    n = len(pairs)
    kappas: list[float] = []
    sum_abs = 0.0
    max_abs = 0.0
    n_zeroed = 0
    n_flip = 0
    n_neg_raw = 0
    n_neg_kept = 0
    n_contract_viol = 0
    for v, se in pairs:
        k = shrink_kappa(se, tau2)
        vp = (float(mu) + (float(v) - float(mu)) * k if tgt == "mean"
              else float(v) * k)
        kappas.append(k)
        d = abs(float(v) - vp)
        sum_abs += d
        max_abs = max(max_abs, d)
        if float(v) != 0.0 and vp == 0.0:
            n_zeroed += 1
        if (float(v) > 0.0 > vp) or (float(v) < 0.0 < vp):
            n_flip += 1
        if float(v) < 0.0:
            n_neg_raw += 1
            if vp < 0.0:
                n_neg_kept += 1
        if tgt == "mean":
            ref = float(mu)
            if abs(vp - ref) > abs(float(v) - ref) + 1e-12:
                n_contract_viol += 1
    if tgt == "mean":
        if n_contract_viol:
            raise GenError("软收缩（mean 档）非收缩：|v'−μ|>|v−μ| 行数=%d"
                           % n_contract_viol)
    else:
        if n_zeroed:
            raise GenError("软收缩出现归零（n_zeroed=%d；κ>0 应保非零——检查数据"
                           "合法性）" % n_zeroed)
        if n_flip:
            raise GenError("软收缩出现符号翻转（n_sign_flip=%d；不静默）"
                           % n_flip)
        if n_neg_raw != n_neg_kept:
            raise GenError("软收缩未保负号（n_neg_raw=%d / n_neg_kept=%d）"
                           % (n_neg_raw, n_neg_kept))
    ks = sorted(kappas)
    return {
        "n_rows": int(n), "tau2": float(tau2), "target": tgt,
        "mu": (None if mu is None else float(mu)),
        "kappa_min": (float(ks[0]) if ks else 1.0),
        "kappa_median": _median(ks), "kappa_max": (float(ks[-1]) if ks
                                                    else 1.0),
        "sum_abs_delta": float(sum_abs), "max_abs_delta": float(max_abs),
        "n_zeroed": int(n_zeroed), "n_sign_flip": int(n_flip),
        "n_neg_raw": int(n_neg_raw), "n_neg_kept": int(n_neg_kept),
        "n_contract_viol": int(n_contract_viol),
        "sign_kept": bool(n_flip == 0),
    }


def _median(sorted_vals: Sequence[float]) -> float:
    """中位（有序序列；空 → 1.0）。"""
    n = len(sorted_vals)
    if n == 0:
        return 1.0
    if n % 2:
        return float(sorted_vals[n // 2])
    return 0.5 * (float(sorted_vals[n // 2 - 1])
                  + float(sorted_vals[n // 2]))


def _table_shrink(pairs: Sequence[tuple[float, float]], *,
                  target: str = "zero", mu: float | None = None
                  ) -> dict[str, Any]:
    """单表软收缩读数 = 行级统计 + 经验贝叶斯 τ² 明细（装载出口用）。"""
    eb = eb_tau2([float(v) for v, _s in pairs], [float(s) for _v, s in pairs])
    st = _shrink_stats(pairs, tau2=eb["tau2"], target=target, mu=mu)
    st.update({"var": eb["var"], "mean_se2": eb["mean_se2"],
               "tau2_raw": eb["tau2_raw"], "floor": eb["floor"],
               "floor_applied": eb["floor_applied"],
               "degenerate": eb["degenerate"]})
    return st


def ring_related(src_gid: int, dst_gid: int) -> bool:
    """环相关键判定（S5.578）：环为边 src 或 dst（现状表内 ring-src=0）。"""
    return int(src_gid) in RING_GIDS or int(dst_gid) in RING_GIDS


def meta_touches_ring(row: Mapping[str, Any]) -> bool:
    """元对行是否引用环（body gid 或环边；S5.578 环排除时整条不计）。"""
    for e in row.get("elements") or ():
        if str(e.get("type")) == "body":
            if int(e.get("gid", -1)) in RING_GIDS:
                return True
        elif ring_related(e.get("src_gid", -1), e.get("dst_gid", -1)):
            return True
    return False


class GenError(ValueError):
    """输入/数据面硬错（不静默）。"""


# =========================================================================
# 评分表（θ/φ/I）
# =========================================================================

def _read_jsonl(path: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            if "_meta" in d:
                continue
            out.append(d)
    return out


_TABLES_CACHE: dict[str, Any] = {}


def load_tables(*, bodies: str | None = None, edges: str | None = None,
                meta: str | None = None, classes: str | None = None,
                refresh: bool = False) -> dict[str, Any]:
    """θ/φ/I 三表装载（进程内缓存；返回只读结构）。

    **消费出口软收缩（S5.616）**：后验均值收缩在装载出口一次性作用于
    **θ/φ/类键**三面——φ/类键 = 收缩到 0（`v·κ`，保符号、不归零）；θ 生产档 =
    收缩到**表均值 μ**（`μ+(v−μ)·κ`）；κ = τ²/(τ²+se²)，τ² 逐表经验贝叶斯
    估计 `max(TAU2_FLOOR, Var(v) − mean(se²))`（退化/floor 情形在 `shrink`
    读数显式登记）。**I（meta）不收缩**（负=协同/超加性，非违反）。
    表文件保留全量测量值，估计锚（`phi_kind_median`/`dst_theta_median`）按
    **原始实测面**计算（锚=表统计量，非逐键值）。行级收缩读数返回在 `shrink`
    键。读表行**必须**带 `se`（缺失/非有限/负 → 硬错，不静默回落）。

    结构键（L0，S5.546；schema 单一源 = `sim.edge_lab.STRUCT_FIELDS`，用户
    2026-09-30 口径：结构分层**全保真入键、不聚合**）：

    * `phi[(src,dst,kind)]` = φ——**仅无结构字段 kind**（4 星类 + contains；
      三元组即精确键）——现有消费者（`build_wishlist`/`tier_estimate`/
      `score_rows` 的 4 星面）行为不变；
    * `phi_struct[(src,dst,kind)]` = {结构键元组: φ}——全 kind；结构类
      （embedded/card_chain/charge_step）同三元组多行 = 各结构档一条；
    * `ekey_measured` = **精确键**集合（(src,dst,kind)+结构键元组）；
    * `struct_fields` = schema（kind → 结构字段名元组）；
    * 精确键重复 → **硬错**（`GenError`）；三元组多结构档 = 正常。

    结构类不得走 `phi` 三元组查询（不会命中——显式查询用 `phi_lookup`）。

    类键（S5.579，可选）：`classes` = 类键表路径（`layout.class_table`；
    显式给定才装载——`None` = 无类键，查询链止于精确键）。类键表缺失/非法
    → 硬错（不静默回落）。

    环排除标记（S5.578）硬校验（双向一致，不静默）：环相关键行**必须**带
    `excluded="ring"`；带标记的行**必须**是环相关键；其他 `excluded` 值 → 硬错。
    返回 `ring_marked_keys` / `n_excluded_ring`（标记面登记；过滤本身在消费面）。

    返回 {"theta": {gid: θ（收缩后）}, "phi": {...},
          "phi_struct": {...},
          "ekey_measured": set, "struct_fields": {...}, "meta": [row, ...],
          "meta_by_edge": {edge_key: [(meta_idx, I, body_gid)]},
          "meta_edge_edge": {edge_key: [(meta_idx, I)]},
          "body_body": [(meta_idx, I, gid_a, gid_b)], "paths": {...},
          "classes": ClassTable|None,
          "shrink": {mode, var_ddof, floor, theta, phi, classes}}。
    """
    key = "|".join([bodies or BODIES_TBL, edges or EDGES_TBL,
                    meta or META_TBL, classes or ""])
    got = _TABLES_CACHE.get(key)
    if got is not None and not refresh:
        return got
    from sim.edge_lab import STRUCT_FIELDS
    from class_table import load_class_keys

    bodies_p = bodies or BODIES_TBL
    edges_p = edges or EDGES_TBL
    meta_p = meta or META_TBL
    theta: dict[int, float] = {}
    theta_se: dict[int, float] = {}
    for row in _read_jsonl(bodies_p):
        g = int(row["gid"])
        theta[g] = float(row["theta"])
        theta_se[g] = _se_of(row, ctx="θ表 gid=%d" % (g,))
    phi_raw: dict[tuple[int, int, str], float] = {}
    phi_struct: dict[tuple[int, int, str], dict[tuple, float]] = {}
    ekey_measured: set[tuple] = set()
    ekey_se: dict[tuple, float] = {}
    ring_marked_keys: set[tuple] = set()
    for row in _read_jsonl(edges_p):
        kind = str(row["kind"])
        fields = STRUCT_FIELDS.get(kind)
        if fields is None:
            raise GenError("φ 表未知 kind %r（结构键 schema 未登记；不静默）"
                           % (kind,))
        k = (int(row["src_gid"]), int(row["dst_gid"]), kind)
        try:
            st = tuple(row[f] for f in fields)
        except KeyError as exc:
            raise GenError("φ 表行缺结构字段 %s（kind=%s，src=%d dst=%d）"
                           % (exc, kind, k[0], k[1])) from None
        # S5.584 聚合键硬校验（表内键=规范键；不静默）：embedded armor 行 src
        # 必须=EMBEDDED_ARMOR_SRC（跨非武器宿主聚合）、weapon 行须具体宿主
        # （≥0）；其余 kind 行态原样。
        if kind == "embedded":
            from sim.edge_lab import EMBEDDED_ARMOR_SRC
            mode = str(st[0])
            if mode == "armor" and k[0] != EMBEDDED_ARMOR_SRC:
                raise GenError(
                    "φ 表 embedded armor 行 src=%d ≠ EMBEDDED_ARMOR_SRC=%d"
                    "（S5.584 聚合键；不静默 loading）"
                    % (k[0], EMBEDDED_ARMOR_SRC))
            if mode == "weapon" and k[0] == EMBEDDED_ARMOR_SRC:
                raise GenError(
                    "φ 表 embedded weapon 行 src 为聚合哨兵（须具体武器宿主；"
                    "不静默）")
            if mode not in ("armor", "weapon"):
                raise GenError("φ 表 embedded 行 gem_mode=%r 未登记" % (mode,))
        # S5.578 环排除标记硬校验（保留行 + excluded="ring"；双向一致，不静默）
        is_ring_row = ring_related(k[0], k[1])
        excl = row.get("excluded")
        if excl is None:
            if is_ring_row:
                raise GenError(
                    "φ 表环行缺 excluded=%r 标记（src=%d dst=%d kind=%s）——"
                    "S5.578 起环行必须标记（v1.2 表；旧表不静默加载）"
                    % (RING_EXCLUDED, k[0], k[1], k[2]))
        else:
            if str(excl) != RING_EXCLUDED:
                raise GenError("φ 表行 excluded=%r 未登记（唯一合法值 %r；不静默）"
                               % (excl, RING_EXCLUDED))
            if not is_ring_row:
                raise GenError("φ 表行标记 excluded=%r 但键非环（%s；不静默）"
                               % (RING_EXCLUDED, k))
            ring_marked_keys.add(k + st)
        bucket = phi_struct.get(k)
        if bucket is None:
            bucket = {}
            phi_struct[k] = bucket
        if st in bucket:
            raise GenError("φ 表精确键重复 %s+%s（不静默取首条）" % (k, st))
        val = float(row["delta"])
        bucket[st] = val
        ekey_se[k + st] = _se_of(
            row, ctx="φ表 src=%d dst=%d kind=%s" % (k[0], k[1], kind))
        ekey_measured.add(k + st)
        if not fields:
            phi_raw[k] = val
    meta_rows = _read_jsonl(meta_p)
    meta_by_edge: dict[tuple, list[tuple[int, float, int]]] = {}
    meta_edge_edge: dict[tuple, list[tuple[int, float]]] = {}
    ee_by_idx: dict[int, tuple[tuple, tuple]] = {}
    body_body: list[tuple[int, float, int, int]] = []
    for j, m in enumerate(meta_rows):
        fam = str(m["family"])
        val = float(m["I"])
        els = m["elements"]
        if fam == "body_body":
            gids = sorted(int(e["gid"]) for e in els if e["type"] == "body")
            body_body.append((j, val, int(gids[0]), int(gids[1])))
        elif fam == "body_edge":
            b = [int(e["gid"]) for e in els if e["type"] == "body"][0]
            e0 = [e for e in els if e["type"] == "edge"][0]
            ek = (int(e0["src_gid"]), int(e0["dst_gid"]), str(e0["kind"]))
            meta_by_edge.setdefault(ek, []).append((j, val, int(b)))
        elif fam == "edge_edge":
            ee = [e for e in els if e["type"] == "edge"]
            ks = tuple((int(e["src_gid"]), int(e["dst_gid"]), str(e["kind"]))
                       for e in ee)
            ee_by_idx[j] = (ks[0], ks[1])
            meta_edge_edge.setdefault(ks[0], []).append((j, val))
            meta_edge_edge.setdefault(ks[1], []).append((j, val))
        else:
            raise GenError("未知元对族 %r（不静默）" % (fam,))
    got = {
        "theta": theta, "phi": None, "phi_struct": phi_struct,
        "ekey_measured": ekey_measured,
        "ring_marked_keys": ring_marked_keys,
        "n_excluded_ring": len(ring_marked_keys),
        "struct_fields": dict(STRUCT_FIELDS),
        "meta": meta_rows, "meta_by_edge": meta_by_edge,
        "meta_edge_edge": meta_edge_edge, "ee_by_idx": ee_by_idx,
        "body_body": body_body,
        "classes": None,
        "paths": {"bodies": bodies_p, "edges": edges_p, "meta": meta_p,
                  "classes": classes},
    }
    # 分档估计锚：kind 级 φ 中位 + 该 kind 实测 dst 的 θ 中位（表外项估计用）。
    # **原始实测面**（收缩前；S5.601 边界：锚=表统计量，非逐键消费值）。
    # 8 类口径（L3）：无结构字段 kind（4 星类 + contains）取 `phi_raw`；结构类取
    # `phi_struct` 全部结构档 δ（估计锚，表键仍精确不聚合）。
    # S5.578 边界：锚 = **表统计面**，不随环排除改动（环行仍在表）；环排除在
    # 消费面（`build_wishlist` 前置过滤——环 dst 键不会到达 `tier_estimate`）。
    # 锚若也排除环行/收缩 = 重标定面（用户未裁，登记 known_gaps；不自行改）。
    import statistics as _stats
    phi_kind_median: dict[str, float] = {}
    dst_theta_median: dict[str, float] = {}
    for kind in GEN_KINDS:
        vals: list[float] = []
        dsts: list[int] = []
        if kind in STRUCT_REL_KINDS:
            for k, bucket in phi_struct.items():
                if k[2] != kind:
                    continue
                vals.extend(float(v) for v in bucket.values())
                if k[1] in theta:
                    dsts.extend([int(k[1])] * len(bucket))
        else:
            for k, v in phi_raw.items():
                if k[2] != kind:
                    continue
                vals.append(float(v))
                if k[1] in theta:
                    dsts.append(int(k[1]))
        if vals:
            phi_kind_median[kind] = float(_stats.median(vals))
            if dsts:
                dst_theta_median[kind] = float(_stats.median(
                    [theta[g] for g in dsts]))
    got["phi_kind_median"] = phi_kind_median
    got["dst_theta_median"] = dst_theta_median

    # ---- 消费出口软收缩（S5.616；装载出口一次性转换，单一路径）----
    # 逐表 τ²（经验贝叶斯）→ 行级 κ=τ²/(τ²+se²)；θ 档 = 生产档（收缩到 0）。
    theta_pairs = [(float(v), theta_se[g]) for g, v in theta.items()]
    phi_pairs = [(float(row_v), ekey_se[k + st])
                 for k, bucket in phi_struct.items()
                 for st, row_v in bucket.items()]
    cls_raw = load_class_keys(classes, struct_fields=STRUCT_FIELDS)
    cls_pairs = ([] if cls_raw is None else
                 [(float(r.value), float(r.se)) for r in cls_raw.rows])
    mu_theta = (sum(v for v, _s in theta_pairs) / len(theta_pairs)
                if theta_pairs else 0.0)
    tau2_theta = eb_tau2([v for v, _s in theta_pairs],
                         [s for _v, s in theta_pairs])["tau2"]
    tau2_phi = eb_tau2([v for v, _s in phi_pairs],
                       [s for _v, s in phi_pairs])["tau2"]
    tau2_cls = eb_tau2([v for v, _s in cls_pairs],
                       [s for _v, s in cls_pairs])["tau2"]
    theta_shr = {g: shrink_theta(v, theta_se[g], tau2_theta, mu_theta)
                 for g, v in theta.items()}
    phi_shr = {k: soft_shrink(v, ekey_se[k + ()], tau2_phi)
               for k, v in phi_raw.items()}
    phi_struct_shr = {
        k: {st: soft_shrink(v, ekey_se[k + st], tau2_phi)
            for st, v in bucket.items()}
        for k, bucket in phi_struct.items()}
    cls_shr = None
    cls_stats = None
    if cls_raw is not None:
        from class_table import ClassTable
        rows = [replace(r, value=soft_shrink(r.value, r.se, tau2_cls))
                for r in cls_raw.rows]
        cls_shr = ClassTable(rows, path=cls_raw.path)
    got["theta"] = theta_shr
    got["phi"] = phi_shr
    got["phi_struct"] = phi_struct_shr
    got["classes"] = cls_shr
    got["shrink"] = {
        "mode": SHRINK_MODE,
        "var_ddof": SHRINK_VAR_DDOF,
        "floor": TAU2_FLOOR,
        "theta": _table_shrink(theta_pairs, target=SHRINK_THETA_TARGET,
                               mu=mu_theta),
        "phi": _table_shrink(phi_pairs),
        "classes": (None if cls_raw is None
                    else _table_shrink(cls_pairs)),
    }
    _TABLES_CACHE[key] = got
    return got


def _struct_fields_of(kind: str) -> tuple[str, ...]:
    """kind 的结构字段（schema 未登记 → 硬错；不静默）。"""
    from sim.edge_lab import STRUCT_FIELDS
    fields = STRUCT_FIELDS.get(str(kind))
    if fields is None:
        raise GenError("未知 kind %r（结构键 schema 未登记）" % (kind,))
    return fields


def phi_triple_measured(tables: dict, src_gid: int, dst_gid: int,
                        kind: str,
                        struct: Sequence[Any] | None = None) -> bool:
    """三元组级「已测量」判定（任一结构档）——结构类登记/频次统计用。

    精确键查询走 `phi_lookup`（结构类不得三元组静默命中）。S5.584：
    embedded 的 armor 聚合键 src=EMBEDDED_ARMOR_SRC（任意非武器宿主）——
    未给 `struct` 时两侧都试（原 (src,dst) 与聚合键）；给 `struct` 则
    走 `norm_struct_key` 规范化后精确判定。
    """
    fields = _struct_fields_of(kind)
    kind = str(kind)
    if not fields:
        return (int(src_gid), int(dst_gid), kind) in tables["phi_struct"]
    if struct is not None:
        nk = norm_struct_key(kind, src_gid, dst_gid, struct)
        bucket = tables["phi_struct"].get((nk[0], nk[1], kind))
        return bucket is not None and tuple(struct) in bucket
    out = (int(src_gid), int(dst_gid), kind) in tables["phi_struct"]
    if kind == "embedded":
        from sim.edge_lab import EMBEDDED_ARMOR_SRC
        out = out or ((EMBEDDED_ARMOR_SRC, int(dst_gid), kind)
                      in tables["phi_struct"])
    return out


def phi_lookup(tables: dict, src_gid: int, dst_gid: int, kind: str,
               struct: Sequence[Any] | None = None
               ) -> tuple[float | None, dict[str, Any]]:
    """φ 精确键查询（L0，S5.546）→ (delta|None, info)。

    * 无结构字段 kind（4 星类/contains）：三元组即精确键（`struct` 须为
      None/()）；
    * 结构类：`struct` = 结构键元组（schema 序）；三元组存在但该结构档缺失
      → 未命中（`info["struct_missing"]=True`，**不聚合、不回落到其他档**）；
      `struct=None` → 未命中 + `reason="struct_not_given"`。

    `info` = {measured, struct_missing, triple_measured, struct, kind_struct,
              n_structs, [reason]}——未命中原因显式登记，不静默。

    类键回退（S5.579；仅无结构字段 kind）：精确键未命中 → 类键成员判定
    （`tables["classes"]`；None = 无类键）→ 命中返回类键值 + info
    {matched:"class", op_id, gate_id}；未命中 → 原未命中 info + class 原因。
    """
    kind = str(kind)
    fields = _struct_fields_of(kind)
    k = (int(src_gid), int(dst_gid), kind)
    cls_tbl = tables.get("classes")
    if not fields:
        if struct not in (None, ()):
            raise GenError("kind=%s 无结构字段（不得传 struct=%r）"
                           % (kind, struct))
        v = tables["phi"].get(k)
        if v is not None:
            return float(v), {
                "measured": True, "struct_missing": False,
                "triple_measured": True, "struct": (),
                "kind_struct": False, "n_structs": 1}
        cinfo: dict[str, Any] = {}
        if cls_tbl is not None:
            cv, cinfo = cls_tbl.lookup(k[0], k[1], kind)
            if cv is not None:
                return float(cv), {
                    "measured": True, "struct_missing": False,
                    "triple_measured": False, "struct": (),
                    "kind_struct": False, "n_structs": 0,
                    "matched": "class",
                    "op_id": cinfo.get("op_id"),
                    "gate_id": cinfo.get("gate_id"),
                    "class_value": float(cv)}
        return None, {
            "measured": False, "struct_missing": False,
            "triple_measured": False, "struct": (),
            "kind_struct": False, "n_structs": 0,
            "reason": "triple_unmeasured",
            "class_reason": cinfo.get("reason")}
    # S5.584：结构类查询先走**规范键**（聚合规则唯一入口——embedded armor
    # 跨非武器宿主键=(EMBEDDED_ARMOR_SRC,gem)；weapon/charge_step 同形）。
    from sim.edge_lab import (EMBEDDED_ARMOR_SRC, norm_struct_key)
    stg = None if struct is None else tuple(struct)
    nk = (norm_struct_key(kind, k[0], k[1], stg)
          if stg is not None else None)
    bucket = (tables["phi_struct"].get((nk[0], nk[1], kind))
              if nk is not None else None)
    n_structs = 0 if bucket is None else len(bucket)
    if struct is None:
        bucket_any = tables["phi_struct"].get(k)
        if bucket_any is None and kind == "embedded":
            bucket_any = tables["phi_struct"].get(
                (EMBEDDED_ARMOR_SRC, k[1], kind))
        return None, {"measured": False, "struct_missing": True,
                      "triple_measured": bucket_any is not None,
                      "struct": None, "kind_struct": True,
                      "n_structs": (0 if bucket_any is None
                                    else len(bucket_any)),
                      "reason": "struct_not_given"}
    st = tuple(struct)
    v = None if bucket is None else bucket.get(st)
    info = {"measured": v is not None,
            "struct_missing": v is None and bucket is not None,
            "triple_measured": bucket is not None, "struct": st,
            "kind_struct": True, "n_structs": n_structs}
    if v is None:
        info["reason"] = ("struct_unmeasured" if bucket is not None
                          else "triple_unmeasured")
    return (None if v is None else float(v)), info


_TRUTH_CACHE: dict[str, Any] = {}
_DELIVERY_CACHE: dict[str, Any] = {}
EST_CONF = 0.5       # 表外项估计置信折扣（分档估计 ≤ 同类实测中位的 0.5 倍）


def _delivery():
    """交付面单源模块（`sim.delivery`，懒加载；S5.575）。"""
    if "mod" not in _DELIVERY_CACHE:
        from sim import delivery as _d
        _DELIVERY_CACHE["mod"] = _d
    return _DELIVERY_CACHE["mod"]


def contains_delivery_gate(bag: str, dst_gid: int) -> dict[str, Any]:
    """contains 交付门（possible 口径，确定性）→ `delivery_scope` 判定字典。

    单源 = `sim.delivery`（S5.575 升格；BAG_MATRIX/CAE_FN/dst_delivery_rule）；
    随机态 dst（环类构造期掷点）走状态空间 `any`，与求值序无关。
    """
    return _delivery().delivery_scope(str(bag), int(dst_gid))


def _truth():
    """星位谓词真值表（懒加载；不可用 → None，调用方按「不门控」处理并登记）。"""
    key = "truth"
    if key not in _TRUTH_CACHE:
        try:
            import star_truth as st
            _TRUTH_CACHE[key] = st.load_truth_table()
        except Exception:   # noqa: BLE001
            _TRUTH_CACHE[key] = None
    return _TRUTH_CACHE[key]


def truth_char(src_gid: int, kind: str, dst_gid: int) -> str:
    """星位谓词真值 char（'T'/'F'/'U'；无表 → ''）。"""
    tt = _truth()
    if tt is None:
        return ""
    try:
        return str(tt.char(int(src_gid), str(kind), int(dst_gid)))
    except Exception:   # noqa: BLE001
        return ""


def tier_estimate(tables: dict, kind: str, dst_gid: int) -> float:
    """表外关系分档估计 = kind 级 φ 中位 × clip(θ(dst)/θ中位, 0.25, 4) × EST_CONF。

    口径：「触发一件有价值的物品比触发一件无价值的更值钱」是一个**估计**
    （非实测）——逐条登记 `tier=kind_median_x_theta_dst`，读数面按 measured/
    estimated 分列报告。S5.578 环排除：环 dst 键在调用侧前置过滤（不会到达
    本函数）；锚（`phi_kind_median`/`dst_theta_median`）保持表统计面不变
    （锚若排除环行属重标定面，未裁——见 VERSION.json known_gaps）。
    """
    base = float(tables["phi_kind_median"].get(kind, 0.0))
    mt = float(tables["dst_theta_median"].get(kind, 0.0))
    td = float(tables["theta"].get(int(dst_gid), 0.0))
    if base <= 0.0 or mt <= 0.0 or td <= 0.0:
        return 0.0
    f = max(0.25, min(4.0, td / mt))
    return float(base) * f * EST_CONF


# =========================================================================
# 星格/闪电格几何（rot0 偏移，layout 层 (row, col) 序）
# =========================================================================

_GEOM_CACHE: dict[tuple, tuple] = {}


def _item_master():
    import item_master as im
    return im


def star_offsets0(item: sv.Item, kind: str) -> tuple[tuple[int, int], ...]:
    """kind 星格 rot0 偏移（(dr, dc)，相对形状 bbox 左上；悬空坐标保留）。

    primary = `sv.rotation_offsets` 同源（item.star_cells 权威；None → 形状
    合并视图回退）；secondary/tertiary 读 item_master；lightning 读
    `layout.row_geom.LIGHTNING_CELLS`（board 层 (dx,dy)=(col,row) → 转置）。
    """
    ck = (item.gid, item.shape, item.star_cells, kind)
    try:
        hit = _GEOM_CACHE.get(ck)
    except TypeError:      # 非哈希形状（旧 fixture）→ 不缓存
        ck = None
        hit = None
    if hit is not None:
        return hit
    if kind == "primary":
        out = tuple(sv.rotation_offsets(item, 0)[1])
    elif kind in ("secondary", "tertiary"):
        im = _item_master()
        fn = im.stars_secondary if kind == "secondary" else im.stars_tertiary
        out = tuple((int(r), int(c)) for r, c in fn(int(item.gid)))
    elif kind == "lightning":
        from layout.row_geom import LIGHTNING_CELLS
        cells = LIGHTNING_CELLS.get(int(item.gid), ())
        out = tuple((int(dy), int(dx)) for dx, dy in cells)
    else:
        raise GenError("未知关系 kind %r" % (kind,))
    if ck is not None:
        _GEOM_CACHE[ck] = out
    return out


def _dyn_offsets(item: sv.Item, rot: int) -> tuple[tuple[int, int], ...]:
    """动态 affected 格（rot 面；`layout.row_geom` 同口径，(dr,dc) 序）。

    `dynamic_affected_offsets` 返回 (dx,dy)=(col,row) 世界系 UP 锚定偏移
    （S5.195；随 rot 参数给出，不再额外旋转）。无几何数据 → 空（不阻断）。
    """
    try:
        from layout.row_geom import dynamic_affected_offsets
        dyn = dynamic_affected_offsets(str(item.item_type), int(item.gid),
                                       item.shape, int(rot))
    except Exception:   # noqa: BLE001
        return ()
    return tuple((int(dy), int(dx)) for dx, dy in dyn)


def star_cells_of(item: sv.Item, kind: str, rot: int) -> tuple[tuple[int, int], ...]:
    """kind 星格 rot 后偏移（(dr, dc)；(r,c) 序与 sv.rotate_star_cells 一致）。

    primary 面 = 静态星 + 动态 affected 扩展格（board_parse.parse_layout 同
    口径）。
    """
    offs = star_offsets0(item, kind)
    out: list[tuple[int, int]] = []
    if offs:
        h = len(item.shape)
        w = len(item.shape[0]) if item.shape else 0
        out.extend(sv.rotate_star_cells(offs, h, w, rot))
    if kind == "primary":
        out.extend(_dyn_offsets(item, rot))
    return tuple(dict.fromkeys((int(r), int(c)) for r, c in out))


def effective_stars(item: sv.Item, kind: str) -> tuple[tuple[int, int], ...]:
    """kind 星格（rot0 面，含动态 affected 扩展格）。"""
    return star_cells_of(item, kind, 0)


# =========================================================================
# 四新类目标语义（L3，S5.547）：实现语义 / 门控 / 容量
# =========================================================================

_SOCKET_CELLS = None


def _socket_cells_mod():
    """`layout.socket_cells` 加载器（延迟导入；纯 layout 单测可用）。"""
    global _SOCKET_CELLS
    if _SOCKET_CELLS is None:
        import socket_cells as sc
        _SOCKET_CELLS = sc
    return _SOCKET_CELLS


def socket_count_of(gid: int) -> int:
    """宿主插槽数（静态面 `layout/socket_cells.json`；未登记=无插槽 0）。

    口径 = `Items/Item.gd:309` sockets.size() / `Sheets/ItemBook.gd:965-977`
    numSockets（GemSocket* 节点数）。
    """
    return int(_socket_cells_mod().count(int(gid)))


def socket_cells_of(gid: int) -> tuple[tuple[int, int], ...]:
    """宿主插槽格 rot0 相对坐标（(r,c)，相对 shape bbox 左上；插槽序 = tscn
    GemSocket* 节点序 = `socket_index`）。无插槽 → ()。
    """
    return tuple((int(r), int(c))
                 for r, c in _socket_cells_mod().cells(int(gid)))


_CHARGE_LEN_CACHE: dict[str, tuple[int, ...]] = {}


def charge_paths_of(item: sv.Item) -> tuple[tuple[tuple[int, int], ...], ...]:
    """发射器充能路径（rot0 topLeft 相对 (dx,dy) 元组；非发射器 → ()）。

    单一源 = 族类常量 `sim.families` 各发射器 `CHARGE_PATHS`（与
    `run_engine._attach_charge_specs` 消费面同源；装配期按 rot 旋转后写入
    `spec.desc_named["charge_paths"]`）。
    """
    try:
        from sim.families import REGISTRY
        cls = REGISTRY.get(str(item.identifier))
        paths = getattr(cls, "CHARGE_PATHS", None) or ()
        return tuple(tuple((int(dx), int(dy)) for dx, dy in p) for p in paths)
    except Exception:   # noqa: BLE001 — sim 面不可用（纯 layout 单测）
        return ()


def charge_path_lengths(item: sv.Item) -> tuple[int, ...]:
    """发射器充能路径长度（类常量 `CHARGE_PATHS` 每径格数；非发射器 → ()）。

    路径=topLeft 相对格（rot 不变长度）；步号 0=起点（自身）不计入实装边，
    合法实装步 = 1..L-1。
    """
    key = str(item.identifier)
    got = _CHARGE_LEN_CACHE.get(key)
    if got is None:
        got = tuple(len(p) for p in charge_paths_of(item))
        _CHARGE_LEN_CACHE[key] = got
    return got


def item_is_weapon(item: sv.Item) -> bool:
    """宿主武器判定（`sim.catalog._damage_flags` 同口径：CSV type 含
    Melee/Ranged 或泛 Weapon）。gem_mode = weapon/armor 由此决定
    （`Gems/Gem.gd:78-88` getGemMode）。"""
    t = str(item.item_type or "")
    return ("Ranged" in t) or ("Melee" in t) or (t == "Weapon")


def item_is_gem(item: sv.Item) -> bool:
    """宝石判定（CSV type == "Gem"；`_is_gem_identifier` 同口径）。"""
    return str(item.item_type or "") == "Gem"


def item_is_card(item: sv.Item) -> bool:
    """卡牌判定（CSV type == "Card"；`crafting.types_of` 的 "Card" 词）。"""
    return str(item.item_type or "") == "Card"


def item_is_deck(item: sv.Item) -> bool:
    """甲板判定（`card_chain_walk` 口径：identifier == "Deck of Cards"）。"""
    return str(item.identifier) == "Deck of Cards"


def kind_structs(items: Sequence[sv.Item], i: int, j: int, kind: str
                 ) -> tuple[tuple, str]:
    """(i, kind, j) 的合法结构档枚举 + 门控（L3 实现语义）。

    返回 (structs, reason)：structs = 结构键元组列表（精确键面）；空时
    reason = 登记原因；reason 空=可枚举。门控（几何/状态）在枚举内完成：

    * contains：型别门（src 须为袋、dst 非袋）；无结构字段（唯一结构 =
      ()）。几何可达性不在生成面判定（由落地层 CP-SAT/协议判定）。
    * embedded：宿主有插槽（静态面插槽数）且目标为宝石；结构档 =
      (socket_index, gem_mode)，socket_index ∈ [0, 插槽数)，gem_mode 由宿主
      武器性决定（weapon/armor）。
    * card_chain：**真实链序**（L4：`complete_graph._card_chain_edges` /
      `card_chain_walk`）——边 = prev→next，rank = 目标卡链位。甲板只连
      链首（rank 0，恒单档）；卡→卡（甲板须在场）rank ∈ [1, 卡数)——dst
      为链上第 rank 位卡，src 为其前驱。
    * charge_step：发射器存在且路径长度 ≥ step；结构档 = (path, step)，
      step ∈ [1, L-1]（步 0=起点不计）。
    """
    kind = str(kind)
    it_i, it_j = items[i], items[j]
    if kind == CONTAINS_KIND:
        if not it_i.is_bag:
            return (), "src_not_bag"
        if it_j.is_bag:
            return (), "dst_bag"
        return ((),), ""
    if kind == EMBEDDED_KIND:
        if not item_is_gem(it_j):
            return (), "dst_not_gem"
        n = socket_count_of(int(it_i.gid))
        if n <= 0:
            return (), "host_no_socket"
        mode = "weapon" if item_is_weapon(it_i) else "armor"
        return tuple((k, mode) for k in range(n)), ""
    if kind == CARD_CHAIN_KIND:
        # 真实链序（L4）：rank = 目标卡链位；甲板→链首 rank0，卡→卡 rank≥1。
        if not item_is_card(it_j):
            return (), "dst_not_card"
        if item_is_deck(it_i):
            return ((0,),), ""
        if not item_is_card(it_i):
            return (), "src_not_deck_or_card"
        if not any(item_is_deck(x) for x in items):
            return (), "no_deck"
        n = sum(1 for x in items if item_is_card(x))
        return tuple((r,) for r in range(1, n)), ""
    if kind == CHARGE_STEP_KIND:
        out: list[tuple[int, int]] = []
        for p, ln in enumerate(charge_path_lengths(it_i)):
            for k in range(1, int(ln)):
                out.append((p, k))
        if not out:
            return (), "src_not_emitter"
        return tuple(out), ""
    raise GenError("kind_structs：未知 kind %r（合法 %s）" % (kind, GEN_KINDS))


def _capacity_of(items: Sequence[sv.Item], i: int, kind: str) -> int:
    """容量（L3 按 kind 口径，见 `slot_counts`）。"""
    it = items[i]
    if kind in STAR_KINDS:
        return len(effective_stars(it, kind))
    if kind == CONTAINS_KIND:
        return len(it.occupied) if it.is_bag else 0
    if kind == EMBEDDED_KIND:
        return socket_count_of(int(it.gid))
    if kind == CARD_CHAIN_KIND:
        # 真实链序出边数：甲板/链上卡各最多 1 条（prev→next）；无甲板 → 0。
        if not (item_is_deck(it) or item_is_card(it)):
            return 0
        if not any(item_is_deck(x) for x in items):
            return 0
        return 1
    if kind == CHARGE_STEP_KIND:
        return sum(max(0, ln - 1) for ln in charge_path_lengths(it))
    raise GenError("slot_counts：未知 kind %r（合法 %s）" % (kind, GEN_KINDS))


def slot_counts(items: Sequence[sv.Item], *, kinds: Sequence[str] | None = None
                ) -> dict[tuple[int, str], int]:
    """(item_idx, kind) → 容量（L3 8 类口径）：

    * 星格类 = rot0 星格数（原口径）；
    * contains = 容器格数（bag 自身 occ；非 bag 0）；
    * embedded = 宿主插槽数（静态面；`Item.sockets.size()`）；
    * card_chain = 出边数（真实链序 prev→next：甲板/卡各 1；无甲板 0）；
    * charge_step = 可交付步数 Σ(L-1)（首格起点不计）。
    """
    ks = tuple(kinds) if kinds is not None else GEN_KINDS
    out: dict[tuple[int, str], int] = {}
    for i, _it in enumerate(items):
        for kind in ks:
            out[(i, str(kind))] = _capacity_of(items, i, str(kind))
    return out


# =========================================================================
# 关系与候选目标图
# =========================================================================

@dataclass(frozen=True)
class Rel:
    """目标关系：src 物品的 kind 星格应被 dst 物品覆盖（IR v4 边 src→dst）。

    `struct`（L3，S5.547）= 结构键元组（`sim.edge_lab.STRUCT_FIELDS` schema
    序；4 星类/contains = ()）；`truth_gate` = 真值门口径（"star_char" /
    "none"）。"""

    src: int
    dst: int
    kind: str
    value: float          # φ（表内实测）或分档估计（estimated=True）
    measured: bool
    estimated: bool = False
    tier: str = ""        # 估计来源（measured 时为空）
    priority: str = "low"  # 阶段 1 分层：high = 价值 ≥ tau（阶段 2 强保档）

    @property
    def key(self) -> tuple[int, int, str]:
        return (self.src, self.dst, self.kind)

    @property
    def uid(self) -> tuple:
        """唯一键（含结构档；结构类同 (src,dst,kind) 多档不互相排斥）。"""
        return (self.src, self.dst, self.kind) + tuple(self.struct)

    @property
    def gid_key(self) -> tuple[int, int, str]:
        return (self.src_gid, self.dst_gid, self.kind)

    @property
    def gid_struct_key(self) -> tuple:
        """实例级精确键（(src_gid,dst_gid,kind)+结构档；读数/meta 面用）。"""
        return (self.src_gid, self.dst_gid, self.kind) + tuple(self.struct)

    # 实例 gid（构造时注入；dataclass 字段化以免重复解析）
    src_gid: int = 0
    dst_gid: int = 0
    # 结构档 / 真值门（L3；缺省 = 4 星类行为不变）
    struct: tuple = ()
    truth_gate: str = ""


@dataclass
class TargetGraph:
    """候选目标图（K 个候选之一；多样来源=随机抖动/结构扰动）。"""

    items: tuple
    relations: tuple          # tuple[Rel, ...]
    const_value: float        # Σθ + body_body I（S 固定 → 常数）
    meta_potential: float     # 选中集合激活的 body_edge/edge_edge I 之和
    round_no: int
    health: float
    stamina: float
    seed: int
    label: str
    registrations: dict = field(default_factory=dict)
    tau: float = 0.02

    @property
    def edge_value(self) -> float:
        return sum(float(r.value) for r in self.relations)

    @property
    def measured_value(self) -> float:
        return sum(float(r.value) for r in self.relations if r.measured)

    @property
    def estimated_value(self) -> float:
        return sum(float(r.value) for r in self.relations if r.estimated)

    @property
    def value(self) -> float:
        return float(self.const_value) + self.edge_value + float(self.meta_potential)

    @property
    def n_high(self) -> int:
        return sum(1 for r in self.relations if r.priority == "high")

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label, "seed": int(self.seed),
            "tau": float(getattr(self, "tau", 0.0)),
            "n_high": int(self.n_high),
            "round": int(self.round_no), "health": float(self.health),
            "stamina": float(self.stamina),
            "const_value": float(self.const_value),
            "edge_value": float(self.edge_value),
            "measured_value": float(self.measured_value),
            "estimated_value": float(self.estimated_value),
            "meta_potential": float(self.meta_potential),
            "value": float(self.value),
            "n_relations": len(self.relations),
            "relations": [
                {"src": int(r.src), "dst": int(r.dst), "kind": r.kind,
                 "value": float(r.value), "measured": bool(r.measured),
                 "estimated": bool(r.estimated), "tier": r.tier,
                 "priority": r.priority,
                 "src_gid": int(r.src_gid), "dst_gid": int(r.dst_gid),
                 "struct": list(r.struct),
                 "truth_gate": str(r.truth_gate)}
                for r in self.relations],
            "registrations": self.registrations,
        }


def _body_body_const(items: Sequence[sv.Item], tables: dict
                     ) -> tuple[float, int]:
    """S 固定下的常数项：Σθ(全件) + body_body 元对（元素齐备）。

    S5.578 环排除：环 θ 不计（节点级）；引用环 gid 的 body_body 元对不计。
    返回 (常数, n_ring_meta_excluded)。
    """
    from collections import Counter
    cnt = Counter(int(it.gid) for it in items)
    tot = 0.0
    for gid, c in cnt.items():
        if int(gid) in RING_GIDS:
            continue
        tot += float(tables["theta"].get(gid, 0.0)) * c
    n_meta_ring = 0
    for _j, val, ga, gb in tables["body_body"]:
        if ga in RING_GIDS or gb in RING_GIDS:
            n_meta_ring += 1
            continue
        ok = (cnt.get(ga, 0) >= 2 if ga == gb
              else (cnt.get(ga, 0) >= 1 and cnt.get(gb, 0) >= 1))
        if ok:
            tot += float(val)
    return tot, n_meta_ring


def build_wishlist(items: Sequence[sv.Item], tables: dict, *,
                   kinds: Sequence[str] = GEN_KINDS,
                   ) -> tuple[list[Rel], dict]:
    """物品集 → 候选关系清单（实测 φ 优先；表外**有效**关系按分档估计）。

    门控（L3，S5.547）：

    * 星格类：星位谓词真值 `char` = F（谓词不满足 ⇒ 几何命中无行为面）→ 不入
      清单（记 `relations_inactive`）；T/U/无表 → 入清单（U 与无表按未确证
      对待，值走分档估计并登记）。型别门 = 该 kind 星格存在
      （`effective_stars`）；几何可达性由落地层判定（S5.610 删生成门）。
    * contains（S5.575）：型别门（`kind_structs`；src 须为袋、dst 非袋）+ 交付面门
      （`sim.delivery` possible 口径）——`delivery=none` / filtered 未命中 →
      不入清单（`relations_inactive`）；表外键**不再走正 tier 估计**（值 0 +
      `relations_unmeasured` 登记）。
    * 其余三新类：**显式无真值门**（登记 `truth_gate["kind"]="none"`）；状态
      门控与结构档枚举见 `kind_structs`；结构类值=**精确结构键**（`phi_lookup`），
      缺档按 kind 结构档中位估计（登记 `struct_stats` / `relations_struct_missing`）。

    8 类缺省 = `GEN_KINDS`（L4b S5.547：求解器实现语义已接线）；4 星类对照
     = 显式 `kinds=STAR_KINDS`。
    """
    n = len(items)
    ks = tuple(str(k) for k in kinds)
    bad = [k for k in ks if k not in GEN_KINDS]
    if bad:
        raise GenError("build_wishlist：未知 kind %r（合法 %s）"
                       % (bad, GEN_KINDS))
    wish: list[Rel] = []
    regs: dict[str, Any] = {
        "theta_missing_gids": sorted({int(it.gid) for it in items
                                      if int(it.gid) not in tables["theta"]}),
        "n_theta_excluded": sum(1 for it in items
                                if int(it.gid) in RING_GIDS),
        "n_ring_filtered": 0, "n_ring_meta_excluded": 0,
        "relations_unmeasured": [], "relations_unreachable": [],
        "relations_inactive": [],
        "relation_kinds_unmeasured": {},
        "n_measured": 0, "n_estimated": 0, "est_value_total": 0.0,
        "truth_unknown": 0, "truth_false": 0,
        "truth_gate": {k: TRUTH_GATE[k] for k in ks},
        "struct_stats": {},
        "relations_struct_missing": [],
        "n_class_key": 0,
    }
    ku: dict[str, int] = {}
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            for kind in ks:
                if kind in STAR_KINDS:
                    _wish_star(items, i, j, kind, tables, wish, regs, ku)
                else:
                    _wish_new(items, i, j, kind, tables, wish, regs)
    regs["relation_kinds_unmeasured"] = ku
    regs["relations_unmeasured"] = regs["relations_unmeasured"][:200]
    regs["relations_unreachable"] = regs["relations_unreachable"][:200]
    regs["relations_inactive"] = regs["relations_inactive"][:200]
    regs["relations_struct_missing"] = regs["relations_struct_missing"][:200]
    wish.sort(key=lambda r: (-r.value, r.src, r.dst, r.kind, repr(r.struct)))
    return wish, regs


def _wish_star(items: Sequence[sv.Item], i: int, j: int, kind: str,
               tables: dict, wish: list[Rel], regs: dict,
               ku: dict[str, int]) -> None:
    """星格类目标（4 类）——真值门 + 环门 + 型别门（`effective_stars`）。

    S5.578：环相关键（环为 src/dst）**先于 measured/estimated 两路**过滤——
    实测 φ 照删（不入清单）+ `relations_inactive(reason="ring")` 登记。
    S5.610：几何可达门已移除——星格几何存在性由落地层（CP-SAT/协议）判定；
    型别门保留（无该 kind 星格 ⇒ 不入图）。
    """
    gk = (int(items[i].gid), int(items[j].gid), kind)
    if ring_related(gk[0], gk[1]):
        regs["n_ring_filtered"] += 1
        regs["relations_inactive"].append(
            {"src_gid": gk[0], "dst_gid": gk[1], "kind": kind,
             "reason": RING_EXCLUDED})
        return
    _val, _info = phi_lookup(tables, gk[0], gk[1], kind)
    measured = _val is not None
    if not measured:
        ku[kind] = ku.get(kind, 0) + 1
        ch = truth_char(gk[0], kind, gk[1])
        if ch == "F":
            regs["truth_false"] += 1
            regs["relations_inactive"].append(
                {"src_gid": gk[0], "dst_gid": gk[1], "kind": kind})
            return
        if ch not in ("T", "U"):
            regs["truth_unknown"] += 1
        val = tier_estimate(tables, kind, gk[1])
        if val <= 0.0:
            regs["relations_unmeasured"].append(
                {"src_gid": gk[0], "dst_gid": gk[1], "kind": kind,
                 "reason": "tier_zero"})
            return
        rel = Rel(src=i, dst=j, kind=kind, value=float(val),
                  measured=False, estimated=True,
                  tier="kind_median_x_theta_dst",
                  src_gid=gk[0], dst_gid=gk[1], truth_gate="star_char")
        regs["n_estimated"] += 1
        regs["est_value_total"] += float(val)
        regs["relations_unmeasured"].append(
            {"src_gid": gk[0], "dst_gid": gk[1], "kind": kind,
             "est": float(val), "tier": rel.tier,
             "truth": ch or "notable"})
    else:
        # 精确键或类键（S5.579）：两类均按实测值处理，tier 标记来源
        cls_hit = _info.get("matched") == "class"
        if cls_hit:
            regs["n_class_key"] = regs.get("n_class_key", 0) + 1
        rel = Rel(src=i, dst=j, kind=kind, value=float(_val),
                  measured=True, tier=("class_key" if cls_hit else ""),
                  src_gid=gk[0], dst_gid=gk[1],
                  truth_gate="star_char")
        regs["n_measured"] += 1
    if effective_stars(items[i], kind):
        wish.append(rel)
    else:
        regs["relations_unreachable"].append(
            {"src_gid": gk[0], "dst_gid": gk[1], "kind": kind})


def _wish_new(items: Sequence[sv.Item], i: int, j: int, kind: str,
              tables: dict, wish: list[Rel], regs: dict) -> None:
    """四新类目标（L3）：结构档枚举 + 精确键查表（缺档 → 分档估计登记）。

    contains（S5.575 交付门）：先过 `contains_delivery_gate`（possible 口径）——
    不可交付 → 丢弃 + `relations_inactive` 登记；**表外 contains 不再走
    tier_estimate**（值 0 + `relations_unmeasured` 登记 `contains_unmeasured_
    no_estimate`），measured/estimated 两路均受门控。
    S5.578 环排除：环相关键先于交付门/measured 两路过滤（reason="ring"）。
    """
    gi, gj = int(items[i].gid), int(items[j].gid)
    if ring_related(gi, gj):
        regs["n_ring_filtered"] += 1
        regs["relations_inactive"].append(
            {"src_gid": gi, "dst_gid": gj, "kind": kind,
             "reason": RING_EXCLUDED})
        return
    stats = regs["struct_stats"].setdefault(
        kind, {"enumerated": 0, "measured": 0, "estimated": 0,
               "struct_missing": 0, "unreachable": 0, "delivery_gated": 0,
               "unmeasured_no_estimate": 0, "class_key": 0})
    if kind == CONTAINS_KIND and items[i].is_bag and not items[j].is_bag:
        bag = getattr(items[i], "identifier", None)
        if bag is None:
            raise GenError("contains 交付门：src 物品缺 identifier（不静默）")
        gate = contains_delivery_gate(str(bag), gj)
        if not gate["applicable"]:
            stats["delivery_gated"] += 1
            regs["relations_inactive"].append(
                {"src_gid": gi, "dst_gid": gj, "kind": kind,
                 "delivery": gate["delivery"],
                 "value_scope": gate["value_scope"],
                 "reason": gate.get("reason", "not_applicable"),
                 "state_dependent": bool(gate["state_dependent"])})
            return
    structs, reason = kind_structs(items, i, j, kind)
    if not structs:
        stats["unreachable"] += 1
        regs["relations_unreachable"].append(
            {"src_gid": gi, "dst_gid": gj, "kind": kind, "reason": reason})
        return
    # S5.584 聚合：φ 键规范化分组——同 (host,gem) 多插槽（embedded）/
    # 同 (emitter,dst,step) 多路径（charge_step）只产**一条 Rel**（价值与
    # 插槽/路径号无关；避免目标图重复计值）；代表档=组内首档（落地几何用，
    # IR 保真：`enumerate_edges_all` 仍逐档输出）。
    from sim.edge_lab import norm_struct_key, phi_struct_of_layout
    groups: dict[tuple, list[tuple]] = {}
    for st in structs:
        # st = 落地档；分组键先用 `phi_struct_of_layout` 投影到 φ 档再规范
        # （embedded 去插槽 / charge_step 去 path），st 本身保留供 IR/落地用。
        groups.setdefault(
            norm_struct_key(kind, gi, gj, phi_struct_of_layout(kind, st)),
            []).append(st)
    stats["n_struct_groups"] = stats.get("n_struct_groups", 0) + len(groups)
    for _nk, sts in groups.items():
        st = sts[0]                          # 落地档（IR/落地全保真）
        st_phi = phi_struct_of_layout(kind, st)   # φ 档（查表用）
        stats["enumerated"] += len(sts)
        val, info = phi_lookup(tables, gi, gj, kind, st_phi)
        if val is None:
            if info.get("struct_missing"):
                stats["struct_missing"] += 1
                regs["relations_struct_missing"].append(
                    {"src_gid": gi, "dst_gid": gj, "kind": kind,
                     "struct": list(st_phi), "n_structs": int(info["n_structs"]),
                     "n_structs_in_group": len(sts)})
            if kind == CONTAINS_KIND:
                # 表外 contains：不估计（防正 tier_estimate 假优势；S5.575）
                stats["unmeasured_no_estimate"] += 1
                regs["relations_unmeasured"].append(
                    {"src_gid": gi, "dst_gid": gj, "kind": kind,
                     "struct": list(st_phi),
                     "reason": "contains_unmeasured_no_estimate"})
                continue
            ev = tier_estimate(tables, kind, gj)
            if ev <= 0.0:
                regs["relations_unmeasured"].append(
                    {"src_gid": gi, "dst_gid": gj, "kind": kind,
                     "struct": list(st_phi), "reason": "tier_zero"})
                continue
            stats["estimated"] += 1
            regs["n_estimated"] += 1
            regs["est_value_total"] += float(ev)
            rel = Rel(src=i, dst=j, kind=kind, value=float(ev),
                      measured=False, estimated=True,
                      tier="kind_median_x_theta_dst",
                      src_gid=gi, dst_gid=gj, struct=tuple(st),
                      truth_gate=TRUTH_GATE[kind])
            regs["relations_unmeasured"].append(
                {"src_gid": gi, "dst_gid": gj, "kind": kind,
                 "struct": list(st_phi), "est": float(ev),"tier": rel.tier})
        else:
            stats["measured"] += 1
            regs["n_measured"] += 1
            cls_hit = bool(info.get("matched") == "class")
            if cls_hit:
                stats["class_key"] += 1
                regs["n_class_key"] = regs.get("n_class_key", 0) + 1
            rel = Rel(src=i, dst=j, kind=kind, value=float(val),
                      measured=True, tier=("class_key" if cls_hit else ""),
                      src_gid=gi, dst_gid=gj,
                      struct=tuple(st), truth_gate=TRUTH_GATE[kind])
        wish.append(rel)


def _marginal(rel: Rel, tables: dict, present_gids: set, selected_keys: set
              ) -> float:
    """关系边际价值 = φ + (body_edge：body 在 S) + (edge_edge：另一条已选)。"""
    val = float(rel.value)
    ek = rel.gid_key
    for _j, ival, body_gid in tables["meta_by_edge"].get(ek, ()):
        if body_gid in present_gids:
            val += float(ival)
    for mj, ival in tables["meta_edge_edge"].get(ek, ()):
        k1, k2 = tables["ee_by_idx"][mj]
        partner = k2 if k1 == ek else k1
        if partner in selected_keys:
            val += float(ival)
    return val


def _meta_potential(relations: Sequence[Rel], tables: dict,
                    present_gids: set) -> float:
    """选中关系集合实际激活的 body_edge/edge_edge I 之和（参考值）。"""
    sel = {r.gid_key for r in relations}
    tot = 0.0
    for ek, lst in tables["meta_by_edge"].items():
        if ek in sel:
            for _j, ival, body_gid in lst:
                if body_gid in present_gids:
                    tot += float(ival)
    seen_pairs: set[int] = set()
    for ek, lst in tables["meta_edge_edge"].items():
        if ek not in sel:
            continue
        for mj, ival in lst:
            if mj in seen_pairs:
                continue
            k1, k2 = tables["ee_by_idx"][mj]
            if k1 in sel and k2 in sel:
                seen_pairs.add(mj)
                tot += float(ival)
    return tot


def _greedy_select(wish: Sequence[Rel], slot_cap: dict, tables: dict,
                   present_gids: set, *, max_sel: int, value_floor: float,
                   rng: random.Random | None, jitter: float,
                   forced: Sequence[Rel] = ()) -> tuple[list[Rel], dict]:
    """值优先贪心（可选随机抖动）：槽位容量 = (src, kind) 容量上限
    （L3 口径：星格数/容器格/插槽数/链位/路径步数——见 `slot_counts`；
    结构类同 (src,dst,kind) 多档共用 (src,kind) 容量，档间互不排斥）。"""
    sel: list[Rel] = []
    used: set[tuple] = set()
    used_slots: dict[tuple[int, str], int] = {}
    stats = {"conflict_skipped": 0, "budget_skipped": 0, "floor_skipped": 0}
    events: list[tuple[float, int, Rel]] = []
    for order, rel in enumerate(forced):
        sel.append(rel)
        used.add(rel.uid)
        used_slots[(rel.src, rel.kind)] = used_slots.get(
            (rel.src, rel.kind), 0) + 1
    while len(sel) < int(max_sel):
        best = None
        best_val = 0.0
        for rel in wish:
            if rel.uid in used:
                continue
            if used_slots.get((rel.src, rel.kind), 0) >= \
                    max(1, slot_cap.get((rel.src, rel.kind), 0)):
                stats["conflict_skipped"] += 1
                continue
            val = _marginal(rel, tables, present_gids,
                            {r.gid_key for r in sel})
            if val <= float(value_floor):
                stats["floor_skipped"] += 1
                continue
            if rng is not None and jitter:
                val = val * (1.0 + jitter * rng.uniform(-1.0, 1.0))
            if best is None or val > best_val:
                best, best_val = rel, val
        if best is None:
            break
        sel.append(best)
        used.add(best.uid)
        used_slots[(best.src, best.kind)] = used_slots.get(
            (best.src, best.kind), 0) + 1
    stats["budget_skipped"] = max(0, len(wish) - len(sel))
    return sel, stats


def generate_targets(items: Sequence[sv.Item], *, tables: dict | None = None,
                     k: int = 4, seed: int = 0, max_sel: int = 12,
                     value_floor: float = 0.0, jitter: float = 0.35,
                     tau: float = 0.02,
                     kinds: Sequence[str] = GEN_KINDS,
                     round_no: int = 1, health: float = 25.0,
                     stamina: float = 5.0,
                     board: tuple[int, int] = BOARD,
                     ) -> tuple[list[TargetGraph], dict]:
    """物品集 → K 个多样候选目标图（候选 0=确定性贪心；1..K−1=抖动/扰动）。

    返回 (candidates, build_info)。`registrations` 逐候选携带表外登记。
    """
    tables = tables or load_tables()
    items_t = tuple(items)
    ks = tuple(str(x) for x in kinds)
    present = {int(it.gid) for it in items_t}
    wish, regs = build_wishlist(items_t, tables, kinds=ks)
    const, n_meta_ring = _body_body_const(items_t, tables)
    cap = slot_counts(items_t, kinds=ks)
    regs = dict(regs)
    regs["n_ring_meta_excluded"] = int(n_meta_ring)
    regs["wishlist_size"] = len(wish)
    regs["wishlist_positive"] = sum(1 for r in wish if r.value > 0)
    regs["wishlist_measured"] = sum(1 for r in wish if r.measured)
    regs["theta_covered"] = sum(1 for it in items_t
                                if int(it.gid) in tables["theta"])
    regs["n_items"] = len(items_t)
    regs["kinds"] = list(ks)
    out: list[TargetGraph] = []
    build_info: dict[str, Any] = {"wishlist": len(wish), "const_value": const,
                                  "kinds": ks}
    seen_sigs: set = set()
    for c in range(int(k)):
        rng = random.Random(int(seed) * 1000003 + c) if c else None
        forced: list[Rel] = []
        label = "greedy"
        if c:
            label = "jitter%d" % c
            # 结构扰动：以概率强制先选一条次优关系（跳过 top-1）——
            # 与纯抖动共用 rng，确定性可复现
            if rng.random() < 0.5 and len(wish) > 2:
                forced = [wish[rng.randrange(1, min(len(wish), 6))]]
                label = "perturb%d" % c
        sel, stats = _greedy_select(
            wish, cap, tables, present, max_sel=max_sel,
            value_floor=value_floor,
            rng=(None if rng is None else rng), jitter=(0.0 if rng is None
                                                        else jitter),
            forced=forced)
        # 多样性底限：与已出候选同签名 → 结构变异（换最后一条 / 减一条）
        for _try in range(6):
            sig = tuple(sorted(r.uid for r in sel))
            if sig not in seen_sigs or c == 0 or len(wish) <= 1:
                break
            if rng is None:
                break
            alt = [r for r in wish if r.uid not in {x.uid for x in sel}]
            head = list(sel[:-1])
            from collections import Counter as _C
            head_cnt = _C((r.src, r.kind) for r in head)
            alt = [r for r in alt if head_cnt.get((r.src, r.kind), 0)
                   < max(1, cap.get((r.src, r.kind), 0))]
            if sel and alt and rng.random() < 0.5:
                pick = alt[rng.randrange(min(len(alt), 8))]
                sel = head + [pick]
                label = "swap%d" % c
            elif len(sel) > 1:
                sel = sel[:-1]
                label = "trim%d" % c
            else:
                break
        seen_sigs.add(tuple(sorted(r.uid for r in sel)))
        # 阶段 1 分层（τ）：高价值关系=强保档（阶段 2 加权 + 松弛账分级）
        sel = [Rel(src=r.src, dst=r.dst, kind=r.kind, value=r.value,
                   measured=r.measured, estimated=r.estimated, tier=r.tier,
                   priority=("high" if float(r.value) >= float(tau) else "low"),
                   src_gid=r.src_gid, dst_gid=r.dst_gid, struct=r.struct,
                   truth_gate=r.truth_gate) for r in sel]
        cand_regs = dict(regs)
        cand_regs.update(stats)
        cand_regs["tau"] = float(tau)
        cand_regs["n_high"] = sum(1 for r in sel if r.priority == "high")
        cand_regs["n_low"] = sum(1 for r in sel if r.priority == "low")
        out.append(TargetGraph(
            items=items_t, relations=tuple(sel), const_value=const,
            meta_potential=_meta_potential(sel, tables, present),
            round_no=int(round_no), health=float(health),
            stamina=float(stamina), seed=int(seed), label=label,
            registrations=cand_regs, tau=float(tau)))
    build_info["candidates"] = out
    return out, build_info


# =========================================================================
# 落地后实际关系（诊断/松弛清单用；与 eval 侧同口径）
# =========================================================================

def realized_edge_keys(rows: Sequence[Sequence[int]]
                       ) -> dict[tuple[int, int, str], int]:
    """布局行 → 实际边多重集 {(src_gid, dst_gid, kind): count}（IR v4 口径）。"""
    from sim.edge_lab import ALL_KINDS, enumerate_edges
    out: dict[tuple[int, int, str], int] = {}
    for e in enumerate_edges([list(r) for r in rows], kinds=ALL_KINDS):
        k = (int(e["src_gid"]), int(e["dst_gid"]), str(e["kind"]))
        out[k] = out.get(k, 0) + 1
    return out


__all__ = ["SCHEMA", "REL_KINDS", "STAR_KINDS", "NEW_KINDS", "GEN_KINDS",
           "STRUCT_REL_KINDS", "TRUTH_GATE", "RING_GIDS", "RING_EXCLUDED",
           "ring_related", "meta_touches_ring",
           "CONTAINS_KIND", "EMBEDDED_KIND",
           "CARD_CHAIN_KIND", "CHARGE_STEP_KIND",
           "BOARD", "GenError", "Rel", "TargetGraph",
           "load_tables", "phi_lookup", "phi_triple_measured", "star_offsets0",
           "star_cells_of", "effective_stars", "socket_count_of",
           "socket_cells_of", "charge_paths_of",
           "charge_path_lengths", "kind_structs",
           "slot_counts", "build_wishlist",
           "generate_targets", "realized_edge_keys", "truth_char",
           "tier_estimate", "contains_delivery_gate", "BODIES_TBL",
           "EDGES_TBL", "META_TBL", "CLASSES_TBL"]
