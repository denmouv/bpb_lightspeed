#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S5.253/S5.458 layout_ir：布局 → 装配期静态关系图（V 表示主路径）。

用户 2026-09-13 裁决：战斗在开战前布局确定后即可编译为「时间/条件效果序列」，
二维几何（绝对位置/旋转）只是装配期实现细节；V 的布局表示主路径 = 从装配期
导出的**效果关系图** `layout_ir`。唯一例外 = Chess 系列（战斗期动态几何）。

本模块 = sim 装配面（`board_parse.parse_layout` + `assemble`）的**结构化投影**：
节点/边/数值全部取自装配产物（单一来源，不做二次机制推导）——「与 sim 装配
语义等价、不改战斗、不打乱 RNG 消费序」由构造方式保证（只读投影，无副作用）。

S5.458（IR v3，设计稿 `825/设计-IR升级-v3.md` §2）在 v1 关系图上补齐三类
行为身份信息：

已完成（v3 图投影，S5.458）：

- **宝石节点化**（两态，`Gem.gd:60-75 getGemMode`）：socket 态 = 宿主子级、
  不占格（`addToSocket` 清 occupiedCells）→ `kind="gem", gem_state="socket"`，
  与宿主之间建 `embedded` 边；Inventory 态（平铺）= 占格普通节点
  （`kind="gem", gem_state="inventory"`，与其它物品同口径参与效果边/相邻）。
* **实例属性**（完备层节点字段；数据不可得者登记不编造）：`pd`（MagicRing
  持久位串，S5.324/S5.453）、`deck`/`chain_position`/`chain_order`（Card 卡链
  `DeckofCards.updateCards` 走链结果，S5.205b）、`piece_color`（ChessPiece
  棋色，White/Black）。`locked/fusing/bonded` 等战斗期不消费（S5.450 §2.2 表）
  ——不录入。
* **新边**：`embedded`（宿主→socket 宝石）+ `contains`（背包类物品→内容物，
  `Bag.getItemsInside` = `Inventory.getItemsInCells(occupiedCells)` 语义：
  非背包类物品 occ ∩ 背包类物品 occ；骑跨物两侧皆含）。

**S5.462 范围变化**：v3 两级签名（`ir_graph_v3`/`identity_v3`）**已整体
退役**（含平移归一几何面 + 外部 `item_order` 入参）；图 = 身份由
`sim.complete_graph` v4 图键（同构不变，无坐标）承担，本模块只保留
`build_ir` 投影（几何/装配面消费：`edge_lab`/`matchup_w`/`phase_power_analysis`
等）与面三态规范化。

旧键策略：v3 签名键属旧物，消费方一律硬报错不加载（`lineups.jsonl`
`ir_key` / 互打产物 `ir` / IR 缓存 schema；见 `sim.fightlib` /
`sim.matchup_ir` / `eval.ir_features`）。

注意（v4 起）：`build_ir` 效果边仍为 v3 `name2i` 口径（同名保留下标，
只连同名实例之一）——已将“引擎读取面”消费全部迁至 `complete_graph` v4
（效果边 = 星主→同名全部实例）；本函数保留为**几何/装配面投影**，
不承担身份/去重面。

════════════════════════════════════════════════════════════════════
IR schema（`bpb.layout_ir.v3`）
════════════════════════════════════════════════════════════════════
输入：`build_ir(rows, *, sockets=None, pd=None)`

- `sockets`：与 rows **逐项对齐**的 socket 宝石名列表（`None`=整面未记录；
  逐件空表=明确无宝石；逐件名列表=有宝石）。长度不齐/逐件 None/非字符串/
  空串 → 硬报错（与 `sim.scoring_table.normalize_sockets` 同语义，不静默）。
- `pd`：与 rows 逐项对齐的持久位列表（`None`=整面未记录；逐件 `str|None`）。
  环（`effects>0`）在已记录面下必须携带 pd、非环不得携带（同 S5.453 硬校验）。

节点（`nodes[i]`，`i` = 样本序：0..n_items-1 = rows 行序；socket 宝石节点
追加于其后，`host` 指向宿主节点下标）：

* 物品/平铺宝石节点：v1 字段全集（name/gid/is_bag/occ/n_stars*/star_activation/
  n_affected*/empty_affected_cells*/face_direction/charge_paths/dynamic_geometry）
  ＋ `kind`（item|gem）/`is_gem`/`gem_state`（None|inventory）
  ＋ 几何面 `tl`/`occ_cells`/`stars_cells`（绝对坐标；**不入签名**，供完备层
  平移归一后重建装配）
  ＋ 装配 spec 面 `affected`/`affected_secondary`/`affected_tertiary`（名字序列，
  引擎按名消费）
  ＋ 实例属性 `pd`/`deck`/`chain_position`/`chain_order`/`piece_color`
  ＋ `socket_gems`（宿主 socket 宝石名列表，序=装载序）
* socket 宝石节点：`kind="gem", gem_state="socket"`、name/gid、`host`、
  `socket_index`（本件列表内下标；**真空槽下标不可得**——corpus `g` 列表
  跳过空槽哨兵，登记 S5.450 §4.4 G4）、`gem_mode`（宿主驱动：宿主
  `spec.types` 非空 → weapon，否则 armor；`families.GemFamilyItem.gem_mode`
  同口径）、`embedded` 边承载绑定；几何字段为空。

边（`edges`）：`{src, dst, src_name, dst_name, kind, count?, ...}`

* 效果边 `primary|secondary|tertiary`（沿用 v1 口径）、`lightning`（count=多重数）；
* `embedded`：宿主 → socket 宝石（`socket_index` + `gem_mode`）；
* `contains`：背包类物品 → 内容物（`shared` = 交集格数；内容物按 placements 序 =
  sim `combat._bind_bag_contents` 消费序，真机容器格扫描序口径见 S5.450 G3）。

其它字段：`adjacency`（非背包类物品实体格曼哈顿 1 相邻对，沿用 v1——socket 宝石
不占格、不入相邻）、`charges`（电荷轨迹，沿用 v1）、`meta`（n_items/n_bag/
n_affected_star/problems/dynamic_channels/dynamic_nodes/geometry_role/
n_gems_socket/faces{sockets,pd,card_chain}）。

签名面（S5.462 起）
────────────────────────────────────────────────────
本模块**不再提供签名/身份函数**（v3 两级签名已退役）——布局身份 =
`sim.complete_graph` v4：`graph_key`（同构不变，无坐标）+ `side_ctx`
（回合/HP/耐力，逐侧）；序由 `canonical_item_order` 唯一导出。

用法：
    from sim.layout_ir import build_ir
    from sim.complete_graph import build_complete_graph, identity_key
    ir = build_ir(rows, sockets=socks, pd=pd)      # 几何/装配面投影（v3 载体）
    cg = build_complete_graph(rows, sockets=socks, pd=pd)
    gk = cg.key()                                  # 图键（= 布局身份）
    ik = identity_key(cg, side_ctx={"round": 12, "health": 30, "stamina": 5})

自检/单测：`train/test_s5253_layout_ir.py`（build_ir 投影）；图/身份面
：`train/test_s5460_complete_graph.py`（v4；S5.462 扩展）。
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from layout.item_data_csv import row_by_name

from .board_parse import assemble, parse_layout

SCHEMA_IR = "bpb.layout_ir.v3"

# 已退役（S5.462，旧键硬报错不兼容）：v3 两级签名（结构层 `ir_graph_v3` /
# 完备层 `identity_v3`）由 `sim.complete_graph` v4 图键取代（图=身份）。


class IRError(ValueError):
    """IR 输入面硬错误（面长度/三态/宝石名/环 pd 一致性——不静默）。"""


def _is_chess(spec: Any) -> bool:
    """Chess 系列判定（family 同口径：item_types 含 "Chess Piece"）。"""
    types = getattr(spec, "item_types", ()) or ()
    return "Chess Piece" in types


def _n_lightning(p: Any) -> int:
    """闪电格数（tile 11；S5.276 O2，与 `layout.row_geom.LIGHTNING_CELLS` 同源）。"""
    try:
        from layout.row_geom import LIGHTNING_CELLS
        return len(LIGHTNING_CELLS.get(int(p.gid), ()))
    except Exception:  # noqa: BLE001
        return 0


def _charge_paths(spec: Any) -> list:
    """装配期 charge 轨迹（旋转后相对路径；无 → 空）。"""
    d = getattr(spec, "desc_named", None)
    if not isinstance(d, dict):
        return []
    paths = d.get("charge_paths") or []
    return [list(map(lambda c: [int(c[0]), int(c[1])], path))
            for path in paths]


def _piece_color(name: str, spec: Any) -> int | None:
    """ChessPiece.PieceColor（White=1 / Black=0；非棋子 → None）。

    棋子 12 件 CSV name 全为 "White|Black <Role>"（gid 313-324），
    棋色 = 名字前缀（`ChessPiece.gd:13-16`；sim 侧 families 类常量同源）。
    """
    if not _is_chess(spec):
        return None
    if str(name).startswith("White "):
        return 1
    if str(name).startswith("Black "):
        return 0
    return None


def _is_gem_identifier(identifier: str) -> bool:
    """CSV `type == "Gem"`（34 件；`run_engine._is_gem_identifier` 同口径）。"""
    row = row_by_name(identifier)
    return row is not None and row.get("type") == "Gem"


# ---------------------------------------------------------------------------
# 面规范化（三态语义与 sim.scoring_table.normalize_sockets/normalize_pd 同构；
# 本模块保持轻依赖（不引 scoring_table/combat），由单测做跨实现一致性核对）
# ---------------------------------------------------------------------------

def normalize_sockets(sockets: Sequence[Any] | None, n_items: int, *,
                      where: str = "") -> list[list[str]] | None:
    """socket 宝石面规范化：None=未记录；序列=逐件宝石名列表（长度必须对齐）。"""
    if sockets is None:
        return None
    if isinstance(sockets, (str, bytes)) or not isinstance(sockets,
                                                         (list, tuple)):
        raise IRError("sockets 须为序列或 None（得到 %s）%s"
                      % (type(sockets).__name__, where))
    seq = list(sockets)
    if len(seq) != int(n_items):
        raise IRError("sockets 长度 %d ≠ rows %d（逐项对齐口径，不静默截断）%s"
                      % (len(seq), int(n_items), where))
    out: list[list[str]] = []
    for k, entry in enumerate(seq):
        if entry is None:
            raise IRError("sockets[%d] 为 None（逐件未记录不可判定）——"
                          "整面未记录请传 `sockets=None`%s" % (k, where))
        if isinstance(entry, (str, bytes)) or not isinstance(entry,
                                                              (list, tuple)):
            raise IRError("sockets[%d] 须为宝石名列表或空表（得到 %r）%s"
                          % (k, entry, where))
        names: list[str] = []
        for g in entry:
            if not isinstance(g, str) or not g:
                raise IRError("sockets[%d] 宝石名非法（须非空字符串）: %r%s"
                              % (k, g, where))
            names.append(str(g))
        out.append(names)
    return out


def normalize_pd(pd: Sequence[Any] | None, n_items: int, *,
                 where: str = "") -> list[str | None] | None:
    """pd 持久位面规范化：None=整面未记录；序列=逐件 str|None。"""
    if pd is None:
        return None
    if isinstance(pd, (str, bytes)) or not isinstance(pd, (list, tuple)):
        raise IRError("pd 须为序列或 None（得到 %s）%s"
                      % (type(pd).__name__, where))
    seq = list(pd)
    if len(seq) != int(n_items):
        raise IRError("pd 长度 %d ≠ rows %d（逐项对齐口径，不静默截断）%s"
                      % (len(seq), int(n_items), where))
    out: list[str | None] = []
    for k, entry in enumerate(seq):
        if entry is None:
            out.append(None)
            continue
        if not isinstance(entry, str) or not entry:
            raise IRError("pd[%d] 须为非空字符串或 None（得到 %r）%s"
                          "（整面未记录请传 `pd=None`）" % (k, entry, where))
        out.append(str(entry))
    return out


def _check_pd_items(names: Sequence[str], specs: Sequence[Any],
                    face: Sequence[str | None] | None) -> None:
    """pd 面 ↔ 物品面一致性（环必须带 pd / 非环不得带；同 S5.453 硬校验）。"""
    if face is None:
        return
    for k, (name, spec) in enumerate(zip(names, specs)):
        n_eff = int(getattr(spec, "desc_named", {}).get("effects") or 0)
        has = face[k] is not None
        if n_eff > 0 and not has:
            raise IRError("pd[%d]：%s 为 PD 物（effects=%d）但缺 pd——已记录面"
                          "下环必须携带持久位（S5.324 创建点定型）"
                          % (k, name, n_eff))
        if n_eff <= 0 and has:
            raise IRError("pd[%d]：%s 非 PD 物却携带 pd=%r（vanilla 仅 "
                          "MagicRing 族有持久位——数据面异常）"
                          % (k, name, face[k]))


# ---------------------------------------------------------------------------
# 装配辅助（卡链）
# ---------------------------------------------------------------------------

def _card_chain(placements: list[Any]) -> dict[str, Any] | None:
    """卡链走链（`combat_prepare.card_chain_walk` 唯一实现）→ 实例属性面。

    返回 {"positions": {i: (deck_i, pos)}, "deck_i": int, "order": [i,...]}；
    无甲板 → {"positions": {}, "deck_i": None, "order": []}；
    实现不可用（import 失败）→ None（meta.faces.card_chain="unavailable"，
    不静默——identity 面随之区分）。
    """
    try:
        from .combat_prepare import card_chain_walk
    except Exception:                                            # noqa: BLE001
        return None
    deck_i, order = card_chain_walk(placements,
                                    lambda i: placements[i].stars)
    if deck_i is None:
        return {"positions": {}, "deck_i": None, "order": []}
    return {"positions": {i: (deck_i, p) for p, i in enumerate(order)},
            "deck_i": int(deck_i), "order": [int(i) for i in order]}


# ---------------------------------------------------------------------------
# 图构造
# ---------------------------------------------------------------------------

def build_ir(rows: Sequence[Sequence[int]], *,
             sockets: Sequence[Any] | None = None,
             pd: Sequence[Any] | None = None) -> dict[str, Any]:
    """布局行 → IR v3 关系图（纯投影：只读装配产物，无副作用）。

    `sockets`/`pd` 三态与逐项对齐口径见模块 docstring（None=未记录）。
    `parse_layout` 宽容模式（problems 入 meta；不因历史脏行硬错——与 v1
    既有行为一致）；面长度/类型/环 pd 一致性则硬报错。
    """
    rows_n = len(list(rows))
    sock_face = normalize_sockets(sockets, rows_n, where="（build_ir）")
    pd_face = normalize_pd(pd, rows_n, where="（build_ir）")

    placed, problems = parse_layout([list(r) for r in rows])
    build = assemble(placed)
    # 电荷轨迹（装配期静电化：`combat_prepare._attach_charge_specs` 把旋转后的
    # 相对路径写入 spec.desc_named；L1 已核验战斗内无几何）。防御式：import/
    # 写入失败不阻断 IR（无电荷物集为常态）。
    try:
        from .combat_prepare import _attach_charge_specs
        _attach_charge_specs(build.items, placed, 0)
    except Exception:  # noqa: BLE001 —— 无电荷物/单测环境不阻断
        pass
    chain = _card_chain(placed)

    specs = []
    for entry in build.items:
        specs.append(entry[1] if isinstance(entry, tuple) else entry)
    _check_pd_items([str(p.identifier) for p in placed], specs, pd_face)

    nodes: list[dict[str, Any]] = []
    charges: list[dict[str, Any]] = []
    for i, (p, spec) in enumerate(zip(placed, specs)):
        is_gem = _is_gem_identifier(str(p.identifier))
        ch = (chain or {}).get("positions", {}).get(i)
        node = {
            "i": i,
            "kind": "gem" if is_gem else "item",
            "name": str(p.identifier),
            "gid": int(p.gid),
            "is_bag": bool(p.is_bag),
            "is_gem": bool(is_gem),
            "gem_state": ("inventory" if is_gem else None),
            "occ": len(p.occ),
            "n_stars": len(p.stars),
            "n_stars_secondary": len(p.stars_secondary),
            "n_stars_tertiary": len(p.stars_tertiary),
            "n_stars_lightning": _n_lightning(p),
            "star_activation": int(spec.star_activation),
            "n_affected": len(spec.affected or ()),
            "n_affected_secondary": len(spec.affected_secondary or ()),
            "n_affected_tertiary": len(spec.affected_tertiary or ()),
            "empty_affected_cells": int(spec.empty_affected_cells),
            "empty_affected_cells_secondary":
                int(spec.empty_affected_cells_secondary or 0),
            "face_direction": int(spec.face_direction),
            "charge_paths": _charge_paths(spec),
            "dynamic_geometry": bool(_is_chess(spec)),
            # v3：几何面（绝对坐标；结构签名不含）
            "tl": [int(p.x), int(p.y)],
            "occ_cells": [[int(c[0]), int(c[1])] for c in p.occ],
            "stars_cells": [[int(c[0]), int(c[1])] for c in p.stars],
            # v3：装配 spec 面——受影响名单=**物品槽位**（装配序下标；S5.682
            # 实例集口径，旧名字集已删；与 `get_affected_items` 匹配键同源）
            "affected": [int(x) for x in (spec.affected or ())],
            "affected_secondary": [int(x) for x in
                                   (spec.affected_secondary or ())],
            "affected_tertiary": [int(x) for x in
                                  (spec.affected_tertiary or ())],
            # v3：实例属性（完备层）
            "pd": (pd_face[i] if pd_face is not None else None),
            "deck": (int(chain["deck_i"]) if ch else
                     (int(chain["deck_i"]) if (chain and chain["deck_i"]
                                               is not None
                                               and _is_card(str(p.identifier)))
                      else None)),
            "chain_position": (int(ch[1]) if ch else -1),
            "chain_order": (list(chain["order"])
                            if (chain and i == chain["deck_i"]) else []),
            "piece_color": _piece_color(str(p.identifier), spec),
            "socket_gems": ([str(g) for g in sock_face[i]]
                            if sock_face is not None else []),
        }
        nodes.append(node)
        if node["charge_paths"]:
            charges.append({"i": i, "paths": node["charge_paths"]})

    # ---- socket 宝石节点（宿主子级、不占格；embedded 边） ----
    n_socket_gems = 0
    embedded: list[dict[str, Any]] = []
    if sock_face is not None:
        for i, host in enumerate(nodes[:len(placed)]):
            for k, gname in enumerate(sock_face[i]):
                if row_by_name(gname) is None:
                    raise IRError("sockets[%d][%d] 未知宝石名 %r（CSV 无此 "
                                  "identifier）" % (i, k, gname))
                gi = len(nodes)
                mode = ("weapon" if (specs[i].types or ()) else "armor")
                nodes.append({
                    "i": gi, "kind": "gem", "gem_state": "socket",
                    "name": str(gname), "gid": int(row_by_name(gname)["id"]),
                    "is_bag": False, "is_gem": True,
                    "host": i, "socket_index": k, "gem_mode": mode,
                    "occ": 0, "n_stars": 0, "n_stars_secondary": 0,
                    "n_stars_tertiary": 0, "n_stars_lightning": 0,
                    "star_activation": 0, "n_affected": 0,
                    "n_affected_secondary": 0, "n_affected_tertiary": 0,
                    "empty_affected_cells": 0,
                    "empty_affected_cells_secondary": 0,
                    "face_direction": 0, "charge_paths": [],
                    "dynamic_geometry": False,
                    "tl": None, "occ_cells": [], "stars_cells": [],
                    "affected": [], "affected_secondary": [],
                    "affected_tertiary": [],
                    "pd": None, "deck": None, "chain_position": -1,
                    "chain_order": [], "piece_color": None,
                    "socket_gems": [],
                })
                embedded.append({
                    "src": i, "dst": gi, "src_name": nodes[i]["name"],
                    "dst_name": str(gname), "kind": "embedded",
                    "socket_index": k, "gem_mode": mode, "count": 1,
                })
                n_socket_gems += 1

    edges: list[dict[str, Any]] = []
    for i, spec in enumerate(specs):
        for kind, slots in (("primary", spec.affected or ()),
                            ("secondary", spec.affected_secondary or ()),
                            ("tertiary", spec.affected_tertiary or ())):
            for slot in slots:
                j = int(slot)
                if j == i or not (0 <= j < len(placed)):
                    continue
                edges.append({
                    "src": i, "dst": j,
                    "src_name": str(placed[i].identifier),
                    "dst_name": str(placed[j].identifier),
                    "kind": kind, "count": 1,
                })
        # S5.276 O2：lightning 边（装配期反查表；count = 多重数）
        _aff = (spec.desc_named.get("lightning_affects")
                if isinstance(getattr(spec, "desc_named", None), dict) else None) or ()
        for cid, cnt in _aff:
            j = int(cid)
            if j == i or not (0 <= j < len(placed)):
                continue
            edges.append({
                "src": i, "dst": j,
                "src_name": str(placed[i].identifier),
                "dst_name": str(placed[j].identifier),
                "kind": "lightning", "count": int(cnt),
            })
    # S5.458：背包类物品 → 内容物（getItemsInside = getItemsInCells(occupiedCells)；
    # sim 消费序 = placements 序，`combat._bind_bag_contents` 同口径）
    for i, p in enumerate(placed):
        if not p.is_bag:
            continue
        bag_cells = set(p.occ)
        for j, other in enumerate(placed):
            if j == i or other.is_bag:
                continue
            shared = len(bag_cells & set(other.occ))
            if not shared:
                continue
            edges.append({
                "src": i, "dst": j, "src_name": str(p.identifier),
                "dst_name": str(other.identifier), "kind": "contains",
                "shared": int(shared), "count": 1,
            })
    edges.extend(embedded)

    # 相邻（非背包类物品实体格曼哈顿 1；同 assemble 的 bag/物品两层语义）
    cell_item: dict[tuple[int, int], int] = {}
    for i, p in enumerate(placed):
        if p.is_bag:
            continue
        for cell in p.occ:
            cell_item[cell] = i
    seen: set = set()
    adjacency: list[list[int]] = []
    for cell, i in cell_item.items():
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            j = cell_item.get((cell[0] + dr, cell[1] + dc))
            if j is None or j == i:
                continue
            key = (i, j) if i < j else (j, i)
            if key in seen:
                continue
            seen.add(key)
            adjacency.append([key[0], key[1]])
    adjacency.sort()
    dynamic = sorted({n["name"] for n in nodes if n["dynamic_geometry"]})
    return {
        "schema": SCHEMA_IR,
        "nodes": nodes,
        "edges": edges,
        "adjacency": adjacency,
        "charges": charges,
        "meta": {
            "n_items": int(build.meta["n_items"]),
            "n_bag": int(build.meta["n_bag"]),
            "n_affected_star": int(build.meta["n_affected_star"]),
            "problems": [str(x) for x in problems],
            "dynamic_channels": ["chess"] if dynamic else [],
            "dynamic_nodes": dynamic,
            "geometry_role": "assembly_time_only",
            "n_gems_socket": int(n_socket_gems),
            "faces": {
                "sockets": ("unrecorded" if sock_face is None
                            else "recorded"),
                "pd": ("unrecorded" if pd_face is None else "recorded"),
                "card_chain": ("unavailable" if chain is None
                               else "computed"),
            },
        },
    }


def _is_card(identifier: str) -> bool:
    """卡（Card 族）：families.types_of 口径（CSV extraTypes 含 "Card"）。"""
    try:
        from .crafting import types_of
        return "Card" in types_of(identifier)
    except Exception:                                            # noqa: BLE001
        return False


