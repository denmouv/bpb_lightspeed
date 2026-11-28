"""sim.duel_stats —— M5 对账统计面：胜率/置信区间/分层聚合/判据（S5.151）。

口径（与 S5.118 L1/L2 判据对齐）：
- **L1（层胜率校准，验收主判据）**：每层游戏胜率 CI vs 模拟器胜率 CI
  重叠且 |Δ|≤0.10/层（825/历史-黑箱期/报告/S5.110-5.119/S5.118-战斗模拟器可行性审计.md §4.5；层内场次 pooled——sim 侧多 seed
  与 real 侧 K 局合并计数；win rate = p 布局侧胜场 / 总场，k 次成功
  的二项比例）。CI = Wilson 95%（k=0/n 边界不塌缩；层内 75-125 场时
  se≈±4-6%，与 S5.118 估一致）。
- **L2（单对校准，诊断）**：10 对 ×K=10 游戏，模拟器胜率 ∈ 游戏精确
  二项 90% CI ≥8/10 对——real 侧 K 小（~5-10 局）用 Clopper-Pearson
  精确区间（beta 分位由 PMF 二分数值求解，无 scipy 依赖）。
- **pair 级 sim 胜率** = seeds 场 pooled 比例（多数决口径：比例
  >0.5 即该对判 p 侧胜，供 S5.49 多数决习惯对照——L2 用比例点估计
  判定，不需多数决）。

分层：band = (lo, hi, label)，hi=None 开上界。**当前口径 = 回合分层
（`round_bands`：单轮各为一层，S5.377 L1 权威）**；旧 S5.50 物品数段
（`default_bands` 3-6/7-9/10-14/15+，按行 p_n）已废止、仅历史对照。
带外返回 None，报告以 unbanded 单列——不静默折叠。

输入行 = sim.duel_table canonical 行（winner: 0=p 侧胜 1=o 侧胜）。
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from typing import Any, Callable, Iterable, Mapping, Sequence

Z95 = 1.96  # 95% 双侧 z


def default_bands() -> tuple[tuple[int, int | None, str], ...]:
    """S5.50 口径物品数段：3-6/7-9/10-14/15+（n<3 带外）。

    **已废止**（S5.377，L1 权威 `825/权威/评价与互斗口径.md`）：物品数分层
    不再用于任何新判据/新分层；分层维度 = 单轮回合（见 `round_bands`）。
    本函数仅保留作历史对照（旧路线物品集直接生成、物品数是当时唯一代理）。
    """
    return ((3, 6, "3-6"), (7, 9, "7-9"), (10, 14, "10-14"),
            (15, None, "15+"))


def round_bands(max_round: int = 18) -> tuple[tuple[int, int, str], ...]:
    """单轮回合层（L1 权威口径，S5.377）：r1..r{max_round} 各为一层。

    **禁止跨回合合并成宽带**（1-3/4-6/7-9 等一律不合法）；键与 band_of
    结构兼容（lo=hi=r），层标签 ``r{r}``。
    """
    return tuple((r, r, "r%d" % r) for r in range(1, int(max_round) + 1))


LAYER_KEYS: tuple[str, ...] = ("round", "items")


def layer_bands(layer_key: str = "round"
                ) -> tuple[tuple[int, int | None, str], ...]:
    """分层键 → 分层表：round=单轮回合（L1 权威口径，默认）；
    items=旧物品数段（已废止，仅历史对照）。"""
    if layer_key == "round":
        return round_bands()
    if layer_key == "items":
        return default_bands()
    raise ValueError("未知分层键 %r（可选 %s）" % (layer_key, LAYER_KEYS))


def layer_value(row: Mapping[str, Any], layer_key: str = "round", *,
                round_keys: Sequence[str] = ("round", "n_rounds"),
                items_keys: Sequence[str] = ("p_n",)) -> int:
    """行 → 分层键值（缺失/非法 → -1，层判定显式 na/记账，不静默）。

    round：取 ``round_keys`` 首个整数（战斗行 round；run 行 n_rounds）；
    items：取 ``items_keys`` 首个整数（旧口径 p_n，已废止仅对照）。
    """
    if layer_key not in LAYER_KEYS:
        raise ValueError("未知分层键 %r（可选 %s）" % (layer_key, LAYER_KEYS))
    keys = round_keys if layer_key == "round" else items_keys
    for k in keys:
        v = row.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            return int(v)
    return -1


def band_of(n: int, bands: Sequence[tuple[int, int | None, str]]
            | None = None) -> str | None:
    """n 归属带（含界 lo..hi；hi=None 开上界）；带外 → None。"""
    for lo, hi, label in bands if bands is not None else default_bands():
        if hi is None:
            if n >= lo:
                return label
        elif lo <= n <= hi:
            return label
    return None


def wilson_ci(k: int, n: int, *, z: float = Z95) -> tuple[float, float]:
    """二项比例 Wilson 95% CI（k∈[0,n]，n>0；k=0/n 用连续修正面
    仍非退化区间）。"""
    if n <= 0:
        raise ValueError(f"wilson_ci: n={n} 必须 >0")
    if not 0 <= k <= n:
        raise ValueError(f"wilson_ci: k={k} 越界 n={n}")
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def win_rate(rows: Iterable[dict[str, Any]],
             ) -> tuple[float | None, int, tuple[float, float] | None]:
    """行表 → (wr, n, ci95)：wr = winner==0（p 侧胜）比例。
    空表 → (None, 0, None)。"""
    n = 0
    wins = 0
    for row in rows:
        n += 1
        if row["winner"] == 0:
            wins += 1
    if n == 0:
        return None, 0, None
    return wins / n, n, wilson_ci(wins, n)


# ---------------------------------------------------------------------------
# Clopper-Pearson 精确二项 CI（L2：real 侧小 K；无 scipy 依赖）
# ---------------------------------------------------------------------------

def _binom_pmf_ge(k: int, n: int, p: float) -> float:
    """P(X ≥ k)，X~Bin(n,p)，log-gamma 求积（n 可达数千，稳定）。"""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    log_terms = [math.lgamma(n + 1) - math.lgamma(i + 1)
                 - math.lgamma(n - i + 1)
                 + i * math.log(p) + (n - i) * math.log1p(-p)
                 for i in range(k, n + 1)]
    mx = max(log_terms)
    return math.exp(mx) * sum(math.exp(t - mx) for t in log_terms)


def _binom_cdf_le(k: int, n: int, p: float) -> float:
    """P(X ≤ k)。"""
    return 1.0 - _binom_pmf_ge(k + 1, n, p)


def clopper_pearson_ci(k: int, n: int, *, alpha: float = 0.10,
                       ) -> tuple[float, float]:
    """Clopper-Pearson 精确双侧 (1-alpha) CI（二分求解下/上界）。

    k=0 → 下界 0（上界 = 1-alpha 单侧）；k=n → 上界 1。二分迭代
    ~60 轮达机器精度。"""
    if n <= 0:
        raise ValueError(f"clopper_pearson_ci: n={n} 必须 >0")
    if not 0 <= k <= n:
        raise ValueError(f"clopper_pearson_ci: k={k} 越界 n={n}")
    if k == 0:
        lo = 0.0
    else:
        # P(X ≥ k | p=lo) = alpha/2；f_lo 随 p 增 → f>0 时 p 过高取 b
        def f_lo(p: float) -> float:
            return _binom_pmf_ge(k, n, p) - alpha / 2.0
        a, b = 0.0, 1.0
        for _ in range(80):
            mid = (a + b) / 2.0
            if f_lo(mid) > 0:
                b = mid
            else:
                a = mid
        lo = (a + b) / 2.0
    if k == n:
        hi = 1.0
    else:
        # P(X ≤ k | p=hi) = alpha/2；f_hi 随 p 减 → f<0 时 p 过高取 b
        def f_hi(p: float) -> float:
            return _binom_cdf_le(k, n, p) - alpha / 2.0
        a, b = 0.0, 1.0
        for _ in range(80):
            mid = (a + b) / 2.0
            if f_hi(mid) < 0:
                b = mid
            else:
                a = mid
        hi = (a + b) / 2.0
    return lo, hi


# ---------------------------------------------------------------------------
# 分层聚合与判据
# ---------------------------------------------------------------------------

def summary_by_layer(
    rows: Iterable[dict[str, Any]],
    *,
    bands: Sequence[tuple[int, int | None, str]] | None = None,
    layer_key: str = "round",
    items_keys: Sequence[str] = ("p_n",),
    key_of: Callable[[dict[str, Any]], int] | None = None,
) -> dict[str, Any]:
    """行表 → {band: {n_fights, wins, wr, ci95}}（有序；含 unbanded）。

    wr/ci95 为 None 当该带无场。**分层键 = layer_key**：round（默认，
    L1 权威口径，取行 ``round``/``n_rounds``）；items=旧物品数段
    （已废止，仅历史对照；取 ``items_keys``，默认 p_n）。``key_of`` 可
    覆盖取键（event_recon 的 opp_items 计数场景）。"""
    bands = bands if bands is not None else layer_bands(layer_key)
    keyf = key_of if key_of is not None else (
        lambda r: layer_value(r, layer_key, items_keys=items_keys))
    grouped: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        key = band_of(keyf(row), bands)
        grouped.setdefault(key, []).append(row)
    out: "OrderedDict[str, Any]" = OrderedDict()
    for _, _, label in bands:
        if label in grouped:
            out[label] = _summarize(grouped.pop(label))
    if grouped:
        unbanded: list[dict[str, Any]] = []
        for key, items in grouped.items():
            unbanded.extend(items)
        out["unbanded"] = _summarize(unbanded)
    return dict(out)


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    wr, n, ci = win_rate(rows)
    return {
        "n_fights": n,
        "wins": sum(1 for r in rows if r["winner"] == 0),
        "wr": wr,
        "ci95": list(ci) if ci is not None else None,
    }


def _ci_overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """双侧区间是否重叠（S5.118 L1：层 CI 重叠要求）。"""
    return not (a[1] < b[0] or b[1] < a[0])


def layer_verdict(real: dict[str, Any], sim: dict[str, Any], *,
                  threshold: float = 0.10) -> dict[str, Any]:
    """单层判据：|Δ|≤threshold 且 CI 重叠 → pass；任一侧无场 → na。

    delta = sim_wr − real_wr（有符号；|Δ| 判据取绝对值）。CI 重叠用
    wilson95 双侧（两侧口径一致；real 侧场少时区间宽——重叠宽松是
    层聚合小样本的固有代价，L2 单对精确判定互补）。"""
    r_wr, _, r_ci = real["wr"], real["n_fights"], real.get("ci95")
    s_wr, _, s_ci = sim["wr"], sim["n_fights"], sim.get("ci95")
    if r_wr is None or s_wr is None or r_ci is None or s_ci is None:
        return {"verdict": "na", "reason": "任一侧无场次"}
    delta = round(s_wr - r_wr, 6)
    overlap = _ci_overlap(tuple(r_ci), tuple(s_ci))
    passed = abs(delta) <= threshold and overlap
    return {
        "delta": delta,
        "ci_overlap": overlap,
        "verdict": "pass" if passed else "fail",
    }


def layer_stats(
    real_rows: Sequence[dict[str, Any]] | Iterable[dict[str, Any]],
    sim_rows: Sequence[dict[str, Any]] | Iterable[dict[str, Any]],
    *,
    threshold: float = 0.10,
    bands: Sequence[tuple[int, int | None, str]] | None = None,
    layer_key: str = "round",
    items_keys: Sequence[str] = ("p_n",),
    key_of: Callable[[dict[str, Any]], int] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """两侧行表 → (real_sums, sim_sums, verdicts)（带序一致）。

    sim-only（real_rows 空）→ verdicts 全 'na'（reason=无 real 行）。
    分层键 = layer_key（round 默认，L1 权威；items=旧口径，已废止）。"""
    bands = bands if bands is not None else layer_bands(layer_key)
    real_sums = summary_by_layer(real_rows, bands=bands, layer_key=layer_key,
                                 items_keys=items_keys, key_of=key_of)
    sim_sums = summary_by_layer(sim_rows, bands=bands, layer_key=layer_key,
                                items_keys=items_keys, key_of=key_of)
    verdicts: "OrderedDict[str, Any]" = OrderedDict()
    for label in list(sim_sums.keys()) + list(real_sums.keys()):
        if label in verdicts:
            continue
        r = real_sums.get(label, {"n_fights": 0, "wins": 0, "wr": None,
                                  "ci95": None})
        s = sim_sums.get(label, {"n_fights": 0, "wins": 0, "wr": None,
                                 "ci95": None})
        if r["n_fights"] == 0 or s["n_fights"] == 0:
            verdicts[label] = {"verdict": "na", "reason": "任一侧无场次",
                               "delta": None, "ci_overlap": None}
        else:
            verdicts[label] = layer_verdict(r, s, threshold=threshold)
    return real_sums, sim_sums, dict(verdicts)


def pair_stats(
    rows: Iterable[dict[str, Any]],
    *, layer_key: str = "round", items_keys: Sequence[str] = ("p_n",),
) -> dict[str, dict[str, Any]]:
    """行表按 pair_id 聚合 → {pair_id: {n_fights, wins, wr, ci95}}。

    band 按 layer_key（round 默认；items=旧口径，已废止仅对照）。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["pair_id"], []).append(row)
    out: dict[str, dict[str, Any]] = {}
    for pair_id, items in sorted(grouped.items()):
        wr, n, ci = win_rate(items)
        key = layer_value(items[0], layer_key, items_keys=items_keys)
        out[pair_id] = {
            "n_fights": n,
            "wins": sum(1 for r in items if r["winner"] == 0),
            "wr": wr,
            "ci95": list(ci) if ci is not None else None,
            "p_n": items[0]["p_n"],
            "o_n": items[0]["o_n"],
            "band": band_of(key, layer_bands(layer_key)),
        }
    return out


def pair_l2_verdict(real_k: int, real_n: int, sim_wr: float, *,
                    alpha: float = 0.10) -> dict[str, Any]:
    """L2 单对校准（S5.118）：sim 胜率点估计 ∈ real 侧精确二项
    (1-alpha) CI → pass。real_n=0 → na。"""
    if real_n <= 0:
        return {"verdict": "na", "reason": "real 无场次"}
    lo, hi = clopper_pearson_ci(real_k, real_n, alpha=alpha)
    passed = lo <= sim_wr <= hi
    return {"verdict": "pass" if passed else "fail",
            "real_ci90": [round(lo, 4), round(hi, 4)],
            "sim_wr": round(sim_wr, 4)}


def count_wins(rows: Iterable[dict[str, Any]]) -> Counter[str]:
    """win/loss 计数（p 侧视角），供报告概览。"""
    return Counter("W" if r["winner"] == 0 else "L" for r in rows)
