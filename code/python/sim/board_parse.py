"""sim.board_parse —— M4 build 解析器输入面：布局样本 → 几何 + SimSetup 装配（S5.150）。

职责链：
  1. parse_layout(rows)：把真实布局样本（互搏评测 player_items / history 库
     平铺编码同构）解析为棋盘几何实例（实体 occ + 星孔世界格）；
  2. 受影响/星位几何装配（L1 星格口径消费方）：
       - affected_slots(placements, item)：星主 item 的星孔命中的其它物品
         槽位集（"受影响"面输入 ItemSpec.affected；逐星主 can_affect
         （Pan→Food 等）在战斗内再过滤，本层只交几何命中集）；
       - star_hits(placements, item)：item 实体格占据的他人星孔格数
         （"<Star> item" 持久态几何输入 ItemSpec.star_activation）；
  3. assemble(placements)：几何 → (类, ItemSpec) 装配表（SimSetup.items
     直接消费），含注册/回退统计 meta。

真实样本格式（S5.53/5.57 评测 player_items、pairs_real_v2 lib 同构）：
    [[gid, x, y, rot], ...]
  - gid = item_master 键 = ItemData_e.csv id 列（0..517 实装；518 Time
    Pendant 无几何不入棋盘）
  - (x, y) = topLeftCell（棋盘 9 列 × 7 行；x=列、y=行，y-down——L1
    坐标与形状口径 §一）
  - rot ∈ {0,90,180,270} 度（顺时针；实测分布 0°57.8%/90°/180°/270°，
    S5.96 §四.4）；历史样本 rot 多样，消费方按 occ 实态处理
  - 数据层忠实：不校验规则层合法性（叠放/悬空/越界样本原样保留——
    棋盘与物品机制 §三 第 3 条／§五 第 3 条；过滤决策留给评测数据准备 M5）
  - 候选受影响者过滤：仅 bag 排除（Item.gd isItemAffected: isBag → false）；
    canActivate 不入本层（S5.973 可受影响与可激活无关），
    谓词面（Goobert.gd canAffect=item.canActivate() 等 15 处）自己管
  - 星格语义（L1 坐标与形状口径 §六）：星格=触发格不参与支撑/占位，
    可悬空越界（Amulet of Steel ±4 星实证）；受影响判定=任一星格被
    命中即算（Item.gd isItemAffected：for cell in occupiedCells）

几何源（只读引用，L1 消费架构）：
  - `layout.row_geom`：行集 → 逐行几何的唯一实现（形状旋转、星格旋转与平移、
    动态 affected 偏移、闪电站 cells、Acorn Ace 受影扩展）；
  - layout.item_master：shape(gid) rot0 实体矩阵 0/1 bbox 归一、
    stars(gid) 星格相对 shape bbox 左上（可越界）；
  - layout.item_data_csv：row_by_id(gid) → identifier（CSV name=运行时键）
    与 type/canActivate 数据面。

棋盘世界格统一用 (x, y)（列, 行）；`layout.row_geom` 内部形状矩阵
坐标 (r, c)（行, 列）按此口径换算：世界 = tl + (c, r)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from layout.row_geom import BOARD_COLS, BOARD_ROWS, row_geoms

from .catalog import item_spec
from .families import REGISTRY
from .item import ItemBase
from .weapon import Weapon

if TYPE_CHECKING:
    from .item import ItemSpec


class LayoutError(ValueError):
    """布局样本硬错（strict 模式）/ 几何或数据缺失（宽容模式记 problems）。"""


@dataclass(frozen=True)
class PlacedItem:
    """一件物品的棋盘解析产物（世界格 (x, y) 同 L1 棋盘坐标系）。

    occ/stars 为旋转后世界坐标元组：occ=实体占用格（星不参与支撑，
    不含星）；stars=星孔格（悬空/越界合法保留——命中判定自然无界外格）。
    stars_secondary/stars_tertiary=次级/三级受影响星格（tile6/tile10，
    S5.207；同 stars 口径与旋转；次级无动态链）。
    stars 含 S5.222 受影扩展格（tile8，仅在**同侧布局存在 Acorn Ace**时
    并入；判据在 `layout.row_geom.row_geoms`）。
    """

    gid: int
    identifier: str  # CSV name（运行时键；sim 数据面/族注册键）
    x: int  # topLeft 列
    y: int  # topLeft 行
    rot: int  # 度数 0/90/180/270（顺时针）
    occ: tuple[tuple[int, int], ...] = ()
    stars: tuple[tuple[int, int], ...] = ()
    stars_secondary: tuple[tuple[int, int], ...] = ()
    stars_tertiary: tuple[tuple[int, int], ...] = ()
    is_bag: bool = False
    can_activate: bool = True

    @property
    def tl(self) -> tuple[int, int]:
        return (self.x, self.y)


def parse_layout(
    rows: list[list[int] | tuple[int, int, int, int]],
    *, strict: bool = False,
) -> tuple[list[PlacedItem], list[str]]:
    """布局样本行 → (placements, problems)（几何单源 `layout.row_geom.row_geoms`）。

    宽容模式（默认）：被剔除行记 problem 并跳过，其余继续（历史库含异常记录的
    忠实消费面）；越界 topLeft 行保留几何并记 problem（数据层忠实，命中判定自然
    处理）。strict=True：首个问题 raise LayoutError。
    受影扩展格按整盘行集判定（同侧存在 Acorn Ace 时并入每件主星格）。
    """
    out: list[PlacedItem] = []
    problems: list[str] = []
    for geom in row_geoms(rows):
        if geom.problem is not None:
            if strict:
                raise LayoutError(geom.problem)
            problems.append(geom.problem)
        if not geom.ok:
            continue
        out.append(PlacedItem(
            gid=int(geom.gid), identifier=geom.identifier, x=int(geom.x),
            y=int(geom.y), rot=int(geom.rot), occ=geom.occ, stars=geom.stars,
            stars_secondary=geom.stars_secondary,
            stars_tertiary=geom.stars_tertiary,
            is_bag=bool(geom.is_bag), can_activate=bool(geom.can_activate),
        ))
    return out, problems


def bag_first_order(placements: list[PlacedItem]
                    ) -> tuple[list[PlacedItem], list[int]]:
    """Game.gd:2780 `items.sort_custom(ItemSort,"sort_BagOrder")`（背包类物品在前）。

    sort_BagOrder（Game.gd:5394-5395）= `int(isBag1)>int(isBag2)`，二分
    分区（Python 稳定排序 → 同组保持样本序）。返回 (排序后列表, 原索引序)
    ——索引序供并行列表（socket 宝石/pd）同步重排。
    """
    order = sorted(range(len(placements)),
                   key=lambda i: 0 if placements[i].is_bag else 1)
    return [placements[i] for i in order], order


def geometry_problems(placements: list[PlacedItem]) -> list[str]:
    """装配几何校验（Game.gd:2862-2896 → Inventory.gd:186-224 直译）。

    按背包类物品先序（canAddBag/canAddItem 逐件模拟）：
      - bag：extensionCells（=sim occ，L1 背包类物品容器格）全在棋盘内且不与
        已放 bag 的容器格相交（canAddBag→allCellsPotentialSpace；
        **不检 filledCells**——canAddBag 无物品层判定）；
      - 非背包类物品：collisionCells（=sim occ）每格 ∈ 已放 bag 容器格并集
        （getPlacableCells=Default 模式 getInsideCells=inventory∩bagCells）
        且不与已放物品相交（filledCells）。
    首个失败即整只对手非法（vanilla addOpponentItem 返回 -1 →
    Game.gd:2641-2647 整只重选）；返回问题列表（空=合法，至多 1 条）。
    """
    problems: list[str] = []
    bag_cells: set[tuple[int, int]] = set()
    filled: set[tuple[int, int]] = set()
    for p in bag_first_order(placements)[0]:
        occ = set(p.occ)
        if not occ:
            problems.append(f"{p.identifier} 无实体格")
            break
        oob = [c for c in sorted(occ)
               if not (0 <= c[0] < BOARD_COLS and 0 <= c[1] < BOARD_ROWS)]
        if oob:
            problems.append(
                f"{p.identifier} tl=({p.x},{p.y}) 越界 {oob[0]}")
            break
        if p.is_bag:
            clash = occ & bag_cells
            if clash:
                problems.append(
                    f"{p.identifier} 背包类物品容器格与已放背包类物品冲突 {sorted(clash)[0]}")
                break
            bag_cells |= occ
        else:
            outside = occ - bag_cells
            if outside:
                problems.append(
                    f"{p.identifier} 格 {sorted(outside)[0]} 不在背包类物品容器格内")
                break
            clash = occ & filled
            if clash:
                problems.append(
                    f"{p.identifier} 物品层冲突 {sorted(clash)[0]}")
                break
            filled |= occ
    return problems


def fold_socket_rows(
    rows: list[list[int] | tuple[int, int, int, int]],
) -> tuple[list[list[int]], list[list[int]]]:
    """行式盘面 → (宿主与平铺件行, 逐行槽内宝石 gid 表)；镶嵌态宝石行不占格、折入宿主。

    判据单源 `layout/gem_anchor.py`（`hosts_of`）：宝石行落在含孔宿主锚点上、朝向
    `ANCHOR_ROT`、且该锚点宝石数不超插槽数 ⇒ 镶嵌态（vanilla `Item.setGem`
    `Items/Item.gd:2979-3045` 把宝石 reparent 成宿主子级、`occupiedCells` 清空）——
    这类行不占棋盘格，从行集里折出并按槽位序（gid 升序）挂到宿主行。

    返回的两表逐项对齐（无宝石行 → 空表）。行被几何校验剔除或锚点歧义/超容量 →
    `GemAnchorError` 上抛（不猜、不夹取）。
    """
    from layout import gem_anchor as GA

    rows_l = [[int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in rows]
    if not rows_l:
        return [], []
    anchors = GA.anchor_rows(rows_l)  # 行被剔除即抛 GemAnchorError
    gids = [r[0] for r in rows_l]
    hosts = GA.hosts_of(anchors, gids)
    keep_rows: list[list[int]] = []
    keep_gems: list[list[int]] = []
    slot_of: dict[int, int] = {}
    for i, row in enumerate(rows_l):
        if int(hosts[i]) >= 0:
            continue
        slot_of[i] = len(keep_rows)
        keep_rows.append(row)
        keep_gems.append([])
    for i, h in enumerate(hosts):
        if int(h) < 0:
            continue
        keep_gems[slot_of[int(h)]].append(int(gids[i]))
    for k in range(len(keep_gems)):
        keep_gems[k] = list(GA.slot_order(keep_gems[k]))
    return keep_rows, keep_gems


def socket_gem_names(gem_gids: list[int]) -> list[str]:
    """槽内宝石 gid → CSV 名（`layout.item_data_csv` 单源；未登记 → 硬报错）。"""
    from layout.item_data_csv import row_by_id

    out: list[str] = []
    for gid in gem_gids:
        row = row_by_id(int(gid))
        if not row:
            raise LayoutError("槽内宝石 gid=%d 无 ItemData 行（不可换算名字）" % int(gid))
        out.append(str(row["name"]))
    return out


def charge_cell_map(placements: list[PlacedItem],                    side_base: int = 0) -> dict[tuple[int, int], int]:
    """物品层格 → charge 归属 id（charge 目标反查表，战斗内消费）。

    vanilla ElectricalCharge.onNewCellEntered 用 inventory.getItemInCell
    （filledCells=非背包类物品碰撞格，Inventory.gd:740-746）→ 只含非背包类物品。
    id = side_base + 样本序（run_engine 侧给两侧不同 base，跨侧不撞）。
    """
    out: dict[tuple[int, int], int] = {}
    for i, p in enumerate(placements):
        if p.is_bag:
            continue
        for cell in p.occ:
            out[cell] = side_base + i
    return out


def _affected_slots_for_cells(placements: list[PlacedItem], item: PlacedItem,
                              cells: tuple[tuple[int, int], ...]
                              ) -> tuple[int, ...]:
    """星格集 → 命中物品的**本侧槽位**（placements 下标序）；共用主体。

    槽位（slot）= 装配序下标 = `SimSetup.items` 下标 = 实例在
    `character.items` 里的构造序（`ItemBase._inst_index`；生产链三者同序，
    `SimEngine._instantiate` 有自检）。命中判定=逐格扫描得到的**实例**，
    候选=非背包的其它物品实例（vanilla `getItemsInAffectedCells` 扫
    `filledCells`）；`canActivate` 不入本层（S5.973）。不做同名去重：
    旧口径按 identifier 去重返回名字集会多算作用域（坑 S5679-1）。
    """
    cell_set = set(cells)
    out: list[int] = []
    for k, b in enumerate(placements):
        if b is item or b.is_bag:
            continue
        if any(cell in cell_set for cell in b.occ):
            out.append(k)
    return tuple(out)


def affected_slots(placements: list[PlacedItem],
                   item: PlacedItem) -> tuple[int, ...]:
    """星主 item 主星孔命中的其它物品**槽位**（几何命中实例集，装配序）。

    候选过滤（源码 Item.gd isItemAffected 面）：bag 非候选（棋盘两层模型：
    bag 容器层不参与星触发）。`canActivate` 不入本层（S5.973：可受影响与
    可激活无关）；受影响只由逐星主 `can_affect*` 决定——战斗内
    `get_affected_items` 与教师图真值表 `truth_of_edge` 各自过滤，
    本层只交几何命中集（spec.md §7.1 口径）。
    """
    return _affected_slots_for_cells(placements, item, item.stars)


def affected_slots_secondary(placements: list[PlacedItem],
                             item: PlacedItem) -> tuple[int, ...]:
    """次级受影响星格（tile6）命中的物品槽位（S5.207，同主星口径）。"""
    return _affected_slots_for_cells(placements, item, item.stars_secondary)


def affected_slots_tertiary(placements: list[PlacedItem],
                            item: PlacedItem) -> tuple[int, ...]:
    """三级受影响星格（tile10）命中的物品槽位（S5.207，同主星口径）。"""
    return _affected_slots_for_cells(placements, item, item.stars_tertiary)


def star_hits(placements: list[PlacedItem], item: PlacedItem) -> int:
    """item 实体格占据的他人星孔格数（格计数，非物品数）。

    语义（"<Star> item"）：星孔上的物品=受影响者；其"星位激活态"随棋盘
    布局持久（跨回合计数维护在整局面 M6）——本函数给出 v0 布局直给的
    几何输入（ItemSpec.star_activation>0 → is_activated()，item.py:999）。
    仅几何：star 主为 bag/不可激活不影响占据格计数（星星主自身视角的
    候选过滤由 affected_names 管）。
    """
    cells = set(item.occ)
    if item.is_bag:
        # bag 不作 "<Star> item" 占据者（数据层 bag 坐星在游戏侧无对应
        # 机制——星触发候选已排除 bag，见 affected_names）
        return 0
    n = 0
    for b in placements:
        if b is item:
            continue
        for cell in b.stars:
            if cell in cells:
                n += 1
    return n


@dataclass
class BuildSetup:
    """一方布局的解析+装配产物（SimSetup.items 直接消费）。"""

    placements: list[PlacedItem]
    items: list[tuple[type, ItemSpec]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def _resolve_class(identifier: str, spec: ItemSpec) -> type:
    """族注册表解析；未登记回退同 families.make_item 语义
    （宝石→GemFamilyItem 零效果占位（socket/inventory 语义正确）；
    攻击者→Weapon 共享攻击；其余→ItemBase）。

    S5.163：宝石未登记回退 ItemBase 会使 _instantiate(host=...) 报
    TypeError（ItemBase 不接受 host）且丢失 gem 语义 → 改 GemFamilyItem。"""
    cls = REGISTRY.get(identifier)
    if cls is None:
        from .board_state import _is_gem_identifier
        if _is_gem_identifier(identifier):
            from .families import GemFamilyItem
            cls = GemFamilyItem
        else:
            cls = Weapon if spec.types else ItemBase
    return cls


def assemble(placements: list[PlacedItem]) -> BuildSetup:
    """几何 → 装配表：逐件 item_spec(affected=主星孔命中的**物品槽位**,
    affected_secondary/tertiary=次级/三级星孔命中槽位（tile6/tile10，S5.207）,
    star_activation=占据他人星孔格数, empty_affected_cells=主星孔集中
    背包类物品内空格数, empty_affected_cells_secondary=次级星孔同口径空格数) +
    族类解析（样本序=布局序；战斗 tie-break 序由 combat.py:build_item_order
    的 shuffle+稳定排序决定，Game.gd:2652-2668 / S5.177-D）。meta：物品/背包类物品/
    注册统计 + 受影响边数（对账量化面；不含次级度）。

    槽位口径（S5.682）：星格命中的是**实例集**（vanilla
    `getItemsInAffectedCells` 逐格扫描），槽位=placements 下标；同名多件
    各自独立（不再按 identifier 去重）。"""
    items: list[tuple[type, ItemSpec]] = []
    reg_names: list[str] = []
    unreg_names: list[str] = []
    n_affected_star = 0
    # 背包类物品容器格/物品占据格并集（S5.200）：vanilla 空格判定 isCellEmpty
    # （Inventory.gd:716-717）= ``cell in bagCells and not cell in filledCells``；
    # bagCells=背包类物品 extensionCells 并集、filledCells=非背包类物品 collisionCells 并集
    # （Inventory.gd:621-627 addItemCells；两集构造同 valid_build 口径）。
    bag_cells: set[tuple[int, int]] = set()
    filled_cells: set[tuple[int, int]] = set()
    for p in placements:
        (bag_cells if p.is_bag else filled_cells).update(p.occ)
    for p in placements:
        affected = affected_slots(placements, p)
        if affected:
            n_affected_star += 1
        hits = star_hits(placements, p)
        empty_aff = sum(1 for c in p.stars
                        if c in bag_cells and c not in filled_cells)
        empty_aff_sec = sum(1 for c in p.stars_secondary
                            if c in bag_cells and c not in filled_cells)
        spec = item_spec(p.identifier, affected=affected,
                         star_activation=hits,
                         empty_affected_cells=empty_aff,
                         face_direction=p.rot // 90,
                         affected_secondary=affected_slots_secondary(
                             placements, p),
                         affected_tertiary=affected_slots_tertiary(
                             placements, p),
                         empty_affected_cells_secondary=empty_aff_sec)
        cls = _resolve_class(p.identifier, spec)
        items.append((cls, spec))
        if p.identifier in REGISTRY:
            reg_names.append(p.identifier)
        else:
            unreg_names.append(p.identifier)
    meta = {
        "n_items": len(placements),
        "n_bag": sum(1 for p in placements if p.is_bag),
        "n_registered": len(reg_names),
        "registered": reg_names,
        "unregistered": unreg_names,
        "n_affected_star": n_affected_star,
    }
    return BuildSetup(placements=placements, items=items, meta=meta)
