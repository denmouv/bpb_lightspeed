"""sim.action_face —— 三段动作面（对象→操作→位姿）与摆放掩码（S5.1172／S5.1319）。

面定义（`825/端到端训练计划.md §四`）：

  动作 a = (对象, 操作, 位姿)，三层按条件分解——
    * 对象 ∈ {已拥有物品, 商店槽, 空对象, 全部盘面物品}；
    * 操作按对象类取合法集（下表）；
    * 位姿只供给「摆放」一支：253 项 = 252 个盘面位姿（位序 `(y*9+x)*4 + rot 序`）
      ＋ 1 个储物箱位姿（序号 252）。

  | 对象类 | 合法操作 |
  |---|---|
  | 已拥有物品（盘面／储物箱／镶嵌态宝石） | 摆放（落板／入箱／镶嵌）／锁定解锁／出售或交换（交易态二选一） |
  | 商店槽 | 摆放（购买即落板／入箱／镶嵌）／冻结／解冻 |
  | 空对象 | 刷新／开战 |
  | 全部盘面物品 | 全部收起／整体上移／整体下移／整体左移／整体右移（宏动作，无参数层） |

宏动作（S5.1319）挂在「全部盘面物品」一个对象上，五个操作各为一条独立操作、无位姿参数：

  * `unplace_all`（全部收起）＝盘面非空；把盘面件逐件收回储物箱；
  * `shift_up`／`shift_down`／`shift_left`／`shift_right`（整体上移／下移／左移／右移）＝
    盘面非空且整盘平移一格后合法（越界／容器层支撑／物品层互斥／背包类互斥四条判据全过）；
  * 执行按实例序展开到既有引擎原语：全部收起＝逐件 `unplace_item`（不连带背包内容）；
    整体平移＝先逐件离板、再逐件落回「原格 ＋ 格增量」且朝向不变（背包类先落、内容物后落，
    两层各自按实例序）。末态与逐件手摆逐位相同；宿主离板时槽内宝石按 PD-013 回落储物箱，
    不在平移后自动回槽。

唯一公开状态：本模块所有量都由 raw obs（`sim.obs.project_shop_obs` 的产物）算出——与观测编码
共用同一份公开状态，不回读引擎内部结构（`masks(raw)` / `objects(raw)` 的入参即 raw obs）。位姿段的
几何真值取 `layout.item_master`（L1 `坐标与形状口径`）与 `sim.run_engine.PlayerBoard.can_place`
同源判据。

对象序（对象段序＝掩码行序＝观测 token 序）：已拥有物品一段＝盘面条目与储物箱条目合并后按
`instance_id` 升序（＝获得序）→ 商店槽 0-4 → 空对象 → 全部盘面物品。已拥有物品段含镶嵌态宝石
（按自身实例号参与排序，单源 `sim.lineup_std.board_entry_order`）；所在处由 `FaceObject.where`
给出。「全部盘面物品」是宏动作的唯一落点，对象表恒有这一条（盘面空则不可选）。

掩码三段（每段实时算，互不牵连）：
  * 对象段 `objects[N]`：该对象是否至少有一个合法操作；
  * 操作段 `ops[N, N_OP]`：该对象在当前状态下的合法操作集；
  * 位姿段 `poses(N)`：摆放位姿集，只在「操作＝摆放」一支上消费。
N = 已拥有物品数 + 5 个商店槽 + 1 个空对象 + 1 个全部盘面物品。位姿段按对象惰性计算
（`FaceMasks.poses(obj)`）。

位姿段只保留代表朝向：形状按旋转等价类取代表（四向等价件 1 类、双向等价件 2 类、无对称件
4 类），单源 `gid_rep_rots`／`gid_rot_class`；落位执行把朝向规范到代表朝向（`gid_rep_rot`）。
摆放掩码 = 合法位姿集 − 当前位姿（盘面件按占格等价类排除、储物箱件排除储物箱位姿），因此每个
合法原子动作都改变状态。

晚段形态（`825/端到端训练计划.md §四` 实测定标：r15–r17 有 41% 的「新增一件」无合法空格）：
拿不到合法位姿只把该件的「摆放」操作置 0，**对象段与其余操作照常**——出售与入箱始终可表达，
替换形态＝收回/出售旧件后摆放新件。

商店变体（`Core/Shop.gd:147-195` openShop 分支、`:305-308` onChooseOneItemBought、
`:355-360` endChooseOneShop、`:714-747` reroll 开头）：
  * 技能轮（r3／r10）与子类轮（r8）是 chooseOneShop=true 的选一商店，槽位固定；
  * `canPlayerReserve()`（`Interface/ShopOffer.gd:449-452`）在选一期恒假 ⇒
    「冻结」「解冻」两操作全掩（引擎侧同款拒绝，`RunEngine.freeze`）；
  * 买下任一槽 ⇒ `endChooseOneShop()` 还原暂存普通店并重掷（买即自动刷新，
    不需要刷新动作）；手动刷新同样结束选一态（`endChooseOneShop` 后正常扣费
    重掷）＝「跳过」的实现路径，故选一期「刷新」照常合法。

执行语义（`apply()`）：每个操作编译到既有引擎原语单源——
  * 摆放（已拥有物品）：盘面位姿 → `RunEngine.place_item`（朝向规范到代表朝向）；储物箱位姿
    → `RunEngine.unplace_item`；锚点位姿 → `RunEngine.place_socket`；从盘面重摆前先
    `unplace_item`，镶嵌态宝石先 `unsocket`；
  * 摆放（商店槽）：`RunEngine.buy` 三条路径——落板 `buy(x, y, rot)`、入箱 `buy(hold=True)`、
    镶嵌 `buy(hold=True)` ＋ `place_socket`；
  * 出售 = `RunEngine.sell`；交换 = `RunEngine.accept_trade`（交易 want 件离盘、give 件入储物箱、
    不结算金币、不走 `onItemSold`）；锁定解锁 = `RunEngine.set_item_locked`（幂等 toggle）；
    冻结／解冻 = `RunEngine.freeze`；刷新 = `RunEngine.reroll`；开战 = `RunEngine.fight`；
  * 全部收起 = 盘面件逐件 `unplace_item`（实例序、不连带背包内容）；四向整体平移 = 先逐件
    `unplace_item`、再逐件 `place_item(x ＋ dx, y ＋ dy, rot)`（背包类先落、内容物后落）。

掩码与执行的单一判据：`apply()` 先按掩码校验（掩码为假即拒绝，`FaceActionError`），
执行返 `*_fail` 事件同样拒绝——两侧口径不一致会被直接暴露，不静默重试。

宝石（S5.1134，口径 `825/权威/坐标与形状口径.md §八`；实例面 S5.1136）：宝石与一般物品同形
同类，不设专门的镶嵌操作。宝石位姿集 = 平铺空位 ∪ 自由镶嵌锚点（宿主锚点 = 宿主占格按
`(x, y)` 字典序的最小格、朝向 0；自由 = 插槽数 − 已镶数，判据单源 `layout/gem_anchor.py`）
∪ 储物箱位姿。位姿落在锚点上即镶嵌、执行 `place_socket`（槽位 = 同锚点宝石的 gid 升序位）；
落在平铺位姿即占格、执行 `place_item`。镶嵌态宝石是宿主子实例（引擎面 `board.items` 内、独立
uid、不占格），在对象段占自己一条、所在处为盘面、位姿取宿主锚点、合法操作与其余已拥有物品
相同。执行分派单源 `place_dispatch`（联合面 `sim/joint_face.py` 同源消费）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from layout.row_geom import rotate_shape

from .board_parse import BOARD_COLS, BOARD_ROWS
from . import lineup_std as LS
from layout import gem_anchor as GA

# ======================================================================
# 段常量（三段面的编号即模型头序；改动即动作面换代）
# ======================================================================
OBJ_ITEM, OBJ_SHOP, OBJ_EMPTY, OBJ_BOARD = 0, 1, 2, 3
OBJECT_KIND_NAMES = ("item", "shop", "empty", "board")

#: 已拥有物品的所在处（对象类不分所在处；掩码与观测按它取条目）
#: 段号与观测 token 段同序：盘面／储物箱／商店／空对象。
WHERE_BOARD, WHERE_STORAGE, WHERE_SHOP, WHERE_NONE = 0, 1, 2, 3
WHERE_NAMES = ("board", "storage", "shop", "empty")

(
    OP_PLACE,
    OP_LOCK,
    OP_SELL,
    OP_FREEZE,
    OP_UNFREEZE,
    OP_REROLL,
    OP_COMBAT,
    OP_EXCHANGE,
    OP_UNPLACE_ALL,
    OP_SHIFT_UP,
    OP_SHIFT_DOWN,
    OP_SHIFT_LEFT,
    OP_SHIFT_RIGHT,
) = range(13)
OP_NAMES = (
    "place",
    "lock",
    "sell",
    "freeze",
    "unfreeze",
    "reroll",
    "combat",
    "exchange",
    "unplace_all",
    "shift_up",
    "shift_down",
    "shift_left",
    "shift_right",
)
N_OP = len(OP_NAMES)

#: 四向整体平移的格增量 (dx, dy)：上移 y−1、下移 y+1、左移 x−1、右移 x+1
SHIFT_DELTAS: dict[int, tuple[int, int]] = {
    OP_SHIFT_UP: (0, -1),
    OP_SHIFT_DOWN: (0, 1),
    OP_SHIFT_LEFT: (-1, 0),
    OP_SHIFT_RIGHT: (1, 0),
}

#: 对象类 → 合法操作集（对象段与操作段联合判定的静态部分）。
#: 已拥有物品的静态集含「出售」与「交换」两名，实际哪一名合法由交易态决定（掩码二选一）。
OPS_BY_KIND: dict[int, tuple[int, ...]] = {
    OBJ_ITEM: (OP_PLACE, OP_LOCK, OP_SELL, OP_EXCHANGE),
    OBJ_SHOP: (OP_PLACE, OP_FREEZE, OP_UNFREEZE),
    OBJ_EMPTY: (OP_REROLL, OP_COMBAT),
    OBJ_BOARD: (
        OP_UNPLACE_ALL,
        OP_SHIFT_UP,
        OP_SHIFT_DOWN,
        OP_SHIFT_LEFT,
        OP_SHIFT_RIGHT,
    ),
}

POSE_ROTS = (0, 90, 180, 270)
N_BOARD_CELLS = BOARD_COLS * BOARD_ROWS  # 63
N_BOARD_POSES = N_BOARD_CELLS * len(POSE_ROTS)  # 252
POSE_STORAGE = N_BOARD_POSES  # 252：储物箱位姿
N_POSE = N_BOARD_POSES + 1  # 253

#: 摆放原子的编译目标（引擎原语；联合面 `target` 数组按此编号）
TARGET_PLACE_ITEM = 0  # RunEngine.place_item（盘面落位，朝向规范到代表朝向）
TARGET_PLACE_SOCKET = 1  # RunEngine.place_socket（锚点位姿）
TARGET_UNPLACE = 2  # RunEngine.unplace_item（储物箱位姿）
TARGET_BUY_PLACE = 3  # RunEngine.buy(x, y, rot)（购买即落板）
TARGET_BUY_STORAGE = 4  # RunEngine.buy(hold=True)（购买即入箱）
TARGET_BUY_SOCKET = 5  # RunEngine.buy(hold=True) + place_socket（购买即镶嵌）
TARGET_NAMES = (
    "place_item",
    "place_socket",
    "unplace_item",
    "buy_place",
    "buy_storage",
    "buy_socket",
)


class FaceActionError(ValueError):
    """动作面拒绝：掩码为假或引擎返回失败事件（不静默重试）。"""


# ======================================================================
# 位姿几何（形状 ← item_master；判据 ← PlayerBoard.can_place 直译）
# ======================================================================
@dataclass(frozen=True)
class _RotGeom:
    """单朝向几何：实体格相对坐标、旋转后外框、合法 top-left 位集。"""

    rot: int
    h: int
    w: int
    cells: tuple[tuple[int, int], ...]
    tl_bits: int  # 合法 top-left 位（位序 y*BOARD_COLS+x；x≤COLS-w、y≤ROWS-h）


_SHAPE_IDS: dict[tuple, int] = {}
_ROT_GEOMS: list[tuple[_RotGeom, ...]] = []
#: 形状号 → 旋转等价类（每类为朝向元组，类内首个朝向即代表朝向）
_ROT_CLASSES: list[tuple[tuple[int, ...], ...]] = []
_LEGAL_TL: dict[tuple[int, int], tuple[int, int, int, int]] = {}
_GID_SHAPE: dict[int, int] = {}
_BAG_GID: dict[int, bool] = {}


def _shape_id(shape: Sequence[Sequence[int]]) -> int:
    """形状矩阵 → 形状号（同形状共用位姿几何、等价类与缓存槽）。"""
    key = tuple(tuple(int(v) for v in row) for row in shape)
    got = _SHAPE_IDS.get(key)
    if got is not None:
        return got
    geoms: list[_RotGeom] = []
    grids: list[tuple] = []
    for rot in POSE_ROTS:
        grid = rotate_shape(key, rot)
        h = len(grid)
        w = len(grid[0]) if grid else 0
        cells = tuple((r, c) for r, line in enumerate(grid) for c, v in enumerate(line) if v == 1)
        tl = 0
        if cells:
            for y in range(BOARD_ROWS - h + 1):
                for x in range(BOARD_COLS - w + 1):
                    tl |= 1 << (y * BOARD_COLS + x)
        geoms.append(_RotGeom(rot=rot, h=h, w=w, cells=cells, tl_bits=tl))
        grids.append(tuple(tuple(int(v) for v in line) for line in grid))
    classes: list[list[int]] = []
    seen: dict[tuple, int] = {}
    for ri, grid in enumerate(grids):
        at = seen.get(grid)
        if at is None:
            seen[grid] = len(classes)
            classes.append([int(POSE_ROTS[ri])])
        else:
            classes[at].append(int(POSE_ROTS[ri]))
    sid = len(_ROT_GEOMS)
    _ROT_GEOMS.append(tuple(geoms))
    _ROT_CLASSES.append(tuple(tuple(c) for c in classes))
    _SHAPE_IDS[key] = sid
    return sid


def gid_shape_id(gid: int) -> int:
    """gid → 形状号（`layout.item_master.shape` 几何权威源；未登记 gid 上抛）。"""
    gid = int(gid)
    got = _GID_SHAPE.get(gid)
    if got is not None:
        return got
    from layout.item_master import shape as master_shape

    sid = _shape_id(master_shape(gid))
    _GID_SHAPE[gid] = sid
    return sid


def gid_is_bag(gid: int) -> bool:
    """gid 是否背包类物品（CSV type 列；容器层判据）。"""
    gid = int(gid)
    got = _BAG_GID.get(gid)
    if got is None:
        from layout.item_data_csv import row_by_id

        row = row_by_id(gid)
        got = bool(row) and str(row.get("type") or "") == "Bag"
        _BAG_GID[gid] = got
    return got


def shape_rot_classes(shape_id: int) -> tuple[tuple[int, ...], ...]:
    """形状号 → 旋转等价类（每类为同几何朝向元组，类序按首个朝向升序）。"""
    return _ROT_CLASSES[int(shape_id)]


def shape_rep_rots(shape_id: int) -> tuple[int, ...]:
    """形状号 → 代表朝向元组（每类取最小朝向；四向等价件 1 项／双向 2 项／无对称 4 项）。"""
    return tuple(cls[0] for cls in _ROT_CLASSES[int(shape_id)])


def shape_rot_class(shape_id: int, rot: int) -> tuple[int, ...]:
    """形状号 + 朝向 → 该朝向所属的等价类（含自身；朝向非法即拒绝）。"""
    r = int(rot)
    for cls in _ROT_CLASSES[int(shape_id)]:
        if r in cls:
            return cls
    raise FaceActionError(f"朝向 rot={rot} 不属于形状 {shape_id} 的等价类")


def shape_rep_rot(shape_id: int, rot: int) -> int:
    """形状号 + 朝向 → 代表朝向（执行落位把朝向规范到此值）。"""
    return shape_rot_class(shape_id, rot)[0]


def gid_rep_rots(gid: int) -> tuple[int, ...]:
    """gid → 代表朝向元组（按形状旋转等价类；掩码只留这些朝向）。"""
    return shape_rep_rots(gid_shape_id(gid))


def gid_rot_class(gid: int, rot: int) -> tuple[int, ...]:
    """gid + 朝向 → 旋转等价类（含自身）。"""
    return shape_rot_class(gid_shape_id(gid), rot)


def gid_rep_rot(gid: int, rot: int) -> int:
    """gid + 朝向 → 代表朝向（落位执行规范值）。"""
    return shape_rep_rot(gid_shape_id(gid), rot)


def pose_index(x: int, y: int, rot: int) -> int:
    """(x, y, rot) → 盘面位姿序号（rot 非 0/90/180/270 即拒绝）。"""
    if rot not in POSE_ROTS:
        raise FaceActionError(f"位姿 rot={rot} 非法（允许 {POSE_ROTS}）")
    if not (0 <= x < BOARD_COLS and 0 <= y < BOARD_ROWS):
        raise FaceActionError(f"位姿 ({x},{y}) 越界")
    return (int(y) * BOARD_COLS + int(x)) * len(POSE_ROTS) + POSE_ROTS.index(rot)


def pose_of(index: int) -> tuple[int, int, int] | None:
    """位姿序号 → (x, y, rot)；储物箱位姿（252）返回 None。"""
    i = int(index)
    if not 0 <= i < N_POSE:
        raise FaceActionError(f"位姿序号 {index} 越界（0-{N_POSE - 1}）")
    if i == POSE_STORAGE:
        return None
    xy, ri = divmod(i, len(POSE_ROTS))
    y, x = divmod(xy, BOARD_COLS)
    return x, y, POSE_ROTS[ri]


def _legal_tl(shape_id: int, free_bits: int) -> tuple[int, int, int, int]:
    """空位位掩码 → 各朝向的合法 top-left 位集（含缓存）。

    判据：外框落在盘内（`tl_bits`），且**每个实体格**在空位位掩码内；外框角上的空格
    不参与判据（凹形件的 top-left 可以落在被占用的格上）。
    """
    key = (int(shape_id), int(free_bits))
    got = _LEGAL_TL.get(key)
    if got is not None:
        return got
    out = []
    for ent in _ROT_GEOMS[shape_id]:
        if not ent.cells:
            out.append(0)
            continue
        bits = ent.tl_bits
        for r, c in ent.cells:
            bits &= free_bits >> (r * BOARD_COLS + c)
        out.append(bits)
    res = (out[0], out[1], out[2], out[3])
    if len(_LEGAL_TL) > 8192:  # 缓存上限（近似 LRU：清空重填，纯函数无副作用）
        _LEGAL_TL.clear()
    _LEGAL_TL[key] = res
    return res


_EMPTY_POSE_IDS = np.zeros(0, dtype=np.int32)
_EMPTY_POSE_IDS.flags.writeable = False
_POSE_IDS: dict[tuple[int, int], np.ndarray] = {}


def pose_ids(shape_id: int, free_bits: int) -> np.ndarray:
    """(形状号, 空位位掩码) → 合法盘面位姿序号（升序只读数组，只含代表朝向）。

    位姿序号 = top-left 位序 × 4 ＋ 朝向序（`pose_index` 同源公式）。
    """
    key = (int(shape_id), int(free_bits))
    got = _POSE_IDS.get(key)
    if got is not None:
        return got
    bits = _legal_tl(*key)
    reps = shape_rep_rots(int(shape_id))
    chunks = []
    for rot in reps:
        b = bits[POSE_ROTS.index(rot)]
        if not b:
            continue
        raw = np.frombuffer(int(b).to_bytes(8, "little"), dtype=np.uint8)
        pos = np.flatnonzero(np.unpackbits(raw, bitorder="little"))
        chunks.append(pos * len(POSE_ROTS) + POSE_ROTS.index(rot))
    if not chunks:
        res = _EMPTY_POSE_IDS
    else:
        arr = chunks[0].astype(np.int32) if len(chunks) == 1 else np.sort(
            np.concatenate(chunks)).astype(np.int32)
        arr.flags.writeable = False
        res = arr
    if len(_POSE_IDS) > 8192:  # 缓存上限（近似 LRU：清空重填，纯函数无副作用）
        _POSE_IDS.clear()
    _POSE_IDS[key] = res
    return res


# ======================================================================
# 对象段
# ======================================================================
@dataclass(frozen=True)
class FaceObject:
    """对象段的一条（序号 = 掩码行号 = 观测 token 序）。

    `kind` 有四类（已拥有物品／商店槽／空对象／全部盘面物品）；已拥有物品的所在处由 `where` 给出，
    镶嵌态由 `socketed` 派生（位姿取宿主锚点，`cell` 与 `rot` 即该锚点）。
    """

    index: int
    kind: int
    where: int  # WHERE_BOARD／WHERE_STORAGE／WHERE_SHOP／WHERE_NONE
    entry_index: int  # 所在处集合内序（盘面条目序／储物箱条目序／商店槽号）
    uid: str  # 引擎实例键（已拥有物品）；shop/empty 为 ""
    instance_id: int
    name: str
    gid: int
    locked: bool = False
    reserved: bool = False
    bought: bool = False
    price: int = 0
    slot: int = -1
    is_gem: bool = False
    socketed: bool = False
    host_uid: str = ""
    cell: tuple[int, int] | None = None  # 盘面所在格（镶嵌态＝宿主锚点）；储物箱为 None
    rot: int = 0

    @property
    def kind_name(self) -> str:
        return OBJECT_KIND_NAMES[self.kind]

    @property
    def where_name(self) -> str:
        return WHERE_NAMES[self.where]

    @property
    def is_item(self) -> bool:
        return self.kind == OBJ_ITEM


def _entry_locked(entry: dict[str, Any]) -> bool:
    """条目锁态：`attrs.locked`（真值）优先，缺省读顶层 `locked`（真机载体）。"""
    attrs = entry.get("attrs")
    if isinstance(attrs, dict) and "locked" in attrs:
        return bool(attrs.get("locked"))
    return bool(entry.get("locked", False))


def _entry_gid(entry: dict[str, Any]) -> int:
    """条目 gid：descriptor 直读；缺失／非数值 → -1（不猜 name）。"""
    d = entry.get("descriptor", -1)
    if d is None or d == "":
        return -1
    try:
        return int(d)
    except (TypeError, ValueError):
        return -1


def _is_gem_gid(gid: int) -> bool:
    """gid 是否宝石（判据单源 `layout/gem_anchor.py`）。"""
    return int(gid) >= 0 and GA.is_gem(int(gid))


def _host_anchor_map(raw: dict[str, Any]) -> dict[int, tuple[int, int]]:
    """宿主实例号 → 锚点（单源 `lineup_std.host_anchors`；缺几何时回落实例坐标）。"""
    out = {int(h.instance_id): (int(h.anchor[0]), int(h.anchor[1])) for h in LS.host_anchors(raw)}
    return out


def objects(raw: dict[str, Any]) -> tuple[FaceObject, ...]:
    """raw obs → 对象表（已拥有物品按获得序 → 商店槽 0-4 → 空对象 → 全部盘面物品）。

    已拥有物品一段跨盘面与储物箱，盘面条目与储物箱条目合并后按 `instance_id` 升序
    （＝`RunEngine.new_uid()` 的获得序，单源 `sim/lineup_std.board_entry_order`）；
    所在处由 `FaceObject.where` 给出，`entry_index` 是该所在处集合内的序。
    对象序同时是掩码行序与观测编码的 token 序：两处共用本函数。
    宝石与一般物品同类同段：`is_gem` 只用于位姿段取镶嵌候选（宿主锚点），不改段序；
    已镶宝石（`socketed`）同样占自己一条，所在处为盘面、位姿取宿主锚点。
    「全部盘面物品」恒在表尾一条（宏动作的唯一落点），盘面空时该条存在但不可选——
    对象段因此与 token 段逐行同序（尾段依次为空对象、全部盘面物品、交易两行、全局）。
    """
    meta = raw.get("meta") or {}
    if meta.get("in_combat") or meta.get("run_over"):
        raise FaceActionError("非商店决策态（战斗/终局）没有动作面对象")
    out: list[FaceObject] = []
    anchors = _host_anchor_map(raw)
    for owned in LS.owned_entries(raw):
        e = owned.entry
        iid = owned.instance_id
        gid = _entry_gid(e)
        if owned.where == LS.OWNED_WHERE_STORAGE:
            out.append(
                FaceObject(
                    index=len(out),
                    kind=OBJ_ITEM,
                    where=WHERE_STORAGE,
                    entry_index=owned.entry_index,
                    uid=LS.uid_of(iid) if iid > 0 else "",
                    instance_id=iid,
                    name=str(e.get("name") or ""),
                    gid=gid,
                    locked=_entry_locked(e),
                    is_gem=_is_gem_gid(gid),
                )
            )
            continue
        socketed = LS.socketed_of(e)
        host_iid = 0
        cell: tuple[int, int] | None = None
        rot = 0
        if socketed:
            host_iid = LS.socket_host_id_of(e)
            cell = anchors.get(host_iid)
            if cell is None:
                cell = (int(e.get("x", 0) or 0), int(e.get("y", 0) or 0))
        else:
            cell = (int(e.get("x", 0) or 0), int(e.get("y", 0) or 0))
            rot = int(e.get("rot", 0) or 0)
        out.append(
            FaceObject(
                index=len(out),
                kind=OBJ_ITEM,
                where=WHERE_BOARD,
                entry_index=owned.entry_index,
                uid=LS.uid_of(iid) if iid > 0 else "",
                instance_id=iid,
                name=str(e.get("name") or ""),
                gid=gid,
                locked=_entry_locked(e),
                is_gem=_is_gem_gid(gid),
                socketed=socketed,
                host_uid=LS.uid_of(host_iid) if host_iid > 0 else "",
                cell=cell,
                rot=int(GA.ANCHOR_ROT) if socketed else rot,
            )
        )
    for slot, e in enumerate((raw.get("shop") or []) or []):
        name = str(e.get("name") or "")
        out.append(
            FaceObject(
                index=len(out),
                kind=OBJ_SHOP,
                where=WHERE_SHOP,
                entry_index=slot,
                uid="",
                instance_id=int(e.get("instance_id", 0) or 0),
                name=name,
                gid=_entry_gid(e),
                reserved=bool(e.get("reserved", False)),
                bought=bool(e.get("bought", False)),
                price=int(e.get("sale_price", 0) or 0),
                slot=slot,
            )
        )
    out.append(
        FaceObject(
            index=len(out),
            kind=OBJ_EMPTY,
            where=WHERE_NONE,
            entry_index=0,
            uid="",
            instance_id=0,
            name="",
            gid=-1,
        )
    )
    out.append(
        FaceObject(
            index=len(out),
            kind=OBJ_BOARD,
            where=WHERE_NONE,
            entry_index=0,
            uid="",
            instance_id=0,
            name="",
            gid=-1,
        )
    )
    return tuple(out)


def board_entry_rows(raw: dict[str, Any]) -> list[tuple[int, bool, int]]:
    """raw obs 盘面 → 逐条目两层位 ``[(instance_id, 是否背包类物品, 占格位)]``。

    盘面件重摆的让位面按**条目**取（`_layers_without_entry`），不以格位相减：
    格位相减会把同格另一件在该格的占用一并让出，掩码因此放出引擎必拒的位姿
    （坑 S51135-1：两件同格的非法盘面，重摆原子放行而 `PlayerBoard.can_place`
    返回 `place_fail`）。
    """
    rows: list[tuple[int, bool, int]] = []
    for e in (raw.get("board") or {}).get("items", []) or []:
        gid = _entry_gid(e)
        rows.append(
            (
                int(e.get("instance_id", 0) or 0),
                gid >= 0 and gid_is_bag(gid),
                _self_bits(e.get("cells") or ()),
            )
        )
    return rows


def _layer_bits_of(rows: Sequence[tuple[int, bool, int]]) -> tuple[int, int]:
    """逐条目两层位 → (容器层位, 物品层位) 累计（全盘占用面）。"""
    bag_bits = 0
    item_bits = 0
    for _iid, is_bag, bits in rows:
        if is_bag:
            bag_bits |= bits
        else:
            item_bits |= bits
    return bag_bits, item_bits


def _layers_without_entry(
    rows: Sequence[tuple[int, bool, int]], iid: int, own_bits: int, is_bag: bool
) -> tuple[int, int]:
    """按条目让位后的两层位（待重摆件走这条，替代「格位相减」）。

    逐条目重算：跳过自身条目；背包类物品连带其内容物条目（任何一格与自身占格相交的
    普通物品条目——判据同 `PlayerBoard.bag_contents` ＝ vanilla `Bag.getItemsInside`
    → `Inventory.getItemsInCells`）。与引擎放置判定同源：`_execute` 的重摆前置把
    这些条目整体移出盘面（`Inventory.removeItem` 逐件清格），`can_place` 看到的正是
    这份「其余条目占用面」。
    """
    bag_bits = 0
    item_bits = 0
    for e_iid, e_is_bag, bits in rows:
        if e_iid == iid:
            continue
        if e_is_bag:
            bag_bits |= bits
        elif is_bag and (bits & own_bits):
            continue
        else:
            item_bits |= bits
    return bag_bits, item_bits


def board_cell_bits(raw: dict[str, Any]) -> tuple[int, int]:
    """raw obs 盘面 → (背包类物品容器格并集位, 物品层占格位)。"""
    return _layer_bits_of(board_entry_rows(raw))


def _self_bits(entry_cells: Sequence[Sequence[int]]) -> int:
    bits = 0
    for cell in entry_cells or ():
        cx, cy = int(cell[0]), int(cell[1])
        if 0 <= cx < BOARD_COLS and 0 <= cy < BOARD_ROWS:
            bits |= 1 << (cy * BOARD_COLS + cx)
    return bits



def _free_bits(is_bag: bool, bag_bits: int, item_bits: int) -> int:
    """放置空位位掩码（can_place 同源判据）。

    普通物品：每实体格须 ∈ 容器格并集且不撞物品层 ⇒ free = 容器格 − 物品层；
    背包类物品：容器层互斥且不压物品格 ⇒ free = 全盘 − (容器格 ∪ 物品格)。
    """
    if is_bag:
        return ((1 << N_BOARD_CELLS) - 1) & ~(bag_bits | item_bits)
    return bag_bits & ~item_bits


# ======================================================================
# 宏动作的盘面判据（全部盘面物品：整盘平移一格是否合法）
# ======================================================================
def board_item_objects(objs: Sequence[FaceObject]) -> tuple[FaceObject, ...]:
    """对象表里的盘面件（宏动作的展开面；镶嵌态宝石随宿主、不单列）。"""
    return tuple(
        o
        for o in objs
        if o.kind == OBJ_ITEM and o.where == WHERE_BOARD and not o.socketed
    )


def shift_legal(raw: dict[str, Any], dx: int = 0, dy: int = 1) -> bool:
    """整盘平移一格 (dx, dy) 后是否合法（越界／容器层支撑／物品层互斥／背包类互斥）。

    判据与 `build_masks` 的摆放掩码同源（`_free_bits` 的三条几何规则）：把盘面件按格增量
    平移后的两份层位图重新判一遍——
      * 越界：任一件的任一实体格落到 63 格之外即不合法；
      * 物品层互斥：普通物品实体格两两不重叠（格数和 ＝ 物品层并集位数）；
      * 背包类互斥：背包类物品实体格两两不重叠（同上）；
      * 容器层支撑：每个普通物品的实体格都落在容器层并集内。
    普通物品落在背包格上是支撑关系的常态（物品层包含于容器层），不属互斥面。
    镶嵌态宝石不占格（`cells` 为空），随宿主锚点走，不参与本节判据。
    """
    bags: list[int] = []
    items: list[int] = []
    for e in (raw.get("board") or {}).get("items", []) or []:
        bits = 0
        for cell in e.get("cells") or ():
            cx, cy = int(cell[0]) + int(dx), int(cell[1]) + int(dy)
            if not (0 <= cx < BOARD_COLS and 0 <= cy < BOARD_ROWS):
                return False
            bits |= 1 << (cy * BOARD_COLS + cx)
        gid = _entry_gid(e)
        if gid >= 0 and gid_is_bag(gid):
            bags.append(bits)
        else:
            items.append(bits)
    bag_bits = 0
    for b in bags:
        bag_bits |= b
    item_bits = 0
    for it in items:
        item_bits |= it
    popcount = int.bit_count
    if sum(popcount(b) for b in items) != popcount(item_bits):
        return False
    if sum(popcount(b) for b in bags) != popcount(bag_bits):
        return False
    for it in items:
        if it & ~bag_bits:
            return False
    return True


# ======================================================================
# 三段掩码
# ======================================================================
class FaceMasks:
    """三段掩码（对象段/操作段即时算；位姿段按对象惰性算并缓存）。"""

    __slots__ = ("objects", "ops", "objs", "_pose_ids", "_pose_cache", "_gold",
                 "_choose_one", "_anchors")

    def __init__(
        self,
        objs: tuple[FaceObject, ...],
        ops: np.ndarray,
        pose_ids_by_obj: dict[int, np.ndarray],
        gold: int,
        choose_one: bool,
        anchors: dict[tuple[int, int], Any],
    ) -> None:
        self.objs = objs
        self.ops = ops
        self.objects = ops.any(axis=1)
        self._pose_ids = pose_ids_by_obj  # 对象序号 → 合法位姿序号（升序只读）
        self._pose_cache: dict[int, np.ndarray] = {}
        self._gold = int(gold)
        self._choose_one = bool(choose_one)
        self._anchors = anchors  # 自由镶嵌锚点 (x, y) → LS.HostAnchor

    # ---- 只读派生 ----
    @property
    def n_objects(self) -> int:
        return len(self.objs)

    @property
    def choose_one_shop(self) -> bool:
        return self._choose_one

    @property
    def gold(self) -> int:
        return self._gold

    def anchor(self, x: int, y: int) -> Any:
        """(x, y) 上的自由镶嵌锚点（无 → None）。"""
        return self._anchors.get((int(x), int(y)))

    def anchors(self) -> tuple[Any, ...]:
        """全部自由镶嵌锚点（(y, x) 升序）。"""
        return tuple(self._anchors[k] for k in sorted(
            self._anchors, key=lambda a: (a[1], a[0])))

    def kind_mask(self, kind: int) -> np.ndarray:
        return np.array([o.kind == kind for o in self.objs], dtype=np.bool_)

    def where_mask(self, where: int) -> np.ndarray:
        return np.array([o.where == where for o in self.objs], dtype=np.bool_)

    def legal_ops(self, obj: int) -> tuple[int, ...]:
        row = self.ops[int(obj)]
        return tuple(int(i) for i in np.nonzero(row)[0])

    # ---- 位姿段 ----
    def poses(self, obj: int) -> np.ndarray:
        """对象 obj 的位姿掩码（bool[N_POSE]）；非摆放对象恒全 0。"""
        i = int(obj)
        got = self._pose_cache.get(i)
        if got is not None:
            return got
        idx = self.pose_indices(i)
        got = np.zeros(N_POSE, dtype=np.bool_)
        got[idx] = True
        if len(self._pose_cache) > 4096:
            self._pose_cache.clear()
        self._pose_cache[i] = got
        return got

    def pose_indices(self, obj: int) -> np.ndarray:
        """对象 obj 的合法位姿序号（升序只读数组）；非摆放对象为空。"""
        got = self._pose_ids.get(int(obj))
        if got is None:
            return _EMPTY_POSE_IDS
        return got

    def poses_all(self) -> np.ndarray:
        """全对象位姿掩码（bool[N, N_POSE]）——一次性展开，成本 = 逐对象枚举。"""
        out = np.zeros((self.n_objects, N_POSE), dtype=np.bool_)
        for o in self.objs:
            out[o.index] = self.poses(o.index)
        return out

    def pose_list(self, obj: int) -> tuple[tuple[int, int, int] | None, ...]:
        """对象 obj 的合法位姿列表（(x, y, rot) 升序；储物箱位姿为 None）。"""
        return tuple(pose_of(int(i)) for i in self.pose_indices(obj).tolist())


def _pose_ids_with(spec: tuple[int, int, bool, tuple[int, ...]]) -> np.ndarray:
    """(形状号, 空位位, 含储物箱位姿, 排除位姿) → 位姿序号（升序只读）。"""
    sid, free, allow_storage, excluded = spec
    base = pose_ids(int(sid), int(free))
    if not allow_storage and not excluded:
        return base
    parts = [base]
    if allow_storage:
        parts.append(np.array([POSE_STORAGE], dtype=np.int32))
    arr = parts[0] if len(parts) == 1 else np.concatenate(parts)
    if excluded:
        arr = arr[~np.isin(arr, np.asarray(excluded, dtype=np.int32))]
    if arr.size == 0:
        return _EMPTY_POSE_IDS
    out = np.sort(arr).astype(np.int32)
    out.flags.writeable = False
    return out


def build_masks(raw: dict[str, Any]) -> FaceMasks:
    """raw obs → 三段掩码（每段按几何与规则实时算）。

    位姿段（S5.1172）：一般物品走容器层支撑与物品层互斥（盘面件按**条目**让位：自身条目整体
    让出，背包类物品连带内容物条目整体让出，见 `_layers_without_entry`）；背包类走容器层互斥；
    宝石另加宿主自由锚点位姿。三类一律排除当前位姿——盘面件按占格等价类排除、储物箱件排除
    储物箱位姿；镶嵌态宝石排除其宿主锚点格上的全部朝向。
    商店槽的位姿集同一般物品（宝石类商品加锚点位姿）并含储物箱位姿，掩码值＝该槽有物品
    且金币足够。

    出售与交换两名在已拥有物品上二选一（S5.1181）：交易激活且该实例名字等于 `trade.want_item`
    ⇒ 出售关闭、交换开启；其余实例 ⇒ 交换恒关、出售照常。名字判据与引擎接受面
    （`TradeEngine.matches`）同源；商店槽与空对象上交换恒关。

    回合决策步预算（S5.1283）：`meta.round_step_budget > 0` 且 `meta.round_steps_used >=` 该值时，
    合法面收窄到只剩空对象上的「开始战斗」——对象层仅空对象、操作层仅开战、位姿段为空，
    三层联合概率因此在这个单动作面上重新归一为 1。预算为 0（关）时本段不生效。

    宏动作（S5.1319）：对象表尾的「全部盘面物品」在盘面非空时可选——「全部收起」恒合法；
    四向整体平移按 `shift_legal` 逐向判（盘面空、整盘平移越界或层位图不合即该向关闭）。
    """
    objs = objects(raw)
    meta = raw.get("meta") or {}
    trade = raw.get("trade") or {}
    trade_want = str(trade.get("want_item") or "") if trade.get("active") else ""
    gold = int(meta.get("gold", 0) or 0)
    choose_one = bool(meta.get("choose_one_shop", False))
    bag_bits, item_bits = board_cell_bits(raw)
    entry_rows = board_entry_rows(raw)
    anchors = {h.anchor: h for h in LS.host_anchors(raw) if h.free > 0}
    anchor_bits = 0
    for (ax, ay) in anchors:
        anchor_bits |= 1 << (int(ay) * BOARD_COLS + int(ax))
    ops = np.zeros((len(objs), N_OP), dtype=np.bool_)
    pose_map: dict[int, np.ndarray] = {}
    board_entries = {int(e.get("instance_id", 0) or 0): e for e in LS.board_entries_of(raw)}
    macro_items = board_item_objects(objs)
    # 宏动作四向判据：盘面空即无意义（与「全部收起」同一条前置），盘面非空再判整盘平移
    shift_open = {
        op: bool(macro_items) and shift_legal(raw, dx, dy)
        for op, (dx, dy) in SHIFT_DELTAS.items()
    }

    def _sell_or_exchange(row: int, name: str) -> None:
        """出售与交换二选一：名字命中交易 want ⇒ 交换开启、出售关闭；否则反之。"""
        if trade_want and name == trade_want:
            ops[row, OP_EXCHANGE] = True
        else:
            ops[row, OP_SELL] = True

    for o in objs:
        if o.kind == OBJ_EMPTY:
            ops[o.index, OP_REROLL] = gold >= int(meta.get("reroll_cost", 0) or 0)
            ops[o.index, OP_COMBAT] = True
            continue
        if o.kind == OBJ_BOARD:
            # 全部盘面物品（宏动作）：盘面非空才可选；四向各自判整盘平移合法性。
            if not macro_items:
                continue
            ops[o.index, OP_UNPLACE_ALL] = True
            for op in SHIFT_DELTAS:
                ops[o.index, op] = bool(shift_open[op])
            continue
        if o.kind == OBJ_SHOP:
            has_item = bool(o.name) and o.gid >= 0 and not o.bought
            if not has_item:
                continue
            ops[o.index, OP_FREEZE] = (not o.reserved) and not choose_one
            ops[o.index, OP_UNFREEZE] = o.reserved and not choose_one
            if o.price < 0 or gold < o.price:
                continue
            sid = gid_shape_id(o.gid)
            free = _free_bits(gid_is_bag(o.gid), bag_bits, item_bits)
            if o.is_gem:
                free |= anchor_bits
            spec = (sid, free, True, ())
            ids = _pose_ids_with(spec)
            if ids.size:
                ops[o.index, OP_PLACE] = True
                pose_map[o.index] = ids
            continue
        # ---- 已拥有物品（盘面／储物箱／镶嵌态宝石）----
        if o.gid < 0:
            continue
        sid = gid_shape_id(o.gid)
        if o.socketed:
            # 镶嵌态宝石（S5.1136）：不占格；位姿＝平铺 ∪ 自由锚点 ∪ 储物箱，
            # 排除宿主锚点格上的全部朝向（同格即同槽位、重镶不改状态）。
            free = _free_bits(False, bag_bits, item_bits)
            if o.is_gem:
                free |= anchor_bits
            excluded: tuple[int, ...] = ()
            if o.cell is not None:
                ax, ay = int(o.cell[0]), int(o.cell[1])
                cell_bit = ay * BOARD_COLS + ax
                excluded = tuple(
                    i for i in range(N_BOARD_POSES) if (i // len(POSE_ROTS)) == cell_bit
                )
            ids = _pose_ids_with((sid, free, True, excluded))
            if ids.size:
                ops[o.index, OP_PLACE] = True
                pose_map[o.index] = ids
            ops[o.index, OP_LOCK] = True
            _sell_or_exchange(o.index, o.name)
            continue
        entry = board_entries.get(int(o.instance_id), {})
        is_bag = gid_is_bag(o.gid)
        b, it = bag_bits, item_bits
        if o.where == WHERE_BOARD:
            # 盘面件重摆：让位按条目取（`_layers_without_entry`）——自身条目整体让出
            # （普通物品的实体格；背包类物品的容器格），背包类物品连带其内容物条目
            # 整体让出。容器格仍是支撑面（支撑用 bag 层，不受物品层让位影响）。
            b, it = _layers_without_entry(
                entry_rows, int(o.instance_id), _self_bits(entry.get("cells") or ()), is_bag
            )
        free = _free_bits(is_bag, b, it)
        if o.is_gem:
            free |= anchor_bits
        if o.where == WHERE_BOARD and o.cell is not None:
            # 当前位姿 = 同占格的全部朝向（等价类内朝向给出同一组占格）
            x, y = int(o.cell[0]), int(o.cell[1])
            excluded = tuple(pose_index(x, y, r) for r in shape_rot_class(sid, o.rot))
            allow_storage = True
        else:
            excluded = (POSE_STORAGE,)
            allow_storage = False
        ids = _pose_ids_with((sid, free, allow_storage, excluded))
        if ids.size:
            ops[o.index, OP_PLACE] = True
            pose_map[o.index] = ids
        ops[o.index, OP_LOCK] = True
        _sell_or_exchange(o.index, o.name)
    budget = int(meta.get("round_step_budget", 0) or 0)
    used = int(meta.get("round_steps_used", 0) or 0)
    if budget > 0 and used >= budget:
        # 预算耗尽（S5.1283）：合法面只剩空对象上的「开始战斗」，位姿段为空。
        empty = _empty_object(objs)
        ops = np.zeros_like(ops)
        ops[empty.index, OP_COMBAT] = True
        pose_map = {}
    return FaceMasks(objs, ops, pose_map, gold, choose_one, anchors)


def _empty_object(objs: Sequence[FaceObject]) -> FaceObject:
    """对象表里的空对象行（`objects()` 恒追加一条；缺即硬报错）。"""
    for o in objs:
        if o.kind == OBJ_EMPTY:
            return o
    raise FaceActionError("对象表缺空对象行（开始战斗的唯一落点）")


# ======================================================================
# 动作三元组与执行
# ======================================================================
@dataclass(frozen=True)
class FaceAction:
    """一次动作：对象序号 + 操作序号 + 位姿序号（非摆放操作为 None）。"""

    obj: int
    op: int
    pose: int | None = None

    def as_tuple(self) -> tuple[int, int, int]:
        return (int(self.obj), int(self.op), -1 if self.pose is None else int(self.pose))


def check_action(masks: FaceMasks, action: FaceAction) -> FaceObject:
    """掩码校验（非法即拒绝，不夹取）。"""
    i = int(action.obj)
    if not 0 <= i < masks.n_objects:
        raise FaceActionError(f"对象序号 {action.obj} 越界（N={masks.n_objects}）")
    op = int(action.op)
    if not 0 <= op < N_OP:
        raise FaceActionError(f"操作序号 {action.op} 越界（0-{N_OP - 1}）")
    obj = masks.objs[i]
    if not masks.objects[i]:
        raise FaceActionError(f"对象不可选：{obj.kind_name}#{obj.entry_index}（{obj.name}）")
    if not masks.ops[i, op]:
        raise FaceActionError(
            f"操作 {OP_NAMES[op]} 对 {obj.kind_name}#{obj.entry_index}（{obj.name}）在当前状态非法"
        )
    if op == OP_PLACE:
        if action.pose is None:
            raise FaceActionError("摆放操作缺少位姿")
        if not 0 <= int(action.pose) < N_POSE:
            raise FaceActionError(f"位姿序号 {action.pose} 越界")
        if not masks.poses(i)[int(action.pose)]:
            raise FaceActionError(
                f"位姿 {action.pose}（{pose_of(int(action.pose))}）对 {obj.name} 非法（几何/规则拒绝）"
            )
    elif action.pose is not None:
        raise FaceActionError(f"操作 {OP_NAMES[op]} 不接受位姿参数")
    return obj


def gem_anchor_slot(host: Any, gid: int) -> int:
    """宝石在某宿主锚点上的槽位号（同锚点宝石按 gid 升序指派，单源 `GA.slot_index`）。"""
    return int(GA.slot_index(host.gem_gids, int(gid)))


def place_dispatch(masks: FaceMasks, obj: int, pose: int) -> tuple[int, Any]:
    """摆放原子的编译目标 → (目标序号, 宿主锚点)。

    * 已拥有物品：储物箱位姿 → `unplace_item`；锚点位姿 → `place_socket`；其余 → `place_item`；
    * 商店槽：储物箱位姿 → `buy_storage`；锚点位姿 → `buy_socket`；其余 → `buy_place`。
    宝石位姿落在宿主锚点（`FaceMasks.anchor`，表源 `lineup_std.host_anchors`）即镶嵌。
    """
    o = masks.objs[int(obj)]
    host = None
    if o.is_gem:
        p = pose_of(int(pose))
        if p is not None:
            host = masks.anchor(p[0], p[1])
    if o.kind == OBJ_SHOP:
        if pose == POSE_STORAGE:
            return TARGET_BUY_STORAGE, None
        if host is not None:
            return TARGET_BUY_SOCKET, host
        return TARGET_BUY_PLACE, None
    if pose == POSE_STORAGE:
        return TARGET_UNPLACE, None
    if host is not None:
        return TARGET_PLACE_SOCKET, host
    return TARGET_PLACE_ITEM, None


def _normalized_pose(gid: int, pose: int) -> tuple[int, int, int]:
    """盘面位姿 → (x, y, 代表朝向)；储物箱位姿即拒绝。"""
    got = pose_of(int(pose))
    if got is None:
        raise FaceActionError(f"位姿 {pose} 是储物箱位姿，没有棋盘坐标")
    x, y, rot = got
    return x, y, gid_rep_rot(int(gid), int(rot))


def apply(eng: Any, masks: FaceMasks, action: FaceAction) -> dict[str, Any]:
    """按动作三元组执行，并按回合决策步预算记账（返回事件 dict）。

    记账单点（S5.1283）：预算开（`eng.cfg.round_step_budget > 0`）时，非开战动作把本回合已用
    步数加一，开战动作执行后归零；预算为 0（关）时不动该计数。推进面（`sim/advance.py`）与
    后端步进面（`sim/backend.py::SimBackend.face_step`）都经本函数执行，计数只有这一份实现。
    """
    event = _execute(eng, masks, action)
    if int(eng.cfg.round_step_budget) > 0:
        eng.round_steps_used = 0 if int(action.op) == OP_COMBAT else int(eng.round_steps_used) + 1
    return event


def _execute(eng: Any, masks: FaceMasks, action: FaceAction) -> dict[str, Any]:
    """按动作三元组执行（编译到引擎原语单源；返回事件 dict）。"""
    obj = check_action(masks, action)
    op = int(action.op)
    if op == OP_PLACE:
        pose = int(action.pose)
        target, host = place_dispatch(masks, obj.index, pose)
        if target == TARGET_UNPLACE:
            if obj.socketed:
                ev = eng.unsocket(obj.uid)
            else:
                ok, detail = eng.unplace_item(obj.uid, carry_bag_contents=None)
                if not ok:
                    raise FaceActionError(f"收回储物箱失败：{detail}")
                return {"type": "unplace", "item": obj.name, "uid": obj.uid}
            _require(ev, "unsocket", obj, op)
            return ev
        if target == TARGET_BUY_STORAGE:
            ev = eng.buy(obj.slot, hold=True)
            _require(ev, "buy", obj, op)
            return ev
        if target in (TARGET_PLACE_SOCKET, TARGET_BUY_SOCKET):
            if target == TARGET_BUY_SOCKET:
                ev = eng.buy(obj.slot, hold=True)
                _require(ev, "buy", obj, op)
                uid = str(ev.get("uid") or "")
            else:
                uid = obj.uid
                if obj.socketed:
                    premove = eng.unsocket(obj.uid)
                    _require(premove, "unsocket", obj, op)
                elif obj.where == WHERE_BOARD:
                    ok, detail = eng.unplace_item(obj.uid, carry_bag_contents=None)
                    if not ok:
                        raise FaceActionError(f"镶嵌前置收箱失败：{detail}")
            gid = int(obj.gid) if target == TARGET_PLACE_SOCKET else _gid_of_bought(eng, uid, obj)
            k = gem_anchor_slot(host, gid)
            ev = eng.place_socket(uid, host.uid, k)
            _require(ev, "place_socket", obj, op)
            return ev
        x, y, rot = _normalized_pose(obj.gid, pose)
        if target == TARGET_BUY_PLACE:
            ev = eng.buy(obj.slot, x, y, rot)
            _require(ev, "buy", obj, op)
            return ev
        if obj.socketed:
            premove = eng.unsocket(obj.uid)
            _require(premove, "unsocket", obj, op)
        elif obj.where == WHERE_BOARD:
            ok, detail = eng.unplace_item(obj.uid, carry_bag_contents=None)
            if not ok:
                raise FaceActionError(f"重摆前置收箱失败：{detail}")
        ev = eng.place_item(obj.uid, x, y, rot)
        _require(ev, "place", obj, op)
        return ev
    if op == OP_LOCK:
        ev = eng.set_item_locked(obj.uid, not obj.locked)
        _require(ev, "lock", obj, op)
        return ev
    if op == OP_SELL:
        ev = eng.sell(obj.uid)
        _require(ev, "sell", obj, op)
        return ev
    if op == OP_EXCHANGE:
        ev = eng.accept_trade(obj.uid)
        _require(ev, "accept_trade", obj, op)
        return ev
    if op in (OP_FREEZE, OP_UNFREEZE):
        ev = eng.freeze(obj.slot)
        _require(ev, "freeze", obj, op)
        if op == OP_UNFREEZE and ev.get("type") != "unfreeze":
            raise FaceActionError(f"解冻未生效：{ev}")
        if op == OP_FREEZE and ev.get("type") != "freeze":
            raise FaceActionError(f"冻结未生效：{ev}")
        return ev
    if op == OP_REROLL:
        ev = eng.reroll()
        _require(ev, "reroll", obj, op)
        return ev
    if op == OP_COMBAT:
        ev = eng.fight()
        _require(ev, "fight", obj, op)
        return ev
    if op == OP_UNPLACE_ALL:
        return _unplace_all(eng, masks, obj)
    if op in SHIFT_DELTAS:
        return _shift_board(eng, masks, obj, SHIFT_DELTAS[op])
    raise FaceActionError(f"未支持操作序号 {op}")


def _macro_items(masks: FaceMasks) -> tuple[FaceObject, ...]:
    """宏动作展开面的盘面件（掩码同源：镶嵌态宝石随宿主、不单列）。"""
    items = board_item_objects(masks.objs)
    if not items:
        raise FaceActionError("盘面为空：宏动作没有可展开的盘面件")
    return items


def _unplace_all(eng: Any, masks: FaceMasks, obj: FaceObject) -> dict[str, Any]:
    """全部收起：盘面件逐件收回储物箱（实例序；不连带背包内容）。

    展开面与逐件手摆同源——每件 `RunEngine.unplace_item(carry_bag_contents=False)`（重摆原语），
    背包内容物随后各自离板，`bag_carry` 不登记；宿主离板时槽内宝石按 PD-013 回落储物箱。
    """
    items = _macro_items(masks)
    uids: list[str] = []
    for o in items:
        ok, detail = eng.unplace_item(o.uid, carry_bag_contents=False)
        if not ok:
            raise FaceActionError(f"全部收起失败：{o.name}（{detail}）")
        uids.append(o.uid)
    return {"type": "unplace_all", "items": uids, "n": len(uids)}


def _shift_board(
    eng: Any, masks: FaceMasks, obj: FaceObject, delta: tuple[int, int]
) -> dict[str, Any]:
    """四向整体平移一格：先逐件离板、再逐件落回「原格 ＋ 格增量」（朝向不变）。

    展开序：离板按实例序（`unplace_item(carry_bag_contents=False)`）；落板分两层——背包类
    先落（内容物要容器层支撑）、普通物品后落，层内各按实例序。末态与逐件手摆逐位相同。
    掩码已在 `build_masks` 里判过整盘平移合法性，落板失败即硬报错（掩码与执行同源）。
    """
    dx, dy = int(delta[0]), int(delta[1])
    items = _macro_items(masks)
    for o in items:
        ok, detail = eng.unplace_item(o.uid, carry_bag_contents=False)
        if not ok:
            raise FaceActionError(f"整体平移离板失败：{o.name}（{detail}）")
    bags = [o for o in items if gid_is_bag(o.gid)]
    rest = [o for o in items if not gid_is_bag(o.gid)]
    for o in bags + rest:
        if o.cell is None:
            raise FaceActionError(f"整体平移缺坐标：{o.name}")
        x, y = int(o.cell[0]) + dx, int(o.cell[1]) + dy
        ev = eng.place_item(o.uid, x, y, int(o.rot))
        _require(ev, "place", o, OP_PLACE)
    return {
        "type": "shift",
        "dx": dx,
        "dy": dy,
        "n": len(items),
        "items": [o.uid for o in items],
    }


def _gid_of_bought(eng: Any, uid: str, obj: FaceObject) -> int:
    """刚买入实例的 gid（槽位商品的 gid 与实际落物可被 identify 替换链改写）。"""
    for it in getattr(eng.board, "items", ()):
        if it.uid == uid:
            return int(LS.gid_of(it.identifier))
    return int(obj.gid)


_FAIL_TYPE = {
    "place": "place_fail",
    "place_socket": "place_socket_fail",
    "lock": "lock_fail",
    "sell": "sell_fail",
    "accept_trade": "trade_fail",
    "buy": "buy_fail",
    "freeze": "freeze_fail",
    "reroll": "reroll_fail",
    "fight": "fight_fail",
    "unsocket": "unsocket_fail",
}


def _require(ev: dict[str, Any], what: str, obj: FaceObject, op: int) -> None:
    """引擎事件不得为失败（掩码与执行口径不一致即暴露）。"""
    if not isinstance(ev, dict):
        raise FaceActionError(f"{what} 无事件返回（{obj.name}）")
    expect_fail = _FAIL_TYPE.get(what)
    if expect_fail is not None and ev.get("type") == expect_fail:
        raise FaceActionError(
            f"{OP_NAMES[op]} 执行失败：{ev.get('type')} {ev.get('reason', '')}"
            f"（{obj.kind_name}#{obj.entry_index} {obj.name}）"
        )
