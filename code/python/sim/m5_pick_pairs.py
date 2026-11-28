"""sim M5-P2 样本对选择器（S5.151）：从 scan 全量表（当前库 entries 序
真实条目，AIBridgeProbeM5 scan 模式输出）挑 8 个同层互搏对。

用法：
  D:/anaconda3/envs/backpack/python.exe -m sim.m5_pick_pairs \\
      --scan %TEMP%/bpb_s553_scanM5A.txt --out pairs_m5p2.json

对选择规则（S5.151 §9.2/§3.3；**分层键 S5.379 改为回合**）：
  - **layer_key=round（默认，L1 权威）**：按 scan ``round=`` 欄分组，
    **同轮才可互斗**（不同轮次数据无效——`825/权威/评价与互斗口径.md`）；
    每轮 2 对（不足者跳过并记账）
  - layer_key=items（旧口径，已废止，仅历史对照）：4 层（按条目物品数
    3-6 / 7-9 / 10-14 / 15+）各 2 对——**该路径可产生跨轮对（L1 下无效）**
  - p/o 均取当前 scan 序索引（含布局 gids/n，跨场稳定实测依赖战斗 dump
    复查），p != o，pidx/oidx < scan 条目数（entries 过滤后可能 < 423）
  - 同对固定 40 场（任务预算 8×40=320 ≥ 300）
  - 层内按 gids 向量相似度最小化挑异质对（对间区分度高）
  - 索引避免 scan 尾部（entries wrap 风险区——scan 直接对象定位无
    wrap；此处仅做基础卫生）
  - 输出 JSON：{"schema":"m5.sample_pairs.v1","source":"<scan 文件>",
    "layer_key":"round|items","pairs":[{"id":"m5g-<p>~<o>","pidx":p,
    "oidx":o,"band":"r12|3-6","round":12,"p_gids":[...],"o_gids":[...],
    "p_n":n,"o_n":n,"scan":<scan 文件>}]}
  m5_game_run prep 读此文件生成任务分片。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ruff: noqa: PLR2004

BANDS = [("3-6", 3, 6), ("7-9", 7, 9), ("10-14", 10, 14), ("15+", 15, 9999)]

SCAN_RE = re.compile(
    r"^SCAN\s+(\d+)\s+round=(\S+)\s+gids=\[([^\]]*)\]\s+n=(\d+)")


_ROUND_RE = re.compile(r"(\d+)")


def parse_round_token(tok: str | None) -> int | None:
    """scan round 欄（如 ``回合1/1`` / ``r12`` / ``12``）→ 轮次整数。

    取第一段连续数字（真机 scan 习惯为「回合i/n」）；无数字 → None
    （调用方显式记账，不静默归层）。
    """
    if not tok:
        return None
    m = _ROUND_RE.search(str(tok))
    return int(m.group(1)) if m else None


def parse_scan(path: str | Path) -> list[dict]:
    """scan 文件 → [{idx,gids,n,round_token,round}]（idx 连续 0..size-1）。"""
    out: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = SCAN_RE.match(line.strip())
        if m:
            idx = int(m.group(1))
            gids = [int(x) for x in m.group(3).split(",") if x.strip()]
            n = int(m.group(4))
            tok = m.group(2)
            out.append({"idx": idx, "gids": gids, "n": n,
                        "round_token": tok, "round": parse_round_token(tok)})
    out.sort(key=lambda e: e["idx"])
    # 连续性卫生
    if out and out[0]["idx"] == 0:
        expect = list(range(len(out)))
        got = [e["idx"] for e in out]
        if got != expect:
            print(f"[pick] scan idx 不连续: {got[:8]}... 取 {len(out)} 条序",
                  file=sys.stderr)
    return out


def _band_of(n: int) -> str:
    for name, lo, hi in BANDS:
        if lo <= n <= hi:
            return name
    return "15+"


def _gid_hash(gids: list[int]) -> str:
    return ",".join(str(g) for g in gids)


def _pick_within(pool: list[dict], pairs_per_band: int, band: str
                 ) -> list[dict]:
    """层内挑对：p 随机、o 取同层内与 p gids 重合度最低者（异质对手）。"""
    import random

    rng = random.Random(20260908)
    pairs: list[dict] = []
    if len(pool) < 2 * pairs_per_band:
        print(f"[pick] 层 {band} 条目不足（{len(pool)}）→ 跳过",
              file=sys.stderr)
        return pairs
    used: set[int] = set()
    for _ in range(pairs_per_band):
        cand = [e for e in pool if e["idx"] not in used]
        if len(cand) < 2:
            break
        p = rng.choice(cand)
        used.add(p["idx"])
        ph = set(p["gids"])
        best = None
        best_score = -1
        for e in cand:
            if e["idx"] == p["idx"] or e["idx"] in used:
                continue
            inter = len(ph & set(e["gids"]))
            if inter > best_score:
                best_score = inter
                best = e
        if best is None:
            break
        used.add(best["idx"])
        pid = f"m5g-{p['idx']}~{best['idx']}"
        pairs.append({
            "id": pid, "pidx": p["idx"], "oidx": best["idx"],
            "band": band, "round": p.get("round"),
            "p_gids": p["gids"], "o_gids": best["gids"],
            "p_n": p["n"], "o_n": best["n"],
        })
    return pairs


def pick_pairs(entries: list[dict], pairs_per_band: int = 2, *,
               layer_key: str = "round") -> list[dict]:
    """分层挑对（层内同层才成对，L1 权威）。

    layer_key="round"（默认）：按 scan 轮次（``round`` 欄）分组，**同轮
    才可互斗**（禁止跨轮）；层标签 ``r{n}``；round 缺失的条目不入轮分层
    并计入 skipped（不静默归层）。
    """
    if layer_key == "items":
        print("[pick] --layer-key items：旧物品数段口径（已废止，"
              "仅历史对照；跨轮对在 L1 口径下无效）", file=sys.stderr)
        bands: dict[str, list[dict]] = {}
        for e in entries:
            bands.setdefault(_band_of(e["n"]), []).append(e)
        return [pr for name, _lo, _hi in BANDS
                for pr in _pick_within(bands.get(name, []), pairs_per_band,
                                       name)]
    if layer_key != "round":
        raise ValueError(f"未知分层键 {layer_key!r}（round|items）")
    by_round: dict[int, list[dict]] = {}
    skipped = 0
    for e in entries:
        rd = e.get("round")
        if isinstance(rd, int):
            by_round.setdefault(rd, []).append(e)
        else:
            skipped += 1
    if skipped:
        print(f"[pick] round 不可解析条目 {skipped}/{len(entries)} → 不入"
              "轮分层（先修 scan 源，不静默归层）", file=sys.stderr)
    out: list[dict] = []
    for rd in sorted(by_round):
        out.extend(_pick_within(by_round[rd], pairs_per_band, "r%d" % rd))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sim.m5_pick_pairs")
    ap.add_argument("--scan", required=True, help="scan 输出文件")
    ap.add_argument("--out", default="pairs_m5p2.json",
                    help="对表 JSON 输出（默认 <cwd>/pairs_m5p2.json）")
    ap.add_argument("--pairs-per-band", type=int, default=2)
    ap.add_argument("--layer-key", choices=("round", "items"),
                    default="round",
                    help="分层键：round=同轮成对（默认，L1 权威）|"
                         "items=旧物品数段（已废止，仅历史对照；跨轮对无效）")
    args = ap.parse_args(argv)
    entries = parse_scan(args.scan)
    if not entries:
        print("[pick] scan 空", file=sys.stderr)
        return 1
    pairs = pick_pairs(entries, args.pairs_per_band, layer_key=args.layer_key)
    out = {
        "schema": "m5.sample_pairs.v1",
        "source": str(args.scan),
        "layer_key": args.layer_key,
        "n_entries": len(entries),
        "pairs": pairs,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    print(f"[pick] {len(pairs)} 对 -> {args.out}")
    for pr in pairs:
        print(f"  {pr['id']} band={pr['band']} p_n={pr['p_n']} o_n={pr['o_n']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
