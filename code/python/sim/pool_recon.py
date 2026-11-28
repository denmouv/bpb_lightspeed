"""sim.pool_recon —— S5.171 轨 A：对手池分布口径对账 + 重要性重加权归因。

背景（S5.163 L3 fight 面 2/4 fail）：
  真机整局自对弈 vs sim 直出的层内胜率差（10-14 Δ−0.094 sim 过弱 /
  15+ Δ+0.103 sim 过强）有两个候选来源：
    ① 分布面——sim 实际抽到的对手 (round, 玩家 wins, 对手物品数) 联合分布
       与真机 matchmaking 产出的联合分布不同（sim 经验池按 (round,wins)
       分层采样，但 sim 自身 run 动力学决定访问哪些 (round,wins) 单元）；
    ② 机制面——同一联合分布单元内，sim 战斗结算与真机有偏。
  本模块量化①并把它从总 Δ 中分离：**重要性重加权（IPW）**——把 sim 逐场
  样本按真机 (round, wins, 对手物品数) 联合分布重新加权，重算层内胜率；
  Δ 的变化量 = 分布面贡献，加权后残余 = 机制面贡献（残差归因）。

口径：
  - 输入行 = sim.l3_selfplay.fight_rows 产出的 m6.fight_result.v1 行
    （真机/sim 同 schema；键 round / wins_before / opp_n_items / winner）；
  - 单元 c = (round, wins_before, min(opp_n_items, n_cap))；
  - 分布距离按 (round, wins) 分层：对手物品数条件分布 TV / KL / 卡方
    （卡方 p 值用自实现 gammaincc，零外部依赖）；
  - IPW 权重 q_i：把真机单元质量 p_real(c) 摊给 sim 单元内样本；sim 无该
    单元支撑时按层级回退 (round,wins) → round（fallback_mass 记账），
    全无支撑 = uncovered（报告为分布面不可解释质量）。

判定口径（S5.171 双判据）：本模块输出**分布距离 + 分布面贡献**，供
  spec §21.7 分布面判据引用；层内胜率仅作回归护栏（不单独定 verdict）。

schema 冻结：REPORT_SCHEMA="m6.pool_recon.v1"（键序 FROZEN_REPORT_KEYS，
test 锁漂移即红）。
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from typing import Any, Sequence

from .duel_stats import band_of, layer_bands, layer_value
from .l3_selfplay import (InputError, audit_logs, canonicalize, fight_rows,
                          load_dir, require_dir_rows)

REPORT_SCHEMA = "m6.pool_recon.v1"
MODE = "l3_pool_dist"

# report 键序冻结（test 锁）
FROZEN_REPORT_KEYS: tuple[str, ...] = (
    "schema", "mode", "accounting", "dist", "reweight", "bands", "summary")

# 对手物品数封顶（长尾裁剪；15+ 段 15..40 全保留）
N_CAP_DEFAULT = 40
# 单元最小支撑（小于此的 (round,wins) 层不单独出分布距离，仅计入总表）
MIN_STRATUM_DEFAULT = 20


# ----------------------------------------------------------------------
# 基础统计
# ----------------------------------------------------------------------

def _cell(row: dict[str, Any], n_cap: int) -> tuple[int, int, int]:
    rnd = int(row.get("round", 0) or 0)
    wins = int(row.get("wins_before", 0) or 0)
    if wins < 0:
        wins = 0
    n = int(row.get("opp_n_items", 0) or 0)
    if n < 0:
        n = 0
    if n > n_cap:
        n = n_cap
    return (rnd, wins, n)


def _counts(rows: Sequence[dict[str, Any]], n_cap: int
            ) -> Counter:
    return Counter(_cell(r, n_cap) for r in rows)


def _probs(cnt: Counter) -> dict[Any, float]:
    tot = float(sum(cnt.values()))
    if tot <= 0:
        return {}
    return {k: v / tot for k, v in cnt.items()}


def tv_distance(p: dict[Any, float], q: dict[Any, float]) -> float:
    """全变差距离（0..1）：0.5 * Σ|p−q|（键并集）。"""
    keys = set(p) | set(q)
    return 0.5 * sum(abs(p.get(k, 0.0) - q.get(k, 0.0)) for k in keys)


def kl_divergence(p: dict[Any, float], q: dict[Any, float],
                  *, eps: float = 1e-3) -> float:
    """KL(p‖q)（加 eps 平滑防 inf；p/q 为概率时按 Σ 归一化后再算）。

    平滑口径：概率尺度加 eps（默认 1e-3，远小于单元概率量级
    1/n_cells）再归一——eps 过大（如 0.5）会把分布抹平使 KL 失真。
    """
    keys = set(p) | set(q)
    if not keys:
        return 0.0
    pc = {k: p.get(k, 0.0) + eps for k in keys}
    qc = {k: q.get(k, 0.0) + eps for k in keys}
    ps = sum(pc.values())
    qs = sum(qc.values())
    out = 0.0
    for k in keys:
        a = pc[k] / ps
        b = qc[k] / qs
        if a > 0 and b > 0:
            out += a * math.log(a / b)
    return out


def gammaincc(a: float, x: float) -> float:
    """正则化上不完全 Gamma 函数 Q(a,x)=Γ(a,x)/Γ(a)（数值食谱 gammq）。

    卡方分布右尾 p 值：chi2_sf(k, x) = gammaincc(k/2, x/2)。
    零外部依赖（sim 包保持纯 Python）。
    """
    if x < 0 or a <= 0:
        return 1.0
    if x == 0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        # 级数展开 P(a,x)，Q = 1 − P
        ap = a
        s = 1.0 / a
        d = s
        for _ in range(500):
            ap += 1.0
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-14:
                break
        p = s * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p))
    # 连分数展开 Q(a,x)
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b if abs(b) > tiny else 1.0 / tiny
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    q = math.exp(-x + a * math.log(x) - gln) * h
    return max(0.0, min(1.0, q))


def chi2_sf(dof: int, x: float) -> float:
    """卡方右尾 p 值（dof<=0 → 1.0）。"""
    if dof <= 0:
        return 1.0
    return gammaincc(dof / 2.0, x / 2.0)


def chi2_test(p: dict[Any, float], q: dict[Any, float],
              n_p: int, n_q: int) -> tuple[float, int, float]:
    """两分布同质性卡方：返回 (chi2, dof, p)。

    用概率与样本量还原期望计数（键并集；期望 <5 的键合并到「其他」桶）。
    """
    keys = sorted(set(p) | set(q), key=lambda k: str(k))
    if not keys or n_p <= 0 or n_q <= 0:
        return (0.0, 0, 1.0)
    obs_p = [p.get(k, 0.0) * n_p for k in keys]
    obs_q = [q.get(k, 0.0) * n_q for k in keys]
    chi2 = 0.0
    dof = 0
    small_chi2 = 0.0
    small_dof = 0
    for op, oq in zip(obs_p, obs_q):
        tot = op + oq
        if tot <= 0:
            continue
        exp_p = tot * n_p / (n_p + n_q)
        exp_q = tot * n_q / (n_p + n_q)
        if exp_p < 5 or exp_q < 5:
            small_chi2 += ((op - exp_p) ** 2 / exp_p if exp_p > 0 else 0.0)
            small_chi2 += ((oq - exp_q) ** 2 / exp_q if exp_q > 0 else 0.0)
            small_dof += 1
            continue
        chi2 += (op - exp_p) ** 2 / exp_p
        chi2 += (oq - exp_q) ** 2 / exp_q
        dof += 1
    if small_dof:
        # 低期望键合并为 1 个自由度的聚合桶（保守口径）
        chi2 += small_chi2
        dof += max(0, small_dof - 1)
    dof = max(0, dof - 1) if dof > 0 else 0
    return (chi2, dof, chi2_sf(dof, chi2))


# ----------------------------------------------------------------------
# 分布对账
# ----------------------------------------------------------------------

def dist_report(real_rows: Sequence[dict[str, Any]],
                sim_rows: Sequence[dict[str, Any]], *,
                n_cap: int = N_CAP_DEFAULT,
                min_stratum: int = MIN_STRATUM_DEFAULT,
                bands=None, layer_key: str = "round") -> dict[str, Any]:
    """(round,wins,对手物品数) 联合分布距离 + 分层条件分布距离。

    分层（层内条件 TV/边际）键 = layer_key：round（默认，L1 权威；
    单轮回合 r1..r18）；items=旧物品数段（已废止，仅历史对照）。
    """
    rc = _counts(real_rows, n_cap)
    sc = _counts(sim_rows, n_cap)
    rp, sp = _probs(rc), _probs(sc)
    joint_tv = tv_distance(rp, sp)
    joint_kl = kl_divergence(rp, sp)
    jc2, jdof, jp = chi2_test(rp, sp, len(real_rows), len(sim_rows))
    strata = []
    # 分层键 = (round, wins)
    by_strat_r: dict[tuple[int, int], Counter] = defaultdict(Counter)
    by_strat_s: dict[tuple[int, int], Counter] = defaultdict(Counter)
    for (rnd, wins, n), cnt in rc.items():
        by_strat_r[(rnd, wins)][n] += cnt
    for (rnd, wins, n), cnt in sc.items():
        by_strat_s[(rnd, wins)][n] += cnt
    for key in sorted(set(by_strat_r) | set(by_strat_s)):
        cr, cs = by_strat_r.get(key, Counter()), by_strat_s.get(key, Counter())
        nr, ns = sum(cr.values()), sum(cs.values())
        pr, ps = _probs(cr), _probs(cs)
        tv = tv_distance(pr, ps) if (nr and ns) else None
        kl = kl_divergence(pr, ps) if (nr and ns) else None
        c2, cdof, cp = (chi2_test(pr, ps, nr, ns) if (nr and ns)
                        else (None, None, None))
        entry: dict[str, Any] = {
            "round": key[0], "wins": key[1],
            "n_real": nr, "n_sim": ns,
            "mean_n_real": (sum(k * v for k, v in cr.items()) / nr
                            if nr else None),
            "mean_n_sim": (sum(k * v for k, v in cs.items()) / ns
                           if ns else None),
            "tv": tv, "kl": kl, "chi2": c2, "dof": cdof, "p": cp,
            "weak": (nr < min_stratum or ns < min_stratum),
        }
        strata.append(entry)
    # 边际：round / wins / n_items
    def _marg(cnt: Counter, idx: int) -> dict[str, float]:
        agg: Counter = Counter()
        for k, v in cnt.items():
            agg[str(k[idx])] += v
        return _probs(agg)

    def _marg_label(cnt: Counter, bands_, *, key: str) -> dict[str, float]:
        agg: Counter = Counter()
        if key == "round":
            for (rnd, _w, _n), v in cnt.items():
                lab = band_of(rnd, bands_) or "?"
                agg[lab] += v
            return _probs(agg)
        for (_rnd, _w, n), v in cnt.items():
            lab = band_of(n, bands_) or ("<3" if n < 3 else "?")
            agg[lab] += v
        return _probs(agg)

    bands_ = bands if bands is not None else layer_bands(layer_key)
    out = {
        "joint_tv": joint_tv,
        "joint_kl": joint_kl,
        "joint_chi2": jc2,
        "joint_dof": jdof,
        "joint_p": jp,
        "n_cells_real": len(rc),
        "n_cells_sim": len(sc),
        "strata": strata,
        "n_strata": len(strata),
        "n_strata_strong": sum(1 for s in strata if not s["weak"]),
        "mean_tv_strong": None,
        "marginal_round": {"real": _marg(rc, 0), "sim": _marg(sc, 0)},
        "marginal_wins": {"real": _marg(rc, 1), "sim": _marg(sc, 1)},
        "marginal_layer": {"real": _marg_label(rc, bands_, key=layer_key),
                           "sim": _marg_label(sc, bands_, key=layer_key)},
        "layer_key": layer_key,
    }
    strong = [s["tv"] for s in strata if not s["weak"] and s["tv"] is not None]
    if strong:
        out["mean_tv_strong"] = sum(strong) / len(strong)
    return out


# ----------------------------------------------------------------------
# 重要性重加权（IPW）
# ----------------------------------------------------------------------

def ipw_weights(real_rows: Sequence[dict[str, Any]],
                sim_rows: Sequence[dict[str, Any]], *,
                n_cap: int = N_CAP_DEFAULT) -> dict[str, Any]:
    """真机联合分布 → sim 逐场 IPW 权重（层级回退；权重和=1−uncovered 归一）。

    返回 {"weights": [float]*len(sim_rows), "fallback_mass": {...},
          "uncovered_mass": float, "n_real": int, "n_sim": int}。
    """
    rc = _counts(real_rows, n_cap)
    total_real = float(sum(rc.values()))
    idx_cell: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    idx_rw: dict[tuple[int, int], list[int]] = defaultdict(list)
    idx_r: dict[int, list[int]] = defaultdict(list)
    for i, s in enumerate(sim_rows):
        c = _cell(s, n_cap)
        idx_cell[c].append(i)
        idx_rw[(c[0], c[1])].append(i)
        idx_r[c[0]].append(i)
    q: dict[int, float] = defaultdict(float)
    fallback = {"exact": 0.0, "round_wins": 0.0, "round": 0.0}
    uncovered = 0.0
    if total_real <= 0:
        return {"weights": [0.0] * len(sim_rows), "fallback_mass": fallback,
                "uncovered_mass": 1.0, "n_real": 0, "n_sim": len(sim_rows)}
    for c, cnt in rc.items():
        p = cnt / total_real
        if idx_cell.get(c):
            fallback["exact"] += p
            share = p / len(idx_cell[c])
            for i in idx_cell[c]:
                q[i] += share
        elif idx_rw.get((c[0], c[1])):
            fallback["round_wins"] += p
            share = p / len(idx_rw[(c[0], c[1])])
            for i in idx_rw[(c[0], c[1])]:
                q[i] += share
        elif idx_r.get(c[0]):
            fallback["round"] += p
            share = p / len(idx_r[c[0]])
            for i in idx_r[c[0]]:
                q[i] += share
        else:
            uncovered += p
    norm = 1.0 - uncovered
    weights = [0.0] * len(sim_rows)
    if norm > 0:
        for i, w in q.items():
            weights[i] = w / norm
    return {"weights": weights, "fallback_mass": fallback,
            "uncovered_mass": uncovered, "n_real": int(total_real),
            "n_sim": len(sim_rows)}


def _kish_ess(ws: Sequence[float]) -> float:
    """Kish 有效样本量 (Σw)²/Σw²。"""
    s1 = sum(ws)
    s2 = sum(w * w for w in ws)
    if s2 <= 0:
        return 0.0
    return (s1 * s1) / s2


def _wr(rows: Sequence[dict[str, Any]], weights: Sequence[float] | None = None
        ) -> tuple[float | None, float, int]:
    """加权胜率 → (wr, 权重和, n)。weights=None → 均匀。"""
    n = len(rows)
    if n == 0:
        return (None, 0.0, 0)
    if weights is None:
        k = sum(1 for r in rows if int(r.get("winner", 0) or 0) == 1)
        return (k / n, float(n), n)
    wsum = sum(weights)
    if wsum <= 0:
        return (None, 0.0, n)
    k = sum(w for r, w in zip(rows, weights) if int(r.get("winner", 0) or 0) == 1)
    return (k / wsum, wsum, n)


def reweight_report(real_rows: Sequence[dict[str, Any]],
                    sim_rows: Sequence[dict[str, Any]], *,
                    n_cap: int = N_CAP_DEFAULT, bands=None,
                    layer_key: str = "round") -> dict[str, Any]:
    """IPW 重加权后的层内胜率 + 分布面贡献分解（层键 = layer_key）。"""
    bands_ = bands if bands is not None else layer_bands(layer_key)
    ipw = ipw_weights(real_rows, sim_rows, n_cap=n_cap)
    ws = ipw["weights"]
    band_rows: list[dict[str, Any]] = []
    for lo, hi, label in bands_:
        rr = [r for r in real_rows
              if band_of(layer_value(r, layer_key, items_keys=("opp_n_items",)),
                         bands_) == label]
        ss = [s for s in sim_rows
              if band_of(layer_value(s, layer_key, items_keys=("opp_n_items",)),
                         bands_) == label]
        sw = [ws[i] for i, s in enumerate(sim_rows)
              if band_of(layer_value(s, layer_key,
                                     items_keys=("opp_n_items",)),
                         bands_) == label]
        wr_r, _, n_r = _wr(rr)
        wr_s, _, n_s = _wr(ss)
        wr_rw, wsum, _ = _wr(ss, sw)
        delta = (wr_s - wr_r) if (wr_r is not None and wr_s is not None) else None
        delta_rw = ((wr_rw - wr_r)
                    if (wr_r is not None and wr_rw is not None) else None)
        band_rows.append({
            "band": label,
            "n_real": n_r, "n_sim": n_s,
            "real_wr": wr_r, "sim_wr": wr_s, "sim_wr_ipw": wr_rw,
            "delta": delta, "delta_ipw": delta_rw,
            "dist_contrib": (None if (delta is None or delta_rw is None)
                             else delta_rw - delta),
            "mech_resid": delta_rw,
            "w_sum": wsum, "ess": _kish_ess(sw),
        })
    return {
        "uncovered_mass": ipw["uncovered_mass"],
        "fallback_mass": ipw["fallback_mass"],
        "n_real": ipw["n_real"], "n_sim": ipw["n_sim"],
        "bands": band_rows,
    }


# ----------------------------------------------------------------------
# 总报告
# ----------------------------------------------------------------------

def report(real_rows: Sequence[dict[str, Any]],
           sim_rows: Sequence[dict[str, Any]], *, n_cap: int = N_CAP_DEFAULT,
           min_stratum: int = MIN_STRATUM_DEFAULT, bands=None,
           threshold: float = 0.10, layer_key: str = "round") -> dict[str, Any]:
    """分布面总报告（m6.pool_recon.v1；层键 = layer_key）。"""
    bands_ = bands if bands is not None else layer_bands(layer_key)
    dist = dist_report(real_rows, sim_rows, n_cap=n_cap,
                       min_stratum=min_stratum, bands=bands_,
                       layer_key=layer_key)
    rw = reweight_report(real_rows, sim_rows, n_cap=n_cap, bands=bands_,
                         layer_key=layer_key)
    bands_out = []
    for b in rw["bands"]:
        lab = b["band"]
        rr = [r for r in real_rows
              if band_of(layer_value(r, layer_key, items_keys=("opp_n_items",)),
                         bands_) == lab]
        ss = [s for s in sim_rows
              if band_of(layer_value(s, layer_key, items_keys=("opp_n_items",)),
                         bands_) == lab]
        bands_out.append({
            "band": lab, "n_real": b["n_real"], "n_sim": b["n_sim"],
            "real_wr": b["real_wr"], "sim_wr": b["sim_wr"],
            "delta": b["delta"], "sim_wr_ipw": b["sim_wr_ipw"],
            "delta_ipw": b["delta_ipw"], "dist_contrib": b["dist_contrib"],
            "ess": b["ess"],
            "n_real_win": sum(1 for r in rr if r.get("winner") == 1),
            "n_sim_win": sum(1 for s in ss if s.get("winner") == 1),
        })
    # 判定（分布面无偏判据）：联合 TV 与强层条件 TV 均值 ≤ threshold
    mtv = dist["mean_tv_strong"]
    verdict = "pass"
    reasons = []
    if dist["joint_tv"] > threshold:
        verdict = "fail"
        reasons.append("joint_tv=%.3f>%.2f" % (dist["joint_tv"], threshold))
    if mtv is not None and mtv > threshold:
        verdict = "fail"
        reasons.append("mean_tv_strong=%.3f>%.2f" % (mtv, threshold))
    if rw["uncovered_mass"] > 0.05:
        verdict = "fail"
        reasons.append("uncovered_mass=%.3f>0.05" % rw["uncovered_mass"])
    summary = {
        "verdict": verdict,
        "reasons": reasons,
        "layer_key": layer_key,
        "note": ("分布面判据（S5.171 双判据）：(round,wins,对手物品数) 联合 "
                 "TV≤%.2f 且强层条件 TV 均值≤%.2f 且 uncovered≤0.05；"
                 "层内胜率仅回归护栏；分层键=%s"
                 % (threshold, threshold,
                    "round（单轮回合，L1 权威）" if layer_key == "round"
                    else "items（旧物品数段，已废止，仅历史对照）")),
    }
    return {
        "schema": REPORT_SCHEMA,
        "mode": MODE,
        "accounting": {"real_fights": len(real_rows),
                       "sim_fights": len(sim_rows)},
        "dist": dist,
        "reweight": {"uncovered_mass": rw["uncovered_mass"],
                     "fallback_mass": rw["fallback_mass"],
                     "n_real": rw["n_real"], "n_sim": rw["n_sim"]},
        "bands": bands_out,
        "summary": summary,
    }


def render_text(rep: dict[str, Any]) -> str:
    """报告 → 文本表（CLI stdout / .txt 落盘）。"""
    lines: list[str] = []
    acc = rep["accounting"]
    lines.append("pool-recon schema=%s mode=%s real=%d sim=%d"
                 % (rep["schema"], rep["mode"], acc["real_fights"],
                    acc["sim_fights"]))
    d = rep["dist"]
    lines.append("joint: tv=%.4f kl=%.4f chi2=%.1f dof=%s p=%.3g cells r/s=%d/%d"
                 % (d["joint_tv"], d["joint_kl"], d["joint_chi2"],
                    d["joint_dof"], d["joint_p"], d["n_cells_real"],
                    d["n_cells_sim"]))
    lines.append("strata: n=%d strong=%d mean_tv_strong=%s"
                 % (d["n_strata"], d["n_strata_strong"],
                    ("%.4f" % d["mean_tv_strong"])
                    if d["mean_tv_strong"] is not None else "-"))
    lines.append("band  n_real n_sim  real_wr  sim_wr   delta  sim_ipw  delta_ipw  dist_contrib  ess")
    for b in rep["bands"]:
        def _f(v, fmt="%.3f"):
            return fmt % v if isinstance(v, (int, float)) else "-"
        lines.append("%-5s %6d %5d  %7s %7s %7s  %7s  %9s  %12s  %5.0f"
                     % (b["band"], b["n_real"], b["n_sim"],
                        _f(b["real_wr"]), _f(b["sim_wr"]), _f(b["delta"]),
                        _f(b["sim_wr_ipw"]), _f(b["delta_ipw"]),
                        _f(b["dist_contrib"]), b["ess"]))
    rw = rep["reweight"]
    lines.append("ipw: uncovered=%.4f fallback=%s"
                 % (rw["uncovered_mass"],
                    json.dumps(rw["fallback_mass"], sort_keys=True)))
    top = sorted([s for s in d["strata"] if not s["weak"] and s["tv"] is not None],
                 key=lambda s: -s["tv"])[:6]
    for s in top:
        lines.append("  r%-2d w%-2d n_r=%-4d n_s=%-4d mean_n %.2f/%.2f tv=%.3f "
                     "kl=%.3f p=%.3g"
                     % (s["round"], s["wins"], s["n_real"], s["n_sim"],
                        s["mean_n_real"] or 0.0, s["mean_n_sim"] or 0.0,
                        s["tv"], s["kl"], s["p"] if s["p"] is not None else 1.0))
    lines.append("summary: verdict=%s %s" % (rep["summary"]["verdict"],
                                             "; ".join(rep["summary"]["reasons"])))
    return "\n".join(lines)


def load_rows(dir_path: str, *, side: str
              ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """目录 → 判据行（l3_selfplay canonicalize + fight_rows；审计一并返回）。"""
    f_raw = load_dir(dir_path, "_fights.jsonl")
    r_raw = load_dir(dir_path, "_runs.jsonl")
    f_can, _r_can, audit = canonicalize(f_raw, r_raw)
    return fight_rows(f_can, side=side), {"audit": audit,
                                          "raw_fights": len(f_raw),
                                          "raw_runs": len(r_raw),
                                          "log_audit": audit_logs(f_can)}


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：
      python -m sim.pool_recon report --real-dir <dir> --sim-dir <dir>
        [--out <prefix>] [--threshold 0.10] [--n-cap 40] [--min-stratum 20]
    """
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m sim.pool_recon")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report", help="真机/sim 战报目录 → 分布面报告")
    p.add_argument("--real-dir", required=True)
    p.add_argument("--sim-dir", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--threshold", type=float, default=0.10)
    p.add_argument("--n-cap", type=int, default=N_CAP_DEFAULT)
    p.add_argument("--min-stratum", type=int, default=MIN_STRATUM_DEFAULT)
    p.add_argument("--layer-key", choices=("round", "items"),
                   default="round",
                   help="层内分层键：round=单轮回合（默认，L1 权威）|"
                        "items=旧物品数段（已废止，仅历史对照）")
    args = ap.parse_args(list(argv) if argv is not None else None)

    try:
        require_dir_rows(args.real_dir, kind="真机战报")
        require_dir_rows(args.sim_dir, kind="sim 战报")
    except InputError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    real_rows, real_audit = load_rows(args.real_dir, side="real")
    sim_rows, sim_audit = load_rows(args.sim_dir, side="sim")
    if not real_rows or not sim_rows:
        print("error: canonicalize 后无有效 fight 行（real=%d sim=%d）"
              % (len(real_rows), len(sim_rows)), file=sys.stderr)
        return 1
    rep = report(real_rows, sim_rows, n_cap=args.n_cap,
                 min_stratum=args.min_stratum, threshold=args.threshold,
                 layer_key=args.layer_key)
    rep["audit"] = {"real": real_audit, "sim": sim_audit}
    body = render_text(rep)
    if args.out:
        with open(args.out + ".pool.json", "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
        with open(args.out + ".pool.txt", "w", encoding="utf-8") as f:
            f.write(body + "\n")
    else:
        print(body)
    return 0 if rep["summary"]["verdict"] == "pass" else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
