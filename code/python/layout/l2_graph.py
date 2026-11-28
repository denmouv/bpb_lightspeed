# -*- coding: utf-8 -*-
"""layout.l2_graph —— L2 全量图、掩码候选图与布局图（S5.861 建；S5.865 四类边定型）。

口径锚（只引 L1 + 最终代码）
--------------------------
* L1 `权威/学习式网络口径.md §五`：全量图两层面（初始全量图 / 生产图）、掩码（给定物品集
  遮掉不在集合的点与边）；样本与标签见 `825/历史-设计/设计-学习式权重训练-v1.md §二`。
* L1 `权威/源码谓词与真值表.md`：星位真值表三值（T/F/U）+ 空格判定 `affectsEmpty`
  覆写清单；`layout/star_truth.py` 是它的运行时装载面（本模块唯一真值来源）。
* L1 `权威/效果图口径.md §三/§十`：L2 只做四种几何关系的压缩（`occupy` 星位占用 /
  `contain` 包→内容物 / `socket` 宝石→有孔件 / `empty_space` 星格→背包空格）。
* 机制事实：`sim/complete_graph.py`（L1→L2 无坐标投影；`contains` 边在 `:487-499`——
  背包实体格与内容物实体格相交即成边，背包不含背包）与 `sim/delivery.py`
  （`BAG_MATRIX` + `can_apply_effect` 命中面，**效果/权重面**）。
* `Items/Gems/Gem.gd:78-88`（`getGemMode`）：宝石模式只区分宿主 `isWeapon` 两种
  （Weapon/Armor），宿主身份不进模式判定；S5.584/S5.585 已证镶槽编号与宿主身份
  对非武器宿主的效果无影响。

四边判据（唯一实现 `truth_of_edge`）
---------------------------------
* `occupy`：星主该通道有星格，且目标件**非背包**、真值表该对为 **T**（不亮即无边）。
  通道取 affected 星格族四值（primary/secondary/tertiary/lightning），判据同一。
  背包目标的 T 位**不成边**：背包记 `bagCells`、不进 `filledCells`
  （`Core/Inventory.gd:621-627`），受影响件只取 `filledCells`（:313-332），
  `isItemAffected` 显式对背包返回 false。
* `empty_space`：星主的星格落在**接收背包的空格**上（`Core/Inventory.gd:313-332` 点亮
  面 → `getNumEmptyAffectedCells`（`Items/Item.gd:1193-1194`）→ `getEmptyCellsInCells`
  （`:719-724`）→ `isCellEmpty`（`:716-717`：格在 `bagCells` 且不在 `filledCells`））。
  真值判据只看 (星主, 通道) 不看目标，机制值是**来源件的标量**、接收背包不进入受影响
  件集 ⇒ 类型级一条**类键边**（`BAG_CLASS_DST = -2`，可匹配任意背包实例）。值面只收
  **8 对**被 `getNumEmptyAffectedCells` 消费的 (星主, 通道)（`EMPTY_SPACE_VALUE_PAIRS`
  逐条带源码锚）；棋类 12 对只驱动界面点亮、摆放期无机制值 ⇒ 登记
  `diagnostics["empty_space_display_only"]`，不产生产图边。星位面父项：同 (来源件, 通道)
  的 `occupy` 与 `empty_space` 共享星格位置，求解器按同源可加计值。
* `contain`：**端点类 + 几何包含关系 + 交付判定**——源是背包、靶是非背包，且该对通过
  交付设施（`sim.delivery.delivery_scope(袋名, dst_gid)["applicable"]`，判据封装在
  `contain_applicable`）才成立。几何包含面与 `sim/complete_graph` 的 `contains` 边同源
  （`_bag_contents` 上方注释给出逐条对应），实例级由摆放几何决定是否真的装进去
  （`layout_l2_graph` / `mask`）。无交付的包内边是常量信息（对任何布局都不改变输出），
  不成边，按袋计入 `diagnostics["contain_invalid_per_bag"]`。
* `socket`：宝石 → 有插槽的件，按 `Gem.getGemMode` 的两态压缩——**非武器类宿主一条类型级
  边**（目标键 = `SOCKET_ARMOR_DST`，可匹配任意非武器插槽），**武器宿主逐件**（武器效果
  随宿主属性走）。某宝石在某模式无机制效果 → 该模式不成边（`gem_modes` 判据，见下）。

四个层面的产物
------------
1. **工作图**（`initial_graph`，role=`working`）：不做筛选能连成的图，全连接、含几何
   不可达关系，只作推导与对照，**禁作训练/求解输入**（`require_role` 拦）。
2. **生产图**（`real_graph`，role=`production`，缺省）：四边判据如上；训练与求解的唯一
    输入。计数：`occupy` 45,814 / `empty_space` 8（类键）/ `contain` 3,284 / `socket` 3,468。
   对照开关 `truth_filter=False` 给 role=`control` 的**几何对照图**（仅评估对照）：
   `empty_space` 展开到 27 个背包 gid（8 对 × 27 = 216 条），类键展开后与生产图逐条相等；
   `contain` 只按端点类收敛（13,284 条，含无交付的包内边）。
3. **候选图**（`mask`）：给定物品集（含镶孔宝石实例）遮掉不在集合的点与相关边；实例层
   仍落具体宿主/具体背包（类型级类键在这里展开成「宝石实例 × 具体宿主实例」「星主实例
   × 背包实例」），掩码面不丢信息。
4. **布局图**（`layout_l2_graph`）：布局摆放集（含宝石行）→ 点＋边，**布局 → L2 图
   的唯一设施**。点集 = 规范行序（`gid → y → x → rot`）的 gid 序列（位置即实例身份）；
   边 = 实例级九类边（四星位通道 + `contains` + `embedded` + `empty_space` +
   `charge_step` + `card_chain`），计数与可选 `score` 见函数文档。类型级常量过滤在此
   设施内施用（背包目标不成星位边、`contain` 交付判定、`empty_space` 只收值面 8 对），
   逐板几何真值由边集本身表达。

方向约定（与 L1 一致）：`occupy` 星主 → 接收件；`empty_space` 星主 → 空间提供背包；
`contain` 背包 → 内容物；`socket` 宝石 → 有孔件（`sim/complete_graph` 的 `embedded`
是宿主 → 宝石，装载时反向）。布局图用 `contains`／`embedded` 两个边类名，方向不变：
`contains` 背包 → 内容物、`embedded` 宝石 → 宿主；`card_chain` 甲板 → 链上卡。

缺口（显式登记，不静默降级；逐条计数见 `real_graph().diagnostics`）
--------------------------------------------------------------
* **动态星格星主**（Bag of Stones / 18 支药剂）：星格位置随朝向变化，类型级按星格
  存在性求真值（真值表 `cells_dynamic` 通道，坐标面 `cells_by_rot`），实例层由
  `layout.row_geom.dynamic_affected_offsets` 按朝向定格；`dynamic_star_owners` 登记
  名单、`dynamic_occupy_edges` 登记这些星主的 occupy 边数。表外 (星主, 通道) 现为 0。
* **U 位**（静态不可判、运行态可解）：不点亮 → 不成边；`occupy_U` 计数 +
  `u_channels` 逐 (星主, 通道) 登记；实例面解法见 `layout/instance_resolve.py`。
  宝石目标的 `gem_mode` 类已按占格态定值（真值表生成器），不入 U。
* **`contain` 的类型级边不表达「容量与形状是否装得下」**：类型级按端点类成边，装得下与
  否由摆放几何与求解器约束决定（`cpsat_v2.build_model` 每格 `norm_vars ≤ Σ bag_vars`）。

不做（本模块边界）：不建训练/求解设施（见 `train/l2_dataset.py`、`train/l2_model.py`、
`layout/l2_weight_arm.py`）；不改 `sim/` 语义（只读 `complete_graph` 与 `delivery`）。

自检：`layout/test_s51062_l2_graph_facility.py`（布局图设施：行序规范形 / 点全覆盖 /
计数 / 九类边 / 可选评分）、`layout/test_s51062_l2_graph_edges.py`（链位与充能步的
结构字段面）、`layout/test_s5861_l2_graph.py`（先导闭环）、
`layout/test_s5862_l2_truth_edges.py`（真值口径三边 + 缺口登记）、
`layout/test_s5863_l2_edges_v2.py`（contain 几何包含 / socket 压缩 / 工作图与生产图分离 /
求解器类边匹配）、`layout/test_s5864_empty_space.py`（第四类边 `empty_space`：类键 /
实例判定 / 同源对拍 / 类键展开 / 棋类诊断面 / 求解器空格见证编码）；
命令行 `python layout/l2_graph.py --check`。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

_HERE = os.path.dirname(os.path.abspath(__file__))
_PY_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _PY_ROOT, os.path.join(_PY_ROOT, "sim")):
    if _p not in sys.path:                      # pragma: no cover
        sys.path.insert(0, _p)

import gem_anchor as GA                         # noqa: E402
import gen_v1 as G                              # noqa: E402
import item_catalog as IC                       # noqa: E402
import rel_charge_recv as RC                    # noqa: E402
import rel_embed as RE                          # noqa: E402
import rel_inside as RI                         # noqa: E402
import rel_star as RS                           # noqa: E402
import row_geom as RG                           # noqa: E402
import score_v1 as sv                           # noqa: E402
import socket_cells as SC                       # noqa: E402
import star_truth as ST                         # noqa: E402
from item_data_csv import row_by_id             # noqa: E402

SCHEMA = "bpb.layout.l2_graph.v4"

#: 四类几何边（L1 `学习式网络口径 §五`）
EDGE_OCCUPY = "occupy"
EDGE_CONTAIN = "contain"
EDGE_SOCKET = "socket"
EDGE_EMPTY_SPACE = "empty_space"
KINDS: tuple[str, ...] = (EDGE_OCCUPY, EDGE_CONTAIN, EDGE_SOCKET, EDGE_EMPTY_SPACE)

#: 图角色（S5.863 工作图/生产图分离）：训练与求解只收 `production`。
ROLE_WORKING = "working"          # 初始全量图（全连接，含几何不可达关系；仅推导）
ROLE_PRODUCTION = "production"    # 生产图（v2 真值边集）
ROLE_CONTROL = "control"          # 几何对照图（仅评估对照）
ROLES: tuple[str, ...] = (ROLE_WORKING, ROLE_PRODUCTION, ROLE_CONTROL)

#: `socket` 的「非武器类宿主」类键目标（S5.584 `EMBEDDED_ARMOR_SRC=-1` 同形态）：
#: 一条这样的边可匹配任意非武器宿主的任意插槽。
SOCKET_ARMOR_DST = -1

#: `empty_space` 的「任意背包实例」类键目标：真值只看 (星主, 通道)、不看背包类型，
#: 27 个背包 gid 不携带信息（S5.864 §3.1），与 `SOCKET_ARMOR_DST` 同形态。
BAG_CLASS_DST = -2

#: `empty_space` 的**值面**（被 `getNumEmptyAffectedCells` 消费的 (星主, 通道)，逐条带
#: 源码锚；S5.864 §1.2 全源 grep 的 8 个消费点）。其余 `affectsEmpty` 覆写面（棋类 12 件）
#: 只驱动界面点亮，属诊断面。
EMPTY_SPACE_VALUE_PAIRS: tuple[tuple[int, str], ...] = (
    (14, "primary"),      # Spear（Items/Spear.gd:13：blockRemoval × 空格数）
    (212, "primary"),     # Molten Spear（Items/Exclusive/MoltenSpear.gd:18）
    (218, "primary"),     # Holy Spear（Items/HolySpear.gd:30：空格数 + 受影响件数）
    (292, "secondary"),   # Extra Bags（Items/Exclusive/ExtraBags.gd:17）
    (373, "primary"),     # Poison Spear（Items/Exclusive/PoisonSpear.gd:17）
    (417, "primary"),     # Long Spear（Items/Exclusive/LongSpear.gd:27）
    (499, "primary"),     # Molten Spear2（Items/Exclusive/MoltenSpear2.gd:22）
    (504, "primary"),     # Halberd（Items/Exclusive/Halberd.gd:18）
)
_EMPTY_SPACE_VALUE_SET = frozenset(EMPTY_SPACE_VALUE_PAIRS)

#: 宝石模式（`Items/Gems/Gem.gd:16-21` 四态里的两态镶嵌面；平铺=Inventory 不产 socket 边）
GEM_MODE_WEAPON = "weapon"
GEM_MODE_ARMOR = "armor"
GEM_MODES: tuple[str, ...] = (GEM_MODE_WEAPON, GEM_MODE_ARMOR)

#: `occupy` 的星位通道（真值表通道，元组位序 = `L2Node.stars` 位序）：affected 星格族
#: 四通道，同读一张 `CollisionMap` 的四个 tile（`Items/Item.gd:189-213` 的 4/6/10/11）、
#: 同走 `canAffect_color` 派发（`:3540-3548`）、同按非背包目标域判定（`:1182-1191`）。
#: 元组单源 `layout.row_geom.CHANNELS`。
OCCUPY_CHANNELS: tuple[str, ...] = RG.CHANNELS

#: 边关系档的**合法 (kind, channel) 组合**（序 = 关系段 one-hot 位次，也是 `EDGE_CODES` 码）：
#: occupy 四通道 4 档、contain/socket 各 1 档（空串通道）、empty_space 四通道 4 档。
RELATIONS: tuple[tuple[str, str], ...] = (
    (EDGE_OCCUPY, "primary"), (EDGE_OCCUPY, "secondary"),
    (EDGE_OCCUPY, "tertiary"), (EDGE_OCCUPY, "lightning"),
    (EDGE_CONTAIN, ""), (EDGE_SOCKET, ""),
    (EDGE_EMPTY_SPACE, "primary"), (EDGE_EMPTY_SPACE, "secondary"),
    (EDGE_EMPTY_SPACE, "tertiary"), (EDGE_EMPTY_SPACE, "lightning"),
)

#: 真值表三值（`star_truth` 同源）
CHAR_TRUE, CHAR_FALSE, CHAR_UNKNOWN = ST.CHAR_TRUE, ST.CHAR_FALSE, ST.CHAR_UNKNOWN

_BAG_TYPE = sv.BAG_TYPE
#: CSV `type` 词（`sim.catalog` 同源）——宝石在 CSV/mater 两侧分别是 `Gem`/`Gemstone`；
#: 单源 = `gem_anchor.GEM_TYPES`（镶嵌判据与点特征同一集合）
_GEM_TYPES = GA.GEM_TYPES


class L2GraphError(ValueError):
    """图面输入/口径硬错（不静默）。"""


# ===========================================================================
# 一、点（物品类型级）特征
# ===========================================================================
@dataclass(frozen=True)
class L2Node:
    """物品类型级点：图的两个层面共用（gid 唯一）。"""

    gid: int
    name: str
    item_type: str                 # CSV type（图鉴主类）
    extra_types: tuple[str, ...]   # CSV extraTypes（多选）
    family: tuple[str, ...]        # 图鉴族词（sv.Item.family；与 extraTypes 独立的登记面）
    classes: tuple[str, ...]       # 图鉴职业位（sv.Item.classes；空 = 未限制）
    classes_bit: int               # 商店职业位掩码（`sim.shop.item_classes_bit`；127=Neutral）
    rarity: str
    price: float
    area: int                      # 形状面积（实体格数）
    stars: tuple[int, ...]         # 四通道星格数（位序 = OCCUPY_CHANNELS）
    sockets: int                   # 插槽数（`layout/socket_cells`；0 = 无孔）
    is_bag: bool
    is_gem: bool
    capacity: int                  # 容器容量（背包类 = 形状面积；非背包 0）

    @property
    def can_hold_contents(self) -> bool:
        return bool(self.is_bag)

    @property
    def can_be_content(self) -> bool:
        """可作内容物：非背包（宝石上盘后占实体格，同样可被包收容）。"""
        return not self.is_bag

    @property
    def can_host_socket(self) -> bool:
        """可作镶孔宿主：有插槽的件（宝石本身无插槽）。"""
        return bool(self.sockets > 0) and not self.is_gem


_NODE_CACHE: dict[int, L2Node] = {}
_CLASS_BIT_CACHE: dict[str, int] = {}


def _class_bit(name: str) -> int:
    got = _CLASS_BIT_CACHE.get(name)
    if got is None:
        from sim.shop import item_classes_bit          # 延迟导入：商店职业位单源
        got = int(item_classes_bit(str(name)))
        _CLASS_BIT_CACHE[name] = got
    return got


def node_of(gid: int) -> L2Node:
    """gid → 点特征（同 gid 缓存；不在 item_catalog → 硬报错）。"""
    key = int(gid)
    got = _NODE_CACHE.get(key)
    if got is not None:
        return got
    item = IC.item_of(key)                     # 缺失即硬报错（不静默）
    row = row_by_id(key) or {}
    raw_name = str(item.identifier)
    extra = tuple(
        w.strip() for w in str(row.get("extraTypes") or "").replace(" ", "").split(",")
        if w.strip())
    stars = tuple(int(len(G.star_cells_of(item, ch, 0)))
                  for ch in OCCUPY_CHANNELS)
    is_bag = bool(item.is_bag)
    is_gem = str(item.item_type) in _GEM_TYPES
    got = L2Node(
        gid=key, name=raw_name, item_type=str(item.item_type),
        extra_types=extra, family=tuple(item.family),
        classes=tuple(item.classes), classes_bit=int(_class_bit(raw_name)),
        rarity=str(row.get("rarity") or ""), price=float(item.cost),
        area=int(item.area), stars=tuple(stars),
        sockets=int(SC.count(key)), is_bag=is_bag, is_gem=is_gem,
        capacity=int(item.area) if is_bag else 0)
    _NODE_CACHE[key] = got
    return got


def catalog_gids() -> tuple[int, ...]:
    """图鉴全集 gid（升序；全量图的点集）。"""
    return tuple(sorted(int(g) for g in IC.load_catalog()))


#: 宝石模式作用的入口钩子（`Items/Gems/Gem.gd` 的模式 dispatch：prepare/combatStart/
#: combatEnd 各分 Inventory/Weapon/Armor 三支；`sim/families.py::GemFamilyItem` 同名）。
_GEM_MODE_HOOKS: dict[str, tuple[str, str, str]] = {
    GEM_MODE_WEAPON: ("prepare_weapon", "combat_start_weapon",
                      "combat_end_weapon"),
    GEM_MODE_ARMOR: ("prepare_armor", "combat_start_armor",
                     "combat_end_armor"),
}
_GEM_MODES_CACHE: dict[int, tuple[str, ...]] = {}
_WEAPON_HOST_CACHE: dict[int, bool] = {}


def gem_modes(gid: int) -> tuple[str, ...]:
    """该宝石在哪些镶嵌模式（weapon/armor）下有机制效果（按模式入口钩子判定）。

    判据：`sim/families.py::GemFamilyItem` 的模式钩子是否被该宝石类覆写成非空实现
    （基类三支全是 `pass`）——它逐条对应 vanilla/mod 源码 `prepareWeapon` /
    `prepareArmor` / `combatStartArmor` 等覆写面。某模式无效果 ⇒ 该模式不成 `socket`
    边（不产空关系）。非宝石 → `L2GraphError`；宝石类未登记同报错（不静默按无边处理）。
    """
    key = int(gid)
    got = _GEM_MODES_CACHE.get(key)
    if got is not None:
        return got
    node = node_of(key)
    if not node.is_gem:
        raise L2GraphError("gem_modes：gid %d（%s）不是宝石" % (key, node.name))
    from sim.families import REGISTRY, GemFamilyItem
    cls = REGISTRY.get(node.name)
    if cls is None:
        raise L2GraphError("gem_modes：宝石 %r（gid %d）在 sim/families.REGISTRY 无登记"
                           % (node.name, key))
    modes = tuple(mode for mode in GEM_MODES
                  if any(getattr(cls, hook) is not getattr(GemFamilyItem, hook)
                         for hook in _GEM_MODE_HOOKS[mode]))
    _GEM_MODES_CACHE[key] = modes
    return modes


def host_is_weapon(gid: int) -> bool:
    """镶孔宿主是否武器（`Gem.getGemMode` 判据：`spec.types` 非空 = 武器）。"""
    key = int(gid)
    got = _WEAPON_HOST_CACHE.get(key)
    if got is not None:
        return got
    from sim.catalog import item_spec            # 延迟导入：宿主类型单源
    got = bool(item_spec(node_of(key).name).types or ())
    _WEAPON_HOST_CACHE[key] = got
    return got


# ===========================================================================
# 二、边（类型级）键
# ===========================================================================
@dataclass(frozen=True, order=True)
class L2Edge:
    """一条类型级 L2 边：`src_gid --kind/channel--> dst_gid`。

    `channel` 仅 `occupy` 与 `empty_space` 用（四通道 primary/secondary/tertiary/
    lightning）；`contain`/`socket` 恒为空串。边方向见模块头（socket = 宝石 → 有孔件）。
    """

    src: int
    dst: int
    kind: str
    channel: str = ""


def _kind_rank(kind: str) -> int:
    return KINDS.index(str(kind))


def _edge_sort_key(e: L2Edge) -> tuple:
    ch_rank = (OCCUPY_CHANNELS.index(e.channel)
               if e.channel in OCCUPY_CHANNELS else len(OCCUPY_CHANNELS))
    return (int(e.src), int(e.dst), _kind_rank(e.kind), ch_rank)


@dataclass(frozen=True)
class L2FullGraph:
    """全量图（类型级）：`nodes` 全覆盖图鉴，`edges` 按边键索引。

    `role` 是训练/求解入口的准入标记（见模块头「四个层面的产物」）：
    `working`（工作图，仅推导）/ `production`（生产图）/ `control`（几何对照图）。

    边的**附加条件由类名自带**：`empty_space` 的实现条件是「接收背包的被星格覆盖格
    为空」，不再另设条件边集合。
    """

    role: str                      # "working" / "production" / "control"
    nodes: tuple[int, ...]
    edges: tuple[L2Edge, ...]
    counts: Mapping[str, int]
    diagnostics: Mapping[str, Any]

    def has(self, src: int, dst: int, kind: str, channel: str = "") -> bool:
        return L2Edge(int(src), int(dst), str(kind), str(channel)) in self._index

    @property
    def _index(self) -> frozenset:
        got = getattr(self, "_idx", None)
        if got is None:
            got = frozenset(self.edges)
            object.__setattr__(self, "_idx", got)
        return got

    def edge_index(self) -> frozenset:
        """边键集合（掩码用；只建一次）。"""
        return self._index


def require_role(graph: L2FullGraph, role: str, *, where: str) -> L2FullGraph:
    """图角色硬校验（训练/求解入口用；角色不符 → `L2GraphError`，不静默回落）。"""
    want = str(role)
    if want not in ROLES:
        raise L2GraphError("%s：未知图角色 %r（合法 %s）" % (where, role, ROLES))
    got = str(getattr(graph, "role", ""))
    if got != want:
        raise L2GraphError(
            "%s：只接受角色 %r 的图（得到 %r）——工作图/几何对照图不得作训练或"
            "求解输入（见模块头「四个层面的产物」）" % (where, want, got or "?"))
    return graph


def _truth():
    return ST.load_truth_table()


# ---------------------------------------------------------------------------
# 真值判定单源（全量图与布局图共用；禁止两处各写一套）
# ---------------------------------------------------------------------------
#: 判定结果码：`KEPT_*` = 成边，`DROP_*` = 不成边（诊断面聚合用，不参与边键）
KEPT_TRUE = "true"                       # 真值表 T 位（非背包目标）
KEPT_EMPTY_SPACE = "empty_space"          # 星格 → 背包空格（值面 + 类键）
KEPT_CONTAIN = "contain"                 # 包内几何包含（端点类成立）
KEPT_SOCKET_ARMOR = "socket_armor"       # 宝石 → 非武器类宿主（类键）
KEPT_SOCKET_WEAPON = "socket_weapon"     # 宝石 → 具体武器宿主
DROP_FALSE = "false"                     # 真值表 F 位（不亮）
DROP_UNKNOWN = "unknown"                 # U 位（静态不可判，按不亮处理）
DROP_UNRECORDED = "unrecorded"           # 表外（星主/通道无真值行）
DROP_NO_CELLS = "no_cells"               # 该通道无星格
DROP_BAG_ENDPOINT = "bag_endpoint"       # 背包不能作 `occupy` 接收件（端点类）
DROP_EMPTY_NO_EFFECT = "empty_no_effect"  # 该通道 `affectsEmpty` 为假
DROP_EMPTY_DISPLAY = "empty_display_only"  # `affectsEmpty` 但无机制消费者（棋类）
DROP_ENDPOINT = "endpoint"               # 端点类不符
DROP_NO_EFFECT = "gem_mode_no_effect"    # 该宝石在该宿主模式下无机制效果
DROP_CHANNEL = "channel"                 # 非 L2 边类
DROP_NO_DELIVERY = "no_delivery"         # 包内边无交付（交付设施判定不适用）


def _delivery_mod():
    """`sim.delivery` 交付面单源（懒加载；`contain` 判据与登记面对拍共用）。"""
    from sim import delivery as _d
    return _d


_CONTAIN_APPLICABLE_CACHE: dict[tuple[int, int], bool] = {}


def contain_applicable(src_gid: int, dst_gid: int) -> bool:
    """`contain` 边是否成立 → 交付设施判定（类型级；`(袋 gid, 内容物 gid)` 缓存）。

    袋名取 `L2Node.name`（与 `sim/delivery.BAG_MATRIX` 键一致），判定 =
    `sim.delivery.delivery_scope(袋名, dst_gid=内容物 gid)["applicable"]`：
    `delivery="unfiltered"` 的袋（Ranger Bag／Storage Coffin）全部内容物成立；
    `filtered` 袋按 `canApplyEffect` 命中；计数袋（Fire Pit／Holdall／
    Vineweave Basket）按机制门命中；其余 `delivery="none"` 袋不成立。
    """
    key = (int(src_gid), int(dst_gid))
    got = _CONTAIN_APPLICABLE_CACHE.get(key)
    if got is None:
        got = bool(_delivery_mod().delivery_scope(
            node_of(key[0]).name, dst_gid=key[1])["applicable"])
        _CONTAIN_APPLICABLE_CACHE[key] = got
    return got


_INSIDE_APPLICABLE_CACHE: dict[tuple[int, int], bool] = {}
_INSIDE_DELIVERY_CACHE: dict[tuple[int, int], str] = {}


def inside_applicable(bag_gid: int, dst_gid: int) -> bool:
    """`Bag.canApplyEffect(item)` 的类型级判定（内容物关系判据 E4 的单源入口）。

    判据面＝`sim/delivery.delivery_scope(袋名, dst_gid)["dst_cae"]`（cae 命中＝
    `canApplyEffect` 为真）：基类 `Bag.canApplyEffect` 恒 `false`
    （`Items/Bag.gd:35-36`），21 条覆写按类型定值。端点类不成立（源非背包或目标为背包）
    → 恒假（`Core/Inventory.gd:317`、`:520-522`）。

    交付面（`delivery`／`edge_model`）不进本判据：见 `inside_delivery`（用户裁决 D0306）。
    """
    key = (int(bag_gid), int(dst_gid))
    got = _INSIDE_APPLICABLE_CACHE.get(key)
    if got is None:
        src = node_of(key[0])
        dst = node_of(key[1])
        if not src.is_bag or not dst.can_be_content:
            got = False
        else:
            got = bool(_delivery_mod().delivery_scope(
                src.name, dst_gid=key[1])["dst_cae"])
        _INSIDE_APPLICABLE_CACHE[key] = got
    return got


def inside_delivery(bag_gid: int, dst_gid: int) -> str:
    """内容物边的**交付面标记**（消费侧读取；不在关系定义内，用户裁决 D0306）。

    取值＝`sim/delivery.delivery_scope(袋名, dst_gid)["edge_model"]`：
    `delivery`（直达交付）／`count_marginal`（计数袋机制门命中）／`none`（无交付）。
    """
    key = (int(bag_gid), int(dst_gid))
    got = _INSIDE_DELIVERY_CACHE.get(key)
    if got is None:
        src = node_of(key[0])
        if not src.is_bag:
            raise L2GraphError("inside_delivery：gid %d（%s）不是背包类件"
                               % (key[0], src.name))
        got = str(_delivery_mod().delivery_scope(
            src.name, dst_gid=key[1])["edge_model"])
        _INSIDE_DELIVERY_CACHE[key] = got
    return got


_CHARGE_REACT_CACHE: dict[int, bool] = {}


def reacts_to_charges(gid: int) -> bool:
    """该 gid 的件是否响应充能（充能接收面判据；`Items/Item.gd:5149-5150`）。

    `Item.reactsToCharges()` ＝ `hasOnChargeReceivedEffect or hasOnChargeLeftEffect`
    （`:503-504` 两标志、`:5140`／`:5145` 两入口的准入面）。类型级静态定值：单源
    `sim/families` 的类属性 `has_on_charge_received_effect`／`has_on_charge_left_effect`；
    图鉴占位行（无 `REGISTRY` 登记、不可上盘）按无响应面处理。
    """
    key = int(gid)
    got = _CHARGE_REACT_CACHE.get(key)
    if got is None:
        node = node_of(key)
        from sim.families import REGISTRY
        cls = REGISTRY.get(str(node.name))
        if cls is None:
            # 图鉴占位行（如 `Amulet Unidentified`）无脚本链、不可上盘 ⇒ 无响应面
            got = False
        else:
            got = bool(getattr(cls, "has_on_charge_received_effect", False)
                       or getattr(cls, "has_on_charge_left_effect", False))
        _CHARGE_REACT_CACHE[key] = got
    return got


def truth_of_edge(owner_gid: int, kind: str, channel: str, dst_gid: int, *,
                  truth: Any = None) -> tuple[bool, str]:
    """一条类型级 L2 边是否**真实成立** → `(成立?, 结果码)`。

    判据（边集 v2 的唯一实现；`real_graph` 与 `layout_l2_graph` 同源）：

    * `occupy`：星主该通道有星格、目标件**非背包**、真值表该对 **T**（F/U/表外不成边）。
      四条星位通道（primary/secondary/tertiary/lightning）判据同一。
      背包目标一律不成 `occupy` 边（引擎受影响件只取 `filledCells`，背包只在 `bagCells`；
      `Items/Item.gd::isItemAffected` 显式对背包返回 false），它们的关系归 `empty_space`。
    * `empty_space`：星主该通道有星格且 `affectsEmpty` 为真，并且该 (星主, 通道) 在
      **值面名单**（`EMPTY_SPACE_VALUE_PAIRS`：源码里被 `getNumEmptyAffectedCells` 消费的
      8 对）之内；否则棋类等只点亮不消费的通道不成边（`DROP_EMPTY_DISPLAY`）。目标键
      `BAG_CLASS_DST` 是「任意背包实例」类键；具体背包 gid 同样成立（实例层判定）。
    * `contain`：端点类是「背包 → 非背包」，且该对通过**交付设施**判定
      （`contain_applicable`：`sim.delivery.delivery_scope(袋名, dst_gid)["applicable"]`）
      才成立。几何包含关系仍由 `sim/complete_graph.contains`（`:487-499`：背包实体格 ∩
      内容物实体格非空，且内容物不得是背包）给实例级判定；无交付的包内边是常量信息，
      不成边（诊断面按 `no_delivery` 逐袋计数）。
    * `socket`：`dst_gid == SOCKET_ARMOR_DST` 是**非武器类宿主**类键，宝石需在该模式下
      有机制效果（`gem_modes` 含 `armor`）；具体宿主 gid 需 `can_host_socket` 且
      宝石在对应模式（武器/非武器）下有机制效果。
    """
    table = truth if truth is not None else _truth()
    owner = node_of(int(owner_gid))
    kind = str(kind)
    if kind == EDGE_SOCKET:
        if not owner.is_gem:
            return False, DROP_ENDPOINT
        if int(dst_gid) == SOCKET_ARMOR_DST:
            if GEM_MODE_ARMOR in gem_modes(owner.gid):
                return True, KEPT_SOCKET_ARMOR
            return False, DROP_NO_EFFECT
        dst = node_of(int(dst_gid))
        if not dst.can_host_socket:
            return False, DROP_ENDPOINT
        mode = GEM_MODE_WEAPON if host_is_weapon(dst.gid) else GEM_MODE_ARMOR
        if mode not in gem_modes(owner.gid):
            return False, DROP_NO_EFFECT
        return True, (KEPT_SOCKET_WEAPON if mode == GEM_MODE_WEAPON
                      else KEPT_SOCKET_ARMOR)
    if kind == EDGE_EMPTY_SPACE:
        channel = str(channel)
        if channel not in OCCUPY_CHANNELS:
            return False, DROP_CHANNEL
        if int(owner.stars[OCCUPY_CHANNELS.index(channel)]) <= 0:
            return False, DROP_NO_CELLS
        if not table.affects_empty(owner.gid, channel):
            return False, DROP_EMPTY_NO_EFFECT
        if (int(owner.gid), channel) not in _EMPTY_SPACE_VALUE_SET:
            return False, DROP_EMPTY_DISPLAY
        if int(dst_gid) == BAG_CLASS_DST:
            return True, KEPT_EMPTY_SPACE
        if not node_of(int(dst_gid)).is_bag:
            return False, DROP_ENDPOINT
        return True, KEPT_EMPTY_SPACE
    dst = node_of(int(dst_gid))
    if kind == EDGE_OCCUPY:
        channel = str(channel)
        if channel not in OCCUPY_CHANNELS:
            return False, DROP_CHANNEL
        if int(owner.stars[OCCUPY_CHANNELS.index(channel)]) <= 0:
            return False, DROP_NO_CELLS
        if dst.is_bag:
            return False, DROP_BAG_ENDPOINT
        ch_char = table.char(owner.gid, channel, dst.gid)
        if ch_char == CHAR_TRUE:
            return True, KEPT_TRUE
        return False, _char_code(ch_char)
    if kind == EDGE_CONTAIN:
        if not owner.is_bag or not dst.can_be_content:
            return False, DROP_ENDPOINT
        if not contain_applicable(owner.gid, dst.gid):
            return False, DROP_NO_DELIVERY
        return True, KEPT_CONTAIN
    return False, DROP_CHANNEL


def _char_code(ch_char: str) -> str:
    if ch_char == CHAR_FALSE:
        return DROP_FALSE
    if ch_char == CHAR_UNKNOWN:
        return DROP_UNKNOWN
    return DROP_UNRECORDED


def _bump(bucket: dict, key: str, n: int = 1) -> None:
    bucket[str(key)] = int(bucket.get(str(key), 0)) + int(n)



def initial_graph() -> L2FullGraph:
    """层面 1：**工作图**（不做筛选时能连成的图；role=`working`，仅推导与对照）。

    此层**不施加端点类筛选**：星主 × 全部图鉴 gid（含宝石与背包）、宝石 × 全部
    gid、背包 × 全部 gid。生产图才把四种几何边的端点类与几何条件判定进去。
    `empty_space` 在工作图里取「机制名单面」：全部 `affectsEmpty` 的 (星主, 通道) × 27
    个背包 gid（20 对 × 27 = 540），**不做值面筛选**（棋类也保留）——值面筛选属生产图。
    工作图含几何不可达关系（用户 2026-10-30 裁：留作全连接工作图），训练与求解
    入口由 `require_role` 拒收。
    """
    gids = catalog_gids()
    nodes = [node_of(g) for g in gids]
    table = _truth()
    bags = [int(nd.gid) for nd in nodes if nd.is_bag]
    edges: list[L2Edge] = []
    for owner in nodes:
        if not any(owner.stars):
            continue
        for ch, n_cells in zip(OCCUPY_CHANNELS, owner.stars):
            if n_cells <= 0:
                continue
            for dst in gids:
                # 同 gid 自环在类型层合法（同名两件的星位可命中另一件）；
                # 实例层的自环由 `mask` 排除（i == j）。
                edges.append(L2Edge(int(owner.gid), int(dst), EDGE_OCCUPY, str(ch)))
            if table.affects_empty(int(owner.gid), str(ch)):
                for bag in bags:
                    edges.append(L2Edge(int(owner.gid), int(bag),
                                        EDGE_EMPTY_SPACE, str(ch)))
    for src in nodes:
        if not src.is_bag:
            continue
        for dst in nodes:
            if int(dst.gid) == int(src.gid):
                continue
            edges.append(L2Edge(int(src.gid), int(dst.gid), EDGE_CONTAIN))
    for src in nodes:
        if not src.is_gem:
            continue
        for dst in nodes:
            if int(dst.gid) == int(src.gid):
                continue
            edges.append(L2Edge(int(src.gid), int(dst.gid), EDGE_SOCKET))
    edges.sort(key=_edge_sort_key)
    counts = {"nodes": len(nodes), "edges": len(edges)}
    for kind in KINDS:
        counts["edges_" + kind] = sum(1 for e in edges if e.kind == kind)
    return L2FullGraph(role=ROLE_WORKING, nodes=tuple(gids), edges=tuple(edges),
                       counts=counts,
                       diagnostics={"note": "不做筛选的推导面（工作图）"})


def real_graph(*, truth: Any = None, truth_filter: bool = True) -> L2FullGraph:
    """层面 2：**生产图**（`truth_filter=True`，role=`production`）／几何对照图。

    `truth_filter=True`（缺省＝生产图）：
    * `occupy`：目标件为非背包、真值表 **T** 位才成边（背包目标不成边，见
      `truth_of_edge`）。
    * `empty_space`：值面 8 个 (星主, 通道) 各一条**类键边**（`BAG_CLASS_DST`）＝ 8 条；
      棋类 12 对只登记 `empty_space_display_only`。
    * `contain`：端点类成立且通过交付设施判定才成边（背包 → 非背包；判据单源
      `sim/complete_graph.contains` 给实例几何、`contain_applicable` 给交付）——
      无交付的包内边不成边，逐袋登记 `contain_invalid_per_bag`。
    * `socket`：非武器类宿主一条类型级边（`SOCKET_ARMOR_DST` 类键，34 条）
      ＋ 武器宿主逐件（34 × 101 = 3,434 条），共 3,468 条。

    `truth_filter=False`（role=`control`，几何口径）：`occupy` 星格相交即成边（含真值
    F/U/表外，**不含背包目标**——背包是端点类事实，与真值筛选无关），`empty_space` 展开
    到具体背包 gid（8 对 × 27 袋 = 216 条），`contain` 只按端点类收敛（27 袋 × 492 件 =
    13,284 条，含无交付的包内边——交付判定属真值筛选面），
    `socket` **全展开**到具体宿主（34 × 144 = 4,896 条）——与生产图的类键压缩互为对照，
    展开后两者逐条相等（信息量不变，见 `socket_expansion` / `empty_space_expansion`）。

    两种口径都把 `occupy` 的 T/F/U/表外四面计数、背包目标面、`empty_space` 值面/诊断面、
    `contain` 端点类与无交付两面计数、`socket` 模式分布与各不成边原因记入 `diagnostics`，
    供对拍与缺口登记。
    """
    table = truth if truth is not None else _truth()
    gids = catalog_gids()
    nodes = {g: node_of(g) for g in gids}
    bags = [int(g) for g in gids if node_of(g).is_bag]
    edges: list[L2Edge] = []
    diag: dict[str, Any] = {
        "occupy_T": 0, "occupy_F": 0, "occupy_U": 0, "occupy_unrecorded": 0,
        "occupy_owner_unrecorded": 0, "lightning_T": 0,
        "truth_filter": bool(truth_filter),
        "occupy_bag_targets": 0, "occupy_bag_unreachable_T": 0,
        "occupy_kept_T": 0,
        "occupy_dropped": {}, "unrecorded_ch": [], "u_channels": [],
        "dynamic_star_owners": [], "dynamic_occupy_edges": 0,
        "affects_empty_pairs": [], "empty_space_display_only": [],
        "empty_space_value_pairs": 0, "empty_space_class_edges": 0,
        "empty_space_concrete_edges": 0, "empty_space_dropped": {},
        "contain_endpoints": 0,
        "contain_per_bag": {}, "contain_invalid_per_bag": {}, "contain_dropped": {},
        "contain_delivery_per_bag": {},
        "contain_delivery_applicable": 0,
        "dropped_inside_cae": 0, "dropped_inside_endpoint": 0,
        "inventory_gems": 0, "embedded_weapon": 0, "embedded_armor": 0,
        "dropped_charge_no_effect": 0, "star_charge_direct": 0,
        "socket_armor_hosts": 0, "socket_weapon_hosts": 0,
        "socket_class_edges": 0, "socket_weapon_edges": 0,
        "socket_dropped": {}, "gem_mode_face": {}}
    for owner in nodes.values():
        if not any(owner.stars):
            continue
        if not table.values_map(int(owner.gid)):
            diag["occupy_owner_unrecorded"] += 1
        dyn_ch = [str(ch) for ch in OCCUPY_CHANNELS
                  if table.is_dynamic(int(owner.gid), str(ch))]
        if dyn_ch:
            diag["dynamic_star_owners"].append([int(owner.gid), dyn_ch])
        for ch, n_cells in zip(OCCUPY_CHANNELS, owner.stars):
            if n_cells <= 0:
                continue
            recorded = table.values(int(owner.gid), ch) is not None
            if not recorded:
                diag["unrecorded_ch"].append([int(owner.gid), str(ch),
                                              int(len(gids))])
            if table.affects_empty(int(owner.gid), str(ch)):
                pair = [int(owner.gid), str(ch)]
                diag["affects_empty_pairs"].append(pair)
                if (int(owner.gid), str(ch)) not in _EMPTY_SPACE_VALUE_SET:
                    diag["empty_space_display_only"].append(pair)
            n_u = 0
            for dst in nodes.values():
                ch_char = table.char(int(owner.gid), str(ch), int(dst.gid))
                if ch_char == CHAR_TRUE:
                    diag["occupy_T"] += 1
                elif ch_char == CHAR_FALSE:
                    diag["occupy_F"] += 1
                elif ch_char == CHAR_UNKNOWN:
                    diag["occupy_U"] += 1
                    n_u += 1
                else:
                    diag["occupy_unrecorded"] += 1
                if truth_filter:
                    ok, code = truth_of_edge(owner.gid, EDGE_OCCUPY, str(ch),
                                             dst.gid, truth=table)
                    if not ok:
                        if code == DROP_BAG_ENDPOINT:
                            diag["occupy_bag_targets"] += 1
                            if ch_char == CHAR_TRUE:
                                diag["occupy_bag_unreachable_T"] += 1
                        _bump(diag["occupy_dropped"], code)
                        continue
                else:
                    if dst.is_bag:
                        # 端点类事实（背包不能作 occupy 接收件）不受真值筛选影响
                        diag["occupy_bag_targets"] += 1
                        if ch_char == CHAR_TRUE:
                            diag["occupy_bag_unreachable_T"] += 1
                        continue
                    code = KEPT_TRUE
                if code == KEPT_TRUE:
                    diag["occupy_kept_T"] += 1
                if str(ch) in dyn_ch:
                    diag["dynamic_occupy_edges"] += 1
                edges.append(L2Edge(int(owner.gid), int(dst.gid),
                                    EDGE_OCCUPY, str(ch)))
            if n_u:
                diag["u_channels"].append([int(owner.gid), str(ch), int(n_u)])
    # empty_space：生产图收值面类键（8 条），对照图展开到具体背包 gid（8 × 27 = 216）
    for (owner_gid, ch) in EMPTY_SPACE_VALUE_PAIRS:
        ok, code = truth_of_edge(owner_gid, EDGE_EMPTY_SPACE, ch, BAG_CLASS_DST,
                                 truth=table)
        if not ok:
            _bump(diag["empty_space_dropped"], code)
            continue
        diag["empty_space_value_pairs"] += 1
        if truth_filter:
            edges.append(L2Edge(int(owner_gid), BAG_CLASS_DST, EDGE_EMPTY_SPACE,
                                str(ch)))
            diag["empty_space_class_edges"] += 1
        else:
            for bag in bags:
                edges.append(L2Edge(int(owner_gid), int(bag), EDGE_EMPTY_SPACE,
                                    str(ch)))
                diag["empty_space_concrete_edges"] += 1
    # 闪电通道 T 位总数（诊断面）：星主门按闪电星格判定，八件闪电星主全部计入
    i_light = OCCUPY_CHANNELS.index("lightning")
    for owner in nodes.values():
        if int(owner.stars[i_light]) <= 0:
            continue
        vals = table.values(int(owner.gid), "lightning")
        if vals:
            diag["lightning_T"] += sum(1 for c in vals if c == CHAR_TRUE)
    for src in nodes.values():
        if not src.is_bag:
            continue
        n_bag = 0
        n_bad = 0
        for dst in nodes.values():
            if not dst.can_be_content:
                continue
            diag["contain_endpoints"] += 1
            ok, code = truth_of_edge(src.gid, EDGE_CONTAIN, "", dst.gid,
                                     truth=table)
            if not ok and code != DROP_NO_DELIVERY:
                raise L2GraphError("contain 端点类判定异常（%s → %s）：%s"
                                   % (src.name, dst.name, code))
            if not ok and truth_filter:
                _bump(diag["contain_dropped"], code)
                n_bad += 1
                continue
            edges.append(L2Edge(int(src.gid), int(dst.gid), EDGE_CONTAIN))
            n_bag += 1
        diag["contain_per_bag"][str(int(src.gid))] = int(n_bag)
        if truth_filter:
            diag["contain_invalid_per_bag"][str(int(src.gid))] = int(n_bad)
    for src in nodes.values():
        if not src.is_gem:
            continue
        modes = gem_modes(src.gid)
        diag["gem_mode_face"][str(int(src.gid))] = list(modes)
        if truth_filter:
            if GEM_MODE_ARMOR in modes:
                edges.append(L2Edge(int(src.gid), SOCKET_ARMOR_DST, EDGE_SOCKET))
                diag["socket_class_edges"] += 1
            else:
                _bump(diag["socket_dropped"], "armor_no_effect")
        for dst in nodes.values():
            if not dst.can_host_socket:
                continue
            mode = GEM_MODE_WEAPON if host_is_weapon(dst.gid) else GEM_MODE_ARMOR
            if mode not in modes:
                _bump(diag["socket_dropped"], mode + "_no_effect")
                continue
            if mode == GEM_MODE_WEAPON:
                edges.append(L2Edge(int(src.gid), int(dst.gid), EDGE_SOCKET))
                diag["socket_weapon_edges"] += 1
            elif not truth_filter:
                # 对照图：非武器宿主全展开到具体件（生产图用类键压缩）
                edges.append(L2Edge(int(src.gid), int(dst.gid), EDGE_SOCKET))
    diag["socket_armor_hosts"] = sum(
        1 for d in nodes.values()
        if d.can_host_socket and not host_is_weapon(d.gid))
    diag["socket_weapon_hosts"] = sum(
        1 for d in nodes.values()
        if d.can_host_socket and host_is_weapon(d.gid))
    diag["contain_delivery_applicable"] = int(
        delivery_face(edges)["applicable"])
    diag["empty_space_value_set"] = [list(p) for p in EMPTY_SPACE_VALUE_PAIRS]
    edges.sort(key=_edge_sort_key)
    counts = {"nodes": len(nodes), "edges": len(edges)}
    for kind in KINDS:
        counts["edges_" + kind] = sum(1 for e in edges if e.kind == kind)
    diag["truth_sha256"] = getattr(table, "sha256", None)
    return L2FullGraph(
        role=(ROLE_PRODUCTION if truth_filter else ROLE_CONTROL),
        nodes=tuple(gids), edges=tuple(edges), counts=counts, diagnostics=diag)


def delivery_face(edges: Iterable[L2Edge]) -> dict:
    """内容物边（`AffectsInside`／类型级 `contain`）的**交付面对拍**（消费侧标记面）。

    对每条内容物边问 `sim/delivery.delivery_scope(袋名, 目标)["applicable"]`，
    返回 `{per_bag: {袋 gid: 命中数}, applicable: 总数, dropped: 总数, reasons: {...}}`。
    关系定义只留 `Bag.canApplyEffect`（`inside_applicable`），交付面按边另记（用户裁决
    D0306）：布局图的内容物边 `dropped` 即「有 cae 命中但无直达交付／无计数边际」的条数。
    """
    d = _delivery_mod()
    per_bag: dict[str, int] = {}
    reasons: dict[str, int] = {}
    total = hit = 0
    for e in edges:
        if str(e.kind) not in (EDGE_CONTAIN, LAYOUT_INSIDE):
            continue
        total += 1
        scope = d.delivery_scope(node_of(e.src).name, int(e.dst))
        if scope["applicable"]:
            hit += 1
            per_bag[str(int(e.src))] = int(per_bag.get(str(int(e.src)), 0)) + 1
        else:
            reason = "%s:%s" % (str(scope.get("edge_model") or "?"),
                                str(scope.get("reason") or "?"))
            _bump(reasons, reason)
    return {"per_bag": per_bag, "applicable": int(hit),
            "dropped": int(total - hit), "reasons": reasons}


def _class_expansion(graph: L2FullGraph, *, kind: str, class_dst: int,
                     expand_targets: Sequence[int],
                     valid_targets: Sequence[int], where: str
                     ) -> tuple[frozenset, dict]:
    """类键边 → 具体 gid 边（共用展开逻辑；`socket` 与 `empty_space` 共用）。

    `class_dst` 是「匹配任意 `expand_targets`」的哨兵目标键；非类键边原样保留，且其
    目标必须落在 `valid_targets` 内（否则硬报错，不静默丢边）。`socket` 的非类键边是
    武器逐件边，故可匹配面 = 非武器宿主 ∪ 武器宿主，而类键只展开到非武器宿主。
    """
    valid = {int(t) for t in valid_targets}
    out: set = set()
    n_class = n_concrete = 0
    for e in graph.edges:
        if str(e.kind) != str(kind):
            continue
        if int(e.dst) == int(class_dst):
            n_class += 1
            for t in expand_targets:
                out.add(L2Edge(int(e.src), int(t), str(kind), str(e.channel)))
        else:
            n_concrete += 1
            if int(e.dst) not in valid:
                raise L2GraphError("%s：%s 边指向非匹配目标：%r" % (where, kind, e))
            out.add(e)
    return frozenset(out), {"class_edges": int(n_class),
                            "concrete_edges": int(n_concrete),
                            "expanded": len(out)}


def socket_expansion(graph: L2FullGraph) -> tuple[frozenset, dict]:
    """`socket` 边按宿主逐个展开 → (实例级边键集, 统计)。

    生产图的非武器类键 `(gem, SOCKET_ARMOR_DST)` 展开成「该宝石 × 每个非武器宿主
    具体 gid」；武器边原样保留。展开结果与对照图（`truth_filter=False`）的 socket
    边集逐条相等——这就是「类键压缩不减少信息」的判据（S5.863 验收）。
    """
    hosts = [node_of(g) for g in graph.nodes]
    armor_hosts = [h.gid for h in hosts
                   if h.can_host_socket and not host_is_weapon(h.gid)]
    weapon_hosts = [h.gid for h in hosts
                    if h.can_host_socket and host_is_weapon(h.gid)]
    out, stat = _class_expansion(graph, kind=EDGE_SOCKET,
                                 class_dst=SOCKET_ARMOR_DST,
                                 expand_targets=armor_hosts,
                                 valid_targets=armor_hosts + weapon_hosts,
                                 where="socket_expansion")
    stat["armor_hosts"] = len(armor_hosts)
    stat["weapon_edges"] = stat.pop("concrete_edges")
    return out, stat


def empty_space_expansion(graph: L2FullGraph) -> tuple[frozenset, dict]:
    """`empty_space` 边按背包逐个展开 → (实例级边键集, 统计)。

    生产图的值面类键 `(星主, BAG_CLASS_DST)` 展开成「该星主 × 每个背包 gid」（8 × 27 =
    216）；对照图（`truth_filter=False`）本就是具体 gid 边、原样返回。展开后两者逐条
    相等——「类键压缩不减少信息」对第四类边同样成立（见 `check()`）。
    """
    bags = [int(g) for g in graph.nodes if node_of(g).is_bag]
    out, stat = _class_expansion(graph, kind=EDGE_EMPTY_SPACE,
                                 class_dst=BAG_CLASS_DST, expand_targets=bags,
                                 valid_targets=bags,
                                 where="empty_space_expansion")
    stat["bags"] = len(bags)
    return out, stat



# ===========================================================================
# 三、掩码（物品集 → 候选图）
# ===========================================================================
@dataclass(frozen=True)
class CandidateGraph:
    """候选图（实例级）：`nodes` = 统一点集（宝石实例与普通件同列，序即实例下标）。

    四种关系对宝石实例与普通件同口径：宝石实例可作 `contain` 内容物、可作 `occupy`
    与 `empty_space` 的接收端（占格态）、可作 `occupy`／`empty_space` 的星主端（Wisp）、
    也可作 `socket` 的源端（插槽态）。该实例最终落在哪一态由求解器决定，候选图不编码。

    `edges` 元素 = `(src, dst, kind, channel)`（int,int,str,str），确定性序
    （src, dst, kind 序, channel 序）。`empty_space` 边的实例条件是「接收背包的被星格
    覆盖格为空」，由类名表达，不另设条件集合。
    """

    gids: tuple[int, ...]              # 统一点集：逐实例 gid（宝石实例与普通件同列）
    n_gems: int                        # 宝石实例数（判据 = 图鉴静态面 is_gem）
    edges: tuple[tuple[int, int, str, str], ...]
    counts: Mapping[str, int]
    diagnostics: Mapping[str, Any]


def mask(graph: L2FullGraph, gids: Sequence[int]) -> CandidateGraph:
    """全量图 × 统一点集 → 候选图（遮掉不在集合的点与相关边）。

    `gids` = **统一点集**的实例 gid 序列（宝石实例与普通件同列，序即实例下标）。宝石
    实例判据取图鉴静态面 `node_of(gid).is_gem`——不需另传宝石面，也不按位置分段。

    宝石实例与普通件同口径进四类关系：作为 `occupy`／`empty_space` 的星主端（Wisp 的
    8 个 primary 星格）、作为 `occupy`／`empty_space` 的接收端（占格态）、作为 `contain`
    的内容物、作为 `socket` 的源端（插槽态）。

    `socket` 与 `empty_space` 的**类键都在这里展开成实例层**：非武器宿主用
    `(宝石, SOCKET_ARMOR_DST)` 查表、命中即对该宿主实例成一条边（武器宿主用具体 gid
    查表）；任意背包用 `(星主, BAG_CLASS_DST)` 查表、命中即对该背包实例成一条边。
    故候选图与布局图始终是「宝石实例 × 具体宿主实例」「星主实例 × 背包实例」，压缩只
    发生在类型级图。
    """
    all_gids = tuple(int(g) for g in gids)
    nodes = [node_of(g) for g in all_gids]
    idx = graph.edge_index()
    out: list[tuple[int, int, str, str]] = []
    n = len(all_gids)
    for i in range(n):
        src = nodes[i]
        for j in range(n):
            if i == j:
                continue
            dst = nodes[j]
            for ch in OCCUPY_CHANNELS:
                if L2Edge(src.gid, dst.gid, EDGE_OCCUPY, ch) in idx:
                    out.append((i, j, EDGE_OCCUPY, ch))
                if not dst.is_bag:
                    continue
                if (L2Edge(src.gid, BAG_CLASS_DST, EDGE_EMPTY_SPACE, ch) in idx
                        or L2Edge(src.gid, dst.gid, EDGE_EMPTY_SPACE, ch) in idx):
                    out.append((i, j, EDGE_EMPTY_SPACE, ch))
            if src.is_bag and dst.can_be_content:
                if L2Edge(src.gid, dst.gid, EDGE_CONTAIN) in idx:
                    out.append((i, j, EDGE_CONTAIN, ""))
    for k in range(n):
        gem = nodes[k]
        if not gem.is_gem:
            continue
        for j in range(n):
            dst = nodes[j]
            if not dst.can_host_socket:
                continue
            concrete = L2Edge(int(gem.gid), dst.gid, EDGE_SOCKET)
            hit = (concrete in idx if host_is_weapon(dst.gid) else
                   (L2Edge(int(gem.gid), SOCKET_ARMOR_DST, EDGE_SOCKET) in idx
                    or concrete in idx))
            if hit:
                out.append((k, j, EDGE_SOCKET, ""))
    out.sort(key=lambda e: (int(e[0]), int(e[1]), _kind_rank(str(e[2])),
                            (OCCUPY_CHANNELS.index(e[3])
                             if e[3] in OCCUPY_CHANNELS else 9)))
    n_gems = sum(1 for nd in nodes if nd.is_gem)
    counts = {"nodes": n, "n_gems": int(n_gems), "edges": len(out)}
    for kind in KINDS:
        counts["edges_" + kind] = sum(1 for e in out if e[2] == kind)
    return CandidateGraph(gids=all_gids, n_gems=int(n_gems), edges=tuple(out),
                          counts=counts,
                          diagnostics={"role": graph.role,
                                       "truth_filter": bool(
                                           graph.diagnostics.get("truth_filter")),
                                       "n_nodes_full": len(graph.nodes)})


# ===========================================================================
# 四、布局图（唯一设施：布局摆放集 → 点＋边）
# ===========================================================================
SCHEMA_LAYOUT = "bpb.layout.l2_graph.layout.v1"

#: 布局图的实例级边类名（与 `sim/complete_graph` 的图词汇同形）。
#: 背包内容物边取源码枚举词汇 `AffectsInside`（`Core/Inventory.gd:22-32`；用户裁决 D0306
#: 的改名面）；充能接收面独立成一类（用户裁决 D0307）。
LAYOUT_INSIDE = "AffectsInside"
LAYOUT_EMBEDDED = "embedded"
LAYOUT_EMPTY_SPACE = EDGE_EMPTY_SPACE
LAYOUT_CHARGE_STEP = "charge_step"
LAYOUT_CHARGE_RECV = "charge_received"
LAYOUT_CARD_CHAIN = "card_chain"

#: 布局图的边类（序 = 同类边内部排序位次、也是输出面位次）：四星位通道 ＋ 内容物 ＋
#: 镶嵌 ＋ 空包格 ＋ 充能弹道 ＋ 充能接收 ＋ 卡链。
LAYOUT_KINDS: tuple[str, ...] = (
    "primary", "secondary", "tertiary", "lightning",
    LAYOUT_INSIDE, LAYOUT_EMBEDDED, LAYOUT_EMPTY_SPACE, LAYOUT_CHARGE_STEP,
    LAYOUT_CHARGE_RECV, LAYOUT_CARD_CHAIN)
#: 星位类边：通道名即 kind，`channel` 字段留空；命中格数进 `count`。
STAR_LAYOUT_KINDS: tuple[str, ...] = ("primary", "secondary", "tertiary",
                                      "lightning")

#: 布局图边类 → 类型级四类边名（**候选图 `mask` 的键形态，属类型级图词汇**，不是观测
#: 编码的关系通道；观测面通道见表 `sim/obs_encode_schema.REL_CHANNELS`）：星位四通道归
#: `occupy`、内容物归 `contain`、镶嵌归 `socket`、空包格归 `empty_space`。
#: `charge_step`、`charge_received`、`card_chain` 与全盘作用／合成绑定无类型级对应物
#: （纯实例面），不入本映射。
TYPE_KIND_OF_LAYOUT_KIND: Mapping[str, str] = {
    "primary": EDGE_OCCUPY, "secondary": EDGE_OCCUPY,
    "tertiary": EDGE_OCCUPY, "lightning": EDGE_OCCUPY,
    LAYOUT_INSIDE: EDGE_CONTAIN, LAYOUT_EMBEDDED: EDGE_SOCKET,
    LAYOUT_EMPTY_SPACE: EDGE_EMPTY_SPACE,
}


def canonical_order(rows: Sequence[Sequence[int]]) -> tuple[int, ...]:
    """布局行集 → 规范行序（`(gid, y, x, rot)` 升序；等值保输入序）。

    返回输入行下标序：输出第 k 位 = 输入第 `order[k]` 行。规范序是实例身份的定义面
    （`layout_l2_graph` 的点位次 = 本序），与输入行序无关。
    """
    keyed = []
    for i, r in enumerate(rows):
        keyed.append((int(r[0]), int(r[2]), int(r[1]), int(r[3]), int(i)))
    keyed.sort()
    return tuple(int(k[-1]) for k in keyed)


def canonical_rows(rows: Sequence[Sequence[int]]) -> list[list[int]]:
    """布局行集 → 规范序行（内容不变、仅换序；`[gid, x, y, rot]` 四元列表）。"""
    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    return [rows_l[i] for i in canonical_order(rows_l)]


def embedded_host_rows(rows: Sequence[Sequence[int]]) -> tuple[int, ...]:
    """布局行集（含宝石行）→ 逐行镶嵌宿主行位（−1 = 未镶入）。

    判据同 `_embedded_hosts`：宝石行的 `(x, y)` 等于某宿主（非宝石、有插槽）的锚点即
    镶入该件；同锚点多件宿主属布局歧义、宝石数超插槽数属超容量（硬报错，不猜宿主）。
    槽位序 = 同锚点宝石的 gid 升序（同 gid 可交换不可分），宿主行位与行序一起还原
    镶嵌面。
    """
    from sim.board_parse import parse_layout
    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    placed, problems = parse_layout(rows_l)
    if len(placed) != len(rows_l):
        raise L2GraphError(
            "embedded_host_rows：布局行被剔除（%d 行 → %d 件；%s）"
            % (len(rows_l), len(placed), (problems or ["?"])[0]))
    return tuple(_embedded_hosts([set(p.occ) for p in placed],
                                 [int(p.gid) for p in placed]))


@dataclass(frozen=True)
class LayoutEdge:
    """一条实例级 L2 边：规范序位次对 + 边类 + 计数。

    `count` 的取值面：星位四通道与 `empty_space` = 该通道星格对同一目标的**命中格数**
    （重复格不去重）；`charge_step` = 同一 (发射体, 目标, 步) 的**路径条数**；
    `AffectsInside`／`embedded`／`charge_received`／`card_chain` = 1。
    `channel` 只在两类边上给值：`empty_space` 给值面通道名（值面 8 对逐对唯一一条
    通道）、`charge_received` 给驱动路（`cells`／`lightning`，两路并列）；星位类的通道
    已编码在 `kind` 里。结构字段口径 = `sim/edge_lab.py::STRUCT_FIELDS` 的擦除后
    投影：`embedded` 带 `gem_mode`（`GemMode` 四值符号）与 `socket_index`、
    `charge_step` 带 `step`、`card_chain` 带 `rank`；`AffectsInside` 带交付面标记
    `delivery`（`delivery`／`count_marginal`／`none`，消费侧读取，不进关系定义）。
    `scale` 是归一分母（`charge_step` 取路径格数、`card_chain` 取链长；其余 -1），
    供 `sim/rel_channels.py` 折成定点通道值。
    """

    src: int
    dst: int
    kind: str
    count: int = 1
    channel: str = ""
    gem_mode: str = ""
    socket_index: int = -1
    step: int = -1
    rank: int = -1
    delivery: str = ""
    scale: int = -1

    def sort_key(self) -> tuple:
        ch_rank = (OCCUPY_CHANNELS.index(self.channel)
                   if self.channel in OCCUPY_CHANNELS else len(OCCUPY_CHANNELS))
        return (int(self.src), int(self.dst), LAYOUT_KINDS.index(str(self.kind)),
                ch_rank, int(self.step), int(self.rank), int(self.socket_index))

    def weight_key(self, src_gid: int, dst_gid: int) -> tuple:
        """边权键 `(源 gid, 目标 gid, kind, channel)`（缺省位为空串）。

        与 `train/l2_weight_table.py::WeightTable` 的边表主键同形；结构字段
        （`gem_mode`／`socket_index`／`step`／`rank`／`delivery`）不入键。
        """
        return (int(src_gid), int(dst_gid), str(self.kind), str(self.channel))

    def as_dict(self) -> dict:
        doc: dict[str, Any] = {"src": int(self.src), "dst": int(self.dst),
                               "kind": str(self.kind), "count": int(self.count)}
        if self.kind == LAYOUT_EMPTY_SPACE:
            doc["channel"] = str(self.channel)
        if self.kind == LAYOUT_EMBEDDED:
            doc["gem_mode"] = str(self.gem_mode)
            doc["socket_index"] = int(self.socket_index)
        if self.kind == LAYOUT_CHARGE_STEP:
            doc["step"] = int(self.step)
        if self.kind == LAYOUT_CHARGE_RECV:
            doc["via"] = str(self.channel)
        if self.kind == LAYOUT_CARD_CHAIN:
            doc["rank"] = int(self.rank)
        if self.kind == LAYOUT_INSIDE:
            doc["delivery"] = str(self.delivery)
        return doc


@dataclass(frozen=True)
class L2LayoutGraph:
    """布局 L2 图：点 = 规范序 gid 序列（位置即实例身份），边 = 实例级边表。

    `order[k]` = 规范序第 k 位对应的输入行下标（外部索引换算的唯一出口）。
    `counts` 逐边类计数（`edges_<kind>` 逐类、`edges_relation` 四类关系可表达的边数）；
    `diagnostics` 记逐板过滤面计数；`score` 只在注入权重时产出。
    """

    gids: tuple[int, ...]
    edges: tuple[LayoutEdge, ...]
    order: tuple[int, ...]
    counts: Mapping[str, int]
    diagnostics: Mapping[str, Any]
    score: float | None = None

    def relation_keys(self, *, by_row: bool = False) -> frozenset:
        """四类关系键集 `{(src, dst, kind, channel)}`（候选图 `mask` 的键形态）。

        `by_row=False`（缺省）下标取规范序位次；`by_row=True` 取输入行下标
        （`order` 换算），供带插槽面的数据面与行序口径的调用方使用。`charge_step`
        与 `card_chain` 无四类对应物，不入本键集。
        """
        idx = list(self.order) if by_row else list(range(len(self.gids)))
        out = set()
        for e in self.edges:
            rel = TYPE_KIND_OF_LAYOUT_KIND.get(str(e.kind))
            if rel is None:
                continue
            ch = (str(e.kind) if e.kind in STAR_LAYOUT_KINDS
                  else (str(e.channel) if e.kind == EDGE_EMPTY_SPACE else ""))
            out.add((idx[int(e.src)], idx[int(e.dst)], rel, ch))
        return frozenset(out)

    def as_dict(self) -> dict:
        doc: dict[str, Any] = {
            "schema": SCHEMA_LAYOUT,
            "gids": [int(g) for g in self.gids],
            "edges": [e.as_dict() for e in self.edges],
            "counts": {str(k): int(v) for k, v in self.counts.items()},
        }
        if self.score is not None:
            doc["score"] = float(self.score)
        return doc


#: 族类 `CHARGE_PATHS` 常量缓存（gid → 路径表；`sim/families.py` 为单源）
_CHARGE_PATHS_CACHE: dict[int, tuple] = {}


def _charge_paths(gid: int) -> tuple:
    """gid → 发射体充能路径（topLeft 相对 rot0 偏移表；无该属性 → 空）。

    单源＝族类常量 `CHARGE_PATHS`（`sim/families.py`，`sim/run_engine.py:
    _attach_charge_specs` 同源读取）；族类未登记 → 无路径（回退类无该属性）。
    """
    key = int(gid)
    got = _CHARGE_PATHS_CACHE.get(key)
    if got is None:
        from sim.families import REGISTRY
        cls = REGISTRY.get(node_of(key).name)
        got = tuple(tuple((int(dx), int(dy)) for dx, dy in path)
                    for path in (getattr(cls, "CHARGE_PATHS", ()) or ()))
        _CHARGE_PATHS_CACHE[key] = got
    return got


def _shape_hw(gid: int) -> tuple[int, int]:
    """gid → rot0 形状 (行数, 列数)（`layout/item_master.shape` 单源）。"""
    from item_master import shape as master_shape
    shp = master_shape(int(gid))
    return (len(shp), len(shp[0]) if shp else 0)


def _embedded_hosts(occ: Sequence[set], gids: Sequence[int]) -> list[int]:
    """宝石行 → 镶嵌宿主（−1 = 未镶入）；判据单源 = `gem_anchor.hosts_of`。

    判据：宝石行 `(x, y)` 等于某宿主（非宝石、有插槽）的**锚点**（占格按 `(x, y)`
    字典序的最小格），且该锚点上的宝石数不超过宿主插槽数；同锚点按 gid 升序取前
    `插槽数` 颗。与多件宿主同锚点属布局歧义、宝石数超插槽数属超容量——两者都硬报错
    （不猜宿主、不夹取）。背包类物品无插槽（`socket_cells` 无 `Bag` 条目），宝石落在
    背包格上按平铺态（占格）。
    """
    anchors = [GA.anchor_of(cells) for cells in occ]
    try:
        return list(GA.hosts_of(anchors, [int(g) for g in gids]))
    except GA.GemAnchorError as exc:
        raise L2GraphError(str(exc)) from exc


def _score_of(gids: Sequence[int], edges: Sequence[LayoutEdge],
              edge_weight: Mapping | None, node_weight: Mapping | None) -> float:
    """布局分数 = Σ（边注入权重 × `count`）＋ Σ 在位实例的点权重（未登记键按 0）。"""
    total = 0.0
    if edge_weight is not None:
        for e in edges:
            w = float(edge_weight.get(
                e.weight_key(int(gids[e.src]), int(gids[e.dst])), 0.0))
            total += w * int(e.count)
    if node_weight is not None:
        for g in gids:
            total += float(node_weight.get(int(g), 0.0))
    return total


def _card_chain_edges(placed: Sequence[Any], active: Sequence[bool]
                      ) -> list[LayoutEdge]:
    """卡链：甲板 → 链上每卡（`rank` = 链位，0 起）。

    走链单源 = `sim/run_engine.card_chain_walk`（甲板 primary 星格逐张取 `Card` 件，
    直到重复或落空），与 `sim/complete_graph` 的卡链装配同源。`active` 为假的行
    （镶入态宝石）不参与走链，占格面因此与装配面一致。
    """
    from sim.run_engine import card_chain_walk
    idx = [i for i in range(len(placed)) if active[i]]
    items = [placed[i] for i in idx]
    deck_i, order = card_chain_walk(items, lambda k: items[k].stars)
    if deck_i is None:
        return []
    return [LayoutEdge(int(idx[deck_i]), int(idx[j]), LAYOUT_CARD_CHAIN,
                       rank=int(k), scale=int(len(order)))
            for k, j in enumerate(order)]


def layout_l2_graph(rows: Sequence[Sequence[int]], *,
                    edge_weight: Mapping | None = None,
                    node_weight: Mapping | None = None,
                    truth: Any = None) -> L2LayoutGraph:
    """布局摆放集 → L2 图（点＋边）。**布局 → L2 图的唯一设施。**

    输入 `rows = [[gid, x, y, rot], ...]`（多重集，含宝石行），不接插槽面与 pd 面。
    点集 = 规范行序（`canonical_order`，`gid → y → x → rot` 升序）的 gid 序列，
    位置即实例身份；每个输入行都出点（无边也出）。宝石行的 `(x, y)` 等于某宿主（非
    宝石、有插槽）的锚点即表达镶嵌（判据单源 `gem_anchor.hosts_of`；同锚点可多颗，
    上限 = 宿主插槽数）；镶入态宝石不再占格、不产星位边、也不作星位目标。

    边类与方向（`LAYOUT_KINDS`）：`primary`／`secondary`／`tertiary`／`lightning`
    星主 → 命中件（`count` = 该通道命中格数）；`contains` 背包 → 内容物；
    `embedded` 宝石 → 宿主（`gem_mode` = 宿主两态）；`empty_space` 星主 → 背包
    （星格落在背包空格上）；`charge_step` 发射体 → 命中件（`step` = 路径步号，
    `count` = 命中该步的路径条数，路径号擦除）；`card_chain` 甲板 → 链上卡
    （`rank` = 链位）。

    判据面两层：
    * **类型级常量过滤**（本设施内施用）：星位边的目标不得是背包；`contains` 过交付
      设施判定（`truth_of_edge` 的 contain 分支）；`empty_space` 只收值面 8 对
      （`EMPTY_SPACE_VALUE_PAIRS`）。
    * **逐板几何真值**：真值表 T 位（`truth_of_edge`，与生产图同一判据）、星格命中
      （背包空格按 `isCellEmpty`：格在背包占格且不在物品占格）、卡链走链
      （`sim/run_engine.card_chain_walk`）。真值由边集本身表达。

    `edge_weight`／`node_weight` 为可选权重注入；两者皆 `None`（缺省）时不产 `score`
    字段、输出逐字节不变。边权键＝`(源 gid, 目标 gid, kind, channel)`
    （`LayoutEdge.weight_key`；星位类 `channel` 空串、`empty_space` 取通道名），
    点权键＝gid。`score` = Σ（边注入权重 × `count`）＋ Σ 在位实例的点权重。
    """
    from sim.board_parse import parse_layout

    from row_geom import rotate_rel_cells
    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    order = canonical_order(rows_l)
    raw, problems = parse_layout(rows_l)
    if len(raw) != len(rows_l):
        raise L2GraphError("layout_l2_graph：布局行被剔除（%d 行 → %d 件；%s）"
                           "——点全覆盖要求逐行对应"
                           % (len(rows_l), len(raw), (problems or ["?"])[0]))
    placed = [raw[i] for i in order]
    n = len(placed)
    nodes = [node_of(p.gid) for p in placed]
    table = truth if truth is not None else _truth()
    # 实例面单源：行几何（`layout.row_geom`）＋星格四通道出边（`layout.rel_star`，
    # 含 E3 去重）
    geoms = RG.row_geoms([[int(p.gid), int(p.x), int(p.y), int(p.rot)]
                          for p in placed])
    try:
        board = RS.StarBoard.from_geoms(geoms, table)
    except RS.RelStarError as exc:
        raise L2GraphError(str(exc)) from exc
    faces = [dict(g.faces()) for g in geoms]
    occ = [set(p.occ) for p in placed]
    is_gem = [bool(nd.is_gem) for nd in nodes]
    is_bag = [bool(nd.is_bag) for nd in nodes]
    host = _embedded_hosts(occ, [int(p.gid) for p in placed])
    active = [occ[i] if host[i] < 0 else set() for i in range(n)]
    filled: set = set()
    for i in range(n):
        if not is_bag[i]:
            filled |= active[i]
    out: list[LayoutEdge] = []
    diag: dict[str, Any] = {
        "rows": int(n), "embedded": sum(1 for h in host if h >= 0),
        "dropped_bag_target": 0,
        "dropped_truth": 0, "display_only": 0, "problems": len(problems),
    }
    # 星位四通道：星主 → 命中件（判据 E1＋E3 单源 `layout.rel_star.star_edges_of`）
    for i in range(n):
        for dst, ch_i, count in RS.star_edges_of(board, i, table, diag=diag):
            out.append(LayoutEdge(int(i), int(dst), RG.CHANNELS[int(ch_i)],
                                  int(count)))
    # 空包格：星主 → 背包（星格落在背包空格上；值面 8 对逐对唯一一条通道）
    for i in range(n):
        if is_bag[i] or host[i] >= 0:
            continue
        for ch in OCCUPY_CHANNELS:
            cells = faces[i].get(ch, ())
            if not cells:
                continue
            ok, code = truth_of_edge(nodes[i].gid, EDGE_EMPTY_SPACE, ch,
                                     BAG_CLASS_DST, truth=table)
            if not ok:
                if code == DROP_EMPTY_DISPLAY:
                    diag["display_only"] += 1
                continue
            for b in range(n):
                if not is_bag[b]:
                    continue
                hits = sum(1 for c in cells if c in occ[b] and c not in filled)
                if hits:
                    out.append(LayoutEdge(i, b, LAYOUT_EMPTY_SPACE, int(hits),
                                          channel=str(ch)))
    # 内容物：背包 → 内容物（判据 E4 单源 `layout.rel_inside`；交付面挂边作标记）
    charge_board = RC.ChargeBoard.from_board(board, [[int(p.gid), int(p.x), int(p.y),
                                                      int(p.rot)] for p in placed])
    for i in RS.positions(board):
        if not is_bag[i]:
            continue
        for j in RI.inside_edges_of(board, i, diag=diag):
            out.append(LayoutEdge(
                int(i), int(j), LAYOUT_INSIDE,
                delivery=inside_delivery(nodes[i].gid, nodes[int(j)].gid)))
    # 镶嵌：宝石 → 宿主（判据 E5 单源 `layout.rel_embed`；`GemMode` 四值 ＋ 槽位号）
    gems_at = [i for i in RS.positions(board) if board.is_gem_of(i)]
    for i in gems_at:
        mode, host_pos, idx = RE.embed_of(board, i, gems=gems_at)
        if host_pos is None:
            continue
        out.append(LayoutEdge(int(i), int(host_pos), LAYOUT_EMBEDDED,
                              gem_mode=str(mode), socket_index=int(idx)))
    # 充能步：发射体 → 命中件（路径号擦除，同一 (目标, 步) 的路径条数进 count）
    for i in range(n):
        if is_bag[i] or host[i] >= 0:
            continue
        paths = _charge_paths(nodes[i].gid)
        if not paths:
            continue
        n_steps = max(len(path) for path in paths)
        p = placed[i]
        h, w = _shape_hw(nodes[i].gid)
        steps: dict[tuple[int, int], int] = {}
        for path in paths:
            for si, (dx, dy) in enumerate(rotate_rel_cells(path, h, w,
                                                           int(p.rot))):
                j = RC.owner_of(charge_board,
                                (int(p.x) + int(dx), int(p.y) + int(dy)))
                if j is None or j == i:
                    continue
                key = (int(si), int(j))
                steps[key] = steps.get(key, 0) + 1
        for (si, j), cnt in sorted(steps.items()):
            out.append(LayoutEdge(i, j, LAYOUT_CHARGE_STEP, int(cnt),
                                  step=int(si), scale=int(n_steps)))
    # 充能接收：发射体 → 接收件（判据单源 `layout.rel_charge_recv`；不带步号）
    for i in range(n):
        for j, via in RC.charge_received_edges_of(charge_board, i, table,
                                                  diag=diag):
            out.append(LayoutEdge(int(i), int(j), LAYOUT_CHARGE_RECV, 1,
                                  channel=str(via)))
    # 卡链：甲板 → 链上卡（rank = 链位）
    out.extend(_card_chain_edges(placed, [bool(a) for a in active]))
    out.sort(key=LayoutEdge.sort_key)
    counts: dict[str, int] = {"nodes": int(n), "edges": len(out)}
    for kind in LAYOUT_KINDS:
        counts["edges_" + kind] = sum(1 for e in out if e.kind == kind)
    counts["edges_relation"] = sum(1 for e in out
                                   if str(e.kind) in TYPE_KIND_OF_LAYOUT_KIND)
    face = delivery_face(
        L2Edge(int(nodes[int(e.src)].gid), int(nodes[int(e.dst)].gid), LAYOUT_INSIDE)
        for e in out if e.kind == LAYOUT_INSIDE)
    diag["contain_per_bag"] = face["per_bag"]
    diag["contain_delivery_applicable"] = int(face["applicable"])
    diag["contain_delivery_dropped"] = int(face["dropped"])
    gids = tuple(int(nd.gid) for nd in nodes)
    score = (None if edge_weight is None and node_weight is None
             else _score_of(gids, out, edge_weight, node_weight))
    return L2LayoutGraph(gids=gids, edges=tuple(out),
                         order=tuple(int(i) for i in order), counts=counts,
                         diagnostics=diag, score=score)


def sv_row_gid(name: str) -> int:
    """物品名 → gid（CSV 单源；未知名硬报错）。"""
    row = row_by_id_by_name(name)
    if row is None:
        raise L2GraphError("未知物品名 %r（CSV 无此行）" % (name,))
    return int(row["id"])


def row_by_id_by_name(name: str) -> Mapping[str, Any] | None:
    from item_data_csv import row_by_name
    return row_by_name(str(name))


def label_stats(cand: CandidateGraph, graph: L2LayoutGraph) -> dict:
    """候选图 × 布局图 → 边标签面读数（逐类正负计数 + 未覆盖正例）。

    两侧实例集约定：布局图的行集与候选图 `gids` 同域同序（盘面件在前、宝石行在其后），
    故布局图的关系键按 `order` 换算到输入行下标后与候选图下标同域。
    """
    pos = graph.relation_keys(by_row=True)
    cand_set = set(cand.edges)
    out = {"edges": len(cand.edges), "pos": 0, "uncovered_pos": 0}
    for kind in KINDS:
        sub = [e for e in cand.edges if e[2] == kind]
        p = sum(1 for e in sub if e in pos)
        out["edges_" + kind] = len(sub)
        out["pos_" + kind] = int(p)
        out["pos"] += int(p)
    by_kind: dict[str, int] = {}
    for e in pos - cand_set:
        by_kind[str(e[2])] = by_kind.get(str(e[2]), 0) + 1
    out["uncovered_pos"] = len(pos - cand_set)
    out["uncovered_pos_by_kind"] = by_kind
    return out


# ===========================================================================
# 五、命令行自检（`--check`）
# ===========================================================================
#: `--check` 用的夹具盘面：容器 + 星主 + 接收件 + 长矛（空背包条件）+ 药剂（动态星格）
_CHECK_BOARD = ((252, 0, 0, 0),        # Vineweave Basket（3×3 容器）
                (10, 0, 1, 0),         # Whetstone（primary 2 星格）
                (45, 1, 1, 0),         # Bloody Dagger（两格接收件）
                (14, 6, 6, 0),         # Spear（affectsEmpty 全通道）
                (19, 8, 8, 0))         # Health Potion（动态星格星主）

#: 夹具盘面（empty_space 面）：长矛星格落在容器空格上（`empty_space` 的实例条件）
_EMPTY_SPACE_BOARD = ((252, 0, 0, 0),  # Vineweave Basket（3×3，占 x0-2 / y0-2）
                      (14, 0, 6, 0))   # Spear（星格 x=0 / y=1..5 ⇒ 命中 (0,1)/(0,2)）

#: 夹具盘面（socket 面）：武器宿主 + 非武器宿主，各镶一颗宝石（宝石行取宿主首格）
_SOCKET_BOARD = ((1, 0, 0, 0),         # Wooden Sword（武器，1 插槽）
                 (17, 2, 2, 0))        # Leather Armor（非武器，2 插槽）


def check() -> list[str]:
    """图面自检 → 问题列表（空 = 绿）。命令行 `--check` 与自检脚本共用。"""
    errs: list[str] = []
    truth_g = real_graph()
    geo_g = real_graph(truth_filter=False)
    work_g = initial_graph()
    if truth_g.role != ROLE_PRODUCTION:
        errs.append("缺省 real_graph 角色应为 production（得到 %r）" % (truth_g.role,))
    if geo_g.role != ROLE_CONTROL:
        errs.append("truth_filter=False 角色应为 control（得到 %r）" % (geo_g.role,))
    if work_g.role != ROLE_WORKING:
        errs.append("initial_graph 角色应为 working（得到 %r）" % (work_g.role,))
    for g, name in ((truth_g, "production"), (geo_g, "control"),
                    (work_g, "working")):
        for kind in KINDS:
            n = sum(1 for e in g.edges if e.kind == kind)
            if int(g.counts["edges_" + kind]) != n:
                errs.append("%s：%s 计数 %d ≠ 实际 %d"
                            % (name, kind, g.counts["edges_" + kind], n))
        if int(g.counts["edges"]) != sum(int(g.counts["edges_" + k])
                                         for k in KINDS):
            errs.append("%s：边总数 ≠ 四类之和（%r）" % (name, dict(g.counts)))
    d = truth_g.diagnostics
    if int(truth_g.counts["edges_occupy"]) != int(d["occupy_kept_T"]):
        errs.append("生产图 occupy 边数 %d ≠ 真值表 T 位成边 %d"
                    % (truth_g.counts["edges_occupy"], d["occupy_kept_T"]))
    if any(e.kind == EDGE_OCCUPY and node_of(e.dst).is_bag
           for e in truth_g.edges):
        errs.append("生产图 occupy 不得有背包目标（背包关系归 empty_space）")
    # 四通道进图：生产图每个有星格的通道都要有 occupy 边（含闪电通道）
    for ch in OCCUPY_CHANNELS:
        n_ch = sum(1 for e in truth_g.edges
                   if e.kind == EDGE_OCCUPY and str(e.channel) == ch)
        if n_ch <= 0:
            errs.append("生产图缺 %s 通道的 occupy 边" % (ch,))
    if int(d["lightning_T"]) <= 0:
        errs.append("闪电通道 T 位计数为 0（诊断门未按闪电星格判定）")
    # 关系档枚举：占据面两类的通道面 = 四通道，非星位两类只有空串
    for kind in KINDS:
        chs = [ch for (k, ch) in RELATIONS if k == kind]
        want = list(OCCUPY_CHANNELS) if kind in (EDGE_OCCUPY, EDGE_EMPTY_SPACE) else [""]
        if chs != want:
            errs.append("关系档枚举与边类定义不符（%s：%r ≠ %r）"
                        % (kind, chs, want))
    if len(set(RELATIONS)) != len(RELATIONS):
        errs.append("关系档枚举有重复项")
    # empty_space：值面 8 条类键；展开后与对照图逐条相等；值面名单与源码消费点一致
    value_pairs = [tuple(p) for p in d["empty_space_value_set"]]
    if value_pairs != list(EMPTY_SPACE_VALUE_PAIRS):
        errs.append("empty_space 值面名单与常量不一致（%r）" % (value_pairs,))
    if int(truth_g.counts["edges_empty_space"]) != len(EMPTY_SPACE_VALUE_PAIRS):
        errs.append("生产图 empty_space 边数 %d ≠ 值面对数 %d"
                    % (truth_g.counts["edges_empty_space"],
                       len(EMPTY_SPACE_VALUE_PAIRS)))
    for e in truth_g.edges:
        if e.kind == EDGE_EMPTY_SPACE and int(e.dst) != BAG_CLASS_DST:
            errs.append("生产图 empty_space 应只含类键边（%r）" % (e,))
    table = _truth()
    for (gid, ch) in EMPTY_SPACE_VALUE_PAIRS:
        if not table.affects_empty(gid, ch):
            errs.append("值面对 %r 不在 affectsEmpty 覆写面（源码消费点漂移）"
                        % ((gid, ch),))
        if int(node_of(gid).stars[OCCUPY_CHANNELS.index(ch)]) <= 0:
            errs.append("值面对 %r 该通道无星格" % ((gid, ch),))
    display = {tuple(p) for p in d["empty_space_display_only"]}
    affects = {tuple(p) for p in d["affects_empty_pairs"]}
    if affects - display != set(EMPTY_SPACE_VALUE_PAIRS):
        errs.append("affectsEmpty 名单 − 诊断面 ≠ 值面（%r）"
                    % (sorted((affects - display) ^ set(EMPTY_SPACE_VALUE_PAIRS)),))
    expanded, est = empty_space_expansion(truth_g)
    geo_empty = frozenset(L2Edge(int(e.src), int(e.dst), EDGE_EMPTY_SPACE,
                                 str(e.channel))
                          for e in geo_g.edges if e.kind == EDGE_EMPTY_SPACE)
    if expanded != geo_empty:
        errs.append("empty_space 类键展开与对照图不相等（展开 %d，对照 %d，统计 %r）"
                    % (len(expanded), len(geo_empty), est))
    if int(geo_g.diagnostics["empty_space_concrete_edges"]) != len(geo_empty):
        errs.append("对照图 empty_space 计数 %d ≠ 实际 %d"
                    % (geo_g.diagnostics["empty_space_concrete_edges"],
                       len(geo_empty)))
    # contain：生产图 = 端点类成立且通过交付判定；对照图 = 端点类成立（几何口径）。
    # 逐袋：生产图有效数 + 无效数 = 对照图同袋数；四者与端点类计数逐条相等。
    per_bag = {int(k): int(v) for k, v in d["contain_per_bag"].items()}
    bad_bag = {int(k): int(v) for k, v in d["contain_invalid_per_bag"].items()}
    if set(per_bag) != set(bad_bag):
        errs.append("contain 逐袋有效/无效袋集不一致（%r vs %r）"
                    % (sorted(set(per_bag) ^ set(bad_bag)),))
    if int(truth_g.counts["edges_contain"]) != sum(per_bag.values()):
        errs.append("生产图 contain 边数 %d ≠ 逐袋有效数之和 %d"
                    % (truth_g.counts["edges_contain"], sum(per_bag.values())))
    if sum(per_bag.values()) + sum(bad_bag.values()) != int(d["contain_endpoints"]):
        errs.append("contain 有效 %d + 无效 %d ≠ 端点类计数 %d"
                    % (sum(per_bag.values()), sum(bad_bag.values()),
                       d["contain_endpoints"]))
    if sum(int(v) for v in d["contain_dropped"].values()) != sum(bad_bag.values()):
        errs.append("contain 无效边原因计数 %r 与逐袋无效数之和 %d 不一致"
                    % (dict(d["contain_dropped"]), sum(bad_bag.values())))
    for gid, n_bad in bad_bag.items():
        if n_bad and int(d["contain_dropped"].get(DROP_NO_DELIVERY) or 0) <= 0:
            errs.append("contain 袋 %d 有 %d 条无效边但未登记 no_delivery"
                        % (gid, n_bad))
    geo_per_bag = {int(k): int(v)
                   for k, v in geo_g.diagnostics["contain_per_bag"].items()}
    if set(geo_per_bag) != set(per_bag):
        errs.append("contain 两图袋集不一致（%r）"
                    % (sorted(set(geo_per_bag) ^ set(per_bag)),))
    for gid in sorted(set(geo_per_bag) & set(per_bag)):
        if geo_per_bag[gid] != per_bag[gid] + bad_bag.get(gid, 0):
            errs.append("contain 袋 %d：对照 %d ≠ 有效 %d + 无效 %d"
                        % (gid, geo_per_bag[gid], per_bag[gid],
                           bad_bag.get(gid, 0)))
    if int(geo_g.counts["edges_contain"]) != int(d["contain_endpoints"]):
        errs.append("对照图 contain 边数 %d ≠ 端点类计数 %d"
                    % (geo_g.counts["edges_contain"], d["contain_endpoints"]))
    if not set(per_bag) or min(per_bag.values()) < 0:
        errs.append("contain 逐袋有效数为负（%r）"
                    % (sorted(g for g, n in per_bag.items() if n < 0),))
    # 无有效边的袋 ⟺ 交付面「无交付且无计数边际」（`delivery=none` 且无 `count_scale`）
    import sim.delivery as _D
    inert = {int(g) for g in per_bag
             if (str(_D.matrix_row(node_of(g).name)["delivery"]) == "none"
                 and not isinstance(
                     _D.matrix_row(node_of(g).name).get("count_scale"), dict))}
    zero = {g for g, n in per_bag.items() if n == 0}
    if zero != inert:
        errs.append("contain 无有效边的袋 %r ≠ 交付面 inert 袋 %r"
                    % (sorted(zero), sorted(inert),))
    prod_contain = {(int(e.src), int(e.dst)) for e in truth_g.edges
                    if e.kind == EDGE_CONTAIN}
    geo_contain = {(int(e.src), int(e.dst)) for e in geo_g.edges
                   if e.kind == EDGE_CONTAIN}
    if not prod_contain <= geo_contain:
        errs.append("生产图 contain 不是对照图子集（多 %d 条）"
                    % (len(prod_contain - geo_contain),))
    face = delivery_face(truth_g.edges)
    if int(face["dropped"]) != 0:
        errs.append("生产图 contain 有 %d 条未通过交付判定（%r）"
                    % (face["dropped"], face["reasons"]))
    if int(face["applicable"]) != int(truth_g.counts["edges_contain"]):
        errs.append("生产图 contain 交付对拍 %d ≠ 边数 %d"
                    % (face["applicable"], truth_g.counts["edges_contain"]))
    face_bag = {int(k): int(v) for k, v in face["per_bag"].items()}
    for gid in sorted(set(face_bag) | set(per_bag)):
        if int(face_bag.get(gid, 0)) != int(per_bag.get(gid, 0)):
            errs.append("生产图 contain 逐袋交付命中与 contain_per_bag 不一致"
                        "（袋 %d：%d vs %d）"
                        % (gid, face_bag.get(gid, 0), per_bag.get(gid, 0)))
            break
    # socket：类键压缩后按宿主展开，须与对照图（全展开）逐条相等
    expanded_s, est_s = socket_expansion(truth_g)
    if expanded_s != frozenset(L2Edge(int(e.src), int(e.dst), EDGE_SOCKET)
                               for e in geo_g.edges if e.kind == EDGE_SOCKET):
        errs.append("socket 类键展开与对照图不相等（展开 %d，统计 %r）"
                    % (len(expanded_s), est_s))
    if int(d["socket_class_edges"]) != sum(
            1 for g in gem_modes_of_graph(truth_g) if GEM_MODE_ARMOR in g):
        errs.append("socket 类键条数 %d ≠ 有 armor 效果的宝石数 %d"
                    % (d["socket_class_edges"],
                       sum(1 for g in gem_modes_of_graph(truth_g)
                           if GEM_MODE_ARMOR in g)))
    # 对照图 occupy：全部候选对 − 背包目标（端点类事实，与真值筛选无关）
    cand_pairs = (int(d["occupy_T"]) + int(d["occupy_F"])
                  + int(d["occupy_U"]) + int(d["occupy_unrecorded"]))
    if int(geo_g.counts["edges_occupy"]) != cand_pairs - int(d["occupy_bag_targets"]):
        errs.append("对照图 occupy 边数 ≠ 候选对 − 背包目标（%d − %d）"
                    % (cand_pairs, d["occupy_bag_targets"]))
    board = [[g, x, y, f] for (g, x, y, f) in _CHECK_BOARD]
    for g, name in ((truth_g, "production"), (geo_g, "control")):
        cand = mask(g, [int(r[0]) for r in board])
        graph = layout_l2_graph(board)
        stats = label_stats(cand, graph)
        if int(stats["uncovered_pos"]) != 0:
            errs.append("%s：夹具盘面未覆盖正例 %d（%r）"
                        % (name, stats["uncovered_pos"],
                           stats["uncovered_pos_by_kind"]))
        if int(stats["pos"]) != int(graph.counts["edges_relation"]):
            errs.append("%s：正例数 %d ≠ 布局图四类关系边数 %d"
                        % (name, stats["pos"], graph.counts["edges_relation"]))
    # empty_space 夹具：长矛星格落在容器空格 ⇒ 候选图有边、布局图成立
    es_board = [[g, x, y, f] for (g, x, y, f) in _EMPTY_SPACE_BOARD]
    for g, name in ((truth_g, "production"), (geo_g, "control")):
        cand = mask(g, [int(r[0]) for r in es_board])
        graph = layout_l2_graph(es_board)
        stats = label_stats(cand, graph)
        if int(stats["edges_empty_space"]) != 1:
            errs.append("%s：empty_space 夹具候选边 %d ≠ 1"
                        % (name, stats["edges_empty_space"]))
        if int(stats["pos_empty_space"]) != 1:
            errs.append("%s：empty_space 夹具正例 %d ≠ 1"
                        % (name, stats["pos_empty_space"]))
        if int(stats["uncovered_pos"]) != 0:
            errs.append("%s：empty_space 夹具未覆盖正例 %d"
                        % (name, stats["uncovered_pos"]))
    # socket 夹具：类键在掩码面展开到具体宿主，布局图只认实际镶嵌的那个宿主
    sock_rows = [[g, x, y, f] for (g, x, y, f) in _SOCKET_BOARD]
    sock_rows += [[sv_row_gid("Chipped Ruby"), 0, 0, 0],
                  [sv_row_gid("Chipped Sapphire"), 2, 2, 0]]
    for g, name in ((truth_g, "production"), (geo_g, "control")):
        cand = mask(g, [int(r[0]) for r in sock_rows])
        graph = layout_l2_graph(sock_rows)
        stats = label_stats(cand, graph)
        if int(stats["edges_socket"]) < 2:
            errs.append("%s：socket 夹具候选边 %d < 2（两颗宝石各应命中两个宿主）"
                        % (name, stats["edges_socket"]))
        if int(stats["pos_socket"]) != int(graph.counts["edges_embedded"]):
            errs.append("%s：socket 夹具正例数 %d ≠ 布局图镶嵌边 %d"
                        % (name, stats["pos_socket"],
                           graph.counts["edges_embedded"]))
        if int(stats["uncovered_pos"]) != 0:
            errs.append("%s：socket 夹具未覆盖正例 %d"
                        % (name, stats["uncovered_pos"]))
    if truth_g.diagnostics["unrecorded_ch"]:
        errs.append("生产图存在表外 (星主, 通道) 缺口 %d 对"
                    % len(truth_g.diagnostics["unrecorded_ch"]))
    if int(truth_g.diagnostics["occupy_unrecorded"]):
        errs.append("生产图 occupy 表外计数 %d ≠ 0"
                    % int(truth_g.diagnostics["occupy_unrecorded"]))
    dyn_diag = {int(g) for g, _ch in truth_g.diagnostics["dynamic_star_owners"]}
    dyn_meta = {int(o["gid"]) for o in
                ((table.meta.get("dynamic_face") or {}).get("owners") or ())}
    if dyn_diag != dyn_meta:
        errs.append("动态星格星主名单与真值表 meta 不一致（%r）"
                    % (sorted(dyn_diag ^ dyn_meta)[:5],))
    if int(truth_g.diagnostics["dynamic_occupy_edges"]) <= 0:
        errs.append("动态星格 occupy 边数为 0（真值面未接入）")
    if truth_g.diagnostics["u_channels"] and not d["occupy_U"]:
        errs.append("U 位通道登记与占位计数不一致")
    return errs


def gem_modes_of_graph(graph: L2FullGraph) -> list[tuple[str, ...]]:
    """图中全部宝石的模式面（升序遍历；自检与报告共用）。"""
    return [gem_modes(g) for g in graph.nodes if node_of(g).is_gem]


def _describe(g: L2FullGraph) -> dict:
    d = dict(g.diagnostics)
    d.pop("truth_sha256", None)
    return {"role": g.role, "counts": dict(g.counts),
            "occupy_dropped": dict(d.pop("occupy_dropped", {})),
            "socket_dropped": dict(d.pop("socket_dropped", {})),
            "diagnostics": d}


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python layout/l2_graph.py",
        description="L2 边集 v2 自检（生产图为缺省，几何对照图作对拍）")
    ap.add_argument("--check", action="store_true",
                    help="跑自检并打印两图读数；有问题 → 退出码 1")
    ap.add_argument("--mode", choices=("production", "control", "both"),
                    default="both", help="打印哪个图的读数")
    args = ap.parse_args(list(argv) if argv is not None else None)
    doc: dict[str, Any] = {"schema": SCHEMA}
    if args.mode in ("production", "both"):
        doc["production"] = _describe(real_graph())
        doc["working"] = dict(initial_graph().counts)
    if args.mode in ("control", "both"):
        doc["control"] = _describe(real_graph(truth_filter=False))
    if args.check:
        errs = check()
        doc["check"] = {"ok": not errs, "problems": errs}
    print(json.dumps(doc, ensure_ascii=False, indent=1))
    if args.check and not doc["check"]["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())


__all__ = [
    "BAG_CLASS_DST", "CHAR_FALSE", "CHAR_TRUE", "CHAR_UNKNOWN",
    "DROP_BAG_ENDPOINT", "DROP_CHANNEL", "DROP_EMPTY_DISPLAY",
    "DROP_EMPTY_NO_EFFECT", "DROP_ENDPOINT", "DROP_FALSE", "DROP_NO_CELLS",
    "DROP_NO_DELIVERY", "DROP_NO_EFFECT",
    "DROP_UNKNOWN", "DROP_UNRECORDED", "CandidateGraph",
    "EDGE_CONTAIN", "EDGE_EMPTY_SPACE", "EDGE_OCCUPY", "EDGE_SOCKET",
    "EMPTY_SPACE_VALUE_PAIRS", "GEM_MODES",
    "GEM_MODE_ARMOR", "GEM_MODE_WEAPON", "KEPT_CONTAIN", "KEPT_EMPTY_SPACE",
    "KEPT_SOCKET_ARMOR", "KEPT_SOCKET_WEAPON", "KEPT_TRUE", "KINDS",
    "L2Edge", "L2FullGraph", "L2GraphError", "L2LayoutGraph", "L2Node",
    "LAYOUT_KINDS", "LAYOUT_CARD_CHAIN", "LAYOUT_CHARGE_RECV",
    "LAYOUT_CHARGE_STEP", "LAYOUT_EMBEDDED", "LAYOUT_EMPTY_SPACE",
    "LAYOUT_INSIDE", "LayoutEdge",
    "OCCUPY_CHANNELS", "RELATIONS",
    "ROLES", "ROLE_CONTROL", "ROLE_PRODUCTION", "ROLE_WORKING", "SCHEMA",
    "SCHEMA_LAYOUT", "SOCKET_ARMOR_DST", "STAR_LAYOUT_KINDS",
    "canonical_order", "canonical_rows", "catalog_gids",
    "check", "contain_applicable", "delivery_face",
    "embedded_host_rows", "empty_space_expansion",
    "gem_modes", "gem_modes_of_graph",
    "host_is_weapon", "initial_graph", "inside_applicable", "inside_delivery",
    "label_stats", "layout_l2_graph", "main",
    "mask", "node_of", "reacts_to_charges", "real_graph", "require_role",
    "socket_expansion", "sv_row_gid", "truth_of_edge",
]

