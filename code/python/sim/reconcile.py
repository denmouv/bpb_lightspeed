"""sim.reconcile —— M5 对账报告生成器：层 |Δ| 判据 + 报告组装/渲染（S5.151）。

用法（part2/3 引用面）：
  python -m sim.reconcile --layout-pairs pairs.json --seeds 200 \\
      --real real_rows.jsonl --out report
  python -m sim.reconcile --sim-rows sim_rows.jsonl --real real_rows.jsonl \\
      --out report
- --seeds 语法："200"（0..199）| "0..29" | "0,5,9"；
- 无 --real → sim-only 模式（层统计照出，判据 na）；
- 输出 {out}.report.json（schema m5.reconcile_report.v1）+ {out}.txt
  （ASCII 稳定文本）。

报告分层 |Δ| 判据口径 = S5.118 L1：层内 pooled 胜率（p 侧胜/总场），
|sim_wr − real_wr| ≤ 0.10 且两侧 wilson95 CI 重叠 → pass（阈值/层定义
参数化：--threshold、band 定义在 duel_stats.default_bands/band_of——
S5.50 口径 3-6/7-9/10-14/15+，行 p_n 归属）；pair 级附 L2 单对校准
（sim 胜率 ∈ real 侧 Clopper-Pearson 90% CI）。

本模块函数面为纯组装（无 IO 除 main CLI）；sim 行产自 duel_batch，
真表行产自 duel_table.read_rows/read_legacy_s557。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .duel_batch import all_rows, sim_batch
from .duel_stats import (band_of, clopper_pearson_ci, layer_bands,
                         layer_value, layer_stats, win_rate)
from .duel_table import read_layout_pairs, read_legacy_s557, read_rows

REPORT_SCHEMA = "m5.reconcile_report.v1"


def _side_summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    wr, n, ci = win_rate(rows)
    return {"n_fights": n, "wins": (None if n == 0 else
                                    sum(1 for r in rows
                                        if r["winner"] == 0)),
            "wr": wr, "ci95": list(ci) if ci is not None else None}


def build_report(*, layout_pairs: dict[str, dict[str, Any]] | None = None,
                 sim_rows: Sequence[dict[str, Any]] = (),
                 real_rows: Sequence[dict[str, Any]] = (),
                 sim_pair_problems: dict[str, list[str]] | None = None,
                 threshold: float = 0.10,
                 bands: Sequence[tuple[int, int | None, str]] | None = None,
                 sources: dict[str, str] | None = None,
                 layer_key: str = "round",
                 ) -> dict[str, Any]:
    """两侧行表 → 报告 dict（schema m5.reconcile_report.v1，纯确定性——
    无时间戳；键序稳定，可逐字节复现比对）。

    layer_key="round"（默认，L1 权威）：单轮回合分层（取行 ``round``；
    缺 round 字段的行落 unbanded 并计入 l1_summary，不静默回落）；
    "items"：旧物品数段（p_n 口径，已废止，仅历史对照）。

    sim_only（real 空）→ L1 判据 na；real_only（sim 空，如 legacy 真表
    玩家侧历史统计）→ 层统计照出；layout_pairs 提供时做 real 行
    pair_id 存在性核对（缺布局对 = sim 无法复刻，accounting 上镜——
    part2 重 dump 前预期非零）。
    """
    bands = bands if bands is not None else layer_bands(layer_key)
    real_rows_l = list(real_rows)
    sim_rows_l = list(sim_rows)
    pairs_present = layout_pairs is not None
    missing_real: list[str] = []
    if pairs_present and layout_pairs is not None:
        seen: set[str] = set()
        for row in real_rows_l:
            if row["pair_id"] not in layout_pairs and \
                    row["pair_id"] not in seen:
                seen.add(row["pair_id"])
                missing_real.append(row["pair_id"])
    n_real_missing = sum(1 for row in real_rows_l
                         if pairs_present and layout_pairs is not None
                         and row["pair_id"] not in layout_pairs)
    # L1 层判据（缺失布局对的 real 行不参与层统计——sim 侧无法复刻；
    # legacy o 侧布局缺失由此排除，避免伪对账）
    real_usable = [r for r in real_rows_l
                   if not (pairs_present and layout_pairs is not None
                           and r["pair_id"] not in layout_pairs)]
    real_sums, sim_sums, verdicts = layer_stats(
        real_usable, sim_rows_l, threshold=threshold, bands=bands,
        layer_key=layer_key, items_keys=("p_n",))
    # pair 级表（含 L2 单对校准）
    pair_ids = sorted(set(sim_rows_l[i]["pair_id"]
                          for i in range(len(sim_rows_l))) |
                      set(r["pair_id"] for r in real_usable))
    if layout_pairs:
        pair_ids = sorted(set(pair_ids) | set(layout_pairs))
    pairs_table: list[dict[str, Any]] = []
    for pair_id in pair_ids:
        s_rows = [r for r in sim_rows_l if r["pair_id"] == pair_id]
        r_rows = [r for r in real_usable if r["pair_id"] == pair_id]
        entry: dict[str, Any] = {"pair_id": pair_id}
        if layout_pairs and pair_id in layout_pairs:
            entry["p_n"] = len(layout_pairs[pair_id]["p"])
            entry["o_n"] = len(layout_pairs[pair_id]["o"])
        else:
            entry["p_n"] = (s_rows[0] if s_rows else (r_rows[0]
                            if r_rows else None))["p_n"]
            entry["o_n"] = (s_rows[0] if s_rows else (r_rows[0]
                            if r_rows else None))["o_n"]
        _row0 = (s_rows[0] if s_rows else (r_rows[0] if r_rows else None))
        _key = layer_value(_row0, layer_key, items_keys=("p_n",)) if _row0 \
            else -1
        entry["band"] = band_of(_key, bands)
        s_sum = _side_summary(s_rows)
        r_sum = _side_summary(r_rows)
        entry["sim"] = {"n_fights": s_sum["n_fights"],
                        "wins": s_sum["wins"], "wr": s_sum["wr"],
                        "ci95": s_sum["ci95"]}
        entry["real"] = {"n_fights": r_sum["n_fights"],
                         "wins": r_sum["wins"], "wr": r_sum["wr"],
                         "ci95": r_sum["ci95"]}
        if s_sum["wr"] is not None and r_sum["n_fights"] > 0:
            lo, hi = _exact_ci_90(r_rows)
            entry["l2"] = {"verdict": ("pass" if lo <= s_sum["wr"] <= hi
                                       else "fail"),
                           "real_ci90": [round(lo, 4), round(hi, 4)],
                           "sim_wr": round(s_sum["wr"], 4)}
        else:
            entry["l2"] = {"verdict": "na"}
        pairs_table.append(entry)
    problems_flat = {k: list(v)
                     for k, v in (sim_pair_problems or {}).items()}
    truncated = [msg for msgs in problems_flat.values()
                 for msg in msgs if "截断" in msg]
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "mode": ("sim-only" if not real_rows_l else
                 "real-only" if not sim_rows_l else "reconcile"),
        "sources": dict(sources or {}),
        "config": {"threshold": threshold,
                   "bands": [[lo, hi, label] for lo, hi, label in bands],
                   "layer_key": layer_key,
                   "ci": "wilson95 (L1) / clopper-pearson90 (L2)",
                   "delta_rule": "|sim_wr - real_wr| <= threshold"
                                 " and ci overlap"},
        "input": {"n_layout_pairs": (len(layout_pairs)
                                     if layout_pairs is not None else 0),
                  "n_sim_rows": len(sim_rows_l),
                  "n_real_rows": len(real_rows_l)},
        "accounting": {
            "real_rows_missing_layout": n_real_missing,
            "missing_layout_pair_ids": missing_real[:20],
            "sim_pair_problem_counts": {k: len(v)
                                        for k, v in problems_flat.items()},
            "sim_truncated_fights": len(truncated),
        },
        "layers": {
            label: {
                "real": real_sums.get(label, {"n_fights": 0, "wins": 0,
                                              "wr": None, "ci95": None}),
                "sim": sim_sums.get(label, {"n_fights": 0, "wins": 0,
                                            "wr": None, "ci95": None}),
                "verdict": verdicts.get(label, {"verdict": "na"}),
            }
            for label in list(sim_sums) + [k for k in real_sums
                                           if k not in sim_sums]
        },
        "pairs": pairs_table,
    }
    l1_counts = {"pass": 0, "fail": 0, "na": 0}
    for label, blk in report["layers"].items():
        v = blk["verdict"].get("verdict", "na")
        l1_counts[v] = l1_counts.get(v, 0) + 1
    report["l1_summary"] = l1_counts
    return report


def _exact_ci_90(r_rows: Sequence[dict[str, Any]]
                 ) -> tuple[float, float]:
    k = sum(1 for r in r_rows if r["winner"] == 0)
    return clopper_pearson_ci(k, len(r_rows), alpha=0.10)


def render_text(report: dict[str, Any]) -> str:
    """报告 → ASCII 稳定文本（仅 ASCII，日志/管道安全）。"""
    lines: list[str] = []
    lines.append("=== M5 reconcile report ===")
    lines.append(f"schema: {report['schema']}")
    lines.append(f"mode: {report['mode']}")
    src = report.get("sources") or {}
    lines.append("sources: " + json.dumps(src, ensure_ascii=False))
    cfg = report["config"]
    lines.append(f"threshold: {cfg['threshold']} | layers: "
                 + ", ".join(label for _, _, label in cfg["bands"])
                 + " | layer_key: " + cfg["layer_key"])
    inp = report["input"]
    lines.append(f"input: layout_pairs={inp['n_layout_pairs']} "
                 f"sim_rows={inp['n_sim_rows']} "
                 f"real_rows={inp['n_real_rows']}")
    acc = report["accounting"]
    lines.append(f"accounting: real_missing_layout="
                 f"{acc['real_rows_missing_layout']} "
                 f"sim_truncated={acc['sim_truncated_fights']} "
                 f"pair_problem_pairs={len(acc['sim_pair_problem_counts'])}")
    lines.append("--- L1 layers (real vs sim, p-side win rate) ---")
    lines.append("band real_n real_wr real_ci95 sim_n sim_wr sim_ci95 "
                 "delta overlap verdict")
    for label, blk in report["layers"].items():
        r, s = blk["real"], blk["sim"]
        v = blk["verdict"]
        def _fmt(sum_: dict[str, Any]) -> str:
            if sum_["n_fights"] == 0:
                return "- - -"
            ci = sum_["ci95"]
            return (f"{sum_['n_fights']} "
                    f"{sum_['wr']:.3f} "
                    f"[{ci[0]:.3f},{ci[1]:.3f}]")
        delta = v.get("delta")
        overlap = v.get("ci_overlap")
        lines.append(f"{label:>8} {_fmt(r):>14} {_fmt(s):>14} "
                     f"{'-' if delta is None else f'{delta:+.3f}':>7} "
                     f"{'-' if overlap is None else str(overlap):>7} "
                     f"{v.get('verdict', 'na')}")
    lines.append("--- pairs ---")
    lines.append("pair_id p_n o_n band sim(k/n wr) real(k/n wr) l2")
    for p in report["pairs"]:
        s, r = p["sim"], p["real"]
        s_txt = ("-" if s["n_fights"] == 0
                 else f"{s['wins']}/{s['n_fights']} {s['wr']:.3f}")
        r_txt = ("-" if r["n_fights"] == 0
                 else f"{r['wins']}/{r['n_fights']} {r['wr']:.3f}")
        lines.append(f"{p['pair_id']:>12} {p['p_n']:>3} {p['o_n']:>3} "
                     f"{str(p['band']):>8} {s_txt:>16} {r_txt:>16} "
                     f"{p['l2'].get('verdict', 'na')}")
    l1 = report["l1_summary"]
    lines.append(f"L1 summary: pass={l1.get('pass', 0)} "
                 f"fail={l1.get('fail', 0)} na={l1.get('na', 0)}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI（全链入口；part2/3 引用面）
# ---------------------------------------------------------------------------

def _parse_seeds(spec: str) -> list[int]:
    spec = spec.strip()
    if ".." in spec:
        lo, hi = spec.split("..", 1)
        return list(range(int(lo), int(hi) + 1))
    if "," in spec:
        return [int(x) for x in spec.split(",") if x.strip() != ""]
    n = int(spec)
    if n <= 0:
        raise ValueError(f"--seeds 需正整数（个/区间/列表）: {spec!r}")
    return list(range(n))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sim.reconcile",
        description="M5 sim-vs-real 层对账报告（S5.151 part1 接口）")
    parser.add_argument("--layout-pairs", default=None,
                        help="m5.layout_pairs.v1 json（布局对表）")
    parser.add_argument("--seeds", default=None,
                        help="sim seed 规格：'200' | '0..29' | '0,5,9'"
                             "（缺省与 --sim-rows 互斥二选一）")
    parser.add_argument("--sim-rows", default=None,
                        help="预跑 sim canonical 行表 jsonl（省批跑）")
    parser.add_argument("--real", default=None,
                        help="real canonical 行表 jsonl（缺省=sim-only）")
    parser.add_argument("--legacy-real", default=None,
                        help="S5.57 legacy jsonl 读入为 real 行（历史对照）")
    parser.add_argument("--threshold", type=float, default=0.10)
    parser.add_argument("--layer-key", choices=("round", "items"),
                        default="round",
                        help="分层键：round=单轮回合（默认，L1 权威）|"
                             "items=旧物品数段（已废止，仅历史对照）")
    parser.add_argument("--out", default=None,
                        help="输出前缀（{out}.report.json/.txt）；缺省仅打印文本")
    args = parser.parse_args(argv)
    has_sim = (args.sim_rows is not None or
               (args.layout_pairs is not None and args.seeds is not None))
    has_real = args.real is not None or args.legacy_real is not None
    if not has_sim and not has_real:
        parser.error("需 sim 侧（--sim-rows 或 --layout-pairs+--seeds）"
                     "或 real 侧（--real/--legacy-real）输入")
    if args.sim_rows is not None and args.seeds is not None:
        parser.error("--sim-rows 与 --seeds 互斥（--sim-rows 已有既定行表）")
    sources: dict[str, str] = {}
    sim_rows: list[dict[str, Any]] = []
    problems: dict[str, list[str]] = {}
    if args.sim_rows is not None:
        sim_rows, sim_problems = read_rows(args.sim_rows)
        sources["sim_rows"] = args.sim_rows
        for i, problem in enumerate(sim_problems):
            problems[f"sim_rows_line_{i}"] = [problem]
    else:
        pairs, _ = read_layout_pairs(args.layout_pairs)  # type: ignore[arg-type]
        seeds = _parse_seeds(args.seeds)  # type: ignore[arg-type]
        batch = sim_batch(pairs, seeds)
        sim_rows = all_rows(batch)
        problems = {p.pair_id: list(p.problems) for p in batch}
        sources["layout_pairs"] = str(args.layout_pairs)
        sources["seeds"] = args.seeds
    real_rows: list[dict[str, Any]] = []
    if args.legacy_real is not None:
        rows, real_problems = read_legacy_s557(args.legacy_real)
        real_rows.extend(rows)
        sources["legacy_real"] = args.legacy_real
        for i, problem in enumerate(real_problems):
            problems[f"legacy_line_{i}"] = [problem]
    if args.real is not None:
        rows, real_problems = read_rows(args.real)
        real_rows.extend(rows)
        sources["real"] = args.real
        for i, problem in enumerate(real_problems):
            problems[f"real_line_{i}"] = [problem]
    layout_pairs = None
    if args.layout_pairs is not None:
        layout_pairs, _ = read_layout_pairs(args.layout_pairs)
    report = build_report(layout_pairs=layout_pairs,
                          sim_rows=sim_rows, real_rows=real_rows,
                          sim_pair_problems=problems,
                          threshold=args.threshold, sources=sources,
                          layer_key=args.layer_key)
    text = render_text(report)
    if args.out:
        Path(args.out + ".report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
        Path(args.out + ".txt").write_text(text, "utf-8")
        print(f"[reconcile] {args.out}.report.json + {args.out}.txt")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
