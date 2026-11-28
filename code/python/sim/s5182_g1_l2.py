"""S5.182 G1 真机指纹对账（只读现行批次真机轨迹；L2 分层判据）。

用法：
  python -m sim.s5182_g1_l2 [--traj-dir DIR] [--out PREFIX] [--limit N]
                            [--mc N]

对账面（G1 = Shop.onItemBought 非选一分支八链，Shop.gd:855-925）：
  1. **触发物购买**：traj buy ack（`detail="bought <名> (-N gold, price=P,
     sale=S salePrice=SP, …)"`）+ 购买前 obs_board 持有链源（Amulet of
     Feasting / Puzzlebox / Puzzle Badge / Sewing Case / Twine Badge /
     Arcane Intellect / King of the Bling；Deck of Cards/Coil 无条件）。
  2. **槽定位**：obs 采样异步（S5.161：动作行 obs 可能已含购买后状态）→
     在前 3 行内找 (normal_price, rarity) == (CSV price, CSV rarity) 且
     on_sale == ack sale 的唯一槽；(j, i] 内出现 reroll → 记 ambiguous。
  3. **替换指纹**：购买后首个同轮快照该槽 (normal_price, rarity) 变化
     （on_sale 在购买时翻转不算变化）→ 替换观测；槽清空 → cleared；
     指纹不变 → undetectable（Deck 的 Ace/Reverse 与购买物同指纹）。
  4. **判定**：观测 (price, rarity) ∈ 该链 sim 预测描述符集合
     （get_replace_descriptor 数据面）；输出观测分布 vs sim 蒙特卡洛
     期望（同一轮次/持有上下文，小样本=方向一致性判据）。

数据纪律：真机轨迹只读；输出 = {prefix}.json + {prefix}.txt。
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict
from typing import Any, Sequence

from sim.rng import RngApi, Xoshiro256StarStar
from sim.shop import (BOOKS, PUZZLE_BAGS, RESTOCK_ITEMS, SCROLLS, ShopEngine,
                      ShopPool)
from sim import real_pool as _real_pool

DEFAULT_TRAJ = _real_pool.latest_traj()      # 现行（≥1.1.9）真机 traj；None=缺数据
DEFAULT_TRAJ = str(DEFAULT_TRAJ) if DEFAULT_TRAJ else None

# 购买 ack 面：price=3, sale=False salePrice=2
_ACK_RE = re.compile(r"price=(\d+), sale=(\w+) salePrice=(\d+)")


def _shop_slots(obs: dict[str, Any]) -> list[tuple[int, int, bool] | None]:
    """前 5 槽 → (normal_price, rarity, on_sale)（target_pool 逆推）。"""
    tp = obs.get("target_pool") or []
    out: list[tuple[int, int, bool] | None] = []
    for i in range(5):
        row = tp[i] if i < len(tp) else None
        if row is None or len(row) <= 10:
            out.append(None)
            continue
        out.append((round(row[3] * 1000), round(row[10] * 5),
                    bool(row[9] > 0.5)))
    return out


def _board_names(obs_board) -> list[str]:
    return [it.get("name") for it in (obs_board or [])]


def _scan_forward(rs: list, j: int, slot: int, rnd: Any, price: float,
                  rarity: int) -> tuple[str, Any] | None:
    """从行 j+1 起找槽 slot 的首个同轮变化（reroll/轮切换中断）。"""
    for k in range(j + 1, min(j + 80, len(rs))):
        rr = rs[k]
        if (rr.get("obs_meta") or {}).get("round") != rnd:
            break
        if rr.get("action_name") == "reroll":
            return ("interrupted", None)
        st = _shop_slots(rr.get("obs") or {})[slot]
        if st is None:
            continue
        if st[0] == 0:
            return ("cleared", None)
        if (st[0], st[1]) != (round(price), rarity):
            return ("replaced", (st[0], st[1]))
    return None


def _chain_for(pool: ShopPool, name: str, held: set[str]) -> str | None:
    """购买物 + 购买前持有 → 链名（None=不触发；elif 首中即止）。"""
    it = pool.by_name(name)
    if it is None:
        return None
    if name == "Deck of Cards":
        return "deck"
    if it.has_type("Food"):
        return "food" if "Amulet of Feasting" in held else None
    if it.has_type("Bag"):
        return "bag" if ({"Puzzlebox", "Puzzle Badge"} & held) else None
    if name == "Twine":
        return "twine" if ({"Sewing Case", "Twine Badge"} & held) else None
    if it.has_type("Spell") and name in SCROLLS:
        return "spell" if "Arcane Intellect" in held else None
    if it.has_type("Book"):
        return "book" if "Arcane Intellect" in held else None
    if name == "Coil":
        return "coil"
    if it.has_type("Accessory"):
        return "accessory" if "King of the Bling" in held else None
    return None


def _expected_sets(pool: ShopPool) -> dict[str, dict[int, set[str]]]:
    """链名 × 稀有度 → sim 预测描述符集合（数据面）。

    只有 Deck/Food/Bag 三链消费 rarity（Shop.gd:860-882）；Twine/Spell/
    Book/Coil/Accessory 的替换物与 rarity 无关 → 全稀有度同集合。
    """
    eng = ShopEngine(pool, RngApi(Xoshiro256StarStar(1)), round_num=5)
    deck = pool.by_name("Deck of Cards")
    all_r = range(5)
    out: dict[str, dict[int, set[str]]] = {
        "coil": {r: {"Battery"} for r in all_r},
        "twine": {r: {"Twine"} for r in all_r},
        "spell": {r: set(SCROLLS) for r in all_r},
        "book": {r: set(BOOKS) for r in all_r},
        "bag": {r: {PUZZLE_BAGS[r]} for r in all_r},
        "accessory": {r: {n for n, _ in RESTOCK_ITEMS} for r in all_r},
    }
    deck_by_r: dict[int, set[str]] = defaultdict(set)
    for r in all_r:
        for _ in range(400):
            got = eng._gated_descriptor(deck, r, 0)
            if got is not None:
                deck_by_r[r].add(got.identifier)
    out["deck"] = dict(deck_by_r)
    out["food"] = {r: {it.identifier for it in pool.foods_by_rarity[r]}
                   for r in range(6)}
    return out


def _source_for(chain: str, name: str, held: set[str]) -> str:
    if chain == "food":
        return "Amulet of Feasting"
    if chain == "bag":
        return ("Puzzlebox" if "Puzzlebox" in held else "Puzzle Badge")
    if chain == "twine":
        return ("Sewing Case" if "Sewing Case" in held else "Twine Badge")
    if chain in ("spell", "book"):
        return "Arcane Intellect"
    if chain == "accessory":
        return "King of the Bling"
    return ""


def _mc_pairs(pool: ShopPool, chain: str, source: str, round_num: int,
              n: int = 4000) -> Counter:
    """同轮次/持有上下文下 get_replace_descriptor 的 (price,rarity) 分布。"""
    from types import SimpleNamespace
    board = SimpleNamespace(items=[
        SimpleNamespace(identifier=source, placed=True)]) if source else None
    eng = ShopEngine(pool, RngApi(Xoshiro256StarStar(round_num * 977 + 3)),
                     round_num=round_num, board=board)
    eng._refresh_owned_cache()
    # 链内 rollShopChance 用主 rng；蒙特卡洛直接调用替换面（含掷骰）
    if chain == "deck":
        item = pool.by_name("Deck of Cards")
    elif chain == "coil":
        item = pool.by_name("Coil")
    elif chain == "food":
        item = next((it for it in pool.foods_by_rarity[0]), None)
    elif chain == "bag":
        item = pool.by_name("Leather Bag")
    elif chain == "twine":
        item = pool.by_name("Twine")
    elif chain == "spell":
        item = pool.by_name("Spell Scroll Ice")
    elif chain == "book":
        item = pool.by_name("Book of Basics")
    else:
        item = pool.by_name("Whetstone")
    out: Counter = Counter()
    for _ in range(n):
        got = eng.get_replace_descriptor(item)
        if got is not None:
            out[(got.price, got.rarity)] += 1
    return out


def analyze(traj_dir: str, limit: int | None = None) -> dict[str, Any]:
    pool = ShopPool("Reaper")
    expected = _expected_sets(pool)
    files = sorted(glob.glob(os.path.join(traj_dir, "*.jsonl")))
    if limit:
        files = files[:limit]
    stat: Counter = Counter()
    obs_pairs: dict[str, Counter] = defaultdict(Counter)
    obs_ctx: dict[str, list[tuple[int, str]]] = defaultdict(list)
    examples: dict[str, list] = defaultdict(list)
    for fp in files:
        rows = [json.loads(line) for line in open(fp, encoding="utf-8")]
        eps: dict[Any, list] = defaultdict(list)
        for r in rows:
            eps[(r.get("iid"), r.get("episode"), r.get("restart"))].append(r)
        for _key, rs in eps.items():
            for i, r in enumerate(rs):
                if r.get("action_name") != "buy":
                    continue
                ack = (r.get("info") or {}).get("ack") or {}
                detail = ack.get("detail", "")
                if ack.get("result") != "ok" or not detail.startswith("bought "):
                    continue
                body = detail[len("bought "):]
                name = body.split(" (", 1)[0].strip()
                m = _ACK_RE.search(body)
                if m is None:
                    continue
                sale = m.group(2) == "True"
                held = set(_board_names(r.get("obs_board")))
                chain = _chain_for(pool, name, held)
                if chain is None:
                    continue
                src = pool.by_name(name)
                if src is None:
                    stat[("buy", chain, "unknown_csv")] += 1
                    continue
                stat[("buy", chain)] += 1
                rnd = (r.get("obs_meta") or {}).get("round")
                # --- 槽定位：前 3 行内唯一 (price,rarity,on_sale) 匹配 ---
                found = []
                for off in (0, -1, -2):
                    j = i + off
                    if not (0 <= j < len(rs)):
                        continue
                    if (rs[j].get("obs_meta") or {}).get("round") != rnd:
                        continue
                    pre = _shop_slots(rs[j].get("obs") or {})
                    for s in range(5):
                        if pre[s] == (round(src.price), src.rarity, sale):
                            found.append((j, s, pre[s]))
                if not found:
                    stat[("buy", chain, "slot_miss")] += 1
                    continue
                best_j = max(c[0] for c in found)
                cands = [c for c in found if c[0] == best_j]
                if any(rr.get("action_name") == "reroll"
                       for rr in rs[best_j + 1:i + 1]):
                    stat[("buy", chain, "reroll_between")] += 1
                    continue
                # --- 购买后首个同轮变化（多候选槽逐试） ---
                outcomes = []
                for _j, slot, pre_state in cands:
                    outcomes.append((slot, pre_state, _scan_forward(
                        rs, best_j, slot, rnd, src.price, src.rarity)))
                replaced = [(s, p, o) for s, p, o in outcomes
                            if o is not None and o[0] == "replaced"]
                if len(replaced) > 1:
                    stat[("buy", chain, "slot_ambig")] += 1
                    continue
                if not replaced:
                    if any(o is not None and o[0] == "cleared"
                           for _s, _p, o in outcomes):
                        stat[("buy", chain, "cleared")] += 1
                    elif any(o is not None and o[0] == "interrupted"
                             for _s, _p, o in outcomes):
                        stat[("buy", chain, "ambiguous")] += 1
                    else:
                        stat[("buy", chain, "same_or_undetectable")] += 1
                    continue
                slot, pre_state, post = replaced[0]
                pair = post[1]
                stat[("buy", chain, "replaced")] += 1
                obs_pairs[chain][pair] += 1
                exp_names = expected.get(chain, {}).get(pair[1], set())
                ok = any(pool.by_name(n) is not None
                         and (pool.by_name(n).price, pool.by_name(n).rarity)
                         == pair for n in exp_names)
                stat[("buy", chain, "match" if ok else "violation")] += 1
                obs_ctx[chain].append((rnd, _source_for(chain, name, held)))
                if len(examples[chain]) < 8:
                    examples[chain].append({
                        "iid": r.get("iid"), "episode": r.get("episode"),
                        "step": r.get("step"), "round": rnd,
                        "bought": name, "slot": slot, "pre": pre_state,
                        "replaced": list(pair), "match": ok})
    # --- 观测 vs sim 蒙特卡洛 ---
    mc_report: dict[str, Any] = {}
    for chain, pairs in obs_pairs.items():
        n_obs = sum(pairs.values())
        exp: Counter = Counter()
        for rnd, source in obs_ctx[chain]:
            exp += _mc_pairs(pool, chain, source, rnd,
                             n=max(1, 4000 // max(1, len(obs_ctx[chain]))))
        tot = sum(exp.values()) or 1
        obs_tot = n_obs or 1
        mc_report[chain] = {
            "n_obs": n_obs,
            "obs": {"%d/%d" % p: round(v / obs_tot, 3)
                    for p, v in sorted(pairs.items())},
            "sim": {"%d/%d" % p: round(v / tot, 3)
                    for p, v in sorted(exp.items())},
        }
    report = {
        "files": len(files),
        "counts": {"|".join(str(x) for x in k): v
                   for k, v in sorted(stat.items(), key=str)},
        "observed_pairs": {k: {"%d/%d" % p: n for p, n in sorted(v.items())}
                           for k, v in obs_pairs.items()},
        "obs_vs_sim": mc_report,
        "examples": {k: v for k, v in examples.items()},
    }
    return report


def render(report: dict[str, Any]) -> str:
    lines = ["== S5.182 G1 真机指纹对账 ==",
             "files=%d" % report["files"], "-- counts --"]
    for k, v in report["counts"].items():
        lines.append("  %-46s %d" % (k, v))
    lines.append("-- 观测替换 (price/rarity) --")
    for chain, pairs in report["observed_pairs"].items():
        lines.append("  %-10s %s" % (chain, pairs))
    lines.append("-- 观测 vs sim 蒙特卡洛（占比） --")
    for chain, d in report["obs_vs_sim"].items():
        lines.append("  %-10s n=%d obs=%s sim=%s"
                     % (chain, d["n_obs"], d["obs"], d["sim"]))
    lines.append("-- 样例 --")
    for chain, ex in report["examples"].items():
        for e in ex:
            lines.append("  %-10s %s" % (chain, json.dumps(
                e, ensure_ascii=False)))
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="s5182_g1_l2")
    ap.add_argument("--traj-dir", default=DEFAULT_TRAJ)
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(list(argv) if argv is not None else None)
    if not args.traj_dir:
        print(_real_pool.MISSING_HINT)
        return 2
    report = analyze(args.traj_dir, args.limit)
    txt = render(report)
    if args.out:
        with open(args.out + ".json", "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        with open(args.out + ".txt", "w", encoding="utf-8") as f:
            f.write(txt + "\n")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
