#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S5.462 完备关系图 v4：**图 = 身份**（无坐标完备关系图 + 序规范化）。

用户 2026-09-21 裁决（方案 B；S5.460 PoC 判据全过 → GO）：同一张图只由
seed 决定战斗——把序类变量全部固定为**图内规范函数**；图**不含几何坐标**。

**身份定义（v4）**：`identity = graph_key`（同构不变）`+ side_ctx`
（回合/HP/耐力，逐侧）。

* `graph_key(cg)`：节点/边多重集（端点以 WL 颜色类描述）+ 计数属性 +
  面状态（sockets/pd 记录与否）+ 全局计数 → sha1（`SCHEMA`）；
* `side_ctx`：图外的逐侧战斗上下文（`round/health/stamina`）——同图不同
  回合/血量=不同身份（`identity_key(cg, side_ctx=...)`，`SCHEMA_IDENTITY`）；
* **序**：行序 / 受影响名单序 / 背包类物品内容序一律由 `canonical_item_order(graph)`
  导出——它是序的**唯一来源**（同图 ⇒ 同序；调用方不得再传外部序）。

图词汇（用户已批准）：

* **节点 = 物品**（含 socket 宝石两态节点）；
* **边 = 引擎实际读取的全部关系**：效果边（primary/secondary/tertiary）、
  lightning（tile 11 命中）、contains（背包类物品→内容物）、embedded（宿主→socket
  宝石）、card_chain（卡链走链结果）、charge_step（充能路径逐步命中）；
* **需要计数的用边/节点属性**（如：背包类物品内 Fire 数=2、shared=交集格数、
  star_activation=占据他人星孔格数、empty_affected_cells=星孔背包类物品空格数）；
* **Chess 动态几何 = 唯一硬例外**（战斗期在动，无法静态化为图函数）：
  初始棋位以棋盘相对坐标属性编码（`chess_*` 面，用户已批准）。

本模块是 `board_parse`（几何装配）的**无坐标投影**与**反向重建器**：
投影只读（不改战斗机制语义），重建器给出「图 → 引擎输入等价物」——
完备性由构造保证（同图 ⇒ 输入逐位一致 ⇔ 引擎读取面全覆盖；S5.460 §二
判据 1930/1930 + 假合并 0 + 置换 0 失败 + 行为对拍 36/36）。

与 S5.458 `layout_ir` v3 的关系（v4 起 v3 签名已退役）
------------------------------------------------
v3 的两级签名（`ir_graph_v3`/`ir_graph_v3_key` 结构层 + `identity_v3`
完备层）**已整体退役**（S5.462）：完备层含平移归一几何面与外部 `item_order`
入参（真机放置史不可从图导出）；v3 效果边按 `name2i`（同名保留下标）只连
同名实例之一（S5.460 §4.3-2 量化：缺边 40.6%/54.2%/52.0%）。本模块（v4）：

* **删除几何面**：`tl/occ_cells/stars_rel` 等一律不入图；几何对引擎的
  影响全部改写为图内关系/计数（见下 K 表）；完备图**同构不变**（平移/
  行序置换同键）；
* **效果边 = 星主 → 命中星格的实例**（S5.682：`spec.affected` = 物品
  槽位集，引擎 `get_affected_items` 按实例槽位匹配，item.py:1491-1523）
  ——修复 v3 缺边；同名多件各自独立（旧「按名匹配同侧全部实例」口径已删）；
* **序 = 图内规范函数**：行序 / 受影响名单序 / 背包类物品内容序 一律改由
  `canonical_item_order(graph)` 导出（WL 精化 + 个体化精化），不再需要
  `item_order` 外部入参；
* **可复用**：面三态规范化（sockets/pd）、`parse_layout+assemble` 投影源、
  charge/lightning/card 的装配期静态化（`combat_prepare._attach_*`）全部沿用。

旧键策略（硬报错，不兼容回落）
------------------------------------------------
v3 键（`bpb.layout_ir.identity.v3` / `bpb.layout_ir.graph.v3`）与 v4 键
互不兼容：`lineups.jsonl` 的 `ir_key`、互打产物 `instances.jsonl` 的 `ir`、
IR 缓存 `ir_rows_*.npz` 均在加载侧按版本戳硬报错（见 `sim.fightlib`
`Library.reload`、`sim.matchup_ir.load_ir`、`eval.ir_features` 缓存 schema）；
消费方一律重算，禁止静默混用旧键。

残余登记（不修，S5.460 §4.3-4）
------------------------------------------------
Chess 动态几何 = 唯一硬例外（战斗期在动）：初始棋位以棋盘相对坐标属性
编码（`chess_*` 面，用户已批准）。**重叠布局下 charge/card 的 cell→物品
映射行序相关**（sim 装配面 `charge_cell_map`/`card_chain_walk` 的 `by_cell`
为后写胜）——属引擎语义，canonical 化无法消除（真机装配保证物品层互斥），
v4 登记而非修复（单测夹具按互不重叠区域规避）。

投影（引擎读取面 → 图元素）核销表（K1..K16；行号=vanilla 源码）
------------------------------------------------
| # | 引擎读取面 | 消费点（sim / vanilla） | 图元素 |
|---|-----------|------------------------|--------|
| K1 | 物品身份/类别/数值 | `ItemSpec`（catalog） | 节点属性 name/gid/kind/is_bag/can_activate |
| K2 | 占格数 occ | `_bind_bag_contents` 交集、charge 反查 | 节点属性 occ_count（+ contains 边 shared） |
| K3 | 星格命中名单（主/次/三） | `spec.affected`（Item.gd:1155-1195） | 边 primary/secondary/tertiary（src=星主 → 每个**命中槽位**实例） |
| K4 | 星位激活计数 | `spec.star_activation`（Item.gd:999/1756） | 节点属性 star_activation |
| K5 | 星孔背包类物品空格数 | `spec.empty_affected_cells`（families 空格族） | 节点属性 empty_affected_cells(_secondary) |
| K6 | 朝向 | `spec.face_direction`（SpinToWin 族） | 节点属性 face_direction |
| K7 | 背包类物品内容绑定+序 | `Bag.getItemsInside` / `_bind_bag_contents` | 边 contains（序=canonical；几何序变体见 `order_mode`） |
| K8 | socket 宝石两态 | `Gem.getGemMode`（Gem.gd:78-88） | 节点 kind=gem/gem_state + 边 embedded + socket_index/gem_mode |
| K9 | 环持久位 | `ring_decode_pd`（MagicRing.gd:258-291） | 节点属性 pd |
| K10 | 卡链走链 | `Card.getNextCard`（Card.gd:63-67） | 边 card_chain（甲板→链上卡）+ 节点属性 chain_position |
| K11 | 充能路径逐步命中 | `ElectricalCharge._enter` → `charge_item_at`（Item.gd:5131-5168） | 边 charge_step（发射器→命中节点，path/step）+ 节点属性 charge_path_lengths |
| K12 | 闪电格命中 | `lightning_affects`（Item.gd:1152-1159） | 边 lightning（count=命中格数） |
| K13 | 棋子颜色 | `piece_color`（ChessPiece.gd:13-16） | 节点属性 piece_color |
| K14 | 棋子初始几何（硬例外） | `ChessPiece.prepare`（occupied_cells[0]/star_cells）；`ChessInventoryGeometry` | 节点属性 chess_cells/chess_move_cells（棋盘相对）+ meta.chess_domain{bag_cells,cell_items} |
| K15 | 回合/HP/耐力 | `SimSetup.health/stamina/round`（Game.gd:2780） | `side_ctx`（图外逐一携带；非布局面） |
| K16 | 相邻关系（非引擎读取） | eval 特征/G0 面 | 派生视图 `adjacency`（可选，不入规范形） |

序规范化
------------------------------------------------
`canonical_item_order(graph)`：节点规范序 = 自键（K1-K6/K8-K14 中不含引用
的字段）→ WL 精化（8 轮，多重集规范哈希）→ 残余 tie 组用个体化-精化（IR）
搜索最小标号。行序/受影响边序/背包类物品内容序全部由该序导出（同图 ⇒ 同序）。
真对称节点（IR 后仍同色）组内序取搜索顺序（内部 id 升序）——组内节点结构
完全等价时任意序行为等价（S5.460 单测 T8 自同构置换实证）。

身份（v4）
------------------------------------------------
* `graph_key(cg)` 同构不变（见上）；
* `side_context(round_no=, health=, stamina=)` 规范化逐侧战斗上下文；
* `identity_key(cg_or_rows, *, sockets/pd, side_ctx)` = sha1(schema +
  图键 + side_ctx)；`identity_payload(...)` 给出可读载荷。

用法：
    from sim.complete_graph import build_complete_graph, rebuild_setup
    cg = build_complete_graph(rows, sockets=socks, pd=pd)
    rb = rebuild_setup(cg)          # → RebuiltSide（items + binds）
    order = cg.canonical_order()    # 图内规范序（节点内部 id 列表）

    from sim.complete_graph import canonical_layout
    cl = canonical_layout(rows, sockets=socks, pd=pd)   # 生产接线：行/面重排
    # cl.rows/cl.sockets/cl.pd = 规范序平行列表；cl.perm[k] = 输出第 k 行
    # 对应的输入行下标（外部索引显式映射，禁静默漂移）
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from layout.item_data_csv import row_by_id, row_by_name
from layout.row_geom import LIGHTNING_CELLS

from .board_parse import (assemble, charge_cell_map,
                          parse_layout, _resolve_class)
from .catalog import item_spec
from .layout_ir import IRError, normalize_pd, normalize_sockets

SCHEMA = "bpb.complete_graph.v4"
SCHEMA_SIDE = "bpb.complete_graph.side.v4"
SCHEMA_IDENTITY = "bpb.complete_graph.identity.v4"

_EFFECT_KINDS = ("primary", "secondary", "tertiary")
_GRAPH_KINDS = ("primary", "secondary", "tertiary", "lightning", "contains",
                "embedded", "charge_step", "card_chain")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _is_chess(spec: Any) -> bool:
    types = getattr(spec, "item_types", ()) or ()
    return "Chess Piece" in types


def _is_bag_identifier(identifier: str) -> bool:
    row = row_by_name(identifier)
    return row is not None and row.get("type") == "Bag"


def _is_gem_identifier(identifier: str) -> bool:
    row = row_by_name(identifier)
    return row is not None and row.get("type") == "Gem"


def _piece_color(name: str, spec: Any) -> int | None:
    if not _is_chess(spec):
        return None
    if str(name).startswith("White "):
        return 1
    if str(name).startswith("Black "):
        return 0
    return None


def _can_activate(identifier: str) -> bool:
    row = row_by_name(identifier)
    if row is None:
        return True
    return (row.get("canActivate") or "").strip().lower() not in ("no",
                                                                  "false")


def _h(*parts: Any) -> str:
    blob = json.dumps(parts, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 图构建
# ---------------------------------------------------------------------------

@dataclass
class CompleteGraph:
    """完备图 + 投影来源（provenance 不属于图语义，仅供对拍/调试）。"""

    graph: dict[str, Any]
    provenance: dict[str, Any] = field(default_factory=dict)
    _order: list[int] | None = field(default=None, repr=False)

    # ---- 图语义面 ----
    @property
    def nodes(self) -> list[dict[str, Any]]:
        return self.graph["nodes"]

    @property
    def edges(self) -> list[dict[str, Any]]:
        return self.graph["edges"]

    def canonical_order(self) -> list[int]:
        """图内规范序（节点内部 id 的排列；确定性、与输入行序无关）。"""
        if self._order is None:
            self._order = canonical_item_order(self.graph)
        return list(self._order)

    def canonical_form(self) -> dict[str, Any]:
        """规范形（同构不变；剔除内部 id/输入序依赖）——图相等判据。"""
        return canonical_form(self.graph)

    def key(self) -> str:
        """图同构不变键 sha1（同图同键；真对称组交换不变）。"""
        return graph_key(self.graph)

    def adjacency(self) -> list[list[int]]:
        """相邻关系派生视图（K16）：非背包类物品实体格曼哈顿 1 相邻对。

        非引擎读取面、**不入规范形/图键**（`canonical_form`/`graph_invariant`
        不含本量）——仅供 eval 特征（G0 面）复用；socket 宝石不占格、不入。
        """
        return [list(e) for e in (self.provenance.get("adjacency") or [])]


# ---------------------------------------------------------------------------
# 规范序重排（生产接线点，S5.464）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CanonicalLayout:
    """布局按图内规范序重排的产物（`canonical_layout` 返回值）。

    - `rows`：规范序行（与输入行逐行同内容，仅换序）；
    - `sockets`/`pd`：随行重排的平行面（输入为 None 时保持 None）；
    - `perm[k]`：输出第 k 行 = 输入第 `perm[k]` 行——**外部索引显式映射**
      （消融掩码/edge_lab src_idx/`index_map` 等按此换算，禁静默漂移）。
    """

    rows: list[list[int]]
    sockets: list | None
    pd: list | None
    perm: list[int]


def _face_cache_key(face: Any) -> Any:
    """面缓存键（sockets: list|None 序列 / pd: str|None 序列）。"""
    if face is None:
        return None
    return tuple(tuple(v) if isinstance(v, (list, tuple)) else v for v in face)


_PERM_CACHE: dict[tuple, list[int]] = {}
_PERM_CACHE_MAX = 8192


def canonical_layout(rows: Sequence[Sequence[int]], *,
                     sockets: Sequence[Any] | None = None,
                     pd: Sequence[Any] | None = None) -> CanonicalLayout:
    """布局行（+面）→ 图内规范序重排（行序/背包类物品内容序/受影响名单序的单一来源）。

    S5.464 生产接线点：同一张图（v4 同构身份）无论以何表示（行序置换/
    平移/等价布局）进入战斗，装配的预洗牌物品序 = `canonical_item_order`
    ——战斗差异只由 seed 决定。各 `build_side` 调用面统一经本助手，禁止
    各自排序。

    硬约束（不静默）：
      - 逐行对应：某行 parse 被剔（gid 无几何/rot 非法）⇒ 行数与装配数
        不符 ⇒ `IRError`（外部索引映射会漂移，调用方须先处置）；
      - 面长度逐项对齐（`normalize_sockets`/`normalize_pd` 同口径）；
      - socket 宝石节点不对应行（随宿主参与规范化，但不入 `perm`）。

    缓存：按（行内容 + 两面）缓存 `perm`（LRU 简化=表满整清）。
    """
    rows_l = [list(r) for r in rows]
    n = len(rows_l)
    key = (tuple(tuple(r) for r in rows_l), _face_cache_key(sockets),
           _face_cache_key(pd))
    perm = _PERM_CACHE.get(key)
    if perm is None:
        placed, problems = parse_layout(rows_l)
        if len(placed) != n:
            raise IRError(
                "canonical_layout：布局 parse 剔行（%d 行 → %d 装配）——"
                "规范序重排要求逐行对应，禁止静默漂移：%s"
                % (n, len(placed), (problems or ["?"])[:1]))
        cg = build_complete_graph(rows_l, sockets=sockets, pd=pd)
        order = cg.canonical_order()
        perm = [i for i in order
                if cg.graph["nodes"][i]["gem_state"] != "socket"]
        if len(perm) != n:
            raise IRError("canonical_layout：规范序物品节点数 %d ≠ 行数 %d"
                          % (len(perm), n))
        if len(_PERM_CACHE) >= _PERM_CACHE_MAX:
            _PERM_CACHE.clear()
        _PERM_CACHE[key] = perm
    return CanonicalLayout(
        rows=[rows_l[i] for i in perm],
        sockets=(None if sockets is None else [sockets[i] for i in perm]),
        pd=(None if pd is None else [pd[i] for i in perm]),
        perm=list(perm),
    )


def _charge_tracks(spec: Any, placed: list[Any], idx: int,
                   cell_map: dict[tuple[int, int], int]
                   ) -> list[list[int]]:
    """充能路径 → 逐步命中节点 id 列表（-1=空；步 0=起点，永不进入）。"""
    d = getattr(spec, "desc_named", None)
    if not isinstance(d, dict):
        return []
    paths = d.get("charge_paths") or []
    origin = (int(placed[idx].x), int(placed[idx].y))
    tracks: list[list[int]] = []
    for path in paths:
        steps: list[int] = []
        for dx, dy in path:
            cid = cell_map.get((origin[0] + int(dx), origin[1] + int(dy)))
            steps.append(int(cid) if cid is not None else -1)
        tracks.append(steps)
    return tracks


def _lightning_targets(spec: Any) -> list[tuple[int, int]]:
    """lightning_affects（装配期静态化）→ [(节点 id, 命中格数)]。"""
    d = getattr(spec, "desc_named", None)
    aff = d.get("lightning_affects") if isinstance(d, dict) else None
    return [(int(cid), int(cnt)) for cid, cnt in (aff or ())]


def _card_chain_edges(specs: list[Any], n_items: int) -> tuple[list[dict],
                                                               dict[int, int]]:
    """卡链（装配期静态化 key 面）→ card_chain 边 + 链位置属性。

    甲板 `card_chain` = (key_i, key_j, ...) 有序键表；每卡的
    `card_chain_next` = 下一张键。key 形如 `cc{base + i}`——本模块按
    key → 节点下标反解（base=0 口径，`_attach_card_chain_specs(.., 0)`）。

    边 = **链的每一步**（甲板→首卡 rank 0，其后逐卡连接；S5.460 单测
    发现 1 卡链/甲板首步曾缺边 → 重建丢 `card_chain`，已修正）。
    """
    key2i: dict[str, int] = {}
    for i, spec in enumerate(specs[:n_items]):
        d = getattr(spec, "desc_named", None)
        k = d.get("card_key") if isinstance(d, dict) else None
        if isinstance(k, str):
            key2i[k] = i
    edges: list[dict] = []
    chain_pos: dict[int, int] = {}
    for i, spec in enumerate(specs[:n_items]):
        d = getattr(spec, "desc_named", None)
        if not isinstance(d, dict):
            continue
        chain = d.get("card_chain")
        if not chain:
            continue
        prev = i            # 链首步 = 甲板 → 首卡（rank 0）
        for pos, k in enumerate(chain):
            j = key2i.get(str(k))
            if j is None:
                prev = None     # 键缺失 = 断链（后续不再连）
                continue
            chain_pos[j] = pos
            if prev is not None:
                edges.append({"src": prev, "dst": j, "kind": "card_chain",
                              "rank": pos, "count": 1})
            prev = j
    return edges, chain_pos


def build_complete_graph(rows: Sequence[Sequence[int]], *,
                         sockets: Sequence[Any] | None = None,
                         pd: Sequence[Any] | None = None) -> CompleteGraph:
    """布局行 → 完备图（无坐标）。

    面三态与硬校验同 `sim.layout_ir`（None=整面未记录；序列=逐项对齐；
    不静默）。`parse_layout` 宽容模式：脏行入 `meta.problems`（不硬错）。
    """
    rows_l = [list(r) for r in rows]
    n_rows = len(rows_l)
    sock_face = normalize_sockets(sockets, n_rows, where="（complete_graph）")
    pd_face = normalize_pd(pd, n_rows, where="（complete_graph）")

    placed, problems = parse_layout(rows_l)
    build = assemble(placed)
    specs = [e[1] for e in build.items]
    n_items = len(placed)

    # 装配期静态化（唯一实现沿用 run_engine；base=0 口径）
    from .combat_prepare import (_attach_card_chain_specs, _attach_charge_specs,
                                 _attach_pd_specs)
    pd_list = [(pd_face[i] or "") if pd_face is not None else ""
               for i in range(n_items)]
    _attach_pd_specs(build.items, placed, pd_list)
    _attach_charge_specs(build.items, placed, 0)
    _attach_card_chain_specs(build.items, placed, 0)

    cell_map = charge_cell_map(placed, 0)

    # pd 面硬校验（同 layout_ir 口径：环必须带 pd、非环不得带）
    from .families import PD_RING_NAMES
    if pd_face is not None:
        for i, p in enumerate(placed):
            is_ring = str(p.identifier) in PD_RING_NAMES
            has = pd_face[i] is not None
            if is_ring and not has:
                raise IRError("pd[%d]：%s 为 PD 物但缺 pd（已记录面下环"
                              "必须携带持久位）" % (i, p.identifier))
            if (not is_ring) and has:
                raise IRError("pd[%d]：%s 非 PD 物却携带 pd=%r"
                              % (i, p.identifier, pd_face[i]))

    nodes: list[dict[str, Any]] = []
    for i, (p, spec) in enumerate(zip(placed, specs)):
        is_gem = _is_gem_identifier(str(p.identifier))
        node = {
            "id": i,
            "kind": "gem" if is_gem else "item",
            "gem_state": ("inventory" if is_gem else None),
            "name": str(p.identifier),
            "gid": int(p.gid),
            "is_bag": bool(p.is_bag),
            "can_activate": bool(_can_activate(str(p.identifier))),
            "occ_count": int(len(p.occ)),
            "n_stars": int(len(p.stars)),
            "n_stars_secondary": int(len(p.stars_secondary)),
            "n_stars_tertiary": int(len(p.stars_tertiary)),
            "n_stars_lightning": int(len(LIGHTNING_CELLS.get(int(p.gid), ()))),
            "star_activation": int(spec.star_activation),
            "empty_affected_cells": int(spec.empty_affected_cells),
            "empty_affected_cells_secondary":
                int(spec.empty_affected_cells_secondary or 0),
            "face_direction": int(spec.face_direction),
            "pd": (pd_face[i] if pd_face is not None else None),
            "piece_color": _piece_color(str(p.identifier), spec),
            "charge_path_lengths": [len(t) for t in
                                    _charge_tracks(spec, placed, i, cell_map)],
            "host": None,
            "socket_index": None,
            "gem_mode": None,
            "socket_gems": ([str(g) for g in sock_face[i]]
                            if sock_face is not None else []),
            "dynamic_geometry": bool(_is_chess(spec)),
            # chess 硬例外（棋盘相对坐标；非棋盘侧为空）
            "chess_cells": [], "chess_move_cells": [],
        }
        nodes.append(node)

    # 效果边（主/次/三）：星主 → **命中星格的实例**（S5.682：spec.affected
    # = 物品槽位集 = 引擎 get_affected_items 的匹配键，item.py:1491-1523；
    # 排除自身）
    edges: list[dict[str, Any]] = []
    for i, spec in enumerate(specs):
        for kind, slots in (("primary", spec.affected or ()),
                            ("secondary", spec.affected_secondary or ()),
                            ("tertiary", spec.affected_tertiary or ())):
            seen: set[int] = set()
            for slot in slots:
                j = int(slot)
                if j == i or j in seen or not (0 <= j < n_items):
                    continue
                seen.add(j)
                edges.append({"src": i, "dst": j, "kind": kind,
                              "count": 1})

    # 闪电边（tile 11 命中）
    for i, spec in enumerate(specs):
        for cid, cnt in _lightning_targets(spec):
            if cid == i or not (0 <= cid < n_items):
                continue
            edges.append({"src": i, "dst": int(cid), "kind": "lightning",
                          "count": int(cnt)})

    # 充能逐步命中边（path/step 属性保留时序；空步不入边、由
    # charge_path_lengths 保留路径长度）
    for i, spec in enumerate(specs):
        tracks = _charge_tracks(spec, placed, i, cell_map)
        for pi, steps in enumerate(tracks):
            for si, tgt in enumerate(steps):
                if tgt < 0 or tgt == i or tgt >= n_items:
                    continue
                edges.append({"src": i, "dst": int(tgt),
                              "kind": "charge_step", "path": pi,
                              "step": si, "count": 1})

    # 背包类物品 → 内容物（contains；shared=交集格数）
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
            edges.append({"src": i, "dst": j, "kind": "contains",
                          "shared": int(shared), "count": 1})

    # 卡链边（甲板→首卡→…；rank=链位）
    chain_edges, chain_pos = _card_chain_edges(specs, n_items)
    edges.extend(chain_edges)
    for i, node in enumerate(nodes):
        node["chain_position"] = int(chain_pos.get(i, -1))
        node["is_deck"] = bool(getattr(specs[i], "desc_named", {})
                               .get("card_chain"))

    # socket 宝石节点 + embedded 边
    n_socket = 0
    if sock_face is not None:
        for i in range(n_items):
            for k, gname in enumerate(sock_face[i]):
                if row_by_name(str(gname)) is None:
                    raise IRError("sockets[%d][%d] 未知宝石名 %r"
                                  % (i, k, gname))
                gi = len(nodes)
                mode = ("weapon" if (specs[i].types or ()) else "armor")
                nodes.append({
                    "id": gi, "kind": "gem", "gem_state": "socket",
                    "name": str(gname),
                    "gid": int(row_by_name(str(gname))["id"]),
                    "is_bag": False, "can_activate": True,
                    "occ_count": 0, "n_stars": 0, "n_stars_secondary": 0,
                    "n_stars_tertiary": 0, "n_stars_lightning": 0,
                    "star_activation": 0, "empty_affected_cells": 0,
                    "empty_affected_cells_secondary": 0, "face_direction": 0,
                    "pd": None, "piece_color": None,
                    "charge_path_lengths": [], "dynamic_geometry": False,
                    "host": i, "socket_index": int(k), "gem_mode": mode,
                    "socket_gems": [], "chess_cells": [],
                    "chess_move_cells": [], "chain_position": -1,
                    "is_deck": False,
                })
                edges.append({"src": i, "dst": gi, "kind": "embedded",
                              "socket_index": int(k), "gem_mode": mode,
                              "count": 1})
                n_socket += 1

    # ---- Chess 硬例外面（棋盘相对坐标）----
    chess_domain = None
    board_i = next((i for i, n in enumerate(nodes)
                    if n["kind"] == "item" and n["name"] == "Chess Board"),
                   None)
    if board_i is not None:
        ax = min(c[0] for c in placed[board_i].occ)
        ay = min(c[1] for c in placed[board_i].occ)
        bag_cells: set[tuple[int, int]] = set()
        for p in placed:
            if p.is_bag:
                bag_cells.update(p.occ)
        rel = lambda c: [int(c[0]) - ax, int(c[1]) - ay]  # noqa: E731
        cell_items = []
        for j, p in enumerate(placed):
            if p.is_bag:
                continue
            for c in p.occ:
                cell_items.append({"cell": rel(c), "node": j})
        chess_domain = {
            "board": board_i,
            "bag_cells": [rel(c) for c in sorted(bag_cells,
                                                 key=lambda c: (c[1], c[0]))],
            "cell_items": cell_items,
        }
        for i, p in enumerate(placed):
            if not nodes[i]["dynamic_geometry"]:
                continue
            occ = list(p.occ)
            origin = occ[0] if occ else (ax, ay)
            nodes[i]["chess_cells"] = [rel(c) for c in occ]
            nodes[i]["chess_move_cells"] = [
                [int(sx) - int(origin[0]), int(sy) - int(origin[1])]
                for sx, sy in p.stars]

    graph = {
        "schema": SCHEMA,
        "nodes": nodes,
        "edges": edges,
        "meta": {
            "n_items": int(n_items),
            "n_bags": int(sum(1 for p in placed if p.is_bag)),
            "n_socket_gems": int(n_socket),
            "problems": [str(x) for x in problems],
            "faces": {
                "sockets": ("unrecorded" if sock_face is None
                            else "recorded"),
                "pd": ("unrecorded" if pd_face is None else "recorded"),
            },
            "chess_domain": chess_domain,
            "dynamic_nodes": sorted({n["name"] for n in nodes
                                     if n["dynamic_geometry"]}),
        },
    }
    prov = {
        "src_index": {i: i for i in range(n_items)},
        "placements": placed,
        "baseline_items": build.items,
        "problems": list(problems),
        "adjacency": _adjacency_pairs(placed),
    }
    return CompleteGraph(graph=graph, provenance=prov)


def _adjacency_pairs(placed: Sequence[Any]) -> list[list[int]]:
    """非背包类物品实体格曼哈顿 1 相邻对（K16 派生视图；不入图语义）。"""
    cell_item: dict[tuple[int, int], int] = {}
    for i, p in enumerate(placed):
        if p.is_bag:
            continue
        for cell in p.occ:
            cell_item[cell] = i
    seen: set[tuple[int, int]] = set()
    out: list[list[int]] = []
    for cell, i in cell_item.items():
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            j = cell_item.get((cell[0] + dx, cell[1] + dy))
            if j is None or j == i:
                continue
            key = (i, j) if i < j else (j, i)
            if key in seen:
                continue
            seen.add(key)
            out.append([key[0], key[1]])
    out.sort()
    return out


# ---------------------------------------------------------------------------
# 序规范化：WL 精化 + 个体化-精化（IR）最小标号
# ---------------------------------------------------------------------------

_SELF_KEY_FIELDS = (
    "kind", "gem_state", "name", "gid", "is_bag", "can_activate",
    "occ_count", "n_stars", "n_stars_secondary", "n_stars_tertiary",
    "n_stars_lightning", "star_activation", "empty_affected_cells",
    "empty_affected_cells_secondary", "face_direction", "pd", "piece_color",
    "socket_index", "gem_mode", "chain_position", "is_deck",
    "dynamic_geometry", "charge_path_lengths", "chess_cells",
    "chess_move_cells",
)


def node_self_key(node: dict[str, Any]) -> tuple:
    """节点自键（只含自身语义；不含内部 id / 邻域引用 / socket_gems 名单）。"""
    return tuple(node.get(f) if not isinstance(node.get(f), list)
                 else tuple(tuple(x) if isinstance(x, list) else x
                            for x in node.get(f))
                 for f in _SELF_KEY_FIELDS)


def _edge_incidence(edges: Sequence[dict], n: int) -> list[list[tuple]]:
    """邻接表：每项 [(kind, dir, other, 边附加属性)]（dir: 0=出 1=入）。"""
    inc: list[list[tuple]] = [[] for _ in range(n)]
    for e in edges:
        extra = tuple(sorted((k, v) for k, v in e.items()
                             if k not in ("src", "dst", "kind")))
        inc[e["src"]].append((e["kind"], 0, e["dst"], extra))
        inc[e["dst"]].append((e["kind"], 1, e["src"], extra))
    return inc


def _wl_refine(keys: Sequence[tuple], inc: list[list[tuple]],
               rounds: int = 8) -> list[str]:
    """WL 颜色精化（多重集规范哈希；与节点/边列表序无关）。"""
    colors = [_h("self", k) for k in keys]
    for _ in range(rounds):
        new = []
        for i in range(len(keys)):
            neigh = []
            for kind, dirn, other, extra in inc[i]:
                neigh.append((kind, dirn, colors[other], extra))
            neigh.sort(key=lambda t: json.dumps(t, sort_keys=True,
                                                separators=(",", ":"),
                                                default=str))
            new.append(_h("wl", colors[i], neigh))
        if len(set(new)) == len(set(colors)):
            # 分区不再精化即停（颜色集合大小相同 ⇒ 分区稳定）
            colors = new
            break
        colors = new
    return colors


def _partition_sig(colors: Sequence[str], keys: Sequence[tuple]) -> str:
    """分区的规范签名（只依赖分区结构与自键，不依赖内部序）。"""
    groups: dict[str, list[tuple]] = {}
    for c, k in zip(colors, keys):
        groups.setdefault(c, []).append(k)
    return json.dumps(sorted((c, sorted(ks, key=str)) for c, ks in
                             groups.items()),
                      sort_keys=True, separators=(",", ":"), default=str)


def canonical_item_order(graph: dict[str, Any]) -> list[int]:
    """图内规范序（节点内部 id 排列）：行序/边序的统一导出函数。

    算法：自键 → WL 精化 → 残余 tie 组用**个体化-精化（IR）**搜索最小标号
    （叶子标号 = 个体化路径 + 最终分区签名）。真对称节点（IR 后仍同色）
    的组内序取搜索顺序（内部 id 升序）——组内节点结构完全等价时任意序
    行为等价（单测 T8 以自同构置换实证）。
    """
    nodes = graph["nodes"]
    n = len(nodes)
    keys = [node_self_key(x) for x in nodes]
    inc = _edge_incidence(graph["edges"], n)

    colors0 = _wl_refine(keys, inc)

    best: tuple | None = None
    best_colors: list[str] | None = None

    def leaf_label(path: tuple, colors: list[str]) -> tuple:
        return (path, _partition_sig(colors, keys))

    # 搜索栈：元素 (colors, path)；path 每步 = (组签名, 所选节点)
    stack: list[tuple[list[str], tuple]] = [(colors0, ())]
    guard = 0
    while stack:
        guard += 1
        if guard > 20000:  # 防御：搜索预算（正常图远低于此）
            break
        colors, path = stack.pop()
        groups: dict[str, list[int]] = {}
        for i, c in enumerate(colors):
            groups.setdefault(c, []).append(i)
        ties = sorted((c, g) for c, g in groups.items() if len(g) > 1)
        if not ties:
            lab = leaf_label(path, colors)
            if best is None or lab < best:
                best = lab
                best_colors = list(colors)
            continue
        c, g = ties[0]
        # 个体化：组内每个候选各试一次（路径标号取最小 ⇒ 需要全部展开）；
        # 标号不含内部 id（用自键/WL 颜色代替）——同构不变性所需
        for v in g:
            new_colors = list(colors)
            new_colors[v] = _h("ind", c, keys[v])
            new_colors = _wl_refine_explicit(new_colors, keys, inc)
            step = (_partition_sig(colors, keys), keys[v], colors[v])
            stack.append((new_colors, path + (step,)))
    if best_colors is None:
        best_colors = colors0
    # 由最终颜色排序（同色组内按自键——真对称组保持内部 id 序，结构等价）
    order = sorted(range(n),
                   key=lambda i: (best_colors[i], str(keys[i])))
    # 稳定性说明：真对称（IR 后仍同色）组内序无法由结构区分，任意序
    # 行为等价（单测 T8 自同构置换实证）；非对称组已被 IR 分离。
    return order


def _wl_refine_explicit(colors: list[str], keys: Sequence[tuple],
                        inc: list[list[tuple]], rounds: int = 8
                        ) -> list[str]:
    """给定初始颜色的 WL 精化（个体化后调用；不重置分区）。"""
    cur = list(colors)
    for _ in range(rounds):
        new = []
        for i in range(len(keys)):
            neigh = []
            for kind, dirn, other, extra in inc[i]:
                neigh.append((kind, dirn, cur[other], extra))
            neigh.sort(key=lambda t: json.dumps(t, sort_keys=True,
                                                separators=(",", ":"),
                                                default=str))
            new.append(_h("wl", cur[i], neigh))
        if len(set(new)) == len(set(cur)):
            cur = new
            break
        cur = new
    return cur


def canonical_form(graph: dict[str, Any]) -> dict[str, Any]:
    """图规范形（同构不变；剔除内部 id）：节点按规范序重命名，边规范化。

    `edges` 保留为「规范端点对 + 全部属性」的多重集（排序后列表）；节点
    属性以规范序排列。用于「同图判定」与 golden 对照。
    """
    order = canonical_item_order(graph)
    pos = {old: new for new, old in enumerate(order)}
    nodes_out = []
    for old in order:
        n = {k: v for k, v in graph["nodes"][old].items()
             if k not in ("id", "socket_gems")}
        # socket_gems 以**边**表达（embedded），此处剔除避免双份
        nodes_out.append(n)
    edges_out = []
    for e in graph["edges"]:
        o = {"src": pos[e["src"]], "dst": pos[e["dst"]], "kind": e["kind"]}
        for k, v in e.items():
            if k in ("src", "dst", "kind"):
                continue
            o[k] = v
        edges_out.append(o)
    edges_out.sort(key=lambda e: json.dumps(e, sort_keys=True,
                                            separators=(",", ":"),
                                            default=str))
    meta = {k: v for k, v in graph["meta"].items()
            if k != "chess_domain"}
    cd = graph["meta"].get("chess_domain")
    if cd:
        meta["chess_domain"] = {
            "board": pos[cd["board"]],
            "bag_cells": cd["bag_cells"],
            "cell_items": sorted(
                ({"cell": ci["cell"], "node": pos[ci["node"]]}
                 for ci in cd["cell_items"]),
                key=lambda ci: (ci["cell"], ci["node"])),
        }
    return {"schema": graph["schema"], "nodes": nodes_out,
            "edges": edges_out, "meta": meta}


def graph_invariant(graph: dict[str, Any]) -> dict[str, Any]:
    """同构不变量（节点/边多重集，端点以 WL 颜色类描述）。

    不依赖节点内部 id / 输入行序；真对称组（同色同自键）交换不改变本量。
    `graph_key` = 本量的 sha1。1-WL 等价但非同构的图在本量下相同（已登记
    局限）——语料实证以 `semantic_sha` 交叉扫描（同键 ⇒ 同引擎读取面）。
    """
    nodes = graph["nodes"]
    n = len(nodes)
    keys = [node_self_key(x) for x in nodes]
    inc = _edge_incidence(graph["edges"], n)
    colors = _wl_refine(keys, inc)

    def _nd(i: int) -> str:
        return _h("node", colors[i], keys[i])

    node_ms = sorted(_nd(i) for i in range(n))
    edge_ms = []
    for e in graph["edges"]:
        extra = sorted((k, json.dumps(v, sort_keys=True, default=str))
                       for k, v in e.items()
                       if k not in ("src", "dst", "kind"))
        edge_ms.append((str(e["kind"]), _nd(e["src"]), _nd(e["dst"]),
                        tuple(extra)))
    edge_ms.sort(key=lambda t: json.dumps(t, sort_keys=True, default=str))

    meta = graph["meta"]
    cd = meta.get("chess_domain")
    chess_ms = None
    if cd is not None:
        chess_ms = {
            "board": _nd(cd["board"]),
            "bag_cells": [list(c) for c in cd["bag_cells"]],
            "cell_items": sorted(
                ((list(ci["cell"]), _nd(ci["node"]))
                 for ci in cd["cell_items"]),
                key=lambda t: json.dumps(t, sort_keys=True, default=str)),
        }
    return {
        "schema": graph["schema"],
        "nodes": node_ms,
        "edges": edge_ms,
        "meta": {
            "n_items": int(meta["n_items"]),
            "n_bags": int(meta["n_bags"]),
            "n_socket_gems": int(meta["n_socket_gems"]),
            "faces": dict(meta["faces"]),
            "chess": chess_ms,
        },
    }


def graph_key(graph: dict[str, Any]) -> str:
    """图同构不变键（sha1）：节点/边多重集 + 全局计数（同图同键）。"""
    blob = json.dumps(graph_invariant(graph), ensure_ascii=True,
                      sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 身份（v4）：graph_key + side_ctx（逐侧回合/HP/耐力）
# ---------------------------------------------------------------------------

def _opt_number(value: Any, field: str) -> int | float | None:
    """side_ctx 字段规范化：None 或数值（bool 不算；不静默）。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IRError("side_ctx.%s 须为数值或 None（得到 %r）" % (field, value))
    return int(value) if isinstance(value, int) else float(value)


def side_context(*, round_no: int | float | None = None,
                 health: int | float | None = None,
                 stamina: int | float | None = None) -> dict[str, Any]:
    """逐侧战斗上下文（图外身份面）：回合号 / HP / 耐力。

    图只编码布局；同图不同回合/血量/耐力 = 不同身份（K15）。未记录面
    用 None（三态：None=未记录）——不静默补默认值。
    """
    return {"schema": SCHEMA_SIDE, "round": _opt_number(round_no, "round_no"),
            "health": _opt_number(health, "health"),
            "stamina": _opt_number(stamina, "stamina")}


def _normalize_side_ctx(side_ctx: Any) -> dict[str, Any]:
    """side_ctx 输入规范化（dict 或 side_context 产物；未知字段硬报错）。"""
    if not isinstance(side_ctx, dict):
        raise IRError("side_ctx 须为 dict 或 None（得到 %s）"
                      % type(side_ctx).__name__)
    extra = set(side_ctx) - {"schema", "round", "health", "stamina"}
    if extra:
        raise IRError("side_ctx 未知字段: %s" % sorted(extra))
    return side_context(round_no=side_ctx.get("round"),
                        health=side_ctx.get("health"),
                        stamina=side_ctx.get("stamina"))


def _graph_key_of(cg_or_rows: Any, *, sockets: Any = None,
                  pd: Any = None) -> str:
    """graph_key 统一入口（CompleteGraph / 图 dict / 布局行）。"""
    if isinstance(cg_or_rows, CompleteGraph):
        if sockets is not None or pd is not None:
            raise IRError("identity 调用：传入 CompleteGraph 时不得再传"
                          " sockets/pd（图已含面）")
        return cg_or_rows.key()
    if isinstance(cg_or_rows, dict):
        if sockets is not None or pd is not None:
            raise IRError("identity 调用：传入图 dict 时不得再传 sockets/pd")
        return graph_key(cg_or_rows)
    return build_complete_graph(cg_or_rows, sockets=sockets, pd=pd).key()


def identity_payload(cg_or_rows: Any, *, sockets: Any = None, pd: Any = None,
                     side_ctx: Any = None) -> dict[str, Any]:
    """身份载荷（可读面）：{schema, graph: graph_key, side_ctx}。"""
    return {"schema": SCHEMA_IDENTITY,
            "graph": _graph_key_of(cg_or_rows, sockets=sockets, pd=pd),
            "side_ctx": (None if side_ctx is None
                         else _normalize_side_ctx(side_ctx))}


def _check_graph_key(value: Any) -> str:
    """图键格式硬校验（sha1 40 位小写十六进制；不静默）。"""
    gk = str(value or "")
    if len(gk) != 40 or any(c not in "0123456789abcdef" for c in gk):
        raise IRError("graph_key 须为 40 位小写 sha1 十六进制（得到 %r）"
                      % (value,))
    return gk


def identity_key_from_graph_key(graph_key_hex: Any,
                                *, side_ctx: Any = None) -> str:
    """由图键（已算好的 sha1）+ side_ctx 算身份键（免重建图）。

    序列化口径与 `identity_key` 同源（后者委托本函数）；图键须为
    `graph_key`/`CompleteGraph.key()` 产物，格式非法 → `IRError`。
    """
    payload = {"schema": SCHEMA_IDENTITY,
               "graph": _check_graph_key(graph_key_hex),
               "side_ctx": (None if side_ctx is None
                            else _normalize_side_ctx(side_ctx))}
    blob = json.dumps(payload, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def identity_key(cg_or_rows: Any, *, sockets: Any = None, pd: Any = None,
                 side_ctx: Any = None) -> str:
    """身份键（sha1）= graph_key（同构不变）+ side_ctx（回合/HP/耐力）。

    图 = 身份（布局面）；side_ctx = 图外逐侧上下文（K15）。未传 side_ctx
    时退化为纯布局身份（graph_key）的包装——调用方对「战斗等价」判据
    须显式传 side_ctx（同图不同回合/血量=不同战）。
    """
    return identity_key_from_graph_key(
        _graph_key_of(cg_or_rows, sockets=sockets, pd=pd),
        side_ctx=side_ctx)


# ---------------------------------------------------------------------------
# 重建器：图 → 引擎输入等价物
# ---------------------------------------------------------------------------

@dataclass
class RebuiltSide:
    """图重建的引擎输入等价物（SimSetup 语义面 + 绑定面）。"""

    items: list[tuple]                       # (cls, spec[, gem_specs])
    order: list[int]                         # 规范序（节点内部 id）
    bag_contents: dict[int, list[int]]       # 重建序下标 → 内容重建序下标
    charge_steps: dict[int, list[list[int]]]
    """重建序下标 → 每条路径逐步的**重建序下标**（-1=空）。"""
    lightning_affects: dict[int, list[tuple[int, int]]]
    card_chain: dict[int, list[int]]
    chess: dict[str, Any] | None
    faces: dict[str, Any] = field(default_factory=dict)

    def desc_named(self, idx: int):
        return self.items[idx][1].desc_named


def _edge_lookup(graph: dict[str, Any]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for e in graph["edges"]:
        out.setdefault(e["kind"], []).append(e)
    return out


def rebuild_setup(cg: CompleteGraph) -> RebuiltSide:
    """图（无坐标）→ 引擎输入等价物（按图内规范序排列）。

    - items：逐节点重建 (cls, spec[, gem_specs])；spec 的 affected 名单由
      **图边** `primary` 导出（目标名字，去重，按规范序）；star_activation /
      empty_affected_cells / face_direction = 节点属性；socket/宝石 = embedded
      边 + socket_gems；pd = 节点属性；卡链 = card_chain 边；
    - bag_contents：contains 边（序=规范序）；
    - charge_steps：charge_step 边（path/step）+ charge_path_lengths；
    - chess：chess_cells/chess_move_cells + meta.chess_domain（硬例外）。
    """
    graph = cg.graph
    nodes = graph["nodes"]
    meta = graph["meta"]
    n_items = int(meta["n_items"])
    order = cg.canonical_order()
    pos = {old: new for new, old in enumerate(order)}
    # 物品节点与 socket 节点分离（socket 由 host 的三元组携带）
    item_order = [i for i in order if nodes[i]["gem_state"] != "socket"]

    by: dict[str, list[dict]] = _edge_lookup(graph)
    # 效果边：目标**实例槽位**（= 重建序下标，按规范序稳定——同图 ⇒ 同序；
    # S5.682：不再是名字集，同名多件各自独立，与引擎 get_affected_items 同口径）
    idx_of: dict[int, int] = {old: new
                             for new, old in enumerate(item_order)}
    affected: dict[int, dict[str, tuple]] = {}
    for kind, key in (("primary", "affected"),
                      ("secondary", "affected_secondary"),
                      ("tertiary", "affected_tertiary")):
        per: dict[int, list[int]] = {}
        for e in by.get(kind, ()):
            per.setdefault(e["src"], []).append(e["dst"])
        for i, dsts in per.items():
            slots = sorted({idx_of[j] for j in dsts if j in idx_of})
            affected.setdefault(i, {})[key] = tuple(slots)

    # 卡链：甲板 → 链（沿边走链，单链；rank 保证串行）
    next_of: dict[int, int] = {}
    for e in by.get("card_chain", ()):
        next_of[e["src"]] = e["dst"]
    decks: dict[int, list[int]] = {}
    for i, node in enumerate(nodes):
        if not node.get("is_deck"):
            continue
        chain: list[int] = []
        cur = next_of.get(i)
        while cur is not None and cur not in chain:
            chain.append(cur)
            cur = next_of.get(cur)
        decks[i] = chain

    # 充能步（path/step）
    ch: dict[int, dict[int, dict[int, int]]] = {}
    for e in by.get("charge_step", ()):
        ch.setdefault(e["src"], {}).setdefault(int(e["path"]), {})[
            int(e["step"])] = e["dst"]
    # 闪电
    lt: dict[int, list[tuple[int, int]]] = {}
    for e in by.get("lightning", ()):
        lt.setdefault(e["src"], []).append((e["dst"], int(e["count"])))
    # 背包类物品内容（contains；序=规范序）
    bags: dict[int, list[int]] = {}
    for e in by.get("contains", ()):
        bags.setdefault(e["src"], []).append(e["dst"])
    for k in bags:
        bags[k] = sorted(bags[k], key=lambda j: pos[j])

    socket_by_host: dict[int, list[str]] = {}
    for e in by.get("embedded", ()):
        socket_by_host.setdefault(e["src"], []).append(
            (int(e["socket_index"]), nodes[e["dst"]]["name"]))
    for k in socket_by_host:
        socket_by_host[k] = [nm for _, nm in sorted(socket_by_host[k])]

    items: list[tuple] = []
    spec_of: dict[int, Any] = {}
    # 先逐节点建 spec（实例属性面）
    for old in item_order:
        n = nodes[old]
        faces = affected.get(old, {})
        spec = item_spec(
            n["name"],
            affected=faces.get("affected", ()),
            star_activation=int(n["star_activation"]),
            empty_affected_cells=int(n["empty_affected_cells"]),
            face_direction=int(n["face_direction"]),
            affected_secondary=faces.get("affected_secondary", ()),
            affected_tertiary=faces.get("affected_tertiary", ()),
            empty_affected_cells_secondary=(
                n["empty_affected_cells_secondary"]),
        )
        d = spec.desc_named
        if n["pd"]:
            d["pd"] = n["pd"]
        spec_of[old] = spec
    # 卡链：甲板携带有序键表；逐卡 card_key/card_chain_next（同一 spec 对象）
    for deck, chain in decks.items():
        if deck not in spec_of:
            continue
        keys = ["cc%d" % pos[j] for j in chain]
        spec_of[deck].desc_named["card_chain"] = tuple(keys)
        spec_of[deck].desc_named["card_key"] = "cc%d" % pos[deck]
        for r, j in enumerate(chain):
            if j not in spec_of:
                continue
            dj = spec_of[j].desc_named
            dj["card_key"] = keys[r]
            if r + 1 < len(chain):
                dj["card_chain_next"] = keys[r + 1]
    # 充能/闪电（图面；装置据此装配）
    for old in item_order:
        n = nodes[old]
        d = spec_of[old].desc_named
        tracks = ch.get(old)
        if n["charge_path_lengths"] or tracks:
            steps_out: list[list[int]] = []
            for pi, L in enumerate(n["charge_path_lengths"]):
                step_map = (tracks or {}).get(pi, {})
                steps_out.append([
                    idx_of.get(step_map.get(si, -1), -1) for si in range(L)])
            d["charge_step_ids"] = steps_out
        if lt.get(old):
            d["lightning_step_ids"] = [
                (idx_of[t], c) for t, c in lt[old] if t in idx_of]
    for old in item_order:
        n = nodes[old]
        gem_specs = None
        names = socket_by_host.get(old) or list(n.get("socket_gems") or ())
        if names:
            from .combat_prepare import _socket_specs
            gem_specs = _socket_specs(list(names))
        spec = spec_of[old]
        cls = _resolve_class(n["name"], spec)
        if gem_specs:
            items.append((cls, spec, gem_specs))
        else:
            items.append((cls, spec))

    # 背包类物品内容（重建序下标）/ 充能 / 闪电 / 卡链 —— 全部映射到重建序
    bag_contents = {
        idx_of[b]: [idx_of[j] for j in js if j in idx_of]
        for b, js in bags.items() if b in idx_of}
    charge_steps = {}
    for i, tracks in ch.items():
        if i not in idx_of:
            continue
        Ls = nodes[i]["charge_path_lengths"]
        out = []
        for pi, L in enumerate(Ls):
            step_map = tracks.get(pi, {})
            out.append([idx_of.get(step_map.get(si, -1), -1)
                        for si in range(L)])
        charge_steps[idx_of[i]] = out
    lightning_out = {
        idx_of[i]: [(idx_of[t], c) for t, c in v if t in idx_of]
        for i, v in lt.items() if i in idx_of}
    card_out = {
        idx_of[i]: [idx_of[j] for j in v if j in idx_of]
        for i, v in decks.items() if i in idx_of}

    # chess（硬例外）
    chess = None
    cd = graph["meta"].get("chess_domain")
    if cd is not None:
        cell_items = {tuple(ci["cell"]): idx_of[ci["node"]]
                      for ci in cd["cell_items"] if ci["node"] in idx_of}
        chess = {
            "bag_cells": {tuple(c) for c in cd["bag_cells"]},
            "cell_items": cell_items,
            "pieces": {
                idx_of[i]: {
                    "cells": [tuple(c) for c in nodes[i]["chess_cells"]],
                    "moves": [tuple(c) for c in nodes[i]["chess_move_cells"]],
                }
                for i in order
                if nodes[i]["dynamic_geometry"] and i in idx_of},
        }

    return RebuiltSide(
        items=items, order=list(item_order),
        bag_contents=bag_contents, charge_steps=charge_steps,
        lightning_affects=lightning_out, card_chain=card_out, chess=chess,
        faces=dict(meta.get("faces") or {}),
    )
