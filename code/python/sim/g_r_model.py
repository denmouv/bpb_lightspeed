#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""sim.g_r_model —— S5.349：``g_r(S)`` 一阶 + r 交互（Harsanyi 截断的 r 版）。

模型（差异参数化，档内对比消去对手池/档效应）：
    对同 r 的两集 A、B（互打 HP 差均值 y）：
        y(A,B) = Σ_i θ_i·d_i + (r−r̄)·Σ_i η_i·d_i + Σ_i δ_i·q_i + ε
        d_i = c_A,i − c_B,i ；q_i = [c_A,i(c_A,i−1) − c_B,i(c_B,i−1)]/2
    θ = 物品边际（r̄ 处）；η = 边际的 r 斜率（交互项，**仅在留出有增量才保留**）；
    δ = 同物品副本的二次（数量轴）项（同为可选，OOF 判据决定）。

    S5.361 扩展（η/δ 补项 + 过拟合控制）：
      * `theta_diag0` / `theta_inter_diag0`：数量二次项收缩为**单一共享 δ0**
        （δ_i ≡ δ0，1 列）——数量轴的「全局饱和」假设；
      * `theta_inter_group` / `theta_inter_diag_group`：η 的**分层收缩**（两层先验
        η_i = μ_group(i) + u_i）：组均值 μ（按物品 type 分组，弱惩罚）+
        个体偏差 u（强惩罚，`RESID_PEN` 倍 α）；δ 同理（θ 无组语义，δ0 共享头 +
        个体偏差 u'）。组映射由 `groups` 参数传入（缺 → 硬报错）。

    收缩判据（预注册，S5.361）：个体残差列（tag 以 `_res` 结尾）惩罚 = `RESID_PEN`×α；
    组头/共享头惩罚 = α；θ 惩罚 = α。

留出（OOF，预注册）：按**集**分组 5 折（同档内轮转分配）——训练边 = 两端
均不在留出折的边；评估边 = 恰有一端在留出折。逐留出集聚合（权重=场次）：
    y_S = Σ w_e y_e / Σ w_e ；ŷ_S = Σ w_e ŷ_e / Σ w_e
指标：集级 pooled ρ（Pearson/Spearman）、逐档 Spearman、top-k 重合、
口径（edge ρ）；模型对照 = 分折重采样的 Δρ 95%CI（cluster bootstrap，
重采样单位=集）。

对照 S5.326（一阶集级 ρ=0.845，**另一数据框**：敏感集框 / r1 / cross_opp）
另实现 `setlevel_theta`（y_S = b_r + Σθ_i c_Si 的直接拟合）供跨框读数对照
与逐档 θ_r 排序（判据①）。

CLI：

    python -m sim.g_r_model fit --tiers-dir <matrix 目录> \
        --out sim/data/g_r_model_v0.json [--seed 20260916] [--folds 5]

预测接口见 `GRModel`（load → `marginal(gid, r, k)` / `predict_counts`）。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import random
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

SCHEMA_MODEL = "bpb.g_r_model.v0"

MODEL_KINDS = ("tier_only", "theta", "theta_inter", "theta_diag",
               "theta_inter_diag", "theta_inter_band",
               "theta_diag0", "theta_inter_diag0",
               "theta_inter_group", "theta_inter_diag_group")

# 分层收缩：个体残差列相对惩罚乘子（η_i = μ_group + u_i，u 先验更紧）
RESID_PEN = 10.0

ALPHAS = (0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0)


class GRModelError(ValueError):
    """模型层硬错误（帧不完整/未知 kind/文件损坏——不静默）。"""


# ---------------------------------------------------------------------------
# 帧构建
# ---------------------------------------------------------------------------

def load_tier_docs(paths: str | os.PathLike | Sequence[str | os.PathLike]
                   ) -> list[dict[str, Any]]:
    if isinstance(paths, (str, os.PathLike)):
        p = str(paths)
        files = sorted(glob.glob(os.path.join(p, "tier_*.json"))) if os.path.isdir(p) else [p]
    else:
        files = [str(x) for x in paths]
    if not files:
        raise GRModelError(f"未找到 tier 文件: {paths}")
    docs = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            doc = json.load(fh)
        if doc.get("schema") != "bpb.s5349.tier.v1":
            raise GRModelError(f"tier schema 不符: {f} -> {doc.get('schema')!r}")
        docs.append(doc)
    docs.sort(key=lambda d: int(d["r"]))
    return docs


def build_frame(tier_docs: Sequence[Mapping[str, Any]], *,
                min_count: int = 2) -> dict[str, Any]:
    """tier docs → 差异回归帧（sets / edges / vocab / totals）。"""
    sets: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    totals: dict[int, int] = {}
    n_battles = 0
    for doc in tier_docs:
        r = int(doc["r"])
        counts_by_id: dict[str, dict[int, int]] = {}
        for sd in doc.get("sets") or []:
            cnt: dict[int, int] = {}
            for g in sd["gids"]:
                cnt[int(g)] = cnt.get(int(g), 0) + 1
            counts_by_id[str(sd["set_id"])] = cnt
            for g, c in cnt.items():
                totals[g] = totals.get(g, 0) + c
            sets.append({"r": r, "set_id": str(sd["set_id"]),
                         "origin": str(sd.get("origin") or ""),
                         "value": float(sd.get("value") or 0.0),
                         "counts": cnt})
        for ed in doc.get("edges") or []:
            n = int(ed.get("n") or 0)
            if n <= 0:
                continue
            edges.append({"r": r, "a": str(ed["a"]), "b": str(ed["b"]),
                          "y": float(ed["hp_sum"]) / n, "w": float(n),
                          "n": n})
            n_battles += n
    vocab = sorted(g for g, c in totals.items() if c >= int(min_count))
    frame = {
        "sets": sets, "edges": edges, "vocab": vocab,
        "totals": totals, "n_battles": n_battles,
        "r_values": sorted({s["r"] for s in sets}),
        "n_tiers": len({s["r"] for s in sets}),
        "min_count": int(min_count),
    }
    if not edges:
        raise GRModelError("帧无边记录（tier docs 缺 edges）")
    return frame


def r_bar(frame: Mapping[str, Any]) -> float:
    rs = [int(e["r"]) for e in frame["edges"]]
    return float(sum(rs)) / len(rs)


def band_index(r: int) -> int:
    """交互带：r≤6 → 0，7-12 → 1，13-18 → 2（分档交互项用）。"""
    r = int(r)
    return 0 if r <= 6 else (1 if r <= 12 else 2)


# ---------------------------------------------------------------------------
# 设计矩阵 / 岭回归
# ---------------------------------------------------------------------------

def feature_names(kind: str, vocab: Sequence[int], *,
                  groups: Sequence[str] | None = None
                  ) -> list[tuple[int, str]]:
    """特征列名；(gid, tag)；gid=-1 表示共享列/组列（tag 内嵌组标签）。"""
    if kind not in MODEL_KINDS:
        raise GRModelError(f"未知 kind={kind!r}（可选 {MODEL_KINDS}）")
    if kind == "tier_only":
        return []
    names: list[tuple[int, str]] = [(int(g), "theta") for g in vocab]
    if kind in ("theta_inter", "theta_inter_diag", "theta_inter_diag0"):
        names += [(int(g), "eta") for g in vocab]
    if kind in ("theta_diag", "theta_inter_diag"):
        names += [(int(g), "delta") for g in vocab]
    if kind == "theta_inter_band":
        for b in (0, 1):                      # 2 个自由度（相对 band2）
            names += [(int(g), f"eta_band{b}") for g in vocab]
    if kind in ("theta_diag0", "theta_inter_diag0"):
        names += [(-1, "delta0")]
    if kind in ("theta_inter_group", "theta_inter_diag_group"):
        if groups is None:
            raise GRModelError(f"kind={kind} 需要 groups（gid→组标签映射）")
        labs = sorted({str(x) for x in groups})
        if len(labs) < 2:
            raise GRModelError(f"kind={kind} 组数 <2（{labs}）")
        names += [(-1, f"eta_group:{L}") for L in labs]
        names += [(int(g), "eta_res") for g in vocab]
    if kind == "theta_inter_diag_group":
        names += [(-1, "delta0")]
        names += [(int(g), "delta_res") for g in vocab]
    return names


def feature_penalty(names: Sequence[tuple[int, str]], *,
                    resid_pen: float = RESID_PEN) -> np.ndarray:
    """逐列惩罚乘子（分层收缩）：个体残差列 ×resid_pen，其余 ×1。"""
    return np.asarray([float(resid_pen) if str(t).endswith("_res") else 1.0
                       for _g, t in names], dtype=float)


def build_design(frame: Mapping[str, Any], kind: str, *,
                 groups: Mapping[int, str] | None = None
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[int, str]]]:
    """帧 → (X, y, w, 特征名)；特征列见 `feature_names`。"""
    vocab = [int(g) for g in frame["vocab"]]
    idx = {g: i for i, g in enumerate(vocab)}
    gseq = ([groups.get(int(g), "_missing") for g in vocab]
            if groups is not None else None)
    names = feature_names(kind, vocab, groups=gseq)
    rbar = r_bar(frame)
    counts = {s["set_id"]: s["counts"] for s in frame["sets"]}
    edges = frame["edges"]
    n_edges, n_vocab = len(edges), len(vocab)
    D = np.zeros((n_edges, n_vocab), dtype=float)      # d_i = c_A − c_B
    Q = np.zeros((n_edges, n_vocab), dtype=float)      # q_i = 二次差
    for row, e in enumerate(edges):
        ca = counts[e["a"]]
        cb = counts[e["b"]]
        for j, g in enumerate(vocab):
            a = ca.get(g, 0)
            b_ = cb.get(g, 0)
            D[row, j] = a - b_
            Q[row, j] = (a * (a - 1) - b_ * (b_ - 1)) / 2.0
    rr = np.asarray([float(e["r"]) - rbar for e in edges])
    band = np.asarray([band_index(e["r"]) for e in edges])
    y = np.asarray([e["y"] for e in edges], dtype=float)
    w = np.asarray([e["w"] for e in edges], dtype=float)
    X = np.zeros((n_edges, len(names)), dtype=float)
    for col, (g, tag) in enumerate(names):
        if tag == "theta":
            X[:, col] = D[:, idx[g]]
        elif tag == "eta" or tag == "eta_res":
            X[:, col] = rr * D[:, idx[g]]
        elif tag == "delta" or tag == "delta_res":
            X[:, col] = Q[:, idx[g]]
        elif tag.startswith("eta_band"):
            X[:, col] = D[:, idx[g]] * (band == int(tag[-1]))
        elif tag.startswith("eta_group:"):
            lab = tag.split(":", 1)[1]
            members = [j for j, gg in enumerate(gseq) if gg == lab]
            if not members:
                raise GRModelError(f"组列 {lab!r} 无成员（groups 映射缺）")
            X[:, col] = rr * D[:, members].sum(axis=1)
        elif tag == "delta0":
            X[:, col] = Q.sum(axis=1)
        else:
            raise GRModelError(f"未知特征 tag={tag!r}")
    return X, y, w, names


def fit_ridge(X: np.ndarray, y: np.ndarray, w: np.ndarray,
              alpha: float, pen: np.ndarray | None = None) -> np.ndarray:
    """加权岭回归（含 λ 截距不惩罚——本模型无截距列）。

    pen：逐列惩罚乘子（None → 全 1；分层收缩用 `feature_penalty`）。
    """
    Xw = X * np.sqrt(w)[:, None]
    yw = y * np.sqrt(w)
    n_feat = X.shape[1]
    pv = np.ones(n_feat) if pen is None else np.asarray(pen, dtype=float)
    A = Xw.T @ Xw + float(alpha) * np.diag(pv)
    b = Xw.T @ yw
    return np.linalg.solve(A, b)


def inner_alpha(X: np.ndarray, y: np.ndarray, w: np.ndarray,
                groups: np.ndarray, *, alphas: Sequence[float] = ALPHAS,
                n_folds: int = 4, seed: int = 0,
                pen: np.ndarray | None = None) -> float:
    """训练折内 4 折（按集分组）选 λ（加权 MSE 最小）。"""
    uniq = sorted(set(groups.tolist()))
    rng = random.Random(int(seed))
    rng.shuffle(uniq)
    fold_of = {g: i % int(n_folds) for i, g in enumerate(uniq)}
    gf = np.asarray([fold_of[g] for g in groups.tolist()])
    best_alpha, best_err = float(alphas[0]), float("inf")
    for alpha in alphas:
        err = tot = 0.0
        for f in range(int(n_folds)):
            tr = gf != f
            va = ~tr
            if not tr.any() or not va.any():
                continue
            beta = fit_ridge(X[tr], y[tr], w[tr], alpha, pen)
            pred = X[va] @ beta
            err += float(np.sum(w[va] * (y[va] - pred) ** 2))
            tot += float(np.sum(w[va]))
        if tot > 0 and err / tot < best_err:
            best_err = err / tot
            best_alpha = float(alpha)
    return best_alpha


# ---------------------------------------------------------------------------
# OOF
# ---------------------------------------------------------------------------

def assign_folds(frame: Mapping[str, Any], *, n_folds: int = 5,
                 seed: int = 20260916) -> dict[str, int]:
    """同档内轮转分配折（集为单位；每档 2..k 折覆盖）。"""
    rng = random.Random(int(seed))
    out: dict[str, int] = {}
    for r in sorted({s["r"] for s in frame["sets"]}):
        ids = sorted(s["set_id"] for s in frame["sets"] if s["r"] == r)
        rng.shuffle(ids)
        for i, sid in enumerate(ids):
            out[sid] = i % max(2, int(n_folds))
    return out


def _pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 3 or float(np.std(a)) == 0 or float(np.std(b)) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _rank(x: np.ndarray) -> np.ndarray:
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x), dtype=float)
    ranks[order] = np.arange(len(x), dtype=float)
    # 平均同分秩
    i = 0
    xs = x[order]
    while i < len(x):
        j = i
        while j + 1 < len(x) and xs[j + 1] == xs[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = (i + j) / 2.0
        i = j + 1
    return ranks


def _spearman(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 3:
        return None
    return _pearson(_rank(a), _rank(b))


def oof_predict(frame: Mapping[str, Any], kind: str, *, n_folds: int = 5,
                seed: int = 20260916,
                groups: Mapping[int, str] | None = None) -> dict[str, Any]:
    """OOF：逐折训练（含内层 λ）→ 逐集聚合留出读数。"""
    fold_of = assign_folds(frame, n_folds=n_folds, seed=seed)
    counts = {s["set_id"]: s["counts"] for s in frame["sets"]}
    rbar = r_bar(frame)
    result: dict[str, Any] = {"kind": kind, "per_set": {}, "edge": [],
                              "folds": fold_of, "alphas": []}
    if kind == "tier_only":
        for r in sorted({s["r"] for s in frame["sets"]}):
            for f in range(max(2, int(n_folds))):
                train = [e for e in frame["edges"]
                         if fold_of[e["a"]] != f and fold_of[e["b"]] != f
                         and e["r"] == r]
                tot = sum(e["w"] for e in train)
                val = (sum(e["w"] * e["y"] for e in train) / tot) if tot else 0.0
                for s in frame["sets"]:
                    if s["r"] != r or fold_of[s["set_id"]] != f:
                        continue
                    result["per_set"][s["set_id"]] = {
                        "r": r, "y": None, "pred": float(val),
                        "y_weighted": None, "w": 0.0, "n_edges": 0,
                        "tier_pred": float(val)}
        _aggregate_observed(frame, result, fold_of)
        return result

    X, y, w, names = build_design(frame, kind, groups=groups)
    pen = feature_penalty(names)
    fa = np.asarray([fold_of[e["a"]] for e in frame["edges"]])
    fb = np.asarray([fold_of[e["b"]] for e in frame["edges"]])
    for f in range(max(2, int(n_folds))):
        tr = (fa != f) & (fb != f)
        ev = ((fa == f) & (fb != f)) | ((fb == f) & (fa != f))
        if not tr.any() or not ev.any():
            continue
        groups = np.asarray([f"{e['r']}:{e['a']}" for e, keep in
                             zip(frame["edges"], tr) if keep])
        alpha = inner_alpha(X[tr], y[tr], w[tr], groups, seed=seed + f, pen=pen)
        result["alphas"].append(alpha)
        beta = fit_ridge(X[tr], y[tr], w[tr], alpha, pen)
        pred = X[ev] @ beta
        for pos, row in enumerate(np.nonzero(ev)[0]):
            e = frame["edges"][int(row)]
            sid = e["a"] if fold_of[e["a"]] == f else e["b"]
            rec = result["per_set"].setdefault(sid, {
                "r": e["r"], "w": 0.0, "y_sum": 0.0, "pred_sum": 0.0,
                "n_edges": 0})
            rec["w"] += float(e["w"])
            rec["y_sum"] += float(e["w"]) * float(e["y"])
            rec["pred_sum"] += float(e["w"]) * float(pred[pos])
            rec["n_edges"] += 1
            result["edge"].append({"r": e["r"], "set_id": sid,
                                   "y": e["y"], "pred": float(pred[pos])})
    for sid, rec in result["per_set"].items():
        if rec["w"] > 0:
            rec["y"] = rec["y_sum"] / rec["w"]
            rec["pred"] = rec["pred_sum"] / rec["w"]
        rec.pop("y_sum", None)
        rec.pop("pred_sum", None)
    return result


def _aggregate_observed(frame: Mapping[str, Any], result: dict[str, Any],
                        fold_of: Mapping[str, int]) -> None:
    """（tier_only 用）补全观测聚合 y_S（仅用训练集边）。"""
    for s in frame["sets"]:
        sid = s["set_id"]
        f = fold_of[sid]
        edges = [e for e in frame["edges"]
                 if ((e["a"] == sid and fold_of[e["b"]] != f)
                     or (e["b"] == sid and fold_of[e["a"]] != f))]
        rec = result["per_set"].setdefault(sid, {"r": s["r"], "w": 0.0,
                                                 "n_edges": 0})
        for e in edges:
            sign = 1.0 if e["a"] == sid else -1.0
            rec["w"] += e["w"]
            rec["n_edges"] += 1
        if rec["w"] > 0:
            rec["y"] = sum((e["w"] * e["y"] * (1.0 if e["a"] == sid else -1.0))
                           for e in edges) / rec["w"]


def evaluate_oof(frame: Mapping[str, Any], oof: Mapping[str, Any]
                 ) -> dict[str, Any]:
    """留出读数：pooled ρ / 逐档 ρ / top-k 重合 / edge ρ。"""
    rows = []
    for s in frame["sets"]:
        rec = oof["per_set"].get(s["set_id"])
        if not rec or rec.get("y") is None or rec.get("pred") is None:
            continue
        if rec.get("n_edges", 0) < 3:
            continue
        rows.append((int(s["r"]), float(rec["y"]), float(rec["pred"])))
    if len(rows) < 5:
        return {"n_sets": len(rows), "pooled_rho": None, "pooled_spearman": None}
    ys = np.asarray([x[1] for x in rows])
    ps = np.asarray([x[2] for x in rows])
    per_tier = {}
    tiers = sorted({x[0] for x in rows})
    top_hits = []
    for r in tiers:
        sub = [(y, p) for rr, y, p in rows if rr == r]
        if len(sub) < 4:
            continue
        yy = np.asarray([s[0] for s in sub])
        pp = np.asarray([s[1] for s in sub])
        per_tier[str(r)] = {"n": len(sub), "rho": _pearson(yy, pp),
                            "spearman": _spearman(yy, pp)}
        k = max(2, min(5, len(sub) // 2))
        oy = set(np.argsort(-yy)[:k].tolist())
        op = set(np.argsort(-pp)[:k].tolist())
        top_hits.append(len(oy & op) / k)
    edge_rows = oof.get("edge") or []
    edge_rho = None
    if len(edge_rows) >= 10:
        edge_rho = _pearson(np.asarray([e["y"] for e in edge_rows]),
                            np.asarray([e["pred"] for e in edge_rows]))
    return {
        "n_sets": len(rows), "pooled_rho": _pearson(ys, ps),
        "pooled_spearman": _spearman(ys, ps), "edge_rho": edge_rho,
        "per_tier": per_tier,
        "topk_overlap_mean": (sum(top_hits) / len(top_hits)) if top_hits else None,
        "y_pred": [[float(y), float(p)] for y, p in zip(ys, ps)],
    }


def bootstrap_delta_rho(pred_a: Mapping[str, tuple[float, float]],
                        pred_b: Mapping[str, tuple[float, float]], *,
                        n_boot: int = 2000, seed: int = 20260916
                        ) -> dict[str, Any]:
    """集簇自助：ρ(A) − ρ(B) 的 95%CI（重采样单位=集）。"""
    ids = sorted(set(pred_a) & set(pred_b))
    if len(ids) < 5:
        return {"delta": None, "ci95": None, "n_sets": len(ids)}
    ys = np.asarray([pred_a[i][0] for i in ids])
    pa = np.asarray([pred_a[i][1] for i in ids])
    pb = np.asarray([pred_b[i][1] for i in ids])
    rng = random.Random(int(seed))
    vals = []
    n = len(ids)
    for _ in range(int(n_boot)):
        idx = [rng.randrange(n) for _ in range(n)]
        ra = _pearson(ys[idx], pa[idx])
        rb = _pearson(ys[idx], pb[idx])
        if ra is None or rb is None:
            continue
        vals.append(ra - rb)
    vals.sort()
    delta = (_pearson(ys, pa) or 0.0) - (_pearson(ys, pb) or 0.0)
    return {"delta": float(delta), "n_boot": len(vals),
            "ci95": [float(vals[int(0.025 * len(vals))]),
                     float(vals[min(len(vals) - 1, int(0.975 * len(vals)))])]
            if vals else None, "n_sets": len(ids)}


def compare_kinds(frame: Mapping[str, Any], kinds: Sequence[str] = MODEL_KINDS,
                  *, n_folds: int = 5, seed: int = 20260916,
                  groups: Mapping[int, str] | None = None
                  ) -> dict[str, Any]:
    """逐 kind OOF + 与 `theta` 的 Δρ 自助 CI（对照 S5.326 判据 J4 口径）。"""
    oofs = {k: oof_predict(frame, k, n_folds=n_folds, seed=seed, groups=groups)
            for k in kinds}
    out: dict[str, Any] = {}
    base = None
    for k in kinds:
        ev = evaluate_oof(frame, oofs[k])
        out[k] = {"metrics": {kk: vv for kk, vv in ev.items()
                              if kk not in ("y_pred", "per_tier")},
                  "per_tier": ev.get("per_tier")}
        if k == "theta":
            base = ev
    if base is not None:
        base_pred = {s["set_id"]: (rec["y"], rec["pred"])
                     for s in frame["sets"]
                     if (rec := oofs["theta"]["per_set"].get(s["set_id"]))
                     and rec.get("y") is not None}
        for k in kinds:
            if k == "theta":
                continue
            pred = {s["set_id"]: (rec["y"], rec["pred"])
                    for s in frame["sets"]
                    if (rec := oofs[k]["per_set"].get(s["set_id"]))
                    and rec.get("y") is not None}
            out[k]["delta_vs_theta"] = bootstrap_delta_rho(pred, base_pred,
                                                           seed=seed)
    return {"kinds": out, "oof_raw": {k: oofs[k] for k in kinds}}


# ---------------------------------------------------------------------------
# 全量拟合 → 模型文件
# ---------------------------------------------------------------------------

def fit_final(frame: Mapping[str, Any], kind: str, *, seed: int = 20260916,
              groups: Mapping[int, str] | None = None,
              resid_pen: float = RESID_PEN) -> dict[str, Any]:
    """全量拟合（λ 用内层 4 折选）+ 档均值 b_r（绝对尺度）。"""
    if kind not in MODEL_KINDS:
        raise GRModelError(f"未知 kind={kind!r}")
    rbar = r_bar(frame)
    tier_mean: dict[str, float] = {}
    for r in sorted({s["r"] for s in frame["sets"]}):
        vals = []
        for s in frame["sets"]:
            if s["r"] != r:
                continue
            es = [e for e in frame["edges"]
                  if e["a"] == s["set_id"] or e["b"] == s["set_id"]]
            tot = sum(e["w"] for e in es)
            if tot:
                vals.append((s["set_id"],
                             sum(e["w"] * e["y"] * (1 if e["a"] == s["set_id"]
                                                    else -1) for e in es) / tot))
        if vals:
            tier_mean[str(r)] = float(sum(v for _s, v in vals) / len(vals))
    if kind == "tier_only":
        return {"kind": kind, "r_bar": rbar, "vocab": [],
                "theta": {}, "eta": {}, "delta": {}, "tier_mean": tier_mean}
    X, y, w, names = build_design(frame, kind, groups=groups)
    pen = feature_penalty(names, resid_pen=resid_pen)
    grp = np.asarray([f"{e['r']}:{e['a']}" for e in frame["edges"]])
    alpha = inner_alpha(X, y, w, grp, seed=seed, pen=pen)
    beta = fit_ridge(X, y, w, alpha, pen)
    vocab = [int(g) for g in frame["vocab"]]
    theta: dict[str, float] = {}
    eta: dict[str, float] = {}
    delta: dict[str, float] = {}
    eta_group: dict[str, float] = {}
    delta0: float | None = None
    for col, (g, tag) in enumerate(names):
        val = float(beta[col])
        if tag == "theta":
            theta[str(g)] = val
        elif tag == "eta":
            eta[str(g)] = val
        elif tag == "delta":
            delta[str(g)] = val
        elif tag == "eta_res":
            eta[str(g)] = eta.get(str(g), 0.0) + val
        elif tag == "delta_res":
            delta[str(g)] = delta.get(str(g), 0.0) + val
        elif tag == "delta0":
            delta0 = val
        elif tag.startswith("eta_group:"):
            eta_group[tag.split(":", 1)[1]] = val
    if eta_group:
        # η_i = μ_group(i) + u_i（组头 + 个体偏差）
        for g in vocab:
            lab = str((groups or {}).get(int(g), "_missing"))
            mu = float(eta_group.get(lab, 0.0))
            eta[str(g)] = mu + eta.get(str(g), 0.0)
    if delta0 is not None:
        for g in vocab:
            delta[str(g)] = float(delta0) + delta.get(str(g), 0.0)
    out = {"kind": kind, "r_bar": rbar, "vocab": [str(g) for g in vocab],
           "theta": theta, "eta": eta, "delta": delta,
           "tier_mean": tier_mean, "alpha": float(alpha)}
    if eta_group:
        out["eta_group"] = eta_group
    if delta0 is not None:
        out["delta0"] = float(delta0)
    if resid_pen != RESID_PEN:
        out["resid_pen"] = float(resid_pen)
    return out


def setlevel_theta(frame: Mapping[str, Any], *, r: int | None = None,
                   alpha: float | None = None, seed: int = 20260916
                   ) -> dict[str, float]:
    """直接集级一阶拟合 y_S = b_r + Σ θ_i c_Si（对照 S5.326 口径 / 判据①）。

    r=None → 全帧（b_r 档固定效应：先逐档中心化再合并）；r=k → 单档
    （无截距中心化）。返回 {gid: θ}（未见 gid 缺省）。
    """
    sets = [s for s in frame["sets"] if r is None or int(s["r"]) == int(r)]
    edges = [e for e in frame["edges"] if r is None or int(e["r"]) == int(r)]
    if not sets or not edges:
        return {}
    y = np.zeros(len(sets))
    ids = [s["set_id"] for s in sets]
    idx = {sid: i for i, sid in enumerate(ids)}
    for i, s in enumerate(sets):
        es = [e for e in edges if e["a"] == s["set_id"] or e["b"] == s["set_id"]]
        tot = sum(e["w"] for e in es)
        y[i] = (sum(e["w"] * e["y"] * (1 if e["a"] == s["set_id"] else -1)
                    for e in es) / tot) if tot else 0.0
    if r is None:
        for rr in sorted({s["r"] for s in sets}):
            sub = [idx[s["set_id"]] for s in sets if s["r"] == rr]
            if sub:
                y[sub] -= float(np.mean(y[sub]))
    vocab = sorted({int(g) for s in sets for g in s["counts"]})
    col = {g: i for i, g in enumerate(vocab)}
    X = np.zeros((len(sets), len(vocab)))
    for i, s in enumerate(sets):
        for g, c in s["counts"].items():
            X[i, col[int(g)]] = c
    w = np.ones(len(sets))
    if alpha is None:
        groups = np.asarray([f"{s['r']}:{s['set_id']}" for s in sets])
        alpha = inner_alpha(X, y, w, groups, seed=seed)
    beta = fit_ridge(X, y, w, float(alpha))
    return {str(g): float(beta[col[g]]) for g in vocab}


def save_model(model: Mapping[str, Any], path: str | os.PathLike) -> None:
    doc = dict(model)
    doc["schema"] = SCHEMA_MODEL
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)


def load_model(path: str | os.PathLike) -> "GRModel":
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema") != SCHEMA_MODEL:
        raise GRModelError(f"模型 schema 不符: {doc.get('schema')!r}")
    return GRModel(doc)


class GRModel:
    """``g_r(S)`` 预测面（load → marginal/predict_counts）。"""

    def __init__(self, doc: Mapping[str, Any]) -> None:
        self.kind = str(doc.get("kind") or "theta")
        self.r_bar = float(doc.get("r_bar") or 0.0)
        self.theta = {int(k): float(v) for k, v in (doc.get("theta") or {}).items()}
        self.eta = {int(k): float(v) for k, v in (doc.get("eta") or {}).items()}
        self.delta = {int(k): float(v) for k, v in (doc.get("delta") or {}).items()}
        self.tier_mean = {int(k): float(v)
                          for k, v in (doc.get("tier_mean") or {}).items()}
        self.doc = dict(doc)

    def term(self, gid: int, r: int, count: int = 1) -> float:
        """单 gid count 份在 r 的强度贡献（θ + r 交互 + 二次项）。"""
        gid, r, k = int(gid), int(r), int(count)
        val = self.theta.get(gid, 0.0) * k
        val += self.eta.get(gid, 0.0) * (r - self.r_bar) * k
        val += self.delta.get(gid, 0.0) * k * (k - 1) / 2.0
        return float(val)

    def marginal(self, gid: int, r: int, k: int = 1) -> float:
        """加第 k 份的边际（第 k 份 = term(k) − term(k−1)）。"""
        return self.term(gid, r, k) - self.term(gid, r, k - 1)

    def base(self, r: int) -> float:
        if int(r) in self.tier_mean:
            return self.tier_mean[int(r)]
        if not self.tier_mean:
            return 0.0
        near = min(self.tier_mean, key=lambda x: abs(x - int(r)))
        return self.tier_mean[near]

    def predict_counts(self, counts: Mapping[int, int], r: int) -> float:
        """集（gid→件数）在 r 的强度预测（绝对尺度 = b_r + Σ term）。"""
        val = self.base(r)
        for gid, c in counts.items():
            val += self.term(int(gid), int(r), int(c))
        return float(val)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cmd_fit(args: argparse.Namespace) -> int:
    docs = load_tier_docs(args.tiers_dir)
    frame = build_frame(docs, min_count=int(args.min_count))
    cmp = compare_kinds(frame, n_folds=int(args.folds), seed=int(args.seed))
    kinds = cmp["kinds"]
    print(json.dumps({"frame": {
        "n_sets": len(frame["sets"]), "n_edges": len(frame["edges"]),
        "n_battles": frame["n_battles"], "vocab": len(frame["vocab"]),
        "r_values": frame["r_values"]},
        "kinds": {k: v["metrics"] for k, v in kinds.items()}},
        ensure_ascii=False, indent=1))
    # 选 kind：theta 为基；交互/二次项仅在 Δρ>0 且 CI 下界>0 时纳入
    chosen = "theta"
    for k in ("theta_diag", "theta_inter", "theta_inter_diag"):
        dv = kinds.get(k, {}).get("delta_vs_theta") or {}
        if dv.get("delta") and dv.get("ci95") and dv["ci95"][0] > 0:
            chosen = k
    model = fit_final(frame, chosen, seed=int(args.seed))
    model["metrics"] = {k: {kk: vv for kk, vv in kinds[k]["metrics"].items()
                            if kk != "y_pred"} for k in kinds}
    model["delta_vs_theta"] = {k: kinds[k].get("delta_vs_theta")
                               for k in kinds}
    model["frame"] = {"n_sets": len(frame["sets"]),
                      "n_edges": len(frame["edges"]),
                      "n_battles": frame["n_battles"],
                      "vocab": len(frame["vocab"]),
                      "r_values": frame["r_values"],
                      "min_count": frame["min_count"],
                      "folds": int(args.folds), "seed": int(args.seed)}
    if args.extra_json:
        with open(args.extra_json, encoding="utf-8") as fh:
            model["frame"].update(json.load(fh))
    save_model(model, args.out)
    print(f"[g_r_model] kind={chosen} alpha={model.get('alpha')} -> {args.out}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sim.g_r_model")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("fit")
    p.add_argument("--tiers-dir", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--min-count", type=int, default=2)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--seed", type=int, default=20260916)
    p.add_argument("--extra-json", default=None)
    p.set_defaults(fn=_cmd_fit)
    args = ap.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
