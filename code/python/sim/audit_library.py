"""sim.audit_library —— S5.152 Part 0 样本分布审计（补族优先级数据面）。

职责：
  1. 全库频次审计：421 条真实 run（sim/data/library_scan.jsonl，S5.151
     scanM5A 探针 %TEMP% 产物 2026-09-08 入库化；421 行经 addEntries 过滤
     = 423 库有效条目数）→ 物品实例/种类分布（gid=ItemData_e.csv id 列，
     identifier=CSV name=families REGISTRY 键）；
  2. m5p2 对账样本（8 对 16 build，sim/data/m5p2_real/m5p2_layout_pairs.json）
     注册覆盖审计：逐 build 缺注册实例清单（逐件）+ 全样本覆盖（实例级，
     identifier ∈ families.REGISTRY 即算注册）；
  3. 补族桶 FAMILY_BUCKETS（族归属表，S5.152 Part 0 分析产物）→ Top-down
     覆盖增益（m5p2 对账验收面 + 全库泛化面双口径累积）。

口径（与 825/历史-设计/sim-spec-legacy-20260908.md §10.4/§10.5 对齐；差异校正见
  825/历史-设计/sim-spec-legacy-20260908.md §11）：
  - 实例 = 布局条目（含容器与内容物平铺条目——与 real fight dump /
    SimSetup assemble 同口径；两层模型 L1 权威/棋盘与物品机制 §一）；
  - 注册 = identifier ∈ REGISTRY（families.py；实测 34 注册）；
  - 覆盖 = 注册实例 / 总实例（m5p2 16 build 237 条目：43 注册 = 18.1%；
    全库 14914 实例：1354 = 9.1%）；
  - 825/历史-设计/sim-spec-legacy-20260908.md §10.4 的 "88 物品实例注册 27=31%" 原 session
    未入库、按已入库
    canonical 数据不可复现（16 build 平铺条目实为 237）→ §11 以本模块
    数字取代之；
  - 目标（825/历史-设计/sim-spec-legacy-20260908.md §10.5 修复建议）：m5p2 基准 18.1% → ≥80% 实例覆盖；
    按桶贪心（m5p2 增益降序）前 4 桶（容器/星位饰物/武器/杂件）即达
    193/237 = 81.4%，全 11 桶 = 100%（72 种缺注册全注册）。

数据文件（sim/data/audit_p0_*，本模块 CLI 生成并入库跟踪）：
  - audit_p0_library_freq.csv   全库 418 种频次表
    （rank/gid/name/inst/runs/registered/star/bucket_plan）；
  - audit_p0_species.csv        m5p2 16 build 72 种缺注册明细
    （gid/name/type/star/can_activate/m5p2_inst/lib_inst/lib_runs/
    lib_rank/bucket/scene/script/decrypted）；
  - audit_p0_m5p2_coverage.json 16 build 逐 build 覆盖 + 逐件缺注册清单 +
    桶增益与贪心累积（schema audit.p0.coverage.v1）。

源码面（species.csv 的 scene/script/decrypted 三列）依赖主项目解包目录
（825/work/extracted_pure_1.1.9b + 825/work/decrypted_src，gitignore 不入库）——
--source-root 显式给出即重生成；缺省两目录不存在时三列置空（测试锁定
的统计数字全部可在纯 repo 输入下重算，不依赖解包目录）。

CLI：python -m sim.audit_library [--data-dir DIR] [--source-root DIR]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Sequence

from layout.item_data_csv import row_by_id

from .families import REGISTRY

# --------------------------------------------------------------------------
# 补族桶（S5.152 Part 0 族归属分析；键=ASCII 桶号，值=identifier 元组）
# 全库 418 种中仅 m5p2 16 build 缺注册 72 种入桶；桶互斥且并集=72 种缺注册。
# 与剪裁注记关系（spec §11 展开）：B7=注记 5 星位 39 名单非 Goobert 成员面
# （Amulet×5+Mana Orb+Toad/Snake/Poison Frog 等，名单大多已可解出）；
# B5+B6=注记 4 P1 概率族面（卡片/技能/净化反射——样本高频，≥80% 不依赖）；
# B4=宝石 socket 面（spec §7.3 M6 后置；样本低频不阻塞）。
# --------------------------------------------------------------------------
FAMILY_BUCKETS: dict[str, tuple[str, ...]] = {
    # 容器面（CSV type=Bag；Bag.gd 容器基类 + 各特殊背包类物品 hook 解码）
    "B1": (
        "Leather Bag", "Fanny Pack", "Stamina Sack", "Potion Belt",
        "Protective Purse", "Relic Case", "Storage Coffin", "Ranger Bag",
        "Engineer Bag 2", "Bag of Giving", "Portable Altar",
    ),
    # 星位饰物被动（星孔激活/受击被动面；GoobertFamilyItem 模板族扩展面）
    "B7": (
        "Shiny Shell", "Mana Orb", "Cursed Hair Comb", "Djinn Lamp",
        "Oil Lamp", "Amulet of Steel", "Amulet of Light", "Amulet of Agility",
        "Amulet of Fortune", "Amulet of Alchemy", "Lucky Cat", "Box of Riches",
        "Unstable Recombobulator", "Cog", "Battery", "Leaf Badge",
        "Twine Badge", "Acorn Collar", "Star of Courage",
    ),
    # 基础武器/攻击者覆写面（Weapon 回退已战斗；注册=显式类，覆写=特殊面）
    "B2": (
        "Wooden Sword", "Broom", "Holy Spear", "Shortbow", "Serpent Staff",
        "Hero Sword", "Hero Longsword", "Crossblades", "Death Scythe",
    ),
    # 经济/杂件（Piggybank onCombatStart/融合面；Bag of Stones onPrepare）
    "B10": ("Piggybank", "Bag of Stones"),
    # 卡片族（注记 4 P1 %chance/随机效果面；样本高频但非 ≥80% 必需）
    "B5": ("Customer Card", "Deck of Cards", "The Lovers", "Reverse", "Fanfare"),
    # 技能牌面（skill 被动/条件面；Smithing/Mana Mastery 等）
    "B6": (
        "Smithing For Dummies", "Mana Mastery", "Girl Power",
        "Buy the Holy Light", "Full Body Protection", "Slime Time",
    ),
    # 火/燃烧链（Fire Pit 容器式产 Flame + Flame 燃烧；机制关键面）
    "B3": ("Fire Pit", "Flame"),
    # 宠物/召唤（Pet 面：Toad/Snake/Poison Frog/Jynx/Ruby Egg）
    "B8": ("Toad", "Poison Frog", "Snake", "Jynx torquilla", "Ruby Egg"),
    # 头饰/特殊护甲（Crown/Evil Cap 周期或受击被动；Stone 系）
    "B9": ("Crown", "Evil Cap", "Stone Gloves", "Stone Badge"),
    # 宝石/插座（Chipped/Flawed 系 + Lump of Coal；socket 面 M6 后置）
    "B4": ("Chipped Ruby", "Chipped Emerald", "Chipped Sapphire",
           "Flawed Emerald", "Lump of Coal"),
    # 食品/药水余量（周期/start 族参数变体注册快件；Divine Potion=Potion 族）
    "B11": ("Fly Agaric", "Chili Pepper", "Slice of Bread", "Divine Potion"),
}

# 桶中文名（spec §11 表格显示用；数据文件一律 ASCII 桶号）
BUCKET_LABELS: dict[str, str] = {
    "B1": "容器面", "B2": "武器覆写面", "B3": "火/燃烧链", "B4": "宝石/插座",
    "B5": "卡片族", "B6": "技能牌面", "B7": "星位饰物被动", "B8": "宠物/召唤",
    "B9": "头饰/护甲", "B10": "经济/杂件", "B11": "食品/药水余量",
}

_SCAN_LINE = re.compile(
    r"^SCAN (\d+) round=\u56de\u5408(\d+)/(\d+) gids=\[(.*?)\] n=(\d+) tl=(\d+)$"
)


def _csv_path() -> Path:
    """sim/data 目录（本模块数据文件默认落点）。"""
    return Path(__file__).resolve().parent / "data"


def _id_name(gid: int) -> str:
    row = row_by_id(gid)
    if row is None:  # pragma: no cover - 防御（数据校验先行）
        raise ValueError(f"ItemData 无 gid: {gid!r}")
    return row["name"]


def parse_scan_text(text: str) -> list[dict]:
    """scan 文本（S5.151 scanM5A _data.txt 行格式）→ canonical run 行。

    canonical：{"idx": int, "rounds": int, "gids": [int, ...]}；
    校验：idx 连续 0..n-1、n==len(gids)、round_cur==round_tot（实测全等）。
    """
    runs: list[dict] = []
    for ln in text.splitlines():
        m = _SCAN_LINE.match(ln)
        if not m:
            continue
        idx, cur, tot = int(m.group(1)), int(m.group(2)), int(m.group(3))
        gids = [int(x) for x in m.group(4).split(",")] if m.group(4).strip() else []
        if cur != tot or idx != len(runs) or len(gids) != int(m.group(5)):
            raise ValueError(f"scan 行不满足 canonical 不变量: {ln!r}")
        for g in gids:
            if not 0 <= g <= 518:  # noqa: PLR2004
                raise ValueError(f"gid 越界 (0..518): {g}")
        runs.append({"idx": idx, "rounds": cur, "gids": gids})
    return runs


def load_library_runs(path: Path | str) -> list[dict]:
    """library_scan.jsonl（每行一个 canonical run）→ run 行表。"""
    runs: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            runs.append(json.loads(ln))
    if not runs or any(
        r.get("idx") != i or not isinstance(r.get("gids"), list) or r.get("rounds", 0) < 1
        for i, r in enumerate(runs)
    ):
        raise ValueError(f"library_scan.jsonl 结构非法: {path}")
    return runs


def library_stats(runs: list[dict]) -> list[dict]:
    """全库逐种统计（inst/runs 双口径，inst 降序；species=418 实测）。

    返回行：{"gid", "name", "inst", "runs", "rank"}。
    """
    inst: Counter[int] = Counter()
    runs_has: Counter[int] = Counter()
    for r in runs:
        seen = set()
        for g in r["gids"]:
            inst[g] += 1
            seen.add(g)
        runs_has.update(seen)
    ordered = sorted(inst, key=lambda g: (-inst[g], g))
    return [
        {"gid": g, "name": _id_name(g), "inst": inst[g], "runs": runs_has[g],
         "rank": i + 1}
        for i, g in enumerate(ordered)
    ]


def load_layout_pairs(path: Path | str) -> dict:
    """m5.layout_pairs.v1 json → pairs dict（宽容：结构与键序不校验，计数面为准）。"""
    with open(path, encoding="utf-8") as f:
        return json.load(f)["pairs"]


def layout_species_counts(pairs: dict) -> tuple[Counter[int], dict[str, dict]]:
    """布局对 → (gid 实例计数, {pair_id: {side: {"n": int, "gids": [int...]}}})。"""
    counts: Counter[int] = Counter()
    detail: dict[str, dict] = {}
    for pid in sorted(pairs):
        detail[pid] = {}
        for side in ("p", "o"):
            gids = [row[0] for row in pairs[pid][side]]
            counts.update(gids)
            detail[pid][side] = {"n": len(gids), "gids": gids}
    return counts, detail


def coverage_split(counts: Counter[int]) -> dict:
    """实例计数 → 注册/缺注册面（registered=identifier ∈ REGISTRY）。"""
    reg: dict[str, int] = {}
    unreg: dict[str, int] = {}
    for gid, n in counts.items():
        name = _id_name(gid)
        (reg if name in REGISTRY else unreg)[name] = n
    return {"reg": reg, "unreg": unreg}


def bucket_of(name: str) -> str:
    """identifier → 桶号（m5p2 缺注册种；非桶成员→""）。"""
    for bid, species in FAMILY_BUCKETS.items():
        if name in species:
            return bid
    return ""


def _bucket_gains(unreg: dict[str, int], lib_inst: dict[str, int]) -> list[dict]:
    """逐桶增益（m5p2 unreg 实例 + 全库实例）；按 m5p2 增益降序、平手按库频次。

    两个增益口径都只统计**仍缺注册**的桶内物种（部分注册桶如 P1-2a B7：
    已注册 Amulet 已入 reg 面，桶增益剔除防 double-count——与 m5p2_gain
    的 unreg.get 同口径）。"""
    rows = []
    for bid, species in FAMILY_BUCKETS.items():
        missing = [s for s in species if s in unreg]
        rows.append({
            "bucket": bid,
            "label": BUCKET_LABELS[bid],
            "n_species": len(species),
            "m5p2_gain": sum(unreg.get(s, 0) for s in species),
            "lib_gain": sum(lib_inst.get(s, 0) for s in missing),
        })
    rows.sort(key=lambda d: (-d["m5p2_gain"], -d["lib_gain"]))
    return rows


def greedy_table(pairs_counts: Counter[int], runs: list[dict]) -> dict:
    """m5p2 覆盖 + 桶贪心累积（验收面与全库面双口径累积表）。

    桶表只含**仍缺注册**的桶（m5p2_gain>0；已补完桶如 P1-1 B1 从贪心
    表剔除防 double-count——其增益已计入 registered_now/库注册实例面）。"""
    split = coverage_split(pairs_counts)
    lib_stats = library_stats(runs)
    lib_inst = {s["name"]: s["inst"] for s in lib_stats}
    total = sum(pairs_counts.values())
    reg_now = sum(split["reg"].values())
    buckets = [b for b in _bucket_gains(split["unreg"], lib_inst)
               if b["m5p2_gain"] > 0]
    cum = reg_now
    lib_cum = sum(lib_inst.get(s, 0) for s in split["reg"])
    lib_total = sum(s["inst"] for s in lib_stats)
    for b in buckets:
        cum += b["m5p2_gain"]
        lib_cum += b["lib_gain"]
        b["cum_m5p2"] = cum
        b["pct_m5p2"] = cum / total
        b["cum_lib"] = lib_cum
        b["pct_lib"] = lib_cum / lib_total
    return {
        "schema": "audit.p0.coverage.v1",
        "total": total,
        "registered_now": reg_now,
        "pct_now": reg_now / total,
        "buckets": buckets,
    }


def build_audit(pairs: dict, runs: list[dict]) -> dict:
    """m5p2 16 build 逐 build 覆盖审计（含逐件缺注册清单）。"""
    counts, detail = layout_species_counts(pairs)
    split = coverage_split(counts)
    builds = {}
    for pid, sides in detail.items():
        builds[pid] = {}
        for side, d in sides.items():
            names = [_id_name(g) for g in d["gids"]]
            unreg_items = [n for n in names if n not in REGISTRY]
            builds[pid][side] = {
                "n": d["n"],
                "registered": d["n"] - len(unreg_items),
                "unregistered_instances": unreg_items,
            }
    return {
        "schema": "audit.p0.coverage.v1",
        "corpus": "m5p2 8 pairs x 2 sides (16 builds)",
        "builds": builds,
        "totals": {
            "placements": sum(counts.values()),
            "registered": sum(split["reg"].values()),
            "unregistered": sum(split["unreg"].values()),
            "unreg_species": len(split["unreg"]),
        },
    }


def _species_rows(pairs_counts: Counter[int], runs: list[dict]) -> list[dict]:
    """m5p2 缺注册 72 种明细（含桶归属；scene 面由 _scene_cols 外挂）。"""
    stats = library_stats(runs)
    inst = {s["name"]: s for s in stats}
    unreg = coverage_split(pairs_counts)["unreg"]
    gid_of = {n: _gid_of(n) for n in unreg}
    rows = []
    for name in sorted(unreg, key=lambda n: (-unreg[n], -inst[n]["inst"], n)):
        gid = gid_of[name]
        row = row_by_id(gid)
        rows.append({
            "gid": gid, "name": name, "type": row["type"],
            "star": _star_of(gid),
            "can_activate": _can_activate(row),
            "m5p2_inst": unreg[name],
            "lib_inst": inst[name]["inst"], "lib_runs": inst[name]["runs"],
            "lib_rank": inst[name]["rank"], "bucket": bucket_of(name),
            "scene": "", "script": "", "decrypted": "",
        })
    return rows


def _gid_of(name: str) -> int:
    for gid in range(519):  # noqa: PLR2004 - ItemData id 0..518
        row = row_by_id(gid)
        if row is not None and row["name"] == name:
            return gid
    raise ValueError(f"ItemData 无 identifier: {name!r}")


def _star_of(gid: int) -> bool:
    from layout.item_master import stars as master_stars  # 局部引避免顶层环

    return bool(master_stars(gid))


def _can_activate(row: dict) -> bool:
    return (row.get("canActivate") or "").strip().lower() not in ("no", "false")


def _scene_cols(root: Path, rows: list[dict]) -> None:
    """源码面三列：scene 名 / script res 路径 / decrypted 标记。

    依赖主项目解包目录（825/work/extracted_pure_1.1.9b + decrypted_src）；缺目录=跳过。
    """
    items_dir = root / "825" / "work" / "extracted_pure_1.1.9b" / "Items"
    dec_dir = root / "825" / "work" / "decrypted_src" / "Items"
    if not items_dir.is_dir() or not dec_dir.is_dir():
        return
    script_re = re.compile(r'ext_resource path="res://(Items/[^"]+\.gd)" '
                           r'type="Script"')
    by_name: dict[str, str] = {}
    for d, _dirs, files in os.walk(items_dir):
        for f in files:
            if f.lower().endswith(".tscn"):
                by_name.setdefault(f[:-5].lower(), os.path.join(d, f))
    for row in rows:
        want = row["name"].replace(" ", "").lower()
        scene = by_name.get(want)
        if not scene:
            continue
        row["scene"] = os.path.relpath(scene, items_dir).replace("\\", "/")
        scripts = []
        with open(scene, encoding="utf-8") as fh:
            for ln in fh:
                m = script_re.search(ln)
                if m:
                    scripts.append(m.group(1))
        row["script"] = ";".join(scripts)
        flags = []
        for s in scripts:
            parts = s.split("/")
            if len(parts) == 3:  # noqa: PLR2004
                p = dec_dir / parts[1] / os.path.basename(s)
            else:
                p = dec_dir / os.path.basename(s)
            flags.append("1" if p.exists() else "0")
        row["decrypted"] = ";".join(flags)


def _write_csv(path: Path, fieldnames: Sequence[str], rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(fieldnames))
        w.writeheader()
        for r in rows:
            w.writerow(r)


def write_artifacts(data_dir: Path, pairs: dict, runs: list[dict],
                    source_root: Path | None = None) -> list[Path]:
    """生成三个 audit_p0_* 数据文件；返回写出路径表。"""
    pairs_counts, _detail = layout_species_counts(pairs)
    stats = library_stats(runs)
    freq_rows = []
    for s in stats:
        freq_rows.append({
            "rank": s["rank"], "gid": s["gid"], "name": s["name"],
            "inst": s["inst"], "runs": s["runs"],
            "registered": 1 if s["name"] in REGISTRY else 0,
            "bucket_plan": bucket_of(s["name"]),
            "star": _star_of(s["gid"]),
        })
    _write_csv(data_dir / "audit_p0_library_freq.csv",
               ("rank", "gid", "name", "inst", "runs", "registered",
                "bucket_plan", "star"), freq_rows)
    species = _species_rows(pairs_counts, runs)
    if source_root is not None:
        _scene_cols(source_root, species)
    _write_csv(data_dir / "audit_p0_species.csv",
               ("gid", "name", "type", "star", "can_activate", "m5p2_inst",
                "lib_inst", "lib_runs", "lib_rank", "bucket", "scene",
                "script", "decrypted"), species)
    cov = build_audit(pairs, runs)
    cov["greedy"] = greedy_table(pairs_counts, runs)
    with open(data_dir / "audit_p0_m5p2_coverage.json", "w", encoding="utf-8") as f:
        json.dump(cov, f, ensure_ascii=False, indent=1)
    return [data_dir / "audit_p0_library_freq.csv",
            data_dir / "audit_p0_species.csv",
            data_dir / "audit_p0_m5p2_coverage.json"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sim.audit_library",
                                     description="S5.152 P0 样本分布审计")
    parser.add_argument("--data-dir", default=None,
                        help="sim/data 目录（缺省=本模块 data/）")
    parser.add_argument("--source-root", default=None,
                        help="主项目根（解出 825/work/extracted_pure_1.1.9b + "
                             "decrypted_src 源码面用）")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir) if args.data_dir else _csv_path()
    pairs = load_layout_pairs(data_dir / "m5p2_real" / "m5p2_layout_pairs.json")
    runs = load_library_runs(data_dir / "library_scan.jsonl")
    root = Path(args.source_root).resolve() if args.source_root else None
    for p in write_artifacts(data_dir, pairs, runs, root):
        print(f"wrote {p}")
    cov = build_audit(pairs, runs)
    t = cov["totals"]
    print(f"library runs={len(runs)} "
          f"placements={sum(len(r['gids']) for r in runs)}")
    print(f"m5p2 builds=16 placements={t['placements']} "
          f"registered={t['registered']} unreg_inst={t['unregistered']} "
          f"unreg_species={t['unreg_species']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
