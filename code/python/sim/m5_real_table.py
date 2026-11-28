"""sim.m5_real_table —— S5.151 sim M5 Part2 互搏 data → canonical real 行表（S5.151 P2）。

输入：互搏探针（AIBridgeProbeM5.gd，tag=m5p2）每实例 data 文件
  %TEMP%/bpb_s553_{tag}{iid}_data.txt，行格式（S553 系探针惯例）：
    EVAL_START <task> pidx=<p> oidx=<o>
    SELECTED  <task> round=<R> gids=[...] n=<k>
    PLAYER    <task> items=[[gid,x,y,rot],...] n=<k>   （战斗实例 p 侧，带坐标）
    OPP       <task> items=[[gid,x,y,rot],...] n=<k>   （M5-P2 扩展：全坐标）
    FIGHT     <task> result=<W|L|DRAW> ph=<..> oh=<..> dur_ms=<..> [err=..]
    DONE_EVAL n=<k>
每 EVAL_START→FIGHT = 一场（task 号全局递增；任务文件重复行 = 同对多场）。

产出（runtime/artifacts/m5p2/，gitignore 不提交）：
  {tag}_rows.jsonl        canonical real 行（schema m5.duel_fight.v1：
                          pair_id/side=real/fight_no=对内第 K 场/
                          winner W→0 L→1/p_n o_n=战斗实例物品数/
                          duration=dur_ms/1000/n_events=None）
  {tag}_layout_pairs.json schema m5.layout_pairs.v1（每对 p/o 布局 =
                          战斗实例 dump（首场）；meta 含场次/一致性）
  {tag}_audit.txt         ASCII 解析审计（场次/异常/布局一致性）

判定：winner 以 FIGHT result 为准（W=p 侧胜→0，L→1）；DRAW 与
result=?（err=fb_no_trigger）剔除记 problem（fb_no_trigger=探针 3 次
重试后跳过——任务行已消耗，层场次预算含少量损耗）。布局跨场一致性：
同 (pidx,oidx) 每场 p/o dump 须逐场一致（BuildEntry 静态前提）；不一致
场次记 problem 且对表保留首场布局（供审计，不静默）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from .duel_table import (  # noqa: E402
    make_row,
    write_layout_pairs,
    write_rows,
)

RE_ITEMS = re.compile(r"items=(\[\[.*?\]\])(?:\s+n=|\s*$)")
RE_FIGHT = re.compile(
    r"FIGHT\s+(\d+)\s+result=(\S+)"
    r"(?:\s+ph=(\S+)\s+oh=(\S+)\s+dur_ms=(\d+))?")


def parse_data_file(path: Path) -> list[dict[str, Any]]:
    """单实例 data 文件 → 场次列表（含审计字段）。宽容：坏行跳过不阻断。"""
    fights: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in path.read_text(encoding="utf-8",
                               errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(" ")
        kind = parts[0]
        if kind == "EVAL_START":
            kv = {seg.split("=", 1)[0]: seg.split("=", 1)[1]
                  for seg in parts[2:] if "=" in seg}
            cur = {"task": int(parts[1]), "pidx": int(kv.get("pidx", -1)),
                   "oidx": int(kv.get("oidx", -1)), "problems": []}
            fights.append(cur)
        elif cur is None:
            continue
        elif kind == "PLAYER":
            m = RE_ITEMS.search(line)
            if m:
                cur["p_items"] = json.loads(m.group(1))
            else:
                cur["problems"].append(f"PLAYER items 解析失败: {line[:120]}")
        elif kind == "OPP":
            m = RE_ITEMS.search(line)
            if m:
                cur["o_items"] = json.loads(m.group(1))
            else:
                cur["problems"].append(f"OPP items 解析失败: {line[:120]}")
        elif kind == "FIGHT":
            m = RE_FIGHT.search(line)
            if m:
                cur["result"] = m.group(2)
                cur["ph"] = (float(m.group(3))
                              if m.group(3) is not None else None)
                cur["oh"] = (float(m.group(4))
                              if m.group(4) is not None else None)
                cur["dur_ms"] = (int(m.group(5))
                                  if m.group(5) is not None else None)
            else:
                cur["problems"].append(f"FIGHT 解析失败: {line[:120]}")
    return fights


def fights_to_tables(fights: Sequence[dict[str, Any]], *,
                     tag: str) -> dict[str, Any]:
    """场次列表 → rows/pairs/audit（多实例合并；场序 = 输入序内 task 序）。"""
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    per_pair: dict[str, list[dict[str, Any]]] = {}
    for f in fights:
        pair_id = f"m5g-{f['pidx']}~{f['oidx']}"
        per_pair.setdefault(pair_id, []).append(f)
        if f["pidx"] < 0 or f["oidx"] < 0:
            problems.append(f"task {f['task']}: pidx/oidx 缺失")
            continue
        if "result" not in f:
            problems.append(f"task {f['task']}: 无 FIGHT 行（进程中断场）")
            continue
        if f["result"] == "DRAW":
            problems.append(f"task {f['task']} ({pair_id}): DRAW 剔除")
            continue
        if f["result"] == "?":
            problems.append(f"task {f['task']} ({pair_id}): "
                            "err=fb_no_trigger 跳过场")
            continue
        if "p_items" not in f or "o_items" not in f:
            problems.append(f"task {f['task']} ({pair_id}): 缺 p/o dump")
            continue
        rows.append(make_row(
            pair_id=pair_id, side="real", fight_no=0,  # 场序后填
            winner=0 if f["result"] == "W" else 1,
            p_n=len(f["p_items"]), o_n=len(f["o_items"]),
            p_reg=None, o_reg=None,
            duration=(f["dur_ms"] / 1000.0 if f.get("dur_ms")
                      else None), n_events=None, source="game"))
        for p in f.get("problems", []):
            problems.append(f"task {f['task']} ({pair_id}): {p}")
    # fight_no = 对内场序（rows 序 = 输入场序；先按输入序过滤有效行）
    counter: dict[str, int] = {}
    for row in rows:
        counter[row["pair_id"]] = counter.get(row["pair_id"], 0) + 1
        row["fight_no"] = counter[row["pair_id"]]
    # 布局对表 + 跨场一致性核验
    pairs: dict[str, Any] = {}
    for pair_id, fs in sorted(per_pair.items()):
        p_dump = [f for f in fs if "p_items" in f]
        o_dump = [f for f in fs if "o_items" in f]
        p_first = next((f["p_items"] for f in p_dump), None)
        o_first = next((f["o_items"] for f in o_dump), None)
        if p_first is None or o_first is None:
            problems.append(f"{pair_id}: 全场合 p/o dump 缺失")
            continue
        p_ok = sum(1 for f in p_dump if f["p_items"] == p_first)
        o_ok = sum(1 for f in o_dump if f["o_items"] == o_first)
        pairs[pair_id] = {
            "p": p_first, "o": o_first,
            "meta": {
                "pidx": fs[0]["pidx"], "oidx": fs[0]["oidx"],
                "n_dump": max(len(p_dump), len(o_dump)),
                "p_consistent": p_ok, "o_consistent": o_ok,
                "n_dump_p": len(p_dump), "n_dump_o": len(o_dump),
            }}
        if p_ok != len(p_dump):
            problems.append(f"{pair_id}: p 布局跨场不一致 "
                            f"{p_ok}/{len(p_dump)} 场与首场一致")
        if o_ok != len(o_dump):
            problems.append(f"{pair_id}: o 布局跨场不一致 "
                            f"{o_ok}/{len(o_dump)} 场与首场一致")
    return {"rows": rows, "pairs": pairs, "problems": problems}


def audit_text(result: dict[str, Any], *, tag: str) -> str:
    """审计文本（ASCII）：场次/层分布/异常/一致性。"""
    lines: list[str] = []
    lines.append(f"=== M5 Part2 real 落表审计 ({tag}) ===")
    rows, pairs = result["rows"], result["pairs"]
    lines.append(f"valid fights: {len(rows)} | pairs: {len(pairs)}")
    per_pair: dict[str, int] = {}
    for r in rows:
        per_pair[r["pair_id"]] = per_pair.get(r["pair_id"], 0) + 1
    for pid in sorted(per_pair):
        p = pairs[pid]
        m = p["meta"]
        lines.append(f"{pid:>14} p_n={len(p['p'])} o_n={len(p['o'])} "
                     f"fights={per_pair[pid]} "
                     f"(p_consistent={m['p_consistent']}/{m['n_dump_p']} "
                     f"o_consistent={m['o_consistent']}/{m['n_dump_o']})")
    from .duel_stats import summary_by_layer
    sums = summary_by_layer(rows)
    lines.append("layers (p_n bands): " + ", ".join(
        f"{k}:{v['n_fights']}" for k, v in sums.items()))
    if result["problems"]:
        lines.append("--- problems ---")
        for p in result["problems"]:
            lines.append("  " + p)
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sim.m5_real_table",
                                 description="S5.151 M5-P2 data → real 行表")
    ap.add_argument("--tag", default="m5p2")
    ap.add_argument("--instances", default="A,B,C,D,E,F,G,H",
                    help="实例 ID 列表（探针 data 文件后缀）")
    ap.add_argument("--temp", default=None,
                    help="data 文件目录（默认 %TEMP%）")
    ap.add_argument("--out", default=None,
                    help="输出前缀目录（默认 <BPB_WORK_DIR>/artifacts/"
                         "{tag}）")
    args = ap.parse_args(argv)
    tag = args.tag
    iids = [s.strip() for s in args.instances.split(",") if s.strip()]
    temp = Path(args.temp) if args.temp else \
        Path(__import__("os").environ.get(
            "TEMP", r"C:\Users\Administrator\AppData\Local\Temp"))
    base = Path(__import__("os").environ.get(
        "BPB_WORK_DIR", "."))
    out_dir = Path(args.out) if args.out else \
        base / "artifacts" / tag
    out_dir.mkdir(parents=True, exist_ok=True)
    fights: list[dict[str, Any]] = []
    for iid in iids:
        p = temp / f"bpb_s553_{tag}{iid}_data.txt"
        if not p.exists():
            print(f"[m5_real_table] 缺 data 文件: {p.name}（该实例未产出）",
                  file=sys.stderr)
            continue
        fs = parse_data_file(p)
        print(f"[m5_real_table] {p.name}: {len(fs)} 场"
              f"（{sum(1 for f in fs if 'result' in f)} 场含 FIGHT）")
        fights.extend(fs)
    result = fights_to_tables(fights, tag=tag)
    rows, pairs = result["rows"], result["pairs"]
    write_rows(out_dir / f"{tag}_rows.jsonl", rows)
    write_layout_pairs(out_dir / f"{tag}_layout_pairs.json", pairs)
    audit = audit_text(result, tag=tag)
    (out_dir / f"{tag}_audit.txt").write_text(audit, encoding="utf-8")
    sys.stdout.write(audit)
    print(f"[m5_real_table] out: {out_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
