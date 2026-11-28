"""sim.m5_dryrun —— M5 Part1 sim-only dry-run 全链验证（S5.151）。

链（零游戏实例，数十场量级）：
  1. 布局对表读入（duel_table.read_layout_pairs → board_parse 同源几何；
     样本 = sim/data/m5_dryrun_layouts.json：S5.57 45 玩家集真实布局
     4 对，覆盖 3-6/7-9/10-14/15+ 层）；
  2. sim 批跑（duel_batch.sim_batch：每对 × N seed，SimEngine 复用）；
  3. canonical sim 行表落盘（duel_table jsonl，schema m5.duel_fight.v1）；
  4. 统计/分层报告（reconcile.build_report sim-only 模式：层胜率 +
     wilson95 CI + pair 级聚合 + L2 占位；**分层键默认 round**=
     单轮回合，L1 权威——本样本布局无 round 绑定 → 落 unbanded/na
     如实记账；旧物品数段 `--layer-key items` 已废止，仅历史对照）；
  5. 确定性：同参重跑行/报告逐位一致比对；半集自洽性：偶/奇 seed
     分半层胜率差（工具链内部一致性冒烟——真对账数据 part2 后接入）。

用法：
  D:/anaconda3/envs/backpack/python.exe -m sim.m5_dryrun [--out PREFIX]
      [--seeds 30] [--sample 布局对表路径]
默认 PREFIX = 本模块 sim/data/m5_dryrun 三件套（rows.jsonl /
report.json / report.txt）——样例即交付物；--out 另指可复现重跑。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .duel_batch import all_rows, sim_batch
from .duel_stats import band_of, layer_bands, layer_value, win_rate
from .duel_table import read_layout_pairs, write_rows
from .reconcile import build_report, render_text

_DEFAULT_SAMPLE = Path(__file__).resolve().parent / "data" / \
    "m5_dryrun_layouts.json"


def _split_half(rows: list[dict[str, Any]], *,
                layer_key: str = "round") -> str:
    """偶/奇 seed 分半 → 层/总 pooled 胜率差文本（自洽性冒烟）。

    layer_key="round"（默认，L1 权威）：取行 ``round``（单轮各一层）；
    行无 round 绑定 → 仅出 pooled（不静默归层）。"items"=旧物品数段
    （已废止，仅历史对照）。
    """
    evens = [r for r in rows if r["fight_no"] % 2 == 0]
    odds = [r for r in rows if r["fight_no"] % 2 == 1]
    lines: list[str] = []
    lines.append("--- self-consistency (even vs odd seeds, pooled) ---")
    e_wr, e_n, _ = win_rate(evens)
    o_wr, o_n, _ = win_rate(odds)
    lines.append(f"all: even {e_n} fights wr={e_wr:.3f} | "
                 f"odd {o_n} fights wr={o_wr:.3f} | "
                 f"|delta|={abs(e_wr - o_wr):.3f}")
    bands_ = layer_bands(layer_key)
    keyf = lambda r: layer_value(r, layer_key, items_keys=("p_n",))  # noqa: E731
    labels = sorted({band_of(keyf(r), bands_) for r in rows}
                    - {None})
    for label in labels:
        e = [r for r in evens if band_of(keyf(r), bands_) == label]
        o = [r for r in odds if band_of(keyf(r), bands_) == label]
        if not e or not o:
            continue
        ew, en, _ = win_rate(e)
        ow, on, _ = win_rate(o)
        lines.append(f"{label}: even {en} fights wr={ew:.3f} | "
                     f"odd {on} fights wr={ow:.3f}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sim.m5_dryrun")
    parser.add_argument("--out", default=None,
                        help="输出前缀（缺省 sim/data/m5_dryrun）")
    parser.add_argument("--seeds", type=int, default=30,
                        help="每对 seed 数（缺省 30 → 4 对 120 场）")
    parser.add_argument("--sample", default=str(_DEFAULT_SAMPLE),
                        help="布局对表路径（m5.layout_pairs.v1 json）")
    parser.add_argument("--layer-key", choices=("round", "items"),
                        default="round",
                        help="分层键：round=单轮回合（默认，L1 权威）|"
                             "items=旧物品数段（已废止，仅历史对照）")
    args = parser.parse_args(argv)
    pairs, pair_problems = read_layout_pairs(args.sample)
    if pair_problems:
        print(f"[m5_dryrun] 布局对表 problems={len(pair_problems)}: "
              f"{pair_problems[:3]}", file=sys.stderr)
    seeds = list(range(args.seeds))
    # 双跑确定性比对
    batch = sim_batch(pairs, seeds)
    batch2 = sim_batch(pairs, seeds)
    rows = all_rows(batch)
    rows2 = all_rows(batch2)
    assert rows == rows2, "确定性破坏：同参双跑行表不一致"
    assert [p.problems for p in batch] == [p.problems for p in batch2], \
        "确定性破坏：同参双跑 problems 不一致"
    report = build_report(
        layout_pairs=pairs, sim_rows=rows, real_rows=[],
        sim_pair_problems={p.pair_id: list(p.problems) for p in batch},
        sources={"sample": str(args.sample), "seeds": f"0..{args.seeds - 1}"},
        layer_key=args.layer_key)
    report2 = build_report(
        layout_pairs=pairs, sim_rows=rows2, real_rows=[],
        sim_pair_problems={p.pair_id: list(p.problems) for p in batch2},
        sources={"sample": str(args.sample), "seeds": f"0..{args.seeds - 1}"},
        layer_key=args.layer_key)
    assert report == report2, "确定性破坏：同参双跑报告不一致"
    text = render_text(report)
    text += _split_half(rows, layer_key=args.layer_key)
    if args.layer_key == "items":
        # 历史对照路径（已废止，仅对照；L1 权威 = 单轮回合）
        text += ("NOTE: 分层=物品数段（旧口径，已废止，仅历史对照）——"
                 "本 M5 样本布局无 round 绑定；新数据应用 --layer-key round"
                 "（单轮回合分层，L1 权威）\n")
    else:
        text += ("NOTE: 分层=单轮回合（L1 权威）——本 M5 样本布局无 round "
                 "绑定 → 全部落 unbanded/na（如实记账，不静默归层）；"
                 "带 round 的新布局对表按 r{n} 分层\n")
    out_prefix = args.out if args.out else str(
        Path(__file__).resolve().parent / "data" / "m5_dryrun")
    write_rows(out_prefix + ".rows.jsonl", rows)
    Path(out_prefix + ".report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    Path(out_prefix + ".txt").write_text(text, encoding="utf-8")
    n_fights = len(rows)
    print(f"[m5_dryrun] OK: {len(pairs)} pairs x {args.seeds} seeds = "
          f"{n_fights} sim fights; deterministic double-run equal")
    print(f"[m5_dryrun] out: {out_prefix}.rows.jsonl / .report.json / .txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
