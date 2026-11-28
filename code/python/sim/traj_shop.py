"""sim.traj_shop —— S5.159 C：真机训练轨迹（traj jsonl）→ L2 真机
商店 offer 行解析器。

背景（S5.159 C 定位结论）：真机 obs 原始行（含 shop 槽 name/price/rarity）只经
IPC 直传 Python 侧，AIBridge 侧文本日志（bpb_train_*.txt）只记动作摘要——
**L2 real 侧唯一可逆存量=轨迹 jsonl 的 obs target_pool（64×12 特征矩阵）**：
  - 槽 0-4=shop 段（f0=1 one-hot）；f3=price_norm（price/1000）；
    f9=on_sale；f10=rarity_norm（rank/5，rank=RARITY_INT_RANK
    0-5=Common..Unique）；
  商店轻量观测 obs.shop（5×4=[price_norm,sale_price_norm,on_sale,reserved]）
  **无 rarity**——rarity 只能从 target_pool 逆推。
  已购槽残留（真机 rarity="?"，坑 92）→ rank 0 误判 common 面：解析只取
  **每 (episode, round) 首个 shop 快照**（轮首刷，buy 尚未发生）规避。
  已购槽（reserved）保留面：首刷无已购（buy 未发生）。

输出行（whole_recon L2 shop_dist 输入同构）：{"round": r, "rarity": "0".."4",
"price": p, "sale": bool}。Unique(5) 槽（Shop.gd getUniqueSlots 独立机制）
不入普通池面——跳过（sim v1 裁剪，shop.py 注记），其占比由统计输出。
CLI 出 {prefix}.offers.jsonl + 统计。

真机/仿真甄别（数据纪律）：真机行 t 间隔 ≥0.5s（obs 500ms 节奏+动作延迟）；
sim 冒烟实测 ≤0.45s——调用方以 --min-gap 过滤（默认 0.45）。
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Iterable, Sequence

# 特征常量（target_pool FEAT 布局）：槽 0-4 shop 段 one-hot f0；f3 price、f9 on_sale、
# f10 rarity_norm
FEAT_DIM = 12
SHOP_SLOTS = 5
MAX_ROUND_NORM = 20.0        # obs.round 归一除数（round/20）
MAX_PRICE = 1000.0           # price_norm 除数


def _scalar(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (list, tuple)):
        v = v[0] if len(v) else None
    if v is None:
        return None
    return float(v)


# obs.shop 槽行 reserved 位索引（5×4 布局第 4 维）
_SHOP_RESERVED_IDX = 3


def _raw_slot_reserved(obs: dict[str, Any], i: int) -> bool:
    """槽 i 的 reserved（freeze 冻结保留）位：读 obs.shop 行第 4 维。
    shop 缺失/行过短（早期桥接/合成轨迹）→ 视为非保留。"""
    sh = obs.get("shop")
    if not isinstance(sh, list) or i >= len(sh):
        return False
    row = sh[i]
    if not isinstance(row, (list, tuple)) or len(row) <= _SHOP_RESERVED_IDX:
        return False
    v = row[_SHOP_RESERVED_IDX]
    try:
        return float(v) > 0.5
    except (TypeError, ValueError):
        return False


def offers_from_traj_rows(rows: Iterable[dict[str, Any]],
                          ) -> list[dict[str, Any]]:
    """轨迹行序列 → 首刷 offer 行表（每 (episode, round) 首个 shop 快照）。

    快照=target_pool 槽 0-4（f0>0.5 生效）逆推（rarity=round(f10×5)、
    price=round(f3×1000)、sale=f9）；rarity 5（Unique，普通池外
    825/历史-设计/sim-spec-legacy-20260908.md §20.2）
    防御跳过；已购残留（price=0，坑 92 rarity="?"→rank0）不入 offer。

    S5.161 修复（r3+ common 偏置根因=解析侧污染，非 sim 机制缺）：
      - **reserved（freeze 冻结）槽剔除**：玩家 freeze 保留的槽是**旧轮生成的
        物品**跨轮继续显示（Shop.gd reserveItems→unstashItems），其 rarity 属
        旧轮表（低轮 common 高）——混入新轮首刷会系统性抬高 common 占比。
        信号=obs.shop 槽行第 4 维 reserved。
      - **async（跨轮未刷新）槽剔除**：AIBridge obs 500ms 采样可能落在「战斗
        结束 round 已 +1、openShop 尚未 rollItems」的窗口（画面=上一轮末槽）——
        与同 (episode) 上一轮末快照**同槽位同 (rarity,price)** 的槽剔除非本轮
        生成物（S5.161 实证：此类槽 common 富集 80%+，剔除后逐轮分布与源码
        表/sim 吻合，r5 new 族 common=0.450 精确=表 0.45）。

    同 (episode, round) 后续快照（reroll 后/残留态）丢弃——规避 reroll 重复
    计数与已购槽污染；async 槽被全剔的快照不计入 seen（同轮后续刷新画面仍
    可取）。行无 target_pool（早期 bridge 轨迹）→ 跳过（空表）。
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    ep_last: dict[int, tuple[int, list[tuple[int, int, bool] | None]]] = {}
    for row in rows:
        obs = row.get("obs")
        if not isinstance(obs, dict):
            continue
        ic = _scalar(obs.get("in_combat"))
        if ic not in (0, None):
            continue                       # 战斗期 obs 最小分支
        rr = _scalar(obs.get("round"))
        if rr is None:
            continue
        r = int(round(rr * MAX_ROUND_NORM))
        if not 1 <= r <= 18:
            continue
        ep = int(row.get("episode", -1) or -1)
        key = (ep, r)
        if key in seen:
            continue                       # 该轮首刷已取
        tp = obs.get("target_pool")
        if not isinstance(tp, list) or len(tp) < SHOP_SLOTS:
            continue
        # 原始 5 槽（含 reserved 位）——异步旧槽判定与轮末参照都基于它
        raw: list[tuple[int, int, bool] | None] = []
        for i in range(SHOP_SLOTS):
            f = tp[i]
            if not isinstance(f, list) or len(f) < FEAT_DIM or not f:
                raw.append(None)
                continue
            if f[0] < 0.5:
                raw.append(None)
                continue                   # 非 shop 段（正常不会）
            rar = int(round(float(f[10]) * 5.0))
            if rar > 4:
                raw.append(None)
                continue                   # Unique(5)：普通池外（Shop.gd
                                           # :365-389 getUniqueSlots），不入面
            price = int(round(float(f[3]) * MAX_PRICE))
            if price <= 0:
                raw.append(None)
                continue                   # 已购残留（price=0）不入 offer
            raw.append((rar, price, _raw_slot_reserved(obs, i)))
        if not any(x is not None for x in raw):
            continue                       # 空/全 Unique/全保留快照不取
        prev = ep_last.get(ep)
        is_first_of_round = prev is not None and prev[0] < r
        prev_slots = prev[1] if prev is not None else None
        slots: list[dict[str, Any]] = []
        async_skip_all = True
        for i, x in enumerate(raw):
            if x is None:
                async_skip_all = False
                continue
            rar, price, resv = x
            if resv:
                async_skip_all = False
                continue                   # S5.161：reserved=旧轮生成保留槽剔除
            if is_first_of_round and prev_slots is not None \
                    and i < len(prev_slots):
                b = prev_slots[i]
                if b is not None and not b[2] and b[0] == rar \
                        and b[1] == price:
                    continue               # async：与上轮末同槽同品=旧画面槽
            async_skip_all = False
            slots.append({"round": r, "rarity": str(rar), "price": price,
                          "sale": bool(
                              isinstance(tp[i], list) and len(tp[i]) > 9
                              and float(tp[i][9]) > 0.5)})
        if slots:
            seen.add(key)
            out.extend(slots)
        if not async_skip_all:
            # 非全 async 画面：更新轮末参照（下一轮比较基准=该轮最后画面）
            ep_last[ep] = (r, raw)
    return out


def parse_traj_file(path: str) -> list[dict[str, Any]]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return offers_from_traj_rows(rows)


def file_scan(path: str) -> dict[str, Any] | None:
    """单 jsonl 文件：行数/avg t gap/offer 行（真机甄别按文件粒度——
    多实例并行目录内文件时间戳交错会摊薄 gap）。"""
    ts: list[float] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                t = row.get("t")
                if isinstance(t, (int, float)):
                    ts.append(float(t))
    except Exception:
        return None
    if len(ts) < 10:
        return None
    ts_sorted = sorted(ts)
    gaps = [b - a for a, b in zip(ts_sorted, ts_sorted[1:]) if b > a]
    avg = (sum(gaps) / len(gaps)) if gaps else None
    offers = parse_traj_file(path)
    return {"rows": len(ts), "offers": len(offers), "avg_gap_s": avg,
            "snapshots": len({o["round"] for o in offers})}


def expand_paths(paths: Sequence[str]) -> list[str]:
    """目录 → 递归收集 jsonl（排除 metrics/progress）；文件直接加入。"""
    out: list[str] = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for fn in files:
                    if fn.endswith(".jsonl") and "_metrics" not in fn \
                            and "progress" not in fn:
                        out.append(os.path.join(root, fn))
        else:
            out.append(p)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：python -m sim.traj_shop --paths DIR... --out PREFIX [--min-gap 0.45]

    --paths：traj 目录或 jsonl 文件（可多个，目录递归）；--min-gap：过滤
    文件级 avg t gap 小于该值者（sim 冒烟甄别，默认 0.45s——真机 obs
    500ms 节奏实测 ≥0.5s）；--out：{prefix}.offers.jsonl + {prefix}.stats.json。
    输出 offer 行=whole_recon shop_dist real 侧输入。
    """
    import argparse
    ap = argparse.ArgumentParser(prog="traj_shop")
    ap.add_argument("--paths", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-gap", type=float, default=0.45)
    args = ap.parse_args(list(argv) if argv is not None else None)

    per_file: dict[str, dict[str, Any]] = {}
    real_offers: list[dict[str, Any]] = []
    for fp in expand_paths(args.paths):
        s = file_scan(fp)
        if s is None:
            continue
        gap = s["avg_gap_s"]
        ok = gap is not None and gap >= args.min_gap
        per_file[os.path.relpath(fp, os.getcwd())] = {
            "rows": s["rows"], "offers": s["offers"],
            "avg_gap_s": gap, "used": ok}
        if ok:
            real_offers.extend(parse_traj_file(fp))
    # 桶序稳定输出（band 归类留 whole_recon）
    real_offers.sort(key=lambda o: (int(o["round"]), o["rarity"]))
    with open(args.out + ".offers.jsonl", "w", encoding="utf-8") as f:
        for o in real_offers:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    with open(args.out + ".stats.json", "w", encoding="utf-8") as f:
        json.dump({"files": per_file, "total_offers": len(real_offers),
                   "used_files": sum(1 for v in per_file.values()
                                      if v["used"])},
                  f, ensure_ascii=False, indent=1)
    print(json.dumps({"total_offers": len(real_offers),
                      "used_files": sum(1 for v in per_file.values()
                                         if v["used"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
