"""sim.shop_dev_recon —— S5.176 L2 扩展对账：技能轮 offer 构成 + 分层分布。

数据面（真机侧）：真机训练轨迹 jsonl（obs 投影）。target_pool 特征
f4=descriptor/2386（AIBridge _item_descriptor_index=getIndex
=CSV id 列）→ **可逆**为物品名；段：shop 0-4 / owned 5-20（storage）/
board 21-60（placed，按 (y,x) 排序）。f10=rarity rank/5、f3=price/1000。

真机快照唯一化：每 (episode, round) 取该轮商店画面（in_combat=0）。
技能轮画面判定=5 槽 rarity 全 5（Unique）且槽名 ∈ 技能物品集。

sim 侧：ShopEngine 直驱（open_shop + refresh），分层条件=注入 board 持有物。

判据（spec §21.1 L2 风格）：桶占比 |Δ|≤0.10 且 wilson95 CI 重叠。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .shop import (JUST_STATS, MORE_STATS, UNIDENTIFIED_SKILL, ShopEngine,
                   ShopPool)
from .rng import RngApi, Xoshiro256StarStar

N_ITEMS = 2386          # descriptor_norm 分母
MAX_SHOP = 5
SEG_OWNED = (5, 20)
SEG_BOARD = (21, 60)

# 分层条件：持有物 → 层名（ItemBook.gd 描述符引用）
TREASURE_ITEMS = ("Platin Customer Card", "Uniquely Unique", "Fedora",
                  "Mega Clover", "Star of Courage")
CUSTOMER_CARD = "Customer Card"
GATE_ITEMS = ("Box of Riches", "Deck of Cards", "Bowl of Treats",
              "Chess Board", "Dragon Nest", "Frozen Flame",
              "Furcifer Prime", "Rainbow Potion", "Shaman Mask",
              "Slime Time", "Speak with Animals", "Wolf Emblem",
              "Mr Struggles")
SKILL_NAMES = None       # 惰性：ShopPool.skills 并集


def descriptor_index(feature: Sequence[float]) -> int | None:
    """f4=descriptor/2386 → CSV id（浮点 round）。无效/空槽 → None。"""
    try:
        v = float(feature[4])
    except (TypeError, IndexError, ValueError):
        return None
    if v <= 0.0:
        return None
    idx = round(v * N_ITEMS)
    return idx if idx > 0 else None


@dataclass
class ShopSnapshot:
    episode: int
    round: int
    source: str
    shop: list[int] = field(default_factory=list)        # CSV id
    shop_rarity: list[int] = field(default_factory=list)
    shop_price: list[int] = field(default_factory=list)
    held: set[str] = field(default_factory=set)          # 持有物名（棋盘+storage）


def _ids_from_segment(pool: Sequence[Sequence[float]],
                      valid: Sequence[float], lo: int, hi: int) -> list[int]:
    out = []
    for i in range(lo, min(hi, len(pool))):
        if i < len(valid) and not int(valid[i]):
            continue
        idx = descriptor_index(pool[i])
        if idx is not None:
            out.append(idx)
    return out


def parse_traj_rows(rows: Iterable[dict[str, Any]],
                    id2name: dict[int, str]) -> list[ShopSnapshot]:
    """traj 行 → 每 (episode, round) 商店快照（in_combat=0 的首行）。"""
    seen: set[tuple[int, int]] = set()
    out: list[ShopSnapshot] = []
    for row in rows:
        obs = row.get("obs") or {}
        ic = obs.get("in_combat")
        if isinstance(ic, (list, tuple)):
            ic = ic[0] if ic else 0
        if ic:
            continue
        rnd = obs.get("round")
        pool = obs.get("target_pool")
        valid = obs.get("target_valid")
        if rnd is None or not isinstance(pool, list) or not isinstance(
                valid, list):
            continue
        r = int(round(float(rnd[0]) * 20.0)) if isinstance(rnd, list) else int(
            rnd)
        key = (int(row.get("episode") or 0), r)
        if key in seen:
            continue
        seen.add(key)
        shop_ids = _ids_from_segment(pool, valid, 0, MAX_SHOP)
        held_ids = (_ids_from_segment(pool, valid, *SEG_OWNED)
                    + _ids_from_segment(pool, valid, *SEG_BOARD))
        snap = ShopSnapshot(
            episode=key[0], round=r, source="real",
            shop=shop_ids,
            shop_rarity=[round(float(pool[i][10]) * 5) for i in range(
                min(MAX_SHOP, len(pool)))],
            shop_price=[round(float(pool[i][3]) * 1000) for i in range(
                min(MAX_SHOP, len(pool)))],
            held={id2name[i] for i in held_ids if i in id2name})
        out.append(snap)
    return out


def csv_id_map() -> dict[int, str]:
    """CSV id → name（ItemBook.gd:948 itemIndex=table id）。"""
    from layout.item_data_csv import rows as csv_rows
    return {int(float(r["id"])): r["name"] for r in csv_rows()
            if (r.get("id") or "").strip()}


def _skill_names() -> set[str]:
    global SKILL_NAMES
    if SKILL_NAMES is None:
        pool = ShopPool("Reaper")
        SKILL_NAMES = {it.identifier for it in pool.skills[1]
                       + pool.skills[2]} | {JUST_STATS, MORE_STATS,
                                            UNIDENTIFIED_SKILL}
    return SKILL_NAMES


def is_skill_round_snapshot(snap: ShopSnapshot, id2name: dict[int, str]
                            ) -> bool:
    """技能轮画面：5 槽全 Unique 且槽名 ∈ 技能集（Shop.gd:323-354）。"""
    if len(snap.shop) != MAX_SHOP:
        return False
    if not all(r == 5 for r in snap.shop_rarity[:MAX_SHOP]):
        return False
    names = {id2name.get(i, "") for i in snap.shop}
    return names <= _skill_names()


def is_subclass_round_snapshot(snap: ShopSnapshot, id2name: dict[int, str],
                               subclass_names: set[str]) -> bool:
    if len(snap.shop) != MAX_SHOP:
        return False
    if not all(r == 5 for r in snap.shop_rarity[:MAX_SHOP]):
        return False
    return {id2name.get(i, "") for i in snap.shop} <= subclass_names


# --------------------------------------------------------------- sim 侧
def sim_snapshot(round_num: int, held: Sequence[str] = (), *,
                 seed: int = 1, class_name: str = "Reaper",
                 id2name: dict[int, str]) -> ShopSnapshot:
    """单轮 sim 商店快照（held=注入棋盘持有物）。"""
    from types import SimpleNamespace
    board = SimpleNamespace(items=[
        SimpleNamespace(identifier=n, placed=True) for n in held])
    pool = ShopPool(class_name)
    eng = ShopEngine(pool, RngApi(Xoshiro256StarStar(seed)),
                     round_num=round_num, board=board)
    eng.open_shop(round_num)
    if not eng.choose_one_shop:
        eng.refresh()
    name2id = {v: k for k, v in id2name.items()}
    return ShopSnapshot(
        episode=seed, round=round_num, source="sim",
        shop=[name2id.get(o.item.identifier, -1) for o in eng.offers
              if o.item is not None],
        shop_rarity=[o.item.rarity for o in eng.offers if o.item is not None],
        shop_price=[int(o.item.price) for o in eng.offers
                    if o.item is not None],
        held=set(held))


def rarity_hist(snaps: Iterable[ShopSnapshot], *,
                exclude_skill_rounds: bool = True,
                id2name: dict[int, str]) -> dict[int, float]:
    """槽级 rarity 分布（占比）。"""
    counts = {r: 0 for r in range(6)}
    total = 0
    for snap in snaps:
        if exclude_skill_rounds and is_skill_round_snapshot(snap, id2name):
            continue
        for r in snap.shop_rarity[:MAX_SHOP]:
            counts[r] = counts.get(r, 0) + 1
            total += 1
    if total == 0:
        return {r: 0.0 for r in counts}
    return {r: counts[r] / total for r in counts}


def wilson95(k: int, n: int) -> tuple[float, float]:
    """Wilson 95% 区间（spec §21.1 L2 口径）。"""
    if n == 0:
        return (0.0, 1.0)
    import math
    z = 1.959963984540054
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def judge_hist(real: dict[int, float], sim: dict[int, float],
               n_real: int, n_sim: int) -> dict[int, dict[str, Any]]:
    """逐桶 |Δ|≤0.10 + wilson95 重叠（任一侧桶空 → na）。"""
    out = {}
    for r in sorted(set(real) | set(sim)):
        pr, ps = real.get(r, 0.0), sim.get(r, 0.0)
        kr, ks = round(pr * n_real), round(ps * n_sim)
        lo_r, hi_r = wilson95(kr, n_real)
        lo_s, hi_s = wilson95(ks, n_sim)
        overlap = not (hi_r < lo_s or hi_s < lo_r)
        if n_real == 0 or n_sim == 0 or (kr == 0 and ks == 0):
            verdict = "na"
        else:
            verdict = "pass" if abs(pr - ps) <= 0.10 and overlap else "fail"
        out[r] = {"real": round(pr, 4), "sim": round(ps, 4),
                  "delta": round(pr - ps, 4),
                  "wilson_real": (round(lo_r, 4), round(hi_r, 4)),
                  "wilson_sim": (round(lo_s, 4), round(hi_s, 4)),
                  "verdict": verdict}
    return out


def main(argv: Sequence[str] | None = None) -> int:
    import glob
    import os
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    pattern = argv[0] if argv else (
        "825/work/portable_train/traj/**/*.jsonl")
    limit = int(argv[1]) if len(argv) > 1 else 120
    id2name = csv_id_map()
    files = sorted(glob.glob(pattern, recursive=True),
                   key=os.path.getmtime, reverse=True)[:limit]
    snaps: list[ShopSnapshot] = []
    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                rows = []
                for i, line in enumerate(f):
                    if i > 2000:
                        break
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
            snaps.extend(parse_traj_rows(rows, id2name))
        except OSError:
            continue
    skill_snaps = [s for s in snaps if is_skill_round_snapshot(s, id2name)]
    print(f"files={len(files)} snapshots={len(snaps)} "
          f"skill_round_snaps={len(skill_snaps)}")
    for s in skill_snaps[:5]:
        print("  skill snap r%d:" % s.round,
              [id2name.get(i) for i in s.shop])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
