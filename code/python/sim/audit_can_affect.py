# -*- coding: utf-8 -*-
"""S5.321 sim can_affect oracle 对账（真值表 vs sim 运行态谓词；不改运行语义）。

输入：
  - 真值表 `data/catalogs/star_truth_table.json`（294 owner × 4 通道 × 519 目标，
    三值 T/F/U；S5.318 转译，S5.320 接入判定面）；
  - sim 物品族 can_affect* 覆写（`sim/families.py`，260 处）+ 基类
    （`sim/item.py`：can_affect 全收 True / secondary·tertiary·lightning 恒 False）。

方法：构造 sim 实例对（owner × target 全枚举），逐 (owner, 通道, target) 调用
sim 运行态判定，与真值表静态三值逐对比较：

  - truth=T/F × sim=True/False → agree / miss（过窄）/ extra（过宽）；
  - truth=U → **运行态不可比**（不判错，单列统计 sim 侧判定分布）；
  - sim 抛异常 → error（单列）。

差异分类（按可修复性排序的清单由统计脚本产出）：
  - 缺覆写：owner 类未覆写该通道（基类语义）而真值表 selective/partial_runtime；
  - 过宽（extra）：sim True 但真值 F；
  - 过窄（miss）：sim False 但真值 T；
  - 运行态不可比：真值 U。

用法（cwd=仓库根，worktree 内同理）：
  D:/anaconda3/envs/backpack/python.exe 825/code/python/sim/audit_can_affect.py \
      --out <runtime>/can_affect_audit.json [--limit-owners N]

出口：0（对账完成）/ 2（真值表缺失等硬错误）。
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

_HERE = Path(__file__).resolve().parent          # sim/
_CODE_PY = _HERE.parent                          # code/python
_L = str(_CODE_PY)
_LL = str(_CODE_PY / "layout")
for _p in (_L, _LL):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import item_data_csv as idc                      # noqa: E402
import star_truth as st                          # noqa: E402
from sim.character import Character              # noqa: E402
from sim.combat_log import CombatLogSim          # noqa: E402
from sim.context import GameContext              # noqa: E402
from sim.eventbus import EventBus                # noqa: E402
from sim.families import REGISTRY, make_item     # noqa: E402
from sim.item import ItemBase                    # noqa: E402

CHANNEL_METHODS: tuple[tuple[str, str], ...] = (
    ("primary", "can_affect"),
    ("secondary", "can_affect_secondary"),
    ("tertiary", "can_affect_tertiary"),
    ("lightning", "can_affect_lightning"),
)


def _ident(gid: int) -> str | None:
    row = idc.row_by_id(gid)
    return row["name"] if row else None


def _mk_ctx():
    ctx = GameContext(seed=3)
    ctx.combat_log = CombatLogSim(ctx)
    ctx.event_bus = EventBus(ctx)
    pc = Character(ctx, 0, 100, 5, 1)
    oc = Character(ctx, 1, 100, 5, 1)
    ctx.set_sides(pc, oc)
    return ctx, pc, oc


def _overrides(cls: type, mname: str) -> bool:
    """cls 是否覆写 mname（相对 ItemBase 基类实现）。"""
    base = getattr(ItemBase, mname)
    fn = getattr(cls, mname, None)
    return fn is not None and fn is not base


def _sim_cls(gid: int) -> type:
    name = _ident(gid)
    cls = REGISTRY.get(name) if name else None
    return cls if cls is not None else ItemBase


def run(out_path: str, limit_owners: int | None = None) -> dict:
    truth = st.load_truth_table()
    targets: list[int] = list(truth.targets)
    owners: list[int] = list(truth.owner_gids())
    if limit_owners:
        owners = owners[:limit_owners]
    ctx, pc, oc = _mk_ctx()

    # ---- 目标实例（一次构造，复用）----
    tgt_obj: dict[int, object] = {}
    tgt_fail: list[dict] = []
    for g in targets:
        name = _ident(g)
        try:
            tgt_obj[g] = make_item(name, ctx, oc)
        except Exception as e:  # noqa: BLE001 探针防御
            tgt_fail.append({"gid": g, "ident": name, "error": repr(e)})

    # ---- 逐 owner × 通道 × 目标 ----
    # agree_T/agree_F/miss/extra/unknown/error + unknown 下 sim True/False 分布
    stat: dict[str, Counter] = {}
    per_owner: dict[tuple[int, str], dict] = {}
    diff_detail: list[dict] = []
    n_pairs = 0
    for og in owners:
        name = _ident(og)
        try:
            o = make_item(name, ctx, pc)
        except Exception as e:  # noqa: BLE001
            stat.setdefault("_owner_construct_fail", Counter())[
                f"{og}:{name}"] += 1
            continue
        ocls = type(o)
        for ch, m in CHANNEL_METHODS:
            col = stat.setdefault(ch, Counter())
            vals = truth.values(og, ch)
            if vals is None:
                col["no_data"] += 1
                continue
            n_cells = truth.n_cells(og, ch)
            kind = truth.kind(og, ch)
            ov = _overrides(ocls, m)
            key = (og, ch)
            po = per_owner.setdefault(key, {
                "owner_gid": og, "owner_ident": name,
                "owner_class": ocls.__name__, "channel": ch, "kind": kind,
                "n_cells": n_cells, "override": ov,
                "agree_T": 0, "agree_F": 0, "miss": 0, "extra": 0,
                "unknown": 0, "error": 0,
                "unknown_sim_true": 0, "unknown_sim_false": 0,
            })
            fn = getattr(o, m)
            for i, tg in enumerate(targets):
                tc = vals[i]
                if not tc:
                    continue
                n_pairs += 1
                try:
                    got = bool(fn(tgt_obj[tg]))
                except Exception as e:  # noqa: BLE001
                    col["error"] += 1
                    po["error"] += 1
                    if len(diff_detail) < 20000:
                        diff_detail.append({
                            "owner_gid": og, "owner": name, "channel": ch,
                            "target_gid": tg, "target": _ident(tg),
                            "truth": tc, "sim": "ERR", "error": repr(e),
                        })
                    continue
                if tc == st.CHAR_TRUE:
                    if got:
                        col["agree_T"] += 1
                        po["agree_T"] += 1
                    else:
                        col["miss"] += 1
                        po["miss"] += 1
                        if len(diff_detail) < 20000:
                            diff_detail.append({
                                "owner_gid": og, "owner": name, "channel": ch,
                                "target_gid": tg, "target": _ident(tg),
                                "truth": tc, "sim": got, "override": ov,
                                "kind": kind, "n_cells": n_cells,
                            })
                elif tc == st.CHAR_FALSE:
                    if not got:
                        col["agree_F"] += 1
                        po["agree_F"] += 1
                    else:
                        col["extra"] += 1
                        po["extra"] += 1
                        if len(diff_detail) < 20000:
                            diff_detail.append({
                                "owner_gid": og, "owner": name, "channel": ch,
                                "target_gid": tg, "target": _ident(tg),
                                "truth": tc, "sim": got, "override": ov,
                                "kind": kind, "n_cells": n_cells,
                            })
                else:  # CHAR_UNKNOWN
                    col["unknown"] += 1
                    po["unknown"] += 1
                    if got:
                        col["unknown_sim_true"] += 1
                        po["unknown_sim_true"] += 1
                    else:
                        col["unknown_sim_false"] += 1
                        po["unknown_sim_false"] += 1

    # ---- 汇总（含切片）----
    def _agg(rows: list[dict]) -> dict:
        a = Counter()
        for r in rows:
            for k in ("agree_T", "agree_F", "miss", "extra", "unknown",
                      "error", "unknown_sim_true", "unknown_sim_false"):
                a[k] += r[k]
        return dict(a)

    all_rows = list(per_owner.values())
    by_channel = {ch: _agg([r for r in all_rows if r["channel"] == ch])
                  for ch, _ in CHANNEL_METHODS}
    # 覆写状态 × 通道
    by_channel_override: dict[str, dict] = {}
    for ch, _ in CHANNEL_METHODS:
        for ov in (True, False):
            key = "override" if ov else "no_override"
            by_channel_override.setdefault(ch, {})[key] = _agg(
                [r for r in all_rows if r["channel"] == ch
                 and r["override"] is ov])
    # 有星格的 owner 通道（n_cells>0）单独切片
    by_channel_with_cells = {
        ch: _agg([r for r in all_rows if r["channel"] == ch
                  and r["n_cells"] > 0])
        for ch, _ in CHANNEL_METHODS}
    # 差异（miss/extra）按 owner 汇总
    diff_by_owner: dict[str, dict] = {}
    for r in all_rows:
        if r["miss"] or r["extra"] or r["error"]:
            diff_by_owner[f"{r['owner_gid']}:{r['owner_ident']}|{r['channel']}"] = {
                k: r[k] for k in ("owner_gid", "owner_ident", "owner_class",
                                  "channel", "kind", "n_cells", "override",
                                  "agree_T", "agree_F", "miss", "extra",
                                  "error", "unknown")
            }

    result = {
        "schema": "bpb.s5321.can_affect_audit.v1",
        "truth_sha256": truth.sha256,
        "n_targets": len(targets),
        "n_owners": len(owners),
        "n_pairs": n_pairs,
        "target_construct_fail": tgt_fail,
        "stat_by_channel": by_channel,
        "stat_by_channel_override": by_channel_override,
        "stat_by_channel_with_cells": by_channel_with_cells,
        "diff_by_owner": diff_by_owner,
        "per_owner": [per_owner[k] for k in sorted(per_owner)],
        "diff_detail": diff_detail,
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    return result


def _print_summary(res: dict) -> None:
    print("=== S5.321 sim can_affect oracle 对账 ===")
    print("truth sha=%s owners=%d targets=%d pairs=%d"
          % (res["truth_sha256"], res["n_owners"], res["n_targets"],
             res["n_pairs"]))
    if res["target_construct_fail"]:
        print("target 构造失败 %d" % len(res["target_construct_fail"]))
    for ch, _m in CHANNEL_METHODS:
        c = res["stat_by_channel"][ch]
        tot = (c.get("agree_T", 0) + c.get("agree_F", 0) + c.get("miss", 0)
               + c.get("extra", 0) + c.get("unknown", 0) + c.get("error", 0))
        denom = max(1, c.get("agree_T", 0) + c.get("agree_F", 0)
                    + c.get("miss", 0) + c.get("extra", 0))
        print("  %-9s pairs=%-7d agree_T=%-6d agree_F=%-6d miss=%-5d extra=%-5d"
              " U=%-5d err=%-3d  一致率=%.4f  (U 中 simT=%d)"
              % (ch, tot, c.get("agree_T", 0), c.get("agree_F", 0),
                 c.get("miss", 0), c.get("extra", 0), c.get("unknown", 0),
                 c.get("error", 0),
                 1 - (c.get("miss", 0) + c.get("extra", 0)) / denom,
                 c.get("unknown_sim_true", 0)))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    out = None
    limit = None
    while args:
        a = args.pop(0)
        if a == "--out":
            out = args.pop(0)
        elif a == "--limit-owners":
            limit = int(args.pop(0))
        else:
            print("未知参数：%s" % a)
            sys.exit(2)
    if not out:
        print("需要 --out <path>")
        sys.exit(2)
    r = run(out, limit)
    _print_summary(r)
    print("落盘 -> %s" % out)
