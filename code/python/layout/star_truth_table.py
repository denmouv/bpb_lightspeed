#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""layout.star_truth_table — S5.318: 星位配对真值表生成器（源码谓词三值投影）。

真值面 = per-item `canAffect*` 谓词（vanilla 源码；转译与三值求值见
`layout/predicates.py` docstring）。本模块把真值在**全目标域**上物化：

  对每个 owner（星格持有件：`gen_v1.star_cells_of` 的 primary/secondary/
  tertiary 任一在四朝向上非空，或闪电格发射器）× 4 通道 × 全目标
  （`data/catalogs/ItemData_e.csv` 519 行，gid 升序）：
    - values            519 字符 T/F/U 串（确定性；目标序 = targets 列表序）
    - true_gids         True 位 gid（升序）
    - unknown_reasons   {gid: [原因串…]}（仅 U 位；来源=Tri.reasons）
    - kind              always_true / always_false / selective / partial_runtime
                        （unknown>0 → partial_runtime；禁止把 unknown 吞成 T/F）
    - def / expr        定义函数（rel:func:line、是否基类默认）+ 源码体
    - cells_n           通道星格数（非动态通道 = cells 长度；动态通道 = 四朝向
                        面最大格数）
    - cells             静态星格坐标（primary=item_master.stars /
                        secondary=stars_secondary / tertiary=stars_tertiary /
                        lightning=layout.row_geom.LIGHTNING_CELLS）
    - cells_dynamic     动态星格通道标记（`layout.row_geom.dynamic_affected_offsets`
                        非空 → True，此时 cells 恒空、坐标看 cells_by_rot）
    - cells_by_rot      动态通道的四朝向星格面（rot → 坐标；`gen_v1.star_cells_of`
                        同源，含静态部分）
    - affects_empty / is_affecting_distinct  该通道颜色下的求值（Item.gd:3524-
                        3547；distinct 语义见 Core/Inventory.gd:311-345 isDistinct）

宝石目标按**占格态**绑定求值（`gemMode=Inventory`，等价 `socket=None`、
`placed=True`；`Items/Gems/Gem.gd:78-88`）：`gem_mode` 类 U 位在该状态下
定值，表内不再留 U。其余 U 类（合成 bond、卡牌链、棋色、戒指、朝向）留 U。

每 owner 另附 color_funcs（affectsEmpty / isAffectingDistinct 的定义 + 表达式）
与 rel_fallback（场景缺失 → 语义按 Items/Item.gd 基类；显式登记不静默）。
canAffect_global（Item.gd:2109-2116 hover 预览 / 全局效果钩子，非星格面）单独
登记于 global_predicates。未被星格消费的 canAffect* 覆写登记于
meta.overrides_without_cells（"不静默跳过"）。

产物（不入库）：runtime/star_truth_table.json
CLI：
  python 825/code/python/layout/star_truth_table.py --out <path> \
      [--source <decrypted_src_vanilla_1.1.9b>] [--extracted <825/work/extracted_pure_1.1.9b>] \
      [--master <item_master.json>] [--csv <ItemData_e.csv>] \
      [--compare-text <out.json>] [--quiet]

对拍（--compare-text）：286 主星 owner × 519 目标，文本近似（catalog
effect_text `$h` 触发词 × trigger_map match_index → match_item）vs primary
真值三值；unknown 对单列统计、不进混淆矩阵。S5.317 基线（99,835 对）随附。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PY = _HERE.parent
for _p in (str(_HERE), str(_PY)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from predicates import (  # noqa: E402
    AFFECTED_COLORS, CHANNEL_FUNCS, SRC_ITEM_GD, UNSUPPORTED_CAN_AFFECT,
    FactsTable, PredicateEvaluator, SceneMap, Tri, VanillaIndex,
)

CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary", "lightning")
_STAR_CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary")
DYNAMIC_ROTS: tuple[int, ...] = (0, 90, 180, 270)
_COLOR_OF: dict[str, str] = {
    "primary": "Primary", "secondary": "Secondary",
    "tertiary": "Tertiary", "lightning": "Lightning"}
KINDS: tuple[str, ...] = (
    "always_true", "always_false", "selective", "partial_runtime")

SCHEMA = "star-truth-table-v1"
COMPARE_SCHEMA = "star-truth-table-vs-text-v1"

# S5.317 基线（825/work/eval/s5317/predicate_vs_text.py 实测；S5.318 批1 复核
# 为 99,835 对——非任务书原写 523k）。口径：216 个可自动求值 owner（排除 6 个
# true-all 与 69 个不可求值件），排除自身对；与本期全 285×519 口径不同。
S5317_BASELINE: dict = {
    "script": "825/work/eval/s5317/predicate_vs_text.py",
    "scope": "216 auto 主星件（排除 true-all 6 / 不可求值 69）；排除自身对",
    "pairs": 99835, "tp": 1573, "fp": 1358, "fn": 12602, "tn": 84302,
}


# ---------------------------------------------------------------------------
# 路径默认值（.git 向上定位；worktree 内 source/extracted 缺失 → 硬报错提示）
# ---------------------------------------------------------------------------
def repo_root() -> Path:
    d = _PY
    while True:
        if (d / ".git").exists():
            return d
        if d.parent == d:
            raise RuntimeError(f"无法从 {_PY} 向上定位仓库根（.git）")
        d = d.parent


def default_source() -> Path:
    env = os.environ.get("BPB_VANILLA_SRC")
    return Path(env) if env else repo_root() / "825" / "work" / "decrypted_src_vanilla_1.1.9b"


def default_extracted() -> Path:
    env = os.environ.get("BPB_EXTRACTED_DIR")
    return Path(env) if env else repo_root() / "825" / "work" / "extracted_pure_1.1.9b"


def default_master() -> Path:
    return repo_root() / "data" / "catalogs" / "item_master.json"


def default_csv() -> Path:
    return repo_root() / "data" / "catalogs" / "ItemData_e.csv"


def _load_lightning() -> dict:
    """闪电格权威源：layout.row_geom.LIGHTNING_CELLS（tile 11，S5.204 对账）。"""
    from layout.row_geom import LIGHTNING_CELLS  # noqa: PLC0415
    return LIGHTNING_CELLS


# ---------------------------------------------------------------------------
# 类型级星格面（静态 + 动态）与宝石目标实例绑定
# ---------------------------------------------------------------------------
def _star_module():
    """`gen_v1` 装载器（星格面单源；延迟导入）。"""
    import gen_v1 as _g  # noqa: PLC0415
    return _g


def load_catalog() -> dict:
    """{gid: sv.Item}（`item_catalog` 单源；几何读 item_master 权威值）。"""
    import item_catalog as _ic  # noqa: PLC0415
    return _ic.load_catalog()


def static_cells(item, channel: str) -> list[list[int]]:
    """通道静态星格（rot0 偏移；`gen_v1.star_offsets0` 单源）。"""
    return [[int(r), int(c)]
            for r, c in _star_module().star_offsets0(item, channel)]


def star_cells_by_rot(item, channel: str) -> dict[str, list[list[int]]]:
    """通道四朝向星格面（`gen_v1.star_cells_of`：静态旋转 + 动态 affected 格）。"""
    star = _star_module()
    return {str(rot): [[int(r), int(c)]
                       for r, c in star.star_cells_of(item, channel, rot)]
            for rot in DYNAMIC_ROTS}


def dynamic_cells_by_rot(item) -> dict[str, dict[str, list[list[int]]]]:
    """动态 affected 星格面 `{通道: {rot: 坐标}}`（无动态面 → `{}`）。

    单源 `layout.row_geom.dynamic_affected_offsets`（返回 (dx,dy)，此处转
    (dr,dc)）；动态面只在 primary 通道（`Items/Potion.gd:101-109`、
    `Items/BagofStones.gd:10-11` 均覆写 `getAffectedCellsAfterRotate_primary`）。
    """
    from layout.row_geom import dynamic_affected_offsets  # noqa: PLC0415
    out: dict[str, dict[str, list[list[int]]]] = {}
    for rot in DYNAMIC_ROTS:
        dyn = dynamic_affected_offsets(str(item.item_type), int(item.gid),
                                       item.shape, int(rot))
        if not dyn:
            continue
        out.setdefault("primary", {})[str(rot)] = [
            [int(dy), int(dx)] for dx, dy in dyn]
    return out


def gem_occupy_inst(target_gid: int, facts: FactsTable, cache: dict):
    """宝石目标 → 占格态实例绑定（`socket=None` + `placed=True`）；非宝石 → None。

    `Items/Gems/Gem.gd:78-88` getGemMode：socket 为空且 placed → `Inventory`，
    即宝石作为 b 类点占格时的状态。属性构造走 `layout/instance_model`（实例
    属性单一来源）。结果按 gid 缓存在调用方给的 `cache` 内。
    """
    key = int(target_gid)
    if key in cache:
        return cache[key]
    f = facts.by_gid.get(key)
    inst = None
    if f is not None and "Gem" in f.types:
        from instance_model import (  # noqa: PLC0415
            InstanceRef, gem_socket_attrs, placed_attrs)
        attrs = dict(gem_socket_attrs(None))
        attrs.update(placed_attrs(True))
        inst = InstanceRef("gem_occupy:%d" % key, key, attrs).to_inst()
    cache[key] = inst
    return inst


# ---------------------------------------------------------------------------
# 数据面装载
# ---------------------------------------------------------------------------
def load_master(path: Path) -> dict:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    items = doc.get("items")
    if not isinstance(items, dict) or not items:
        raise ValueError(f"item_master 结构异常（无 items）：{path}")
    return items


def _cells_json(raw) -> list[list[int]]:
    return [[int(a), int(b)] for a, b in (raw or ())]


def _tri_json(t: Tri) -> dict:
    return {"value": t.value, "reasons": sorted(set(t.reasons))}


def _norm_name(raw: str) -> str:
    """名字归一（去空白 + 小写）：脚本 stem ↔ CSV identifier 对齐。"""
    return "".join(str(raw).split()).lower()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(Path(path).read_bytes())
    return h.hexdigest()


def _source_digest(index: VanillaIndex) -> str:
    """源语料指纹（rel + 文本，排序后 sha256）——接入方案的版本锚点。"""
    h = hashlib.sha256()
    for rel in sorted(index.files):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(index.files[rel].text.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _tri_char(t: Tri) -> str:
    if t.value is True:
        return "T"
    if t.value is False:
        return "F"
    return "U"


def _resolve(index: VanillaIndex, rel: str | None, func: str):
    """owner 脚本链上的函数定义 → (def_rel, GdFunc) 或 (None, None)。

    rel=None（场景缺失/未实装）→ 按 Items/Item.gd 基类默认（显式 rel_fallback）。
    """
    found = index.find_method(rel or SRC_ITEM_GD, func)
    if found is None:
        return None, None
    return found[0], found[1]


# ---------------------------------------------------------------------------
# 生成器
# ---------------------------------------------------------------------------
def build_truth_table(
    *,
    source: Path | None = None,
    extracted: Path | None = None,
    master: Path | None = None,
    csv: Path | None = None,
    owners=None,
    targets=None,
    lightning_cells=None,
    progress=None,
) -> dict:
    """真值表 dict（确定性；见模块 docstring 的 schema）。"""
    src = Path(source) if source else default_source()
    ext = Path(extracted) if extracted else default_extracted()
    mpath = Path(master) if master else default_master()
    cpath = Path(csv) if csv else default_csv()

    index = VanillaIndex(src)
    master_items: dict = load_master(mpath)
    master_gids = {int(k) for k in master_items}
    facts = FactsTable(cpath, master_gids)
    scenes = SceneMap(ext, index)               # 目录缺失 → SourceError（硬报错）
    ev = PredicateEvaluator(index, facts, scenes)
    lcells = dict(lightning_cells) if lightning_cells is not None else dict(_load_lightning())
    target_gids: list[int] = ([int(g) for g in targets] if targets is not None
                              else list(facts.gids))
    catalog = load_catalog()

    def item_of(g: int):
        item = catalog.get(int(g))
        if item is None:
            raise ValueError("gid %d 不在 item_catalog（星格面无法求值，不静默）"
                             % int(g))
        return item

    def has_cells(g: int, channel: str) -> bool:
        """类型级星格存在性（四朝向任一非空；含动态 affected 格）。"""
        if channel == "lightning":
            return bool(lcells.get(int(g)))
        item = catalog.get(int(g))
        if item is None:
            return False
        star = _star_module()
        return any(star.star_cells_of(item, channel, rot) for rot in DYNAMIC_ROTS)

    # ---- owner 全集：星格持有件 ∪ 闪电发射器（显式过滤参数优先）----
    if owners is not None:
        owner_gids = sorted({int(g) for g in owners})
    else:
        owner_gids = set(lcells)
        for k in master_items:
            if any(has_cells(int(k), ch) for ch in _STAR_CHANNELS):
                owner_gids.add(int(k))
        owner_gids = sorted(owner_gids)

    # ---- 全库 canAffect* 语料解析统计（覆盖不变量：每个函数 parsed 或显式登记）----
    parse_ok = parse_bad = parse_unsupported = 0
    parse_failures: list[list[str]] = []
    for rel in sorted(index.files):
        gd = index.files[rel]
        for name in sorted(gd.funcs):
            if not name.startswith("canAffect"):
                continue
            node, why = ev.parse_body(rel, name)
            if node is None:
                if (rel, name) in UNSUPPORTED_CAN_AFFECT:
                    parse_unsupported += 1
                else:
                    parse_bad += 1
                    parse_failures.append([rel, name, str(why)])
            else:
                parse_ok += 1

    # ---- 未被星格消费的 canAffect* 覆写登记（不静默跳过）----
    overrides_without_cells: list[list] = []
    for g in facts.gids:
        rel = ev.rel_of(g)
        for ch in CHANNELS:
            if has_cells(g, ch):
                continue
            def_rel, _fn = _resolve(index, rel, CHANNEL_FUNCS[ch])
            if def_rel is not None and def_rel != SRC_ITEM_GD:
                overrides_without_cells.append(
                    [g, ch, def_rel, (facts.by_gid[g].identifier)])

    # ---- 逐 owner × 通道求值 ----
    kind_totals: dict[str, dict[str, int]] = {ch: {k: 0 for k in KINDS}
                                              for ch in CHANNELS}
    unresolved_rel: list[list] = []
    unresolved_def: list[list] = []
    out_owners: list[dict] = []
    n_targets = len(target_gids)

    gem_inst_cache: dict = {}
    for gi, g in enumerate(owner_gids):
        f = facts.by_gid.get(g)
        row = master_items.get(str(g)) or {}
        ident = (f.identifier if f is not None else None) or row.get("name") or str(g)
        rel = ev.rel_of(g)
        rel_fallback = rel is None
        item = item_of(g)
        dyn_face = dynamic_cells_by_rot(item)
        cells = {ch: (_cells_json(lcells.get(g)) if ch == "lightning"
                      else static_cells(item, ch))
                 for ch in CHANNELS}
        cells_dynamic = {ch: bool(dyn_face.get(ch)) for ch in CHANNELS}
        cells_by_rot = {ch: star_cells_by_rot(item, ch) for ch in CHANNELS
                        if cells_dynamic[ch]}
        if rel_fallback:
            unresolved_rel.append([g, ident])

        # 颜色函数定义（affectsEmpty / isAffectingDistinct）
        color_funcs: dict[str, dict] = {}
        color_nodes: dict[str, object] = {}
        for cname in ("affectsEmpty", "isAffectingDistinct"):
            d_rel, d_fn = _resolve(index, rel, cname)
            if d_fn is None:
                color_funcs[cname] = {"def": None, "expr": None}
                color_nodes[cname] = None
                continue
            node, why = ev.parse_body(d_rel, cname)
            color_funcs[cname] = {
                "def": {"rel": d_rel, "func": cname, "line": d_fn.line,
                        "is_base": d_rel == SRC_ITEM_GD},
                "expr": d_fn.body.strip(),
            }
            if node is None:
                unresolved_def.append([g, cname, str(why)])
            color_nodes[cname] = node

        chans: dict[str, dict] = {}
        for ch in CHANNELS:
            func = CHANNEL_FUNCS[ch]
            d_rel, d_fn = _resolve(index, rel, func)
            node = None
            why = None
            if d_fn is None:
                why = f"missing:{func}"
            else:
                node, why = ev.parse_body(d_rel, func)
                if node is None:
                    unresolved_def.append([g, ch, str(why)])
            color_i = AFFECTED_COLORS[_COLOR_OF[ch]]
            chars: list[str] = []
            true_gids: list[int] = []
            unknown: dict[str, list[str]] = {}
            n_true = n_false = n_unknown = 0
            for t in target_gids:
                if node is None:
                    tri = Tri(None, (f"def_unresolved:{why}",))
                else:
                    tri = ev.is_affected(g, t, node,
                                         target_inst=gem_occupy_inst(
                                             t, facts, gem_inst_cache))
                c = _tri_char(tri)
                chars.append(c)
                if c == "T":
                    n_true += 1
                    true_gids.append(t)
                elif c == "F":
                    n_false += 1
                else:
                    n_unknown += 1
                    unknown[str(t)] = sorted(set(tri.reasons))
            if n_unknown:
                kind = "partial_runtime"
            elif n_true == n_targets:
                kind = "always_true"
            elif n_true == 0:
                kind = "always_false"
            else:
                kind = "selective"
            kind_totals[ch][kind] += 1
            ae_node = color_nodes.get("affectsEmpty")
            id_node = color_nodes.get("isAffectingDistinct")
            ae = (ev.eval_body_owner(g, ae_node, {"color": color_i})
                  if ae_node is not None else Tri(None, ("def_unresolved",)))
            idn = (ev.eval_body_owner(g, id_node, {"color": color_i})
                   if id_node is not None else Tri(None, ("def_unresolved",)))
            chans[ch] = {
                "def": (None if d_fn is None else
                        {"rel": d_rel, "func": func, "line": d_fn.line,
                         "is_base": d_rel == SRC_ITEM_GD}),
                "expr": None if d_fn is None else d_fn.body.strip(),
                "cells": [] if cells_dynamic[ch] else cells[ch],
                "cells_n": (max(len(v) for v in cells_by_rot[ch].values())
                            if cells_dynamic[ch] else len(cells[ch])),
                "cells_dynamic": cells_dynamic[ch],
                **({"cells_by_rot": cells_by_rot[ch]} if cells_dynamic[ch] else {}),
                "kind": kind,
                "counts": {"true": n_true, "false": n_false, "unknown": n_unknown},
                "values": "".join(chars),
                "true_gids": true_gids,
                "unknown_reasons": unknown,
                "affects_empty": _tri_json(ae),
                "is_affecting_distinct": _tri_json(idn),
            }
        out_owners.append({
            "gid": g,
            "identifier": ident,
            "in_master": g in master_gids,
            "facts_missing": f is None,
            "rel": rel,
            "rel_fallback": rel_fallback,
            "cells": {ch: ([] if cells_dynamic[ch] else cells[ch])
                      for ch in CHANNELS},
            "cells_extension": _cells_json(row.get("stars_extension")),
            "cells_dynamic": cells_dynamic,
            "cells_by_rot": cells_by_rot,
            "channels": chans,
            "color_funcs": color_funcs,
        })
        if progress is not None:
            progress(gi + 1, len(owner_gids), out_owners[-1])

    # ---- canAffect_global 单独登记（预览/全局钩子面，非星格）----
    norm_index: dict[str, int] = {}
    for name, gid in facts.by_name.items():
        norm_index.setdefault(_norm_name(name), gid)
    global_predicates: list[dict] = []
    for rel in sorted(index.files):
        gd = index.files[rel]
        fn = gd.funcs.get("canAffect_global")
        if fn is None:
            continue
        gid = norm_index.get(_norm_name(Path(rel).stem))
        if gid is None and gd.class_name:
            gid = norm_index.get(_norm_name(gd.class_name))
        global_predicates.append({
            "rel": rel, "line": fn.line, "expr": fn.body.strip(),
            "gid": gid,
            "identifier": facts.by_gid[gid].identifier if gid is not None else None,
        })

    dynamic_owners = [
        {"gid": int(o["gid"]), "identifier": o["identifier"],
         "channels": [ch for ch in CHANNELS if o["cells_dynamic"][ch]]}
        for o in out_owners if any(o["cells_dynamic"].values())]

    meta = {
        "schema": SCHEMA,
        "s5": "S5.964",
        "generator": "layout/star_truth_table.py",
        "source": str(src),
        "source_sha256": _source_digest(index),
        "master": str(mpath),
        "master_sha256": _sha256_file(mpath),
        "csv": str(cpath),
        "csv_sha256": _sha256_file(cpath),
        "extracted": str(ext),
        "targets_n": n_targets,
        "owners_n": len(out_owners),
        "channels": list(CHANNELS),
        "channel_funcs": dict(CHANNEL_FUNCS),
        "colors": dict(AFFECTED_COLORS),
        "lightning_cells_source": "layout.row_geom.LIGHTNING_CELLS",
        "star_face_source": "gen_v1.star_cells_of（静态旋转 + 动态 affected 格）",
        "dynamic_face": {
            "source": "layout.row_geom.dynamic_affected_offsets",
            "rots": list(DYNAMIC_ROTS),
            "channel": "primary",
            "owners_n": len(dynamic_owners),
            "owners": dynamic_owners,
        },
        "gem_target_state": {
            "gemMode": "Inventory",
            "socket": None,
            "placed": True,
            "source": "Items/Gems/Gem.gd:78-88（socket 空且 placed → Inventory）",
            "bind": "layout/instance_model（占格态实例绑定）",
        },
        "kind_totals": kind_totals,
        "parse": {"functions": parse_ok + parse_bad + parse_unsupported,
                  "parsed": parse_ok,
                  "unsupported": parse_unsupported,
                  "unsupported_registry": {
                      f"{rel}:{name}": doc for (rel, name), doc
                      in sorted(UNSUPPORTED_CAN_AFFECT.items())},
                  "failures": parse_failures},
        "unresolved_rel": unresolved_rel,
        "unresolved_def": unresolved_def,
        "overrides_without_cells": overrides_without_cells,
        "global_predicates_n": len(global_predicates),
        "static_boundary": [
            "dynamicTypes 按空集处理（Item.gd:3578-3579 运行态注入类型不入静态面）",
            "运行态覆写（MagicRing/Gem/棋子/卡牌/bond）→ unknown + 原因串（Kleene）",
            "item != self 同 gid → unknown（rt:self_identity，同实例/副本不可判）",
            "targets=ItemData_e.csv 全 519 行（含未入 item_master 的演示件）",
            "宝石目标按占格态（gemMode=Inventory）绑定求值；镶入态的 socket 边由 "
            "layout/l2_graph.gem_modes 判定，不入本表",
            "动态星格通道（cells_dynamic=True）的 cells 恒空，坐标看 cells_by_rot；"
            "四朝向面由 layout.row_geom.dynamic_affected_offsets 唯一确定",
        ],
    }
    return {
        "meta": meta,
        "targets": target_gids,
        "owners": out_owners,
        "global_predicates": global_predicates,
    }


# ---------------------------------------------------------------------------
# 文本近似对拍（S5.317 口径扩展：全 286 主星 × 519 目标，unknown 单列）
# ---------------------------------------------------------------------------
def compare_text(*, table: dict, catalog_path: Path | None = None,
                 tmap_path: Path | None = None) -> dict:
    """primary 通道：文本近似（$h 词 × trigger_map match_item）vs 源码真值三值。"""
    import score_v1 as sv  # noqa: PLC0415  （布局域依赖，按需装载）

    cat = sv.load_catalog(catalog_path)
    tmap = sv.load_trigger_map(tmap_path)
    midx = sv.build_match_index(tmap)
    targets: list[int] = list(table["targets"])
    keys = ("tp", "fp", "fn", "tn")
    totals = {k: 0 for k in keys}
    totals_excl_self = {k: 0 for k in keys}
    unknown_n = 0
    unknown_self_n = 0
    unknown_reasons: dict[str, int] = {}
    per_owner: dict[str, dict] = {}
    owners_n = 0
    owners_no_words = 0

    for owner in table["owners"]:
        if not owner["cells"]["primary"]:
            continue
        owners_n += 1
        g = int(owner["gid"])
        ch = owner["channels"]["primary"]
        values: str = ch["values"]
        ci = cat.get(g)
        words = [w for w in (ci.trigger_words if ci is not None else ())
                 if w in midx]
        if not words:
            owners_no_words += 1
        cnt = {k: 0 for k in keys}
        cnt_self = {k: 0 for k in keys}
        unk = unk_self = 0
        for i, t in enumerate(targets):
            oi = cat.get(t)
            pred = bool(oi) and any(sv.match_item(oi, midx[w]) for w in words)
            v = values[i]
            if v == "U":
                unk += 1
                unknown_n += 1
                if t == g:
                    unk_self += 1
                    unknown_self_n += 1
                for r in ch["unknown_reasons"].get(str(t), ()):
                    unknown_reasons[r] = unknown_reasons.get(r, 0) + 1
                continue
            truth = v == "T"
            if truth and pred:
                k = "tp"
            elif truth and not pred:
                k = "fn"
            elif pred and not truth:
                k = "fp"
            else:
                k = "tn"
            cnt[k] += 1
            totals[k] += 1
            if t == g:
                cnt_self[k] += 1
            else:
                totals_excl_self[k] += 1
        per_owner[str(g)] = {
            "identifier": owner["identifier"],
            "kind": ch["kind"],
            "words_n": len(words),
            "unknown_n": unk,
            **cnt,
            "self": {**cnt_self, "unknown": unk_self},
        }

    def _prf(tot: dict) -> dict:
        prec = tot["tp"] / max(1, tot["tp"] + tot["fp"])
        rec = tot["tp"] / max(1, tot["tp"] + tot["fn"])
        return {"precision": round(prec, 6), "recall": round(rec, 6),
                "f1": round(2 * prec * rec / max(1e-9, prec + rec), 6)}

    def _slice(keep) -> dict:
        agg = {k: sum(r[k] for r in per_owner.values() if keep(r)) for k in keys}
        return {"owners": sum(1 for r in per_owner.values() if keep(r)),
                **agg, **_prf(agg)}

    slices = {
        "with_words": _slice(lambda r: r["words_n"] > 0),
        "with_words_selective": _slice(lambda r: r["words_n"] > 0
                                      and r["kind"] in ("selective",
                                                         "partial_runtime")),
        "no_words": _slice(lambda r: r["words_n"] == 0),
    }

    base = dict(S5317_BASELINE)
    base["precision"] = round(base["tp"] / max(1, base["tp"] + base["fp"]), 6)
    base["recall"] = round(base["tp"] / max(1, base["tp"] + base["fn"]), 6)
    base["f1"] = round(2 * base["precision"] * base["recall"]
                       / max(1e-9, base["precision"] + base["recall"]), 6)
    return {
        "meta": {
            "schema": COMPARE_SCHEMA,
            "s5": "S5.318",
            "script": "layout/star_truth_table.py --compare-text",
            "truth_source": "star_truth_table primary 通道（三值）",
            "text_pred": "catalog effect_text $h 词 ∩ trigger_map match_index → "
                         "sv.match_item（S5.317 口径）",
            "targets_n": len(targets),
            "owners_n": owners_n,
            "owners_no_words_n": owners_no_words,
            "unknown_excluded": True,
            "unknown_n": unknown_n,
            "unknown_self_n": unknown_self_n,
            "baseline_s5317": base,
        },
        "totals": totals,
        "totals_excl_self": totals_excl_self,
        **_prf(totals),
        "prf_excl_self": _prf(totals_excl_self),
        "slices": slices,
        "unknown_reasons_top": dict(sorted(unknown_reasons.items(),
                                           key=lambda kv: -kv[1])[:40]),
        "unknown_reasons_n": len(unknown_reasons),
        "per_owner": per_owner,
    }


# ---------------------------------------------------------------------------
# IO / CLI
# ---------------------------------------------------------------------------
def dump_json(doc: dict, path: Path) -> str:
    """确定性序列化（sort_keys + 紧凑分隔符）→ sha256（按写入字节）。"""
    text = json.dumps(doc, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _progress(done: int, total: int, owner: dict) -> None:
    kinds = {ch: owner["channels"][ch]["kind"][:5] for ch in CHANNELS}
    print(f"[truth] {done}/{total} gid={owner['gid']:3d} "
          f"{owner['identifier']!r} {kinds}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="S5.318 星位配对真值表生成器")
    ap.add_argument("--out", type=Path, default=None,
                    help="产物路径（默认 $BPB_WORK_DIR/star_truth_table.json）")
    ap.add_argument("--source", type=Path, default=None,
                    help="vanilla 源根（默认 BPB_VANILLA_SRC / "
                         "<root>/825/work/decrypted_src_vanilla_1.1.9b）")
    ap.add_argument("--extracted", type=Path, default=None,
                    help="解包提取根（默认 BPB_EXTRACTED_DIR / "
                         "<root>/825/work/extracted_pure_1.1.9b）")
    ap.add_argument("--master", type=Path, default=None)
    ap.add_argument("--csv", type=Path, default=None)
    ap.add_argument("--compare-text", type=Path, default=None,
                    dest="compare_text", help="文本近似对拍 JSON 输出路径")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    table = build_truth_table(
        source=args.source, extracted=args.extracted,
        master=args.master, csv=args.csv,
        progress=None if args.quiet else _progress)
    t0 = time.time()
    out = args.out
    if out is None:
        work = os.environ.get("BPB_WORK_DIR")
        if not work:
            raise SystemExit("--out 未给且 BPB_WORK_DIR 未设：无法确定 runtime 产物路径")
        out = Path(work) / "star_truth_table.json"
    sha = dump_json(table, out)
    meta = table["meta"]
    print(f"[truth] out={out}")
    print(f"[truth] sha256={sha}")
    print(f"[truth] owners={meta['owners_n']} targets={meta['targets_n']} "
          f"parse={meta['parse']['parsed']}/{meta['parse']['functions']} "
          f"unresolved_rel={len(meta['unresolved_rel'])} "
          f"unresolved_def={len(meta['unresolved_def'])} "
          f"overrides_without_cells={len(meta['overrides_without_cells'])} "
          f"elapsed={round(time.time() - t0, 3)}s")
    for ch in CHANNELS:
        print(f"[truth] {ch}: {meta['kind_totals'][ch]}")
    if args.compare_text:
        cmp_doc = compare_text(table=table)
        sha_cmp = dump_json(cmp_doc, args.compare_text)
        m = cmp_doc["meta"]
        print(f"[truth] compare out={args.compare_text} sha256={sha_cmp}")
        print(f"[truth] compare totals={cmp_doc['totals']} "
              f"unknown={m['unknown_n']} owners={m['owners_n']}")
        print(f"[truth] compare precision={cmp_doc['precision']} "
              f"recall={cmp_doc['recall']} f1={cmp_doc['f1']} "
              f"(excl-self: {cmp_doc['prf_excl_self']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
