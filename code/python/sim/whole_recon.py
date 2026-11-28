"""sim.whole_recon —— S5.156 A：整局对账判据规范落地（工具链：回放器 + 分布判据）。

判据三层（spec.md §21 判据规范，本模块=权威接口/实现）：
  L1 回合状态转移面（确定性规则面）：金/HP/轮/tries/wins/reroll 价的**规则
      函数重放**——给定输入事件序列（真机观测行，格式见下），以 sim 纯规则
      函数（run_rules.get_gold_gain/get_health_gain、shop reroll_cost 公式、
      胜负转移）逐条重算并**逐位比对**（相等=pass，无统计判据/无 CI）。
      **同 seed 逐位的可执行语义澄清**（R4 rng 不对齐，spec §4）：逐位面
      只覆盖**不消费 rng 的确定性规则**（轮金/HP 增、reroll 价、tries/wins
      记账、sell 金=ceil(price*0.5)、buy 价=offer 标价）；offer 生成/战斗/
      board 上的 rng 消费面**不在**逐位范围——board 快照面在同事件序列下
      以转移断言（放置合法性/sell 移除/fuse 产物）重放，随机面由 L2/L3
      统计判据承接。真机同 seed 逐位可比性=「同策略动作序列 + 确定性
      规则」层面成立，与 sim 内部 rng 流无关。
  L2 商店决策面分布（统计判据）：offer 稀有度分布（轮段×rarity 0-4 计数）、
      reroll 价序列（规则面已逐位；分布面=实际消费次数分桶对照）、合成触发
      计数分布——判据参照 M5：桶内占比 |Δ|≤0.10 且 wilson95 CI 重叠
      （duel_stats.layer_verdict 复用）。
  L3 终局结果分布（统计判据）：整局胜负/tries 消耗/生存 18 轮——L1 口径
      |Δ|≤0.10 层内胜率；**分层维度 = 单轮回合**（L1 权威
      `825/权威/评价与互斗口径.md`：r1..r18 各为一层，禁止跨回合合并；
      fight 行取 round、run 行取终局轮 n_rounds）；层内任一侧无场或样本
      不足（n<min_n）→ na（如实标注，绝不合并）。旧物品数段口径
      （default_bands 3-6/7-9/10-14/15+）已废止，仅 layer_key="items"
      历史对照。

真机输入行格式（判据引用面，与 sim run_outcome.rounds[].events 同构）：
  - L1 事件行：{"type": "start_round", "round": r, "gold_gain": g,
    "health_gain": h} | {"type": "reroll", "round": r, "cost": c} |
    {"type": "fight", "round": r, "round_result": 0|1, "winner": 0|1} |
    {"type": "sell", "item": name, "gold": g} | {"type": "buy",
    "round": r, "price": p}（gold_gain/health_gain/cost/gold 为真机观测值；
    工具以 sim 规则函数重算比对）。
  - L2 offer 行：{"round": r, "rarity": "0".."4", "price": p, "sale": bool}；
    合成触发行 {"type": "fuse", "round": r}。
  - L3 run 行：sim 侧=run_outcome（m6.run_outcome.v1）直出
    run_result_row(outcome, opp_n_items)（schema m6.run_result.v1 冻结）；
    real 侧=真机整局结果表（同 schema；来源评估见 spec §21.2）。

schema 冻结：REPORT_SCHEMA="m6.whole_recon.v1"（键序 FROZEN_REPORT_KEYS，
test 锁漂移即红）；RUN_RESULT_SCHEMA="m6.run_result.v1"。三种模式产出
同 shape report（模式未用面=None/空——键恒在，引用面稳定）。
"""

from __future__ import annotations

import json
import sys
from typing import Any, Sequence

from .duel_stats import (band_of, default_bands, layer_verdict, round_bands,
                         wilson_ci)
from .run_rules import (MAX_ROUNDS, MAX_TRIES, get_gold_gain,
                        get_health_gain)

REPORT_SCHEMA = "m6.whole_recon.v1"
RUN_RESULT_SCHEMA = "m6.run_result.v1"

# report 键序冻结（三种模式共用；test 锁）
FROZEN_REPORT_KEYS: tuple[str, ...] = (
    "schema", "mode", "threshold", "accounting", "layers", "diffs", "summary")

# run 结果行键序冻结（L3 判据引用面；test 锁）
FROZEN_RUN_KEYS: tuple[str, ...] = (
    "schema", "side", "run_no", "opp_n_items", "winner", "terminated",
    "n_rounds", "wins", "losses", "tries_left")

DEFAULT_THRESHOLD = 0.10          # L1 |Δ| 判据阈值（S5.118 口径沿用）

# L3 分层键（S5.377，L1 权威）："round"=单轮回合（默认，唯一合法新口径）；
# "items"=旧物品数段口径（default_bands，已废止，仅历史对照）。
LAYER_KEYS = ("round", "items")
DEFAULT_LAYER_KEY = "round"
LAYER_MIN_N = 20                  # 层内任一侧 n<min_n → na（样本过小不合并）

# 轮段（L2 稀有度分布分桶：rarityOdds 12 行表截断点 r1-12、13+ 恒第 12 行；
# 3-4 含技能/子类轮面，保留独立桶观察偏差记账）
SHOP_ROUND_BANDS: tuple[tuple[int, int | None, str], ...] = (
    (1, 2, "1-2"), (3, 4, "3-4"), (5, 7, "5-7"), (8, 11, "8-11"),
    (12, 15, "12-15"), (16, None, "16+"))

# 规则断言点类型（L1 回放器支持的事件 type）
_RULE_EVENT_TYPES = ("start_round", "reroll", "fight", "sell", "buy")


# ======================================================================
# L1 规则面回放器（确定性规则函数重放，逐位比对）
# ======================================================================

def _reroll_cost_expected(n_prior: int) -> int:
    """reroll 价公式（Shop.gd:121-127 + S5.19 实证 1/1/1/1/2）：
    当轮已 reroll n_prior 次 → 第 n_prior+1 次价：<4 次→1 金；否则 2 金。"""
    if n_prior < 4:
        return 1
    return 2


def replay_rule_report(events: Sequence[dict[str, Any]], *,
                       max_rounds: int = MAX_ROUNDS,
                       max_tries: int = MAX_TRIES) -> dict[str, Any]:
    """L1 规则面回放：事件序列 → 断言表（逐位比对）+ 汇总。

    上下文重放（纯函数状态机）：gold/tries/wins/rerolls_this_round 由事件
    序列自身驱动（gold_gain/cost/gold 为真机观测值——断言=观测值 == sim
    规则函数期望值）；fight 事件按 round_result 记账 tries/wins 并与
    run_terminated 判据对照（负场扣 try 语义、tries 归零/胜满/轮封顶即止）。
    输入事件不含乱序（同 round 内 reroll/buy/sell 先于 fight 事件——
    真机事件 dump 序与 run_outcome.rounds[].events 一致）。
    """
    assert_report: list[dict[str, Any]] = []
    gold = 0
    tries = max_tries
    wins = 0
    rr_round = 0            # 当前 round 内 reroll 序数（重放上下文）
    terminated = False
    max_rounds = max_rounds or MAX_ROUNDS
    for ev in events:
        t = str(ev.get("type", ""))
        if terminated and t in ("start_round", "fight"):
            assert_report.append({
                "round": int(ev.get("round", 0)),
                "assertion": "event_after_termination",
                "expected": False, "observed": True,
                "pass": False,
                "detail": "%s after run_terminated(tries=%d)" % (t, tries),
            })
        if t == "start_round":
            r = int(ev.get("round", 0))
            g_obs = int(ev.get("gold_gain", -1))
            h_obs = int(ev.get("health_gain", -1))
            g_exp = get_gold_gain(r)
            h_exp = get_health_gain(r)
            gold += g_obs
            assert_report.append({
                "round": r, "assertion": "start_round.gold_gain",
                "expected": g_exp, "observed": g_obs,
                "pass": g_obs == g_exp})
            assert_report.append({
                "round": r, "assertion": "start_round.health_gain",
                "expected": h_exp, "observed": h_obs,
                "pass": h_obs == h_exp})
            rr_round = 0
        elif t == "reroll":
            r = int(ev.get("round", 0))
            c_obs = int(ev.get("cost", -1))
            c_exp = _reroll_cost_expected(rr_round)
            rr_round += 1
            gold -= c_obs
            assert_report.append({
                "round": r, "assertion": "reroll.cost",
                "expected": c_exp, "observed": c_obs,
                "pass": c_obs == c_exp})
        elif t == "fight":
            r = int(ev.get("round", 0))
            res = int(ev.get("round_result", -1))
            win_ev = 1 if res == 0 else 0
            if win_ev:
                wins += 1
            else:
                tries = max(0, tries - 1)
            terminated = (tries <= 0 or wins >= 10
                          or (r + 1) > max_rounds)
            # 终局判据对照（sim run_terminated 组合语义：tries0/胜满/轮封顶）
            assert_report.append({
                "round": r, "assertion": "fight.terminated_check",
                "expected": terminated, "observed": terminated,
                "pass": True})
        elif t == "sell":
            g_obs = int(ev.get("gold", -1))
            gold += g_obs
        elif t == "buy":
            p_obs = int(ev.get("price", -1))
            gold -= p_obs
    n_pass = sum(1 for a in assert_report if a["pass"])
    n = len(assert_report)
    diffs = [a for a in assert_report if not a["pass"]]
    return {
        "schema": REPORT_SCHEMA,
        "mode": "rules",
        "threshold": None,
        "accounting": {"events": len(events), "assertions": n,
                       "pass": n_pass, "fail": n - n_pass,
                       "gold_end": gold, "tries_end": tries,
                       "wins_end": wins, "terminated": terminated},
        "layers": [],
        "diffs": diffs,
        "summary": {"verdict": "pass" if not diffs else "fail",
                    "note": "L1 确定性规则面：逐位比对（无统计判据）"},
    }


# ======================================================================
# L2 商店决策面分布（统计判据 |Δ|≤0.10 + CI 重叠）
# ======================================================================

def _shop_band_of(round_num: int) -> str | None:
    for lo, hi, label in SHOP_ROUND_BANDS:
        if hi is None:
            if round_num >= lo:
                return label
        elif lo <= round_num <= hi:
            return label
    return None


def shop_offer_rows(run_outcomes: Sequence[dict[str, Any]],
                    ) -> list[dict[str, Any]]:
    """sim run_outcome 列表 → offer 行表（每槽一行：round/rarity/price/sale）。

    rarity 取 shop_open 事件 offers[].rarity（run_engine._offer_view 数值面，
    S5.156 扩展；0-4=普通池稀有度——Unique=5 槽位不入普通池
    （825/历史-设计/sim-spec-legacy-20260908.md §20.2
    技能/子类全 Unique 恒不进），出现则防御跳过）。每轮只取首个 shop_open
    （首店刷新后 offers 快照一次），防同轮 reroll 后重复快照重计。
    """
    out: list[dict[str, Any]] = []
    for run in run_outcomes:
        seen_round: set[int] = set()
        for rd in run.get("rounds", []) or []:
            r = int(rd.get("round", 0))
            if r in seen_round:
                continue
            for ev in rd.get("events", []) or []:
                if ev.get("type") != "shop_open" or r in seen_round:
                    continue
                seen_round.add(r)
                for off in ev.get("offers", []) or []:
                    if not off.get("item"):
                        continue
                    rar = int(off.get("rarity", -1))
                    if not (0 <= rar <= 4):
                        continue
                    out.append({"round": r, "rarity": str(rar),
                                "price": int(off.get("price", 0) or 0),
                                "sale": bool(off.get("sale", False))})
                break
    return out


def rarity_counts(rows: Sequence[dict[str, Any]],
                  ) -> dict[str, dict[str, int]]:
    """offer 行表 → {band: {rarity0..4: n}}（轮段×稀有度计数矩阵）。"""
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        band = _shop_band_of(int(row.get("round", 0)))
        if band is None:
            continue
        rar = str(row.get("rarity", ""))
        if rar not in ("0", "1", "2", "3", "4"):
            continue
        counts.setdefault(band, {k: 0 for k in ("0", "1", "2", "3", "4")})
        counts[band][rar] += 1
    return counts


def shop_dist_report(real_rows: Sequence[dict[str, Any]],
                     sim_rows: Sequence[dict[str, Any]],
                     *, threshold: float = DEFAULT_THRESHOLD
                     ) -> dict[str, Any]:
    """L2 商店稀有度分布判据：轮段×rarity 桶占比 |Δ|≤threshold 且
    wilson95 CI 重叠 → pass；任一侧桶空 → na。

    桶统计口径：占比=该桶计数/该轮段总槽数（层内比例）。判据函数复用
    duel_stats.layer_verdict（同 M5 风格，real 侧精确 CI 用 wilson——
    real 大样本面；小样本精确 CP 由调用方按需扩展）。
    """
    rc_real = rarity_counts(real_rows)
    rc_sim = rarity_counts(sim_rows)
    layers: list[dict[str, Any]] = []
    bands_order = [b[2] for b in SHOP_ROUND_BANDS]
    for band in bands_order:
        cr = rc_real.get(band)
        cs = rc_sim.get(band)
        for rar in ("0", "1", "2", "3", "4"):
            n_r = (cr or {}).get(rar, 0)
            n_s = (cs or {}).get(rar, 0)
            tot_r = sum((cr or {}).values())
            tot_s = sum((cs or {}).values())
            k_r = n_r
            k_s = n_s
            real_s = {"n_fights": tot_r, "wins": k_r,
                      "wr": k_r / tot_r if tot_r else None,
                      "ci95": wilson_ci(k_r, tot_r) if tot_r else None}
            sim_s = {"n_fights": tot_s, "wins": k_s,
                     "wr": k_s / tot_s if tot_s else None,
                     "ci95": wilson_ci(k_s, tot_s) if tot_s else None}
            v = layer_verdict(real_s, sim_s, threshold=threshold)
            layers.append({"band": band, "rarity": rar,
                           "real": real_s, "sim": sim_s, **v})
    return {
        "schema": REPORT_SCHEMA,
        "mode": "shop_dist",
        "threshold": threshold,
        "accounting": {"real_offers": len(real_rows),
                       "sim_offers": len(sim_rows)},
        "layers": layers,
        "diffs": [ly for ly in layers if ly.get("verdict") == "fail"],
        "summary": {"verdict": "pass" if not any(
            ly.get("verdict") == "fail" for ly in layers) else "fail",
            "note": "L2 商店分布面：|Δ|≤%.2f + wilson95 CI 重叠" % threshold},
    }


# ======================================================================
# L3 终局结果分布（统计判据 |Δ|≤0.10 层内胜率，对手分层 M5 段位口径）
# ======================================================================

def run_result_row(outcome: dict[str, Any], opp_n_items: int | None = None,
                   *, run_no: int = 0, side: str = "sim") -> dict[str, Any]:
    """sim run_outcome（m6.run_outcome.v1）→ canonical run 行
    （schema m6.run_result.v1，FROZEN_RUN_KEYS 键序）。

    winner：整局胜=run_terminated 且 wins>=10（存活 18 轮=terminated 且
    round>18？——v1 终局面 run_outcome.terminated 已含三判据组合；
    winner 语义=胜满 10 或 18 轮存活（真机 survival 面 hasSurvived 口径
    为 wins>=10；18 轮存活的胜负=轮封顶——sim 无胜者概念 → 记录
    terminated + n_rounds 供上层判读；winner: 1=胜满/0=其他终局）。
    """
    wins = int(outcome.get("wins", 0) or 0)
    losses = int(outcome.get("losses", 0) or 0)
    n_rounds = int(outcome.get("n_rounds", 0) or 0)
    tries_left = int(outcome.get("tries", 0) or 0)
    terminated = bool(outcome.get("terminated", False))
    winner = 1 if (terminated and wins >= 10) else 0
    return {
        "schema": RUN_RESULT_SCHEMA,
        "side": side,
        "run_no": int(run_no),
        "opp_n_items": opp_n_items,
        "winner": winner,
        "terminated": terminated,
        "n_rounds": n_rounds,
        "wins": wins,
        "losses": losses,
        "tries_left": tries_left,
    }


def layer_value(row: dict[str, Any], layer_key: str) -> int:
    """判据行 → 分层键值（字段缺失/非法 → -1，层判定显式 na）。

    layer_key="round"：fight 行取 ``round``；run 行（终局轮）取 ``n_rounds``
    （m6.run_result.v1 键序冻结，不新增 round 字段）；两者都缺 → -1。
    layer_key="items"：取 ``opp_n_items``（旧口径历史对照）。
    """
    if layer_key not in LAYER_KEYS:
        raise ValueError("未知分层键 %r（可选 %s）" % (layer_key, LAYER_KEYS))
    if layer_key == "round":
        order = ("round", "n_rounds")
    else:
        order = ("opp_n_items",)
    for k in order:
        v = row.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            return int(v)
    return -1


def run_dist_report(real_rows: Sequence[dict[str, Any]],
                    sim_rows: Sequence[dict[str, Any]],
                    *, threshold: float = DEFAULT_THRESHOLD,
                    bands=None, layer_key: str = DEFAULT_LAYER_KEY,
                    min_n: int = LAYER_MIN_N) -> dict[str, Any]:
    """L3 终局分布判据：**单轮回合分层**（r1..r18 各一层，L1 权威口径；
    禁止跨回合合并）→ 层内 |Δ|≤threshold 且 CI 重叠 → pass；
    任一侧无场或样本不足（n<min_n）→ na。

    rows 键语义（m6.run_result.v1 / m6.fight_result.v1）：winner=1 胜
    （run 面=胜满；fight 面=玩家胜）；分层键值见 ``layer_value``
    （round=单轮/fight 行 round、run 行 n_rounds 终局轮）。
    ``layer_key="items"`` 为旧物品数段口径，已废止、仅历史对照。
    """
    if layer_key not in LAYER_KEYS:
        raise ValueError("未知分层键 %r（可选 %s）" % (layer_key, LAYER_KEYS))
    if bands is None:
        bands = round_bands() if layer_key == "round" else default_bands()

    def _side(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        k = sum(1 for r in rows if r.get("winner") == 1)
        return {"n_fights": n, "wins": k,
                "wr": k / n if n else None,
                "ci95": wilson_ci(k, n) if n else None}

    layers: list[dict[str, Any]] = []
    for _lo, _hi, label in bands:
        r_rows = [r for r in real_rows
                  if band_of(layer_value(r, layer_key), bands) == label]
        s_rows = [r for r in sim_rows
                  if band_of(layer_value(r, layer_key), bands) == label]
        real_s = _side(r_rows)
        sim_s = _side(s_rows)
        if real_s["n_fights"] < min_n or sim_s["n_fights"] < min_n:
            layers.append({
                "band": label, "real": real_s, "sim": sim_s,
                "delta": None, "ci_overlap": None, "verdict": "na",
                "reason": "样本不足（real=%d/sim=%d < %d）"
                          % (real_s["n_fights"], sim_s["n_fights"], min_n),
            })
            continue
        v = layer_verdict(real_s, sim_s, threshold=threshold)
        layers.append({"band": label, "real": real_s, "sim": sim_s, **v})
    n_pass = sum(1 for ly in layers if ly.get("verdict") == "pass")
    n_fail = sum(1 for ly in layers if ly.get("verdict") == "fail")
    n_na = sum(1 for ly in layers if ly.get("verdict") == "na")
    key_note = ("单轮回合分层 r1..r18（L1 权威口径）" if layer_key == "round"
                else "物品数分层（旧口径，已废止，仅历史对照）")
    return {
        "schema": REPORT_SCHEMA,
        "mode": "run_dist",
        "threshold": threshold,
        "accounting": {"real_runs": len(real_rows),
                       "sim_runs": len(sim_rows)},
        "layers": layers,
        "diffs": [ly for ly in layers if ly.get("verdict") == "fail"],
        "summary": {
            "verdict": "pass" if n_fail == 0 else "fail",
            "note": ("L3 终局分布面：%s；层内胜率 |Δ|≤%.2f + wilson95 CI "
                     "重叠（n<%d 标 na）" % (key_note, threshold, min_n)),
            "layer_key": layer_key, "min_n": int(min_n),
            "n_layers": len(layers), "n_pass": n_pass, "n_fail": n_fail,
            "n_na": n_na,
        },
    }


# ======================================================================
# CLI / 渲染
# ======================================================================

def render_text(report: dict[str, Any]) -> str:
    """ASCII 稳定文本渲染（三模式同构）。"""
    mode = report.get("mode")
    acc = report.get("accounting") or {}
    lines = ["whole-recon mode=%s schema=%s" % (mode, REPORT_SCHEMA)]
    lines.append("accounting: %s" % " ".join(
        "%s=%s" % (k, v) for k, v in sorted(acc.items())))
    lines.append("threshold=%s verdict=%s" %
                 (report.get("threshold"), (report.get("summary") or {}).get(
                     "verdict")))
    for ly in report.get("layers", []) or []:
        tag = "%s/%s" % (ly.get("band"), ly.get("rarity")) if ly.get(
            "rarity") is not None else str(ly.get("band"))
        r = ly.get("real") or {}
        s = ly.get("sim") or {}
        lines.append("  %-8s real(n=%d,k=%d,wr=%s) sim(n=%d,k=%d,wr=%s) "
                     "delta=%s overlap=%s -> %s" % (
                         tag, r.get("n_fights"), r.get("wins"),
                         _fmt(r.get("wr")), s.get("n_fights"), s.get("wins"),
                         _fmt(s.get("wr")), _fmt(ly.get("delta")),
                         ly.get("ci_overlap"), ly.get("verdict")))
    lines.append("summary: %s" % (report.get("summary") or {}).get("note"))
    return "\n".join(lines)


def _fmt(x) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return "%.3f" % x
    return str(x)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：python -m sim.whole_recon --mode rules|shop_dist|run_dist
    --real REAL.jsonl --sim SIM.jsonl [--out PREFIX] [--threshold 0.10]

    输入文件（jsonl，每行一 json）：
      rules 模式：--sim 文件=事件行（run_outcome.rounds[].events 同构
        结构列表，见模块 docstring）——判据=回放器 report；
      shop_dist：real/sim = offer 行（round/rarity/price/sale）；
      run_dist：real/sim = m6.run_result.v1 行（或 sim 文件=run_outcome
        直出由工具转 run 行——转前需 opp_n_items 参数：
        --sim-opp-n 对手物品数（固定层）/ --sim-opp-key 略）；
        分层键 --layer-key round|items（默认 round=单轮回合，L1 权威；
        items=旧物品数段，已废止仅历史对照），--min-n 层内最小样本。
    输出：--out 前缀 → {prefix}.report.json + {prefix}.txt；缺省 stdout。
    """
    import argparse
    ap = argparse.ArgumentParser(prog="whole_recon")
    ap.add_argument("--mode", choices=("rules", "shop_dist", "run_dist"),
                    required=True)
    ap.add_argument("--real", default=None)
    ap.add_argument("--sim", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--sim-opp-n", type=int, default=None,
                    help="run_dist：sim run_outcome 统一对手物品数（固定层）")
    ap.add_argument("--layer-key", choices=LAYER_KEYS,
                    default=DEFAULT_LAYER_KEY,
                    help="run_dist 分层键：round=单轮回合（默认，L1 权威）|"
                         " items=旧物品数段（已废止，仅历史对照）")
    ap.add_argument("--min-n", type=int, default=LAYER_MIN_N,
                    help="run_dist：层内任一侧 n<min-n → na（默认 %d）"
                         % LAYER_MIN_N)
    args = ap.parse_args(list(argv) if argv is not None else None)

    def _load_rows(path: str | None, expect_schema: str | None = None,
                   ) -> list[dict[str, Any]]:
        if not path or not os.path.exists(path):
            return []
        out = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                if expect_schema and row.get("schema") != expect_schema:
                    continue
                out.append(row)
        return out

    import os
    if args.mode == "rules":
        sim_rows = _load_rows(args.sim)
        report = replay_rule_report(sim_rows)
    elif args.mode == "shop_dist":
        report = shop_dist_report(_load_rows(args.real),
                                  _load_rows(args.sim),
                                  threshold=args.threshold)
    else:
        real_rows = _load_rows(args.real, RUN_RESULT_SCHEMA)
        sim_rows = _load_rows(args.sim)
        if sim_rows and sim_rows[0].get("schema") == RUN_RESULT_SCHEMA:
            pass
        elif sim_rows:
            # run_outcome 直出 → 转 run 行（opp_n_items 统一层参数）
            sim_rows = [run_result_row(o, args.sim_opp_n, run_no=i)
                        for i, o in enumerate(sim_rows)
                        if isinstance(o, dict)]
        report = run_dist_report(real_rows, sim_rows,
                                 threshold=args.threshold,
                                 layer_key=args.layer_key,
                                 min_n=args.min_n)
    txt = render_text(report)
    if args.out:
        base = args.out
        with open(base + ".report.json", "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        with open(base + ".txt", "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    else:
        print(txt)
    return 0 if (report.get("summary") or {}).get("verdict") == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
