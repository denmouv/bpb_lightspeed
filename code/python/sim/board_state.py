"""sim.board_state —— 主棋盘状态面（S5.1207，解析推进第一步）。

本模块承载 `PlayerBoard`：盘面几何与条目操作（占格、容器层互斥、物品层支撑、
朝向旋转取格、储物箱挂载、镶嵌槽位查询、破坏性移除）。`sim/run_engine.py`
的 `RunEngine` 继承本类，`eng.board` 是引擎自身的盘面视图。

几何真值单源 `layout.item_master`（gid → 形状矩阵）与 `layout/row_geom`
（旋转），与 `sim/action_face.py` 的位姿掩码独立实现互为对拍面。
**本模块不 import `run_engine`／`backend`／`shop`**：条目类型来自
`sim/crafting.py`，几何常量来自 `sim/board_parse.py`，环持久位初始化与
`sim/families.py` 的惰性导入只在 `add_item` 内发生。
"""

from __future__ import annotations

from enum import IntEnum

from layout.row_geom import rotate_shape

from .board_parse import BOARD_COLS, BOARD_ROWS
from .crafting import BoardItem


def _shape_for(identifier: str, x: int, y: int, rot: int):
    """identifier → occ 世界格（crafting.BoardItem 装配用）。"""
    return occ_of(identifier, x, y, rot)


def occ_of_gid(gid: int, x: int, y: int, rot: int) -> tuple[tuple[int, int], ...]:
    """gid → 世界格实体 occ（rot 旋转，同 board_parse 口径）。
    几何源=item_master（未登记 gid → KeyError 上抛，不静默）。"""
    from layout.item_master import shape as master_shape

    sh = master_shape(gid)
    if not sh:
        return ()
    occ = tuple(
        (x + c, y + r)
        for r, line in enumerate(rotate_shape(sh, rot))
        for c, v in enumerate(line)
        if v == 1
    )
    return occ


def occ_of(identifier: str, x: int, y: int, rot: int) -> tuple[tuple[int, int], ...]:
    """identifier → 世界格实体 occ（rot 旋转，同 board_parse 口径）。
    几何源=item_master（gid 键）→ identifier 先换 gid。"""
    return occ_of_gid(gid_of(identifier), x, y, rot)


def gid_of(identifier: str) -> int:
    """identifier（CSV name 列，运行时唯一键）→ gid。
    S5.316：display 名（外显名层）经 row_by_name 的 display 诊断面 →
    NamingLayerError（ValueError 子类；display 名不可作键）。"""
    from layout.item_data_csv import row_by_name

    row = row_by_name(identifier)
    if row is None:
        raise ValueError(f"无 ItemData 行: {identifier}")
    return int(row["id"])


def _is_bag_identifier(identifier: str) -> bool:
    from layout.item_data_csv import row_by_name

    row = row_by_name(identifier)
    return row is not None and row["type"] == "Bag"


def _master_shape_of(identifier: str) -> list[list[int]]:
    """identifier → 形状矩阵（几何权威源 `layout.item_master.shape`）。"""
    from layout.item_master import shape as master_shape

    return master_shape(gid_of(identifier))


def _is_gem_identifier(identifier: str) -> bool:
    from layout.item_data_csv import row_by_name

    row = row_by_name(identifier)
    return row is not None and row["type"] == "Gem"


class SocketConsistencyError(RuntimeError):
    """宿主 `gems` 名表与宝石实例表不一致（S5.1136：镶嵌态宝石是宿主子实例，
    两侧槽位号与名必须逐槽相等；不一致硬报错，不静默修补）。"""


class EditMode(IntEnum):
    """Game.InventoryEditMode（Game.gd:523-527）：0/1/2。

    Default=全可拾取；BagLayer=仅背包类物品可拾取（非背包类物品禁拖拽）；ItemLayer=仅非背包类物品
    可拾取且放置域=63 格全域（免支撑）。"""

    Default = 0
    BagLayer = 1
    ItemLayer = 2


class PlayerBoard:
    """主棋盘状态面（L1 两层模型）。

    bag 层互斥、63 格内；物品层每格 ∈ bag 容器格并集；gem=物品层成员
    （占格）；背包类物品内容物=普通条目（occ 与容器格重叠）。所有条目同一 items
    列表（bag=容器层；其余=物品层）。storage=placed=False 挂载区。
    """

    def __init__(self, items: list[BoardItem] | None = None, *, rng=None) -> None:
        self.items: list[BoardItem] = items if items is not None else []
        self._uid_counter = 0
        self.rng = rng  # run rng（S5.324 批 4：环 pd 创建点擩定）
        # 破坏性移除钩子（S5.331）：RunEngine 挂 crafting.item_removed——
        # vanilla Inventory.removeItem:648 → Item.removeFromInventory:1373-1378
        # → CraftingManager.itemRemoved 单点（链清理不再依赖调用方顺序）。
        self.on_item_removed = None

    def new_uid(self) -> str:
        self._uid_counter += 1
        return f"i{self._uid_counter}"

    # ------------------------------------------------------------ 查询
    def placed_items(self) -> list[BoardItem]:
        """盘面（网格）条目：placed 且非镶嵌态宝石（镶嵌态宝石是宿主子实例）。"""
        return [it for it in self.items if it.placed and not it.is_socketed]

    def storage_items(self) -> list[BoardItem]:
        """储物箱条目：未 placed 且非镶嵌态宝石。"""
        return [it for it in self.items if not it.placed and not it.is_socketed]

    def socketed_items(self) -> list[BoardItem]:
        """镶嵌态宝石实例（宿主子实例，槽位序按宿主分组）。"""
        return [it for it in self.items if it.is_socketed]

    def socketed_items_on_board(self) -> list[BoardItem]:
        """宿主仍在盘面上的镶嵌态宝石（obs 盘面段与布局载体只认这批）。"""
        on_board = {it.uid for it in self.placed_items()}
        return [it for it in self.items if it.is_socketed and it.socket_host in on_board]

    def socket_gems_of(self, host: BoardItem) -> list[BoardItem]:
        """宿主 socket 内宝石实例（槽位序；与 `host.gems` 名表逐槽一致）。"""
        gems = [it for it in self.items if it.socket_host == host.uid]
        gems.sort(key=lambda g: int(g.socket_slot))
        return gems

    def fusable_items(self) -> list[BoardItem]:
        """进熔炼队列的实例（`Game.gd:3620` `INVENTORY.getItemsAndGems`
        ＋ `Item.gd:3464-3468` shopEntered 递归到槽内宝石）：在盘件 ＋ 在盘
        宿主槽内宝石。条目序＝盘面条目注册序（`ready_to_fuse` 复检与
        `crafting_priority` 降序排序由调用方做）。"""
        on_board = {it.uid for it in self.items if it.placed}
        return [
            it
            for it in self.items
            if it.placed or (it.is_gem and it.is_socketed and str(it.socket_host) in on_board)
        ]

    def check_socket_consistency(self) -> None:
        """宿主 `gems` 名表与宝石实例表双向一致校验（不一致硬报错）。

        逐宿主：实例的槽位号覆盖 `0..len(gems)-1`、逐槽名相等；反向逐宝石：
        宿主存在且 `host.gems[slot]` 等于自身名。
        """
        by_uid = {it.uid: it for it in self.items}
        hosts = [it for it in self.items if it.gems]
        for host in hosts:
            gems = self.socket_gems_of(host)
            slots = [int(g.socket_slot) for g in gems]
            if slots != list(range(len(host.gems))):
                raise SocketConsistencyError(
                    "宿主 %s(%s) 槽位号 %r ≠ 名表长度 %d"
                    % (host.identifier, host.uid, slots, len(host.gems))
                )
            for g in gems:
                if str(host.gems[int(g.socket_slot)]) != str(g.identifier):
                    raise SocketConsistencyError(
                        "宿主 %s(%s) 槽 %d 名表 %r ≠ 实例 %r"
                        % (
                            host.identifier,
                            host.uid,
                            int(g.socket_slot),
                            host.gems[int(g.socket_slot)],
                            g.identifier,
                        )
                    )
        for gem in self.items:
            if not gem.is_socketed:
                continue
            host = by_uid.get(str(gem.socket_host))
            if host is None:
                raise SocketConsistencyError(
                    "宝石 %s(%s) 的宿主 %r 不在条目表" % (gem.identifier, gem.uid, gem.socket_host)
                )
            k = int(gem.socket_slot)
            if not 0 <= k < len(host.gems):
                raise SocketConsistencyError(
                    "宝石 %s(%s) 槽位号 %d 越出宿主 %s 名表长度 %d"
                    % (gem.identifier, gem.uid, k, host.identifier, len(host.gems))
                )
            if str(host.gems[k]) != str(gem.identifier):
                raise SocketConsistencyError(
                    "宝石 %s(%s) 槽 %d 与宿主名表 %r 不符"
                    % (gem.identifier, gem.uid, k, host.gems[k])
                )

    def bag_items(self) -> list[BoardItem]:
        return [it for it in self.placed_items() if it.is_bag]

    def item_cells(self, bag_like: bool = True) -> dict[tuple[int, int], BoardItem]:
        out: dict[tuple[int, int], BoardItem] = {}
        for it in self.placed_items():
            for cell in it.occ:
                out[cell] = it
        return out

    def board_items(self) -> list[BoardItem]:
        return self.placed_items()

    # ------------------------------------------------------------ 合法面
    def bag_union_cells(self) -> set[tuple[int, int]]:
        """bag 容器格并集（L1 §二：bag footprint 全展开）。"""
        cells: set[tuple[int, int]] = set()
        for bag in self.bag_items():
            cells.update(bag.occ)
        return cells

    def _occupied_cells(
        self, exclude: BoardItem | None = None, *, bag_layer: bool = False
    ) -> set[tuple[int, int]]:
        """占格集。bag_layer=True=容器层（bag 条目 occ 互斥面——真机 bag 层
        彼此不重叠）；False=物品层（非 bag 条目 occ；bag 自身格不占——
        L1 两层模型：物品可叠于容器格上层）。"""
        cells: set[tuple[int, int]] = set()
        for it in self.placed_items():
            if it is exclude:
                continue
            if bag_layer:
                if it.is_bag:
                    cells.update(it.occ)
            elif not it.is_bag:
                cells.update(it.occ)
        return cells

    def _place_ok(
        self, occ, is_bag: bool, mode: "EditMode | None", item_cells: set, bag_union: set
    ) -> tuple[bool, str]:
        """放置判据本体（`can_place` 与 `place_scan` 共用）。

        `item_cells`＝物品层占格集；`bag_union`＝背包类物品：容器层占格集（互斥面）／
        普通物品：容器格并集（支撑面）。两层输入由调用方提到循环外。
        """
        for cx, cy in occ:
            if not (0 <= cx < BOARD_COLS and 0 <= cy < BOARD_ROWS):
                return False, f"越界 ({cx},{cy})"
        if is_bag:
            if mode == EditMode.ItemLayer:
                return False, "ItemLayer 内 bag 不可放置"
            for cell in occ:
                if cell in bag_union:
                    return False, f"容器格冲突 {cell}"
            for cell in occ:
                if cell in item_cells:
                    return False, f"背包类物品压物品格 {cell}"
            return True, ""
        if mode == EditMode.ItemLayer:
            for cell in occ:
                if cell in item_cells:
                    return False, f"物品格冲突 {cell}"
            return True, ""
        for cell in occ:
            if cell in item_cells:
                return False, f"物品格冲突 {cell}"
            if cell not in bag_union:
                return False, f"格 {cell} 无容器支撑"
        return True, ""

    def place_scan(self, identifier: str, rots: tuple[int, ...]) -> list[list[int]]:
        """逐朝向逐行取首个合法 left-top（raw obs `mask.place` 的取值面）。

        判据与 `can_place` 同源（共用 `_place_ok`）；把形状旋转与两层占格集提到
        循环外——逐格只做集合成员判定，省掉逐格重算几何与占格集的成本。
        """
        is_bag = _is_bag_identifier(identifier)
        item_cells = self._occupied_cells()
        bag_union = self._occupied_cells(bag_layer=True) if is_bag else self.bag_union_cells()
        shape0 = _master_shape_of(identifier)
        out: list[list[int]] = []
        for rot in rots:
            shape = rotate_shape(shape0, rot)
            rel = [(c, r) for r, line in enumerate(shape) for c, v in enumerate(line) if v == 1]
            if not rel:
                continue
            for y in range(BOARD_ROWS):
                for x in range(BOARD_COLS):
                    occ = tuple((x + c, y + r) for (c, r) in rel)
                    ok, _why = self._place_ok(occ, is_bag, None, item_cells, bag_union)
                    if ok:
                        out.append([x, y])
                        break
        return out

    def can_place(
        self,
        identifier: str,
        x: int,
        y: int,
        rot: int,
        bag_like: bool | None = None,
        mode: "EditMode | None" = None,
    ) -> tuple[bool, str]:
        """放置合法性（L1 §一/三 + edit items 模式面）。

        - 越出 9×7 → 拒；
        - bag：容器层互斥（不压其它 bag）且不压普通物品格（L1 §三.3）→ 可；
          ItemLayer 下层回退缩：模式面 bag 不可拾取→不可达，直接拒；
        - 普通物品 Default/BagLayer：每实体格 ∈ bag 并集（容器格）且物品层
          无占用 → 可；
        - 普通物品 ItemLayer（getPlacableCells=inventoryCells 63 格，
          Inventory.gd:119-124）：免支撑，仅物品层互斥。

        mode=None → Default。
        """
        occ = occ_of(identifier, x, y, rot)
        if not occ:
            return False, f"{identifier} 无几何"
        is_bag = _is_bag_identifier(identifier) if bag_like is None else bag_like
        item_cells = self._occupied_cells()
        bag_union = self._occupied_cells(bag_layer=True) if is_bag else self.bag_union_cells()
        return self._place_ok(occ, is_bag, mode, item_cells, bag_union)

    def is_floating(self, item: BoardItem) -> bool:
        """isItemFloating（Inventory.gd:395-399）：逐 occ 格，任一 ∉
        bagCells → True（部分支撑即悬空）；背包类物品/未放置恒 False。"""
        if not item.placed or item.is_bag:
            return False
        bag_union = self.bag_union_cells()
        return any(c not in bag_union for c in item.occ)

    def bag_contents(self, bag: BoardItem) -> list[BoardItem]:
        """背包类物品内容（Bag.getItemsInside → Inventory.getItemsInCells，Inventory.gd:729-739）：
        placed 非背包类物品条目且任一 occ 格落在背包类物品 footprint 内；不含背包类物品自身。
        S5.256（v4）：Default 收背包类物品连带/放背包类物品带回的几何判据。
        S5.438（S5437-3）：独立宝石同属背包类物品内容物——vanilla `getItemsInCells`
        无宝石排除（宝石非背包类物品 → addItemCells 走 filledCells，Inventory.gd:621-627、
        729-739）；背包类物品排除保留（容器层互斥下背包类物品不入容器格）。"""
        if not bag.is_bag or not bag.placed:
            return []
        cells = set(bag.occ)
        out: list[BoardItem] = []
        for it in self.items:
            if it is bag or not it.placed or it.is_bag:
                continue
            if any(c in cells for c in it.occ):
                out.append(it)
        return out

    def add_item(
        self,
        identifier: str,
        x: int,
        y: int,
        rot: int,
        *,
        to_storage: bool = False,
        pd: str | None = None,
    ) -> BoardItem:
        """创建条目并挂板（假设已过 can_place；storage 不加校验）。

        pd：环持久位（S5.324 批 4，(b)）。真机口径：Magic Ring 族实例的 pd 在
        **创建点**定型——非刚合成实例 `_ready` → randEffects（MagicRing.gd:
        167-190）；报价购买/合成继承由调用方显式传入。故：
          - 环 + 显式 pd → 直接用（报价携带 / onCraftedFrom 继承）；
          - 环 + 无 pd → 当场以 run rng 擩定（生成物/替换物创建时刻，同真机）；
          - board 无 rng 且无 pd → 硬错（不静默回落）；
          - 非环 + 非空 pd → 硬错（接线错误暴露）。
        """
        from .families import PD_RING_NAMES, init_item_state, roll_ring_pd

        is_ring = identifier in PD_RING_NAMES
        if pd:
            if not is_ring:
                raise ValueError(f"非环物品不接受 pd（{identifier!r}）")
        if is_ring and not pd:
            rng = self.rng
            if rng is None:
                raise RuntimeError(
                    f"环 pd 缺失且 board 无 rng（{identifier}）——创建点必须显式"
                    "传入 pd 或接 run rng（S5.324 批 4：禁止惰性擩定）"
                )
            from .catalog import item_spec

            n_eff = int(item_spec(identifier).desc_named.get("effects") or 0)
            pd = roll_ring_pd(rng, n_eff)
        item = BoardItem(
            uid=self.new_uid(),
            identifier=identifier,
            x=x,
            y=y,
            rot=rot,
            occ=occ_of(identifier, x, y, rot),
            is_bag=_is_bag_identifier(identifier),
            is_gem=_is_gem_identifier(identifier),
        )
        item.placed = not to_storage
        if pd:
            item.pd = pd
        init_item_state(item)
        self.items.append(item)
        return item

    def remove_item(self, uid: str) -> BoardItem | None:
        """破坏性移除（Inventory.removeItem:648-652 → Item.removeFromInventory）。

        先落 placed=False + 通知 `on_item_removed`（RunEngine 挂
        crafting.item_removed）再从条目表删——真机 removeFromInventory:1371-1378
        单点（自身 + 逐 socket 宝石各发一次 itemRemoved）。storage 迁移
        （placed→False、条目保留）不走本函数，其断链由
        `_unplace_uid_same_object` / `_push_floating_to_storage` 原地调。
        socket 子实例（S5.1136）：宿主销毁即子宝石实例一并销毁（vanilla 子级
        随父释放）；需保留宝石的路径（出售/交易/离板迁移/熔炼催化剂）先经
        `pushGemsToStorage` 迁移实例（`RunEngine._push_gems_to_storage`）。"""
        for it in self.items:
            if it.uid == uid:
                kids = self.socket_gems_of(it)
                it.placed = False
                if self.on_item_removed is not None:
                    self.on_item_removed(uid)
                    for g in kids:
                        self.on_item_removed(g.uid)
                for g in kids:
                    self.items.remove(g)
                it.gems.clear()
                self.items.remove(it)
                return it
        return None

    def find_place(
        self, identifier: str, mode: "EditMode | None" = None
    ) -> tuple[int, int, int] | None:
        """findPlaceForItem（Inventory.gd:667-675）：free 容器格 ×
        UP/RIGHT 两向首个合法位（本实现=全格扫描 + can_place 判定）。

        ItemLayer：topLeft 候选仍为自由 bag 格（getFreeBagCells=
        bagCells−filledCells），canAddItem 用 63 格全域准入（免支撑）。"""
        is_bag = _is_bag_identifier(identifier)
        if mode == EditMode.ItemLayer:
            if is_bag:
                return None
            free = self.bag_union_cells() - self._occupied_cells()
            for rot in (0, 90):
                for x, y in sorted(free, key=lambda c: (c[1], c[0])):
                    ok, _ = self.can_place(identifier, x, y, rot, mode=mode)
                    if ok:
                        return (x, y, rot)
            return None
        rots = (0,) if is_bag else (0, 90)
        for rot in rots:
            for y in range(BOARD_ROWS):
                for x in range(BOARD_COLS):
                    ok, _ = self.can_place(identifier, x, y, rot)
                    if ok:
                        return (x, y, rot)
        return None
