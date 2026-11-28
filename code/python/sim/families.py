"""sim.families —— M2-P0 物品族：族模板 + 注册表 + 物品级覆写（直译）。

架构（S5.149 任务书 §二-2：item.py doCooldownEffect 分发面 → 族模板注册表
+ 物品级覆写表；新增面为主，不动既有 item/weapon/context/des 公共接口）：

  - 族模板 = 共享基类（PeriodicFamilyItem 等），把源码族文件的通用骨架
    （doCooldownEffect=效果+activate() 等）与数值参数分离；
  - 物品级覆写 = 每件真物品一个子类（直译其绑定场景脚本，名字=identifier）；
  - 注册表 REGISTRY：identifier → 类（make_item 入口）。未登记物品自动回退：
    攻击者（有 damage flags）→ Weapon（Weapon.gd 共享语义），其余 → ItemBase
    （无战斗效果——未实装物品在 SimSetup 装配时零效果，不误伤胜负）。

实装面（每类 docstring 标注源码文件；行号引用 Items/*.gd）：
  批次2（本文件初版）：周期定时器族（periodic_timer 157；cd 到期效果序列）
    Banana/Pineapple/Garlic/Blueberries/HolyArmor/VampiricArmor。
  后续批次追加：Start of battle / on-hit·事件面 / 药水阈值 / 盾牌 block 面 /
  星位门控（同文件增量 commit）。
  P1-1 背包类物品族（S5.152 B1 容器面 11 种）：文件尾 BagFamilyItem 族模板 +
  逐背包类物品覆写（内容物几何绑定在 combat.SimEngine._bind_bag_contents）。
  P1-2a Amulet 饰物被动（S5.152 B7 亚批 1，5 种）：AmuletFamilyItem 族 +
  逐件直译（Steel/Light/Agility/Fortune/Alchemy；受影响=星位几何邻居，
  M4 spec.affected 输入）。

受影响物面（affected）：棋盘几何环 M4 前由布局显式声明（ItemSpec.affected），
can_affect 过滤在族类覆写。v0 战斗中 affected 集合不变。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any
from .catalog import item_spec
from .crafting import types_of
from .damage import DamageSource
from .effect_switch import guard, off, targets
from .events import EventType, is_buff
from .gdmath import gd_int, gd_round
from .generate import (
    FILTER_AMULETS,
    FILTER_ANY_RARITY,
    FILTER_CRAFTED,
    FILTER_GATED,
    FILTER_GEMS,
    FILTER_IGNORE_WEIGHT,
    FILTER_ONLY_CRAFTED,
    FILTER_OTHER_CLASSES,
    FILTER_TREASURES,
    GenDescriptor,
    ItemPool,
    ShopEnterContext,
    _gen_descriptor,
    _gen_list,
    _is_released,
    explode_on_shop_entered,
)
from .item import PRIORITY_HIGH, PRIORITY_HIGHEST, PRIORITY_NORMAL, ItemBase
from .shop_data import _CLASS_BIT, _NEUTRAL_CLASSES, AMULET_NAMES
from .weapon import Weapon

if TYPE_CHECKING:
    from .character import Character
    from .context import GameContext

REGISTRY: dict[str, type[ItemBase]] = {}


def register(cls: type[ItemBase]) -> type[ItemBase]:
    """族类登记（name=identifier 键，全局唯一）。"""
    REGISTRY[cls.NAME] = cls
    return cls


def make_item(identifier: str, ctx: GameContext, character: Character, *,
              affected: tuple[str, ...] = (), star_activation: int = 0,
              host: ItemBase | None = None) -> ItemBase:
    """identifier → 族实例（布局装配入口；spec 数据面来自 ItemData CSV）。

    未登记：攻击者回退 Weapon（Weapon.gd 共享攻击语义）；其余 ItemBase
    （无效果占位——真实验证需族登记，防静默假实现）。

    host 非 None = B4 socket 挂载（S5.160）：宝石入宿主 socket（宿主侧
    socket_gems 持有、不入 all_items）——仅 GemFamilyItem 子类构造接受
    host；非 gem 类传 host → TypeError（显式失败防静默错用）。
    """
    spec = item_spec(identifier, affected=affected,
                     star_activation=star_activation)
    cls = REGISTRY.get(identifier)
    if cls is None:
        cls = Weapon if spec.types else ItemBase
    if host is not None:
        return cls(ctx, spec, character, host=host)
    return cls(ctx, spec, character)


# ============================================================================
# 族模板：周期定时器（periodic_timer）
# ============================================================================
class PeriodicFamilyItem(ItemBase):
    """周期定时器族模板（源码面 Items/Food.gd + 各 doCooldownEffect 覆写）：
    cd 到期 → apply_periodic_effect()（效果序列）→ activate()。

    子类职责=只写效果序列 + 需要时的数值字段。类自身不带 cd（由 CSV spec
    提供 cd：has_cooldown → pre_combat_start 起首轮 cd，触发链走 item.trigger
    DES 面——M1 已交付，不重复实现）。"""

    def do_cooldown_effect(self) -> None:
        self.apply_periodic_effect()
        self.activate()

    def apply_periodic_effect(self) -> None:
        raise NotImplementedError  # 子类覆写

    # ------------------------------------------------------------------ 数据
    @classmethod
    def for_name(cls, name: str, ctx: GameContext,
                 character: Character) -> PeriodicFamilyItem:
        return cls(ctx, item_spec(name), character)


class FoodFamilyItem(PeriodicFamilyItem):
    """Food 族模板（Items/Food.gd 全 9 行直译）：受影响集=**星格命中**的异型 Food（hasType(Food)
    且 descriptor!=自身；计数=getAffectedItems∩canAffect，Item.gd:1196-1197/1161-1173/1155-1156
    ——**非「相邻」/非全盘同族**；19/20 件星格集=4 邻域环，gid 162 斜角反例见坑 S5806-1）
    prepare 追加受影响数×0.1 速（Food.gd:7-9）；G11 加速网（S5.197：真机节拍比 sim 快 7–19%，本网主因）。"""

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food") and item.name != self.name

    def prepare(self) -> None:
        super().prepare()
        n = len(self.get_affected_items())
        if n > 0:
            self.add_speed(n * 0.1)

    # ------------------------------------------------------------------ 数据
    @classmethod
    def for_name(cls, name: str, ctx: GameContext,
                 character: Character) -> FoodFamilyItem:
        return cls(ctx, item_spec(name), character)


# ------------------------------------------------------------------ 食物族
@register
class BananaItem(FoodFamilyItem):
    """Banana（Food.gd 直译）：周期 heal(默认 p1=4:heal) + 耐力 +1。"""

    NAME = "Banana"

    def apply_periodic_effect(self) -> None:
        self.heal()
        self.give_stamina()


@register
class PineappleItem(FoodFamilyItem):
    """Pineapple：周期 heal(4) + 尖刺 1。"""

    NAME = "Pineapple"

    def apply_periodic_effect(self) -> None:
        self.heal()
        self.give_spikes(1)


@register
class GarlicItem(FoodFamilyItem):
    """Garlic（Garlic.gd 直译）：周期 block（自身 descriptor.block+extraBlock
    ——战斗内 extraBlock 无增长源，v0 恒 0）+ rollChance → 卸对手吸血 1。"""

    NAME = "Garlic"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.extra_block = 0

    def apply_periodic_effect(self) -> None:
        self.give_block(self.get_block() + self.extra_block)
        if self.roll_chance():
            self.remove_vampirism(int(self.get_p(0)))

    def add_bonus_block(self, extra_block: float) -> None:
        """addBonusBlock（Garlic.gd:15-16）：extraBlock 累加（Smelly
        Barrier onPrepare 对 Garlic 调用）。"""
        self.extra_block += extra_block


@register
class BlueberriesItem(FoodFamilyItem):
    """Blueberries（Blueberries.gd 直译）：周期 mana capped(p1=1/p2=10)，
    溢出 → lucky(p3=1)。"""

    NAME = "Blueberries"

    def apply_periodic_effect(self) -> None:
        overflow = self.give_mana_capped(self.get_p(0), self.get_p(1))
        if overflow > 0:
            self.give_lucky(self.get_p(2))


# ------------------------------------------------------------------ 盔甲周期族
@register
class HolyArmorItem(ItemBase):
    """Holy Armor（HolyArmor.gd 直译；周期+Start of battle 混合族）：
    onCombatStart：block（自身 65）→ affected(Holy) 计数>0 时 regeneration=
    n*2 → activate；周期 doCooldownEffect：cleansePoison(2)+activate。"""

    NAME = "Holy Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_combat_start(self) -> None:
        self.give_block()
        n = self.get_num_affected_items()
        if n > 0:
            self.give_regeneration(n * self.get_p(0))
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.cleanse_poison(int(self.get_p(1)))
        self.activate()


@register
class VampiricArmorItem(ItemBase):
    """Vampiric Armor（VampiricArmor.gd 直译；周期+Start 混合族）：
    onCombatStart：healthToBlock(50, 自身 block=100) + 吸血 5 + activate；
    周期：healthToBlock(p3=10, p4=20)+activate。"""

    NAME = "Vampiric Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.health_to_block(self.get_p(0), self.get_block())
        self.give_vampirism(self.get_p(1))
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.health_to_block(self.get_p(2), self.get_p(3))
        self.activate()


# ============================================================================
# 族模板：Start of battle（onCombatStart 面；start_of_battle 109）
# ============================================================================
class StartOfBattleItem(ItemBase):
    """Start of battle 族模板：on_combat_start 一次性/持续增益。子类=覆写
    apply_start_of_battle（combat_start 三 pass 保证全部 Start 先于交互）。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.apply_start_of_battle()

    def apply_start_of_battle(self) -> None:
        raise NotImplementedError  # 子类覆写


@register
class HealingHerbsItem(StartOfBattleItem):
    """Healing Herbs：再生 p1=2 + consume（战斗内一次性）。"""

    NAME = "Healing Herbs"

    def apply_start_of_battle(self) -> None:
        self.give_regeneration(self.get_p(0))
        self.consume()


@register
class LuckyCloverItem(StartOfBattleItem):
    """Lucky Clover：幸运 p1=1 + consume。"""

    NAME = "Lucky Clover"

    def apply_start_of_battle(self) -> None:
        self.give_lucky(self.get_p(0))
        self.consume()


@register
class WalrusTuskItem(StartOfBattleItem):
    """Walrus Tusk：尖刺 p1=1 + consume。"""

    NAME = "Walrus Tusk"

    def apply_start_of_battle(self) -> None:
        self.give_spikes(self.get_p(0))
        self.consume()


@register
class PocketSandItem(StartOfBattleItem):
    """Pocket Sand：致盲对手 p1=1 + consume。"""

    NAME = "Pocket Sand"

    def apply_start_of_battle(self) -> None:
        self.inflict_blind(self.get_p(0))
        self.consume()


@register
class LeatherArmorItem(StartOfBattleItem):
    """Leather Armor：debuff 抵抗 stacks p1=3 + block（自身 45）+ activate。"""

    NAME = "Leather Armor"

    def apply_start_of_battle(self) -> None:
        self.character().change_debuff_resist_stacks(int(self.get_p(0)))
        self.give_block()
        self.activate()


# ------------------------------------------------------------------ 受影响物（affected 加值 Start 族）
@register
class WhetstoneItem(StartOfBattleItem):
    """Whetstone：给可强化邻居 +dam（p1=1:dam）。can_affect=canBeEmpowered
    （Whetstone.gd；受影响=v0 布局显式）。"""

    NAME = "Whetstone"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def apply_start_of_battle(self) -> None:
        for item in targets(self, "apply_start_of_battle", self.get_affected_items()):
            item.add_bonus_damage(self.get_p(0))
        self.activate()


# ======================================================================
# B5a：Chess 棋子族 + Chess Board（S5.206；ChessPiece.gd/ChessBoard.gd 直译）
# ======================================================================
# 运行期几何：vanilla 棋子移动/吃子读 Inventory 的 filledCells（非背包类物品占
# 格）/bagCells（背包类物品容器格）（Inventory.gd:621-627/716-717/726-727）；sim 战
# 斗内无棋盘对象 → 装配期 combat.SimEngine._bind_chess_geometry →
# bind_chess_geometry(placements, items) 建 ChessInventoryGeometry 并挂
# board.geometry / 逐棋子 occupied_cells+star_cells（move cells = 星格
# world − occupiedCells[0]，ChessPiece.gd:47-55）。无棋盘/无几何不绑定
# （vanilla 无 ChessBoard 的棋子不产生吃子/移动）。

# ChessPiece.PieceColor（ChessPiece.gd:13-16）
PIECE_BLACK = 0
PIECE_WHITE = 1


class ChessGeometryError(RuntimeError):
    """棋盘/棋子 inventory 几何未绑定（S5.328）。

    无 geometry 却跑棋盘逻辑 = 硬错（工程原则②：暴露问题，禁止静默退化/
    静默落格）；装配期 combat.SimEngine._bind_chess_geometry 负责绑定。
    """


class ChessInventoryGeometry:
    """sim 侧 Inventory 几何（filledCells/bagCells 运行期等价）。

    - cell_items = filledCells：非背包类物品占格 → 物品（getItemInCell）；
    - bag_cells = bagCells：已放背包类物品 footprint 并集（isCellEmpty 的容器域，
      L1 棋盘与物品机制 §二：容器域=已放背包类物品展开格，自由格不可放）。
    更新链镜像 Inventory.moveItem/clearItemCells（640-646/629-636）。
    """

    def __init__(self, placements, items) -> None:
        self.cell_items: dict[tuple[int, int], ItemBase] = {}
        self.bag_cells: set[tuple[int, int]] = set()
        for p, it in zip(placements, items):
            if p.is_bag:
                self.bag_cells.update(p.occ)
            else:
                for cell in p.occ:
                    self.cell_items[cell] = it

    def get_item_in_cell(self, cell):
        """Inventory.getItemInCell（Inventory.gd:726-727）。"""
        return self.cell_items.get(cell)

    def is_cell_empty(self, cell) -> bool:
        """Inventory.isCellEmpty（Inventory.gd:716-717）：cell ∈ bagCells
        且 ∉ filledCells。"""
        return cell in self.bag_cells and cell not in self.cell_items

    def clear_item_cells(self, item: ItemBase) -> None:
        """Inventory.clearItemCells（Inventory.gd:629-636）：只清归属本身
        的格（吃子链中同格已归新主——不清他人）。"""
        for cell in item.occupied_cells:
            if self.cell_items.get(cell) is item:
                del self.cell_items[cell]

    def move_item(self, item: ItemBase, new_cells) -> None:
        """Inventory.moveItem（Inventory.gd:640-646）：清旧格 → 注新格 →
        item.occupiedCells=newCells。"""
        self.clear_item_cells(item)
        for cell in new_cells:
            self.cell_items[cell] = item
        item.occupied_cells = tuple(new_cells)


class ChessPieceItem(ItemBase):
    """棋子基类（ChessPiece.gd 全 146 行的战斗面直译）。

    - canAffect=异色棋子（26-27）；canBeBlocked 默认 true（145-146）；
    - prepare（47-55）：moveCells 重算 + numCaptures=0；
    - getMoveCells/getCaptureCells（57-61）返回同一 moveCells 引用
      （vanilla 两函数均 `return moveCells`——Array 引用语义下棋盘侧
      shuffle 就地改序；sim 必须同引用）；
    - onPieceMoved（72-74）/onPieceCaptured（76-82）/onEliminatedBy
      （86-95）→ setState 面：重定位/占格清理/被吃隐藏（Inventory
      moveItem/clearItemCells 语义见 ChessInventoryGeometry）。
    """

    PIECE_COLOR = PIECE_WHITE

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.piece_color = int(self.PIECE_COLOR)
        self.board: ChessBoardItem | None = None
        self.captured = False
        self.num_captures = 0
        self.occupied_cells: tuple[tuple[int, int], ...] = ()
        self.star_cells: tuple[tuple[int, int], ...] = ()  # world 星格
        self.move_cells: list[tuple[int, int]] = []

    # ------------------------------------------------------------ 判定
    def affects_empty(self, color: int = 0) -> bool:
        """affectsEmpty（ChessPiece.gd:29-30）：恒 true。"""
        return True

    def can_affect(self, item) -> bool:
        """canAffect（ChessPiece.gd:26-27）：Type.ChessPiece 词面 + 异色。"""
        return (item.has_item_type("Chess Piece")
                and getattr(item, "piece_color", self.piece_color)
                != self.piece_color)

    def can_be_blocked(self) -> bool:
        """canBeBlocked（ChessPiece.gd:145-146）：默认 true（骑士覆写
        false，ChessBoard.findBestPieceToCapture 屏蔽惩罚用）。"""
        return True

    # ------------------------------------------------------------ 生命周期
    def prepare(self) -> None:
        """ChessPiece.prepare（ChessPiece.gd:47-55）。"""
        self.num_captures = 0
        self.captured = False
        origin = self.occupied_cells[0] if self.occupied_cells else (0, 0)
        self.move_cells = [(sx - origin[0], sy - origin[1])
                           for sx, sy in self.star_cells]
        super().prepare()

    def get_move_cells(self) -> list:
        """getMoveCells（ChessPiece.gd:57-58）——返回内部引用。"""
        return self.move_cells

    def get_capture_cells(self) -> list:
        """getCaptureCells（ChessPiece.gd:60-61）——同 moveCells 引用。"""
        return self.move_cells

    # ------------------------------------------------------------ 棋盘回调
    def _geometry(self) -> ChessInventoryGeometry:
        """棋盘几何面（S5.328 不变式：无几何却跑棋盘逻辑 = 硬错）。"""
        if self.board is None:
            raise ChessGeometryError(
                f"棋子 {self.get_name()} 未绑定 Chess Board——装配期 "
                "bind_chess_geometry 未执行（或战斗装配无 placements）；"
                "禁止静默落格/清格")
        return self.board.require_geometry()

    def on_piece_moved(self, target_cell) -> None:
        """onPieceMoved（ChessPiece.gd:72-74）：setState(targetCell) →
        repositionPiece（inventory.moveItem(self,[toCell])）。"""
        self._geometry().move_item(self, (tuple(target_cell),))

    def on_piece_captured(self, eliminated_piece, activate_event=None):
        """onPieceCaptured（ChessPiece.gd:76-82）：numCaptures++ → 清被吃者
        格 → 本体移入被吃格（setState）→ doCapturingEffect。"""
        self.num_captures += 1
        geometry = self._geometry()
        target_cell = eliminated_piece.occupied_cells[0]
        geometry.clear_item_cells(eliminated_piece)
        self.on_piece_moved(target_cell)
        return self.do_capturing_effect(eliminated_piece)

    def on_eliminated_by(self, capturing_piece, activate_event=None) -> None:
        """onEliminatedBy（ChessPiece.gd:86-95）：setState(true) → captured
        + 清格 + doEliminatedEffect（粒子/声音表现剪）。"""
        self.captured = True
        self._geometry().clear_item_cells(self)
        self.do_eliminated_effect(capturing_piece)

    def do_capturing_effect(self, eliminated_piece):
        """doCapturingEffect（ChessPiece.gd:84-85 空实现；逐件覆写）。"""
        return None

    def do_eliminated_effect(self, capturing_piece) -> None:
        """doEliminatedEffect（ChessPiece.gd:97-98 空实现；逐件覆写）。"""
        return None

    # ------------------------------------------------------------ 数值面
    def _named(self, name: str) -> float:
        """descriptor.getP(name)（ItemDescriptor.gd:138-142）：带名参数
        原值（棋子脚本均用 getP，不加 paramAdd/Mult 修正区）。"""
        return float(self.spec.desc_named.get(name, 0.0))


@register
class ChessBoardItem(ItemBase):
    """Chess Board（ChessBoard.gd 战斗面直译）。

    - onPrepare（64-76）：清空 + 按库存序收集双方棋子 + originCells 记录
      + turnColor=White（玩家库存专属 pre_shop_opened_from_combat →
      resetPieces 连接=商店面，裁剪）；
    - doCooldownEffect（78-94）：当前回合色棋子 shuffle → 有 Chess Master
      时 findBestPieceToCapture（价格评分 + blocked −100）否则
      findPieceToCapture → 有吃子 activate+capture，否则 findSpaceToMove
      → turnColor 翻面；
    - 吃子/移动判定见 find*/capture/movePiece（96-183）。
    """

    NAME = "Chess Board"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.active_black_pieces: list[ChessPieceItem] = []
        self.active_white_pieces: list[ChessPieceItem] = []
        self.origin_cells: dict[ChessPieceItem, tuple] = {}
        self.turn_color = PIECE_WHITE
        self.geometry: ChessInventoryGeometry | None = None
        self._inventory_items: list[ItemBase] = []

    def require_geometry(self) -> ChessInventoryGeometry:
        """S5.328 不变式：棋盘逻辑必须有 inventory 几何（装配期
        bind_chess_geometry 绑定）；缺失 → 硬错（禁止静默退化）。"""
        if self.geometry is None:
            raise ChessGeometryError(
                f"Chess Board(owner={self.character().player_id}) 无 "
                "inventory 几何——装配期 bind_chess_geometry 未执行"
                "（或战斗装配无 placements）；无几何不得跑棋盘逻辑")
        return self.geometry

    # ------------------------------------------------------------ 库存面
    def inventory_items(self) -> list:
        """inventory.getItems() 面：装配期绑定的本侧物品层清单（不含
        socket 宝石；未绑定 → character().items 兜底）。"""
        if self._inventory_items:
            return self._inventory_items
        return list(self.character().items)

    def has_chess_master(self) -> bool:
        """isTypeInInventory(chessMasterDescr)（Item.gd:5790-5794 →
        ItemBook.isItemInInventory：己方库存含 Chess Master）。"""
        return any(it.get_name() == "Chess Master"
                   for it in self.inventory_items())

    def pieces_for_color(self, color: int) -> list:
        """getPiecesForColor（ChessBoard.gd:58-62）。"""
        if color == PIECE_BLACK:
            return self.active_black_pieces
        return self.active_white_pieces

    # ------------------------------------------------------------ 生命周期
    def on_prepare(self) -> None:
        """ChessBoard.onPrepare（ChessBoard.gd:64-76）。"""
        self.active_black_pieces = []
        self.active_white_pieces = []
        self.origin_cells = {}
        self.turn_color = PIECE_WHITE
        for item in self.inventory_items():
            if item.has_item_type("Chess Piece") and item.occupied_cells:
                self.pieces_for_color(item.piece_color).append(item)
                self.origin_cells[item] = tuple(item.occupied_cells)

    # ------------------------------------------------------------ 周期效果
    def do_cooldown_effect(self) -> None:
        """doCooldownEffect（ChessBoard.gd:78-94）。"""
        self.require_geometry()
        active_pieces = self.pieces_for_color(self.turn_color)
        self.ctx.rng.shuffle(active_pieces)
        if self.has_chess_master():
            capturing = self.find_best_piece_to_capture(active_pieces)
        else:
            capturing = self.find_piece_to_capture(active_pieces)
        if capturing is not None:
            event = self.activate()
            self.capture(capturing[0], capturing[1], event)
        else:
            self.find_space_to_move(active_pieces)
        self.turn_color = PIECE_WHITE - self.turn_color

    # ------------------------------------------------------------ 吃子/移动
    def _global_cell(self, piece, cell):
        origin = piece.occupied_cells[0]
        return (origin[0] + cell[0], origin[1] + cell[1])

    def find_piece_to_capture(self, active_pieces):
        """findPieceToCapture（ChessBoard.gd:96-112）：按（shuffle 后）序
        首个可吃目标（captureCells 就地 shuffle 镜像 vanilla Array.shuffle）。"""
        geometry = self.require_geometry()
        for piece in active_pieces:
            capture_cells = piece.get_capture_cells()
            self.ctx.rng.shuffle(capture_cells)
            for cell in capture_cells:
                item_in_cell = geometry.get_item_in_cell(
                    self._global_cell(piece, cell))
                if item_in_cell is not None \
                        and piece.can_affect(item_in_cell):
                    return (piece, item_in_cell)
        return None

    def find_best_piece_to_capture(self, active_pieces):
        """findBestPieceToCapture（ChessBoard.gd:114-152）：getPrice 评分
        最高者；可被挡（canBeBlocked）且路径长 >1 时，路径中间格有棋子
        → score−100（源 `length=max(abs(x),abs(y))`；dir=cell/length 浮点
        除法——非整分量在 Godot Dictionary 命中失败，sim dict 同语义）。"""
        geometry = self.require_geometry()
        best_piece = None
        best_capture = None
        best_score = -10000.0
        for piece in active_pieces:
            capture_cells = piece.get_capture_cells()
            self.ctx.rng.shuffle(capture_cells)
            for cell in capture_cells:
                item_in_cell = geometry.get_item_in_cell(
                    self._global_cell(piece, cell))
                if item_in_cell is None or not piece.can_affect(item_in_cell):
                    continue
                score = float(item_in_cell.get_price())
                if score > best_score:
                    if piece.can_be_blocked():
                        length = max(abs(cell[0]), abs(cell[1]))
                        if length > 1:
                            dx = cell[0] / length
                            dy = cell[1] / length
                            origin = piece.occupied_cells[0]
                            for i in range(1, length):
                                between = geometry.get_item_in_cell(
                                    (origin[0] + i * dx,
                                     origin[1] + i * dy))
                                if between is not None and \
                                        between.has_item_type("Chess Piece"):
                                    score -= 100
                                    break
                    if score > best_score:
                        best_score = score
                        best_capture = item_in_cell
                        best_piece = piece
        if best_capture is not None:
            return (best_piece, best_capture)
        return None

    def capture(self, capturing_piece, eliminated_piece,
                activate_event=None) -> None:
        """capture（ChessBoard.gd:154-159）：先被吃标记/移入 → 再被吃方
        收尾 → 活动列表 erase → piece_captured 信号（双王监听面）。"""
        capturing_piece.on_piece_captured(eliminated_piece, activate_event)
        eliminated_piece.on_eliminated_by(capturing_piece, activate_event)
        pieces = self.pieces_for_color(eliminated_piece.piece_color)
        if eliminated_piece in pieces:
            pieces.remove(eliminated_piece)
        self.ctx.event_bus.emit_signal(
            self, "piece_captured", [capturing_piece, eliminated_piece])

    def find_space_to_move(self, active_pieces) -> None:
        """findSpaceToMove（ChessBoard.gd:161-171）：首个空格（isCellEmpty）
        落子（moveCells 就地 shuffle 镜像）。"""
        geometry = self.require_geometry()
        for piece in active_pieces:
            move_cells = piece.get_move_cells()
            self.ctx.rng.shuffle(move_cells)
            for cell in move_cells:
                global_cell = self._global_cell(piece, cell)
                if geometry.is_cell_empty(global_cell):
                    self.move_piece(piece, global_cell)
                    return

    def move_piece(self, piece, to_cell) -> None:
        """movePiece（ChessBoard.gd:182-183）。"""
        piece.on_piece_moved(to_cell)

    def reset_pieces(self) -> None:
        """resetPieces（ChessBoard.gd:188-195）——商店面回位（战斗后
        pre_shop_opened_from_combat 触发；sim 整局面单场战斗内不达，
        保留直译供商店面接入）。"""
        geometry = self.require_geometry()
        for piece, cells in self.origin_cells.items():
            geometry.move_item(piece, cells)


@register
class WhitePawnItem(ChessPieceItem):
    """White Pawn（WhitePawn.gd）：吃子 giveRegeneration(regen=2)、被吃
    giveLucky(luck=1)（CSV p1=1:luck、p2=2:regen）。"""

    NAME = "White Pawn"
    PIECE_COLOR = PIECE_WHITE

    def do_capturing_effect(self, eliminated_piece):
        return self.give_regeneration(int(self._named("regen")))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.give_lucky(int(self._named("luck")))


@register
class BlackPawnItem(ChessPieceItem):
    """Black Pawn（BlackPawn.gd）：吃子 giveMana(mana=3)、被吃
    inflictPoison(poison=2)。"""

    NAME = "Black Pawn"
    PIECE_COLOR = PIECE_BLACK

    def do_capturing_effect(self, eliminated_piece):
        return self.give_mana(int(self._named("mana")))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.inflict_poison(int(self._named("poison")))


@register
class WhiteKnightItem(ChessPieceItem):
    """White Knight（WhiteKnight.gd）：吃子 board.addSpeed(speed/100=0.5)、
    被吃 giveMaxStaminaTemporary(stamina=2.5)；canBeBlocked=false。"""

    NAME = "White Knight"
    PIECE_COLOR = PIECE_WHITE

    def can_be_blocked(self) -> bool:
        return False

    def do_capturing_effect(self, eliminated_piece) -> None:
        self.board.add_speed(self._named("speed") / 100.0)

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.character().gain_max_stamina_temporary(
            self._named("stamina"), self)


@register
class BlackKnightItem(ChessPieceItem):
    """Black Knight（BlackKnight.gd）：吃子 giveVampirism(vampirism=3)、
    被吃 drainStamina(stamina=2.5)；canBeBlocked=false。"""

    NAME = "Black Knight"
    PIECE_COLOR = PIECE_BLACK

    def can_be_blocked(self) -> bool:
        return False

    def do_capturing_effect(self, eliminated_piece):
        return self.give_vampirism(self._named("vampirism"))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.drain_stamina(self._named("stamina"))


@register
class WhiteBishopItem(ChessPieceItem):
    """White Bishop（WhiteBishop.gd）：吃子 cleanseRandomDebuffs(10)、
    被吃 character.addHealingEfficiency(0.25)。"""

    NAME = "White Bishop"
    PIECE_COLOR = PIECE_WHITE

    def do_capturing_effect(self, eliminated_piece):
        return self.cleanse_random_debuffs(int(self._named("cleanse")))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.character().add_healing_efficiency(self._named("healamp") / 100.0)


@register
class BlackBishopItem(ChessPieceItem):
    """Black Bishop（BlackBishop.gd）：吃子 inflictRandomDebuffs(5)、被吃
    对手 reduceHealingEfficiency(0.2)+changeMaxHealthGain(−0.2)。"""

    NAME = "Black Bishop"
    PIECE_COLOR = PIECE_BLACK

    def do_capturing_effect(self, eliminated_piece):
        return self.inflict_random_debuffs(int(self._named("debuffs")))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.opponent().reduce_healing_efficiency(
            self._named("healreduction") / 100.0)
        self.opponent().change_max_health_gain(
            -self._named("healthreduction") / 100.0)


@register
class WhiteRookItem(ChessPieceItem):
    """White Rook（WhiteRook.gd）：吃子 giveBlock()（CSV block=35）、被吃
    changeDamageResistance(35) + BuffTimer(dur=3) 到期 −35。"""

    NAME = "White Rook"
    PIECE_COLOR = PIECE_WHITE

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._timer_handle: int | None = None

    def _start_buff_timer(self) -> None:
        """$BuffTimer.start(getP_m("dur"))（WhiteRook.tscn timeout→
        buffEnded，one_shot）：再次 start 重置计时（cancel 旧事件）。"""
        if self._timer_handle is not None:
            self.ctx.loop.cancel(self._timer_handle)
        self._timer_handle = self.ctx.register(self.get_p_m("dur"),
                                               self.buff_ended)

    def do_capturing_effect(self, eliminated_piece):
        return self.give_block()

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.character().change_damage_resistance(self._named("dam"))
        self._start_buff_timer()

    def buff_ended(self) -> None:
        """buffEnded（WhiteRook.gd:15-16）。"""
        self._timer_handle = None
        self.character().change_damage_resistance(-self._named("dam"))


@register
class BlackRookItem(ChessPieceItem):
    """Black Rook（BlackRook.gd）：吃子 giveSpikes(3)、被吃
    changeAllItemsCritRate(35) + BuffTimer(dur=3) 到期 −35。"""

    NAME = "Black Rook"
    PIECE_COLOR = PIECE_BLACK

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._timer_handle: int | None = None

    def _start_buff_timer(self) -> None:
        if self._timer_handle is not None:
            self.ctx.loop.cancel(self._timer_handle)
        self._timer_handle = self.ctx.register(self.get_p_m("dur"),
                                               self.buff_ended)

    def do_capturing_effect(self, eliminated_piece):
        return self.give_spikes(int(self._named("spikes")))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.change_all_items_crit_rate(self._named("crit"))
        self._start_buff_timer()

    def buff_ended(self) -> None:
        """buffEnded（BlackRook.gd:15-16）。"""
        self._timer_handle = None
        self.change_all_items_crit_rate(-self._named("crit"))


@register
class WhiteQueenItem(ChessPieceItem):
    """White Queen（WhiteQueen.gd）：吃子 numCaptures==1 ? giveHeat(8) :
    giveHeat(2)；被吃 makeInvulnerable(1.3)。"""

    NAME = "White Queen"
    PIECE_COLOR = PIECE_WHITE

    def do_capturing_effect(self, eliminated_piece):
        if self.num_captures == 1:
            return self.give_heat(self._named("heat1"))
        return self.give_heat(self._named("heat2"))

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.character().make_invulnerable(self.get_p_m("dur"), self)


@register
class BlackQueenItem(ChessPieceItem):
    """Black Queen（BlackQueen.gd）：吃子首吃 stealRandomBuff(4) 后续 1；
    被吃 stun(1.3)。"""

    NAME = "Black Queen"
    PIECE_COLOR = PIECE_BLACK

    def do_capturing_effect(self, eliminated_piece):
        n = int(self._named("buffs")) if self.num_captures == 1 else 1
        return self.steal_random_buff(n)

    def do_eliminated_effect(self, capturing_piece) -> None:
        self.stun(self.get_p_m("dur"))


@register
class WhiteKingItem(ChessPieceItem):
    """White King（WhiteKing.gd）：吃子 giveEmpower(1)；onPrepare 连
    board.piece_captured → 白子吃子时首吃 giveRandomBuffs(2)、后续 1。"""

    NAME = "White King"
    PIECE_COLOR = PIECE_WHITE

    def on_prepare(self) -> None:
        if self.board is not None:
            self.connect_for_combat(self.board, "piece_captured",
                                    "on_any_piece_captured")

    def do_capturing_effect(self, eliminated_piece):
        return self.give_empower(self._named("empower"))

    def on_any_piece_captured(self, capturing_piece, eliminated_piece) -> None:
        """onAnyPieceCaptured（WhiteKing.gd:14-18）。"""
        if capturing_piece.piece_color == PIECE_WHITE:
            n = (int(self._named("buffs"))
                 if capturing_piece.num_captures == 1 else 1)
            self.give_random_buffs(n)


@register
class BlackKingItem(ChessPieceItem):
    """Black King（BlackKing.gd）：吃子全武器 addSpeed(0.05)；onPrepare 连
    board.piece_captured → 黑子吃子时首吃 removeRandomBuffs(2)、后续 1。"""

    NAME = "Black King"
    PIECE_COLOR = PIECE_BLACK

    def on_prepare(self) -> None:
        if self.board is not None:
            self.connect_for_combat(self.board, "piece_captured",
                                    "on_any_piece_captured")

    def do_capturing_effect(self, eliminated_piece) -> None:
        speed = self._named("speed") / 100.0
        for item in self.board.inventory_items():
            if item.is_weapon():
                item.add_speed(speed)

    def on_any_piece_captured(self, capturing_piece, eliminated_piece) -> None:
        """onAnyPieceCaptured（BlackKing.gd:16-20）。"""
        if capturing_piece.piece_color == PIECE_BLACK:
            n = (int(self._named("buffs"))
                 if capturing_piece.num_captures == 1 else 1)
            _remove_random_buffs(self, n)


@register
class ChessMasterItem(ItemBase):
    """Chess Master（ChessMaster.gd 战斗面）：onPrepare 己方首个 Chess
    Board addSpeed(speed/100=0.4)（ChessMaster.gd:5-10）；商店面
    onShopEntered 掷棋子由 G9 ChessMasterShopHook 实装。"""

    NAME = "Chess Master"

    def on_prepare(self) -> None:
        speed = self.get_p_m("speed") / 100.0
        for item in self.character().items:
            if item.get_name() == "Chess Board":
                item.add_speed(speed)
                break


def bind_chess_geometry(placements, items) -> None:
    """战斗装配期 Chess 几何绑定（combat.SimEngine 消费；ChessBoard.gd:33-56
    onAddToInventory/onItemAdded → setBoard 直译）。

    - board.geometry = ChessInventoryGeometry（filledCells/bagCells，每侧一份）；
    - board._inventory_items = 本侧物品层清单（库存遍历序，不含 socket
      宝石——GemFamilyItem 构造即挂宿主子级不入 inventory）；
    - 逐棋子 occupied_cells=布局实体格、star_cells=布局星格、board=棋盘。
    无棋盘 → 不绑定（棋子无驱动源，vanilla 同态）；棋盘存在但未绑定几何
    → 跑棋盘逻辑时 ChessGeometryError 硬错（S5.328，禁静默退化）。

    **同侧 >1 块棋盘 = 不变式违反 → 硬错**（S5.328 用户方向：不改写多棋盘
    语义、不静默支持）：Chess Board 为 tags=Singular（canOnlyExistOnce，
    gid312）——vanilla 商店 roll/交易均剔除第二块（ItemBook.gd:502-520、
    1605-1608），获取侧由 shop._singular_exclusions 封死；此处出现 >1 块
    即上游缺口，必须暴露（不静默、不崩溃式 AttributeError）。vanilla 侧
    N 块棋盘的真实语义（共享角色 inventory/各板独立 cooldown/setBoard 后
    绑定者胜）记于 825/权威/物品族与战斗面机制.md §三（Chess 棋子族战斗面），sim 不实现。"""
    boards = [it for it in items if isinstance(it, ChessBoardItem)]
    if not boards:
        return
    if len(boards) > 1:
        raise ChessGeometryError(
            f"同侧出现 {len(boards)} 块 Chess Board（非法状态，不变式违反）："
            "Chess Board 为 tags=Singular（canOnlyExistOnce gid312，vanilla"
            " 商店 roll/交易剔除第二块，ItemBook.gd:502-520/1605-1608）；"
            "获取侧应由 shop._singular_exclusions 封死——出现 >1 块即上游"
            "缺口，禁止静默支持多棋盘语义（S5.328）")
    board = boards[0]
    board.geometry = ChessInventoryGeometry(placements, items)
    board._inventory_items = list(items)
    for p, it in zip(placements, items):
        if isinstance(it, ChessPieceItem):
            it.star_cells = tuple(p.stars)
            it.occupied_cells = tuple(p.occ)
            it.board = board


@register
class GlovesofHasteItem(StartOfBattleItem):
    """Gloves of Haste：给有 cd 邻居 +speed p1/100（GlovesofHaste.gd）。"""

    NAME = "Gloves of Haste"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def apply_start_of_battle(self) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p(0) / 100.0)
        self.activate()


@register
class PanItem(Weapon):
    """Pan（Pan.gd；食神锅）：食品邻居数 × p1=1 加攻（onPreCombatStart），
    攻击=Weapon 共享（doCooldownEffect 继承）。"""

    NAME = "Pan"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_pre_combat_start(self) -> None:
        self.add_bonus_damage(self.get_p(0) * self.get_num_affected_items())


# ------------------------------------------------------------------ 时间窗 Start 族
@register
class LeatherHelmItem(ItemBase):
    """Leather Helm（LeatherHelm.gd 直译；时间窗伤害抗性族）：
    onPrepare：crit/stun 抵抗 += chance；onPreCombatStart：+damageResistance
    p1（窗 dur=p2:dur 到期移除）；onCombatStart：activate。
    Timer 面 DES 化：窗结束=ctx 注册事件，combat_end 取消。"""

    NAME = "Leather Helm"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.buffs_active = 0
        self._buff_end_handle: int | None = None
        self._buff_end_at = 0.0

    def get_stun_protect_chance(self) -> float:
        return self.get_chance()

    def on_prepare(self) -> None:
        self.character().change_crit_resistance(self.get_chance())
        self.character().change_stun_resistance(
            self.get_stun_protect_chance())

    def _arm_buff_timer(self, duration: float) -> None:
        """起/延窗（LeatherHelm.gd onPreCombatStart buffTimer.start(dur)；
        延窗=Util.changeTimer 语义由调用方拼 dur+剩余）。"""
        if self._buff_end_handle is not None:
            self.ctx.loop.cancel(self._buff_end_handle)

        def _on_buff_end() -> None:
            self._buff_end_handle = None
            self.buff_ended()

        self._buff_end_at = self.ctx.loop.now + duration
        self._buff_end_handle = self.ctx.register(duration, _on_buff_end)

    def on_pre_combat_start(self) -> None:
        self.character().change_damage_resistance(self.get_p(0))
        self.buffs_active += 1
        self._arm_buff_timer(self.get_buff_dur())

    def get_buff_dur(self) -> float:
        """getBuffDur（LeatherHelm.gd）：默认=命名参数 dur；子类可覆写
        （Spirit Bells=dur_base+dur_bonus×受影响数）。"""
        return self.get_p_m("dur")

    def on_combat_start(self) -> None:
        self.activate()

    def buff_ended(self) -> None:
        """buffTimer.timeout（窗到期）。"""
        self.character().change_damage_resistance(-self.get_p(0))
        self.buffs_active -= 1

    def on_combat_end(self) -> None:
        if self._buff_end_handle is not None:
            self.ctx.loop.cancel(self._buff_end_handle)
            self._buff_end_handle = None


@register
class StoneHelmItem(LeatherHelmItem):
    """Stone Helm（StoneHelm.gd：extends LeatherHelm 直译）：stun 抵抗面用
    chance2；onCombatStart 先给 block（自身 block）再父类 activate。"""

    NAME = "Stone Helm"

    def get_stun_protect_chance(self) -> float:
        return self.get_chance2()

    def on_combat_start(self) -> None:
        self.give_block()
        super().on_combat_start()


# ============================================================================
# Part 4a：基础攻击者族（Weapon 回退族=M1 Weapon 共享；此面=子类覆写
# doCooldownEffect 攻击模式）
# ============================================================================
@register
class FalconBladeItem(Weapon):
    """Falcon Blade（FalconBlade.gd 直译）：doCooldownEffect 覆写=耐力门控后
    连续两段 dealDamage（源码逐击 activate(res,false)——表现参数剪，事件面
    每击全发）；onCombatStart：affected(has_cooldown) 邻居 +speed p1/100。"""

    NAME = "Falcon Blade"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p(0) / 100.0)
        self.activate(play_combat_ani=False)  # activate(null,false) 表现面

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            self.attack()  # dealDamage + activate
            self.attack()


# ============================================================================
# Part 4b：耐力门控族（共享=Weapon 回退 useStamina 门控；代表=Greatsword
# empower 条件减耗/减 cd buff——源码 getStaminaCost/setBaseCooldown 覆写面）
# ============================================================================
@register
class GreatswordItem(Weapon):
    """Greatsword（Greatsword.gd 直译）：staminaCost=5 高耗（耐力门控紧张）；
    onPrepare 连接 character_empower_changed——empower≥p1(5) 时 buff：
    stamina 5→p2(2)（get_stamina_cost 覆写）+ cd 5→p3(2)（set_base_cooldown）。
    statDisplayOverrides 面（源码 getStaminaCost 首查显示覆写）v0 无消费方不实现。"""

    NAME = "Greatsword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.buffed = False
        self.empower_needed = int(self.get_p(0))      # p1=5:empowert
        self.buffed_stamina = float(self.get_p(1))    # p2=2:stamina
        self.buffed_cooldown = float(self.get_p(2))   # p3=2:cd

    def is_buffed(self) -> bool:
        return self.buffed

    def on_prepare(self) -> None:
        self.ctx.event_bus.connect_event(
            self.character(), "character_empower_changed",
            self._on_empower_changed)

    def _on_empower_changed(self, _amount, _event) -> None:
        if not self.buffed and self.character().get_empower() >= self.empower_needed:
            self.buffed = True
            self.set_base_cooldown(self.buffed_cooldown)

    def get_stamina_cost(self) -> float:
        if self.buffed:
            return self.buffed_stamina * self.stamina_factor
        return super().get_stamina_cost()


# ============================================================================
# Part 4c：生命阈值族（health_threshold；character_damaged 阈值触发 +
# Potion 消耗事件触发）
# ============================================================================
@register
class LeatherBootsItem(ItemBase):
    """Leather Boots（LeatherBoots.gd 直译）：受击后相对血量 <p1/100-0.0001
    且未激活 → 一次性 lucky(p2)+empower(p3)+block(自身 15)+consume。"""

    NAME = "Leather Boots"

    def on_prepare(self) -> None:
        self.has_activated = False
        self.ctx.event_bus.connect_event(
            self.character(), "character_damaged", self._on_damaged)

    def _on_damaged(self, _health_change, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            self.has_activated = True
            self.give_lucky(self.get_p(1), event)
            self.give_empower(self.get_p(2), event)
            self.give_block(self.get_block(), True, event)
            self.consume()   # LeatherBoots.gd:onDamaged 内层分支内（阈值未达不消耗）


class PotionFamilyItem(ItemBase):
    """Potion（Potion.gd 直译族模板）：内容瓶——战斗内一次（is_full=true 起，
    drink 后空，跨回合 fill 为 M6 面）；consumePotion=drink → triggerPotion
    （自身 on_trigger_potion）→ affected[0]（Type.Potion 邻瓶）联动 trigger
    → activate。表现面（液体/连接器/激活动画）剪。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.is_full = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def is_empty(self) -> bool:
        return not self.is_full

    def trigger_potion(self, trigger_event=None) -> None:
        """triggerPotion（Potion.gd:75-78）：onTriggerPotion + 表现剪 +
        potion_triggered 信号（Pot.gd:33 connectForCombat 消费面）。"""
        self.on_trigger_potion(trigger_event)
        self.ctx.event_bus.emit_signal(self, "potion_triggered", [self])

    def on_trigger_potion(self, trigger_event=None) -> None:
        raise NotImplementedError  # 子类覆写

    def consume_potion(self, trigger_event=None, with_activate: bool = True
                       ) -> None:
        if self.is_empty():
            return
        self.is_full = False  # drink()→setState(false)→empty()
        self.trigger_potion(trigger_event)
        affected = self.get_affected_items()
        if affected:
            # Potion.gd:69-72 affected[0].triggerPotion()（邻瓶联动，不 drink）；
            # affected 按 canAffect=Type.Potion 过滤，sim 中未直译的 Potion 型
            # 物品（G 系缺口，generic ItemBase）无 trigger_potion → 跳过联动
            # （该瓶族钩子未建模，保持零效果口径）。
            nxt = affected[0]
            trigger = getattr(nxt, "trigger_potion", None)
            if trigger is not None:
                trigger()
            # affected[0].miniActivate()：Mini 激活表现 → v0 剪
        if with_activate:
            self.activate()
        # potion_emptied（Potion.gd:96-99 activate 覆写 emitSignal 直译；
        # 背包类物品族监听面：PotionBelt.gd onPrepare connectForCombat(item,
        # "potion_emptied")——消耗即发，空瓶返回不重发）
        self.ctx.event_bus.emit_signal(self, "potion_emptied", [self])


@register
class HealthPotionItem(PotionFamilyItem):
    """Health Potion（HealthPotion.gd 直译）：相对血量 <p1/100（0.5）受击后
    自动喝：heal(p2=12:heal) + cleansePoison(p3=4)。触发顺序 Priority.High
    面 v0 按连接序（单瓶场景等价）。"""

    NAME = "Health Potion"

    def on_prepare(self) -> None:
        self.health_threshold = self.get_p(0) / 100.0
        self.ctx.event_bus.connect_event(
            self.character(), "character_damaged", self._on_damaged)

    def _on_damaged(self, _health_change, event) -> None:
        if self.is_empty():
            return
        if self.character().get_relative_health() < self.health_threshold:
            self.consume_potion(event)

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.heal(self.get_p_m("heal"), trigger_event)
        self.cleanse_poison(int(self.get_p(2)), trigger_event)


@register
class StrongHealthPotionItem(HealthPotionItem):
    """Strong Health Potion（StrongHealthPotion.gd：extends HealthPotion）：
    同 Health Potion 阈值（p1=50），效果增强（heal 24/cleanse 4）+ regen p4=3。"""

    NAME = "Strong Health Potion"

    def on_trigger_potion(self, trigger_event=None) -> None:
        super().on_trigger_potion(trigger_event)
        self.give_regeneration(self.get_p(3), trigger_event)


@register
class ManaPotionItem(PotionFamilyItem):
    """Mana Potion（ManaPotion.gd 直译）：双触发条件——①相对血量
    <p1/100-0.0001（受击后）②己方物品消耗 mana（character_mana_changed
    净负且 origin=己方 Item）→ 自动喝：giveMana(p2=4) + giveMaxHealth
    （p3=18:maxhealth，默认量）。"""

    NAME = "Mana Potion"

    def on_prepare(self) -> None:
        self.health_threshold = self.get_p(0) / 100.0 - 0.0001
        self.ctx.event_bus.connect_event(
            self.character(), "character_damaged", self._on_damaged)
        self.ctx.event_bus.connect_event(
            self.character(), "character_mana_changed",
            self._on_mana_changed)

    def _on_damaged(self, _health_change, event) -> None:
        if self.is_empty():
            return
        if self.character().get_relative_health() < self.health_threshold:
            self.consume_potion(event)

    def _on_mana_changed(self, amount, event) -> None:
        if self.is_empty():
            return
        origin = event.origin
        if (amount < 0 and isinstance(origin, ItemBase)
                and origin.character() is self.character()):
            self.consume_potion(event)

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.give_mana(self.get_p(1), trigger_event)
        self.give_max_health(None, trigger_event)


# ============================================================================
# Part 5a：on-attacked 盾族模板（Shield.gd 家族直译；'On attacked' 词面）
# ============================================================================
class ShieldFamilyItem(ItemBase):
    """族模板（Shield.gd）：受击概率挡格盾。
    prepare 重置 + 连接 pre_take_damage / character_attacked；
    受击（hit 且 melee——canBlockDamageRes=triggerOnMeleeAttacked）且
    rollChance 成功 → blockedDamageRes 缓存 + before_block
    （applyDamageReduction(damblock)，后被伤害链统一扣减）；
    本次受击结算（character_attacked，同一 damageRes）→ after_block。
    rollChance=chance 列（Wooden Buckler 30%/Spiked Shield 30%）。"""

    def on_prepare(self) -> None:
        self.blocked_damage_res = None
        self.ctx.event_bus.connect_event(
            self.character(), "pre_take_damage", self._pre_take_damage)
        self.ctx.event_bus.connect_event(
            self.character(), "character_attacked",
            self._on_character_attacked)

    def get_damage_block(self) -> float:
        return self.get_p_m("damblock")

    def before_block(self) -> None:
        self.blocked_damage_res.apply_damage_reduction(
            int(self.get_damage_block()), self)

    def after_block(self) -> None:
        pass

    def can_block_damage_res(self, damage_res) -> bool:
        return damage_res.trigger_on_melee_attacked()

    def _pre_take_damage(self, damage_res) -> None:
        if self.can_block_damage_res(damage_res) and self.roll_chance():
            self.blocked_damage_res = damage_res
            self.before_block()

    def _on_character_attacked(self, damage_res) -> None:
        if self.blocked_damage_res is damage_res:
            self.after_block()
            self.ctx.event_bus.emit_signal(
                self, "blocked", [self.blocked_damage_res])
            self.blocked_damage_res = None


@register
class WoodenBucklerItem(ShieldFamilyItem):
    """Wooden Buckler（WoodenBuckler.gd）：挡成后抽攻方耐力 p2=0.3 + activate。"""

    NAME = "Wooden Buckler"

    def after_block(self) -> None:
        self.drain_stamina(self.get_p(1))  # getP2()=0.3
        self.activate()


@register
class SpikedShieldItem(ShieldFamilyItem):
    """Spiked Shield（SpikedShield.gd）：挡格时先给尖刺（p3=1:spikes，
    累计上限 p4=5:maxspikes，per-combat 重置）；挡成后 afterBlock 抽攻方
    耐力 p2=0.3 + activate（S5.171 补：源码 afterBlock 覆写）。"""

    NAME = "Spiked Shield"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.spikes_given = 0
        self.max_spikes = int(self.get_p_m("maxspikes"))

    def on_prepare(self) -> None:
        super().on_prepare()
        self.spikes_given = 0
        self.max_spikes = int(self.get_p_m("maxspikes"))

    def before_block(self) -> None:
        super().before_block()
        spikes_left = self.max_spikes - self.spikes_given
        if spikes_left > 0:
            give = min(spikes_left, int(self.get_p_m("spikes")))
            self.spikes_given += give
            self.give_spikes(give, self.blocked_damage_res.event)

    def after_block(self) -> None:
        """SpikedShield.gd afterBlock：drainStamina(getP2(),event)+activate。"""
        self.drain_stamina(self.get_p(1),
                           getattr(self.blocked_damage_res, "event", None))
        self.activate()


# ============================================================================
# Part 5b：on-hit 族模板（命中后效果武器；源码面=子类覆写 onDealtDamage，
# 内部各自 hasHit / 条件 gate）
# ============================================================================
class OnHitWeaponItem(Weapon):
    """族模板：开 on_dealt_damage 钩子（伤害链 has_dealt_damage_effect
    门控，攻击结算后调用——命中与否则由钩子内判定）。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True


@register
class HammerItem(OnHitWeaponItem):
    """Hammer（Hammer.gd）：命中且 rollChance（chance 45%）→ stun
    p1=0.5:dur_stun（表现粒子剪）。"""

    NAME = "Hammer"

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), damage_res.event)


@register
class FancyFencingRapierItem(OnHitWeaponItem):
    """Fancy Fencing Rapier（FancyFencingRapier.gd）：命中时
    try_use_lucky(p1=3:luckt) 成功 → +bonus dmg p2=3:dam（addBonusDamage
    面——战斗内无 purge 源则保留，整场累加）；未命中 → give_lucky p3=3
    （miss 补偿）。"""

    NAME = "Fancy Fencing Rapier"

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit():
            if self.try_use_lucky(int(self.get_p(0)), damage_res.event):
                self.add_bonus_damage(self.get_p(1))
        else:
            self.give_lucky(self.get_p(2), damage_res.event)


# ============================================================================
# Part 5c：类词限定族（条件门限定触发：mana/stack 消耗类条件词）
# ============================================================================
@register
class EggscaliburItem(PanItem):
    """Eggscalibur（extends Pan.gd；食神锅蛋剑变体）：命中结算（不判
    hit——源码无条件）→ try_use_mana(p2=11:manacost) 成功 → 受影响
    (Food) 逐个 do_cooldown_effect（激活食物周期效果）。源码
    affected.shuffle() 用 Godot 熵=不可比 → v0 注册序（差异记录）。
    Pan 继承面：can_affect=Food、pre_combat_start 食品数加攻保留。"""

    NAME = "Eggscalibur"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True

    def on_dealt_damage(self, damage_res) -> None:
        event = self.try_use_mana(self.get_p(1), damage_res.event)
        if event is not None:
            for food in self.get_affected_items():
                food.do_cooldown_effect()


# ============================================================================
# Part 6：dot/持续资源族——毒/再生 Character 1s tick 已 M1，本族落地物品侧
# 施加源（毒/热/资源）直译。热/冷=资源 stack（无 Character 自动 tick，
# 由物品条件消费），tick 型仅毒/再生（Character.gd:401-414 直译在 M1）。
# ============================================================================
class EarlyHitWeaponItem(Weapon):
    """族模板：早钩子命中效果武器（源码面=覆写 onPreDealDamage_early——
    命中判定后、伤害滚前调用：效果参与本击伤害链）。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True


@register
class BurningTorchItem(EarlyHitWeaponItem):
    """Burning Torch（BurningTorch.gd，extends Weapon）：combat start
    giveHeat(p1=2:heat)；命中且 rollChance（chance 30%）→
    addBonusDamage(p2=1:damagegain，早钩子=本击伤害已含，永久累加）。"""

    NAME = "Burning Torch"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_heat(int(self.get_p_m("heat")))
        self.activate()

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.add_bonus_damage(int(self.get_p_m("damagegain")))


@register
class PestilenceFlaskItem(PotionFamilyItem):
    """Pestilence Flask（PestilenceFlask.gd，extends Potion）：触发=对手被
    heal 时自动喝（drink→triggerPotion→邻瓶联动→activate）；效果=给对手
    毒 p1=3 + 自毒 p2=1。onTriggerPotion 直译。"""

    NAME = "Pestilence Flask"

    def on_prepare(self) -> None:
        self.ctx.event_bus.connect_event(
            self.opponent(), "character_healed", self._on_opponent_healed)

    def _on_opponent_healed(self, _amount, event) -> None:
        if self.is_empty():
            return
        self.consume_potion(event)

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.inflict_poison(self.get_p(0), trigger_event)
        self.self_inflict_poison(self.get_p(1), trigger_event)


# ============================================================================
# Part 7：星位激活计数族（规划 P0 star_activation_counter 39；Goobert 家族
# 为主体，Goobert.gd 直译）——受影响（星孔覆盖）的邻近可激活物品每次
# activate() → 计数+1；计数到 p1=activations → doCooldownEffect（家族
# heal 系）+ 自身 activate()。受影响集合=几何层星孔命中，v0 由装配输入
# spec.affected 提供（families.make_item 的 affected 参数）。
# 剪裁注记：iterationCooldown/工具提示视觉剪；doubleActivationChance
# （源码 Item 面，家族子类未设→恒 0）剪；CarrotGoobert（cleanse 随机
# P1）、SteelGoobert（affected_secondary=Affected.Secondary 几何面未入
# v0）、Rainbow/Cheese/Cupcake/Toast/Broccoli 等子类=同族参数变体，留
# 解出补全/数据面扩展后增补。
# ============================================================================
@register
class GoobertFamilyItem(ItemBase):
    """Goobert（Goobert.gd 直译族模板，星位激活计数型）：
    activations=受影响邻居 activated 计数，达到 p1 触发族效果。
    canAffect（canActivate 判定）：descriptor canActivate 默认 true
    （42 个商店物 no）→ v0 受影响集合由装配输入限定，can_affect 全收。"""

    NAME = "Goobert"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activations = 0

    def can_affect(self, item: ItemBase) -> bool:
        """canAffect（Goobert.gd:13-14）= item.canActivate()。"""
        return item.can_activate()

    def on_prepare(self) -> None:
        self.activations = 0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated",
                                    "on_item_activated")

    def do_cooldown_effect(self) -> None:
        """doCooldownEffect（家族覆写点，Goobert=heal()）。"""
        self.heal()

    def on_item_activated(self, event=None) -> None:
        """onItemActivated（Goobert.gd:29-44；activate 信号回调 + Slime Time
        doCooldownEffect 直接调用同名入口——vanilla 两条路径同方法）：计数到
        p1 → 触发+自身激活；doubleActivationChance>0 → 追加一式（Goobert.gd:
        36-39，Bowl of Treats 商店面接入）。"""
        self.activations += 1
        if self.activations == int(self.get_p(0)):
            self.activations = 0
            self.do_cooldown_effect()
            self.activate()
            if self.double_activation_chance > 0 and self.ctx.rng.flip(
                    self.double_activation_chance):
                self.do_cooldown_effect()
                self.activate()


@register
class LightGoobertItem(GoobertFamilyItem):
    """Light Goobert（LightGoobert.gd）：heal(p2=25) + 对手 Blind
    temporary（p3=7，dur p4=3s）。"""

    NAME = "Light Goobert"

    def do_cooldown_effect(self) -> None:
        self.heal()
        self.give_stacks_temporary(
            self.opponent(), EventType.Blind, int(self.get_p(2)),
            self.get_p_m("dur_blind"))


@register
class PoisonGoobertItem(GoobertFamilyItem):
    """Poison Goobert（PoisonGoobert.gd）：heal(p2=10) + 对手
    inflictPoison(p3=4)。"""

    NAME = "Poison Goobert"

    def do_cooldown_effect(self) -> None:
        self.heal()
        self.inflict_poison(int(self.get_p(2)))


# ============================================================================
# 背包类物品族（S5.152 P1-1 B1 容器面，2026-09-08；源码 Items/Bag.gd + 各背包类物品）
# ============================================================================
#: contains 边（袋→内容物）交付断 kind 标签（S5.564；与
#: `sim.edge_lab.CONTAINS_KIND` / `ablation.SideMask.edge_off` 同口径）。
CONTAINS_EDGE_KIND = "contains"


class BagFamilyItem(ItemBase):
    """背包类物品族模板（Items/Bag.gd 容器基类直译：棋盘放置/容量 UI 面裁剪，
    isBag=true / hasBagEffect 层序等）。战斗面 = 内容物交互家族钩子：
    can_apply_effect（Bag.gd:41-43 默认 false）+ get_affected_items_inside
    （Bag.gd:158-168 等价）。inside_items 由装配层按棋盘几何注入
    （combat.SimEngine._bind_bag_contents；两层模型 L1——物品层物品每格
    落于某 bag 容器格）；无注入时为空列表（等价空背包类物品，防御面）。"""

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.inside_items: list = []

    def is_bag(self) -> bool:
        return True

    def can_apply_effect(self, item: ItemBase) -> bool:
        """canApplyEffect（Bag.gd:41-43）：默认 false（纯容器无背包类物品内效果）。"""
        return False

    def get_items_inside(self) -> list:
        return self.inside_items

    def get_affected_items_inside(self) -> list:
        """getAffectedItemsInside（Bag.gd:158-168）：几何内容物 ∩ 生效判据。"""
        return [i for i in self.inside_items if self.can_apply_effect(i)]

    def get_num_affected_inside(self) -> int:
        """getNumAffectedInside（Bag.gd:281-285）；结构面（掩码不参与）。"""
        return sum(1 for _ in self.get_affected_items_inside())

    def get_scaled_affected_inside(self) -> list:
        """**计数缩放消费面**（S5.583）：受影响内容物 ∩ contains 交付掩码。

        计数型自身效果（Fire Pit / Holdall / Vineweave Basket——内容物计数
        缩放，`sim/delivery.BAG_MATRIX[*]["count_scale"]` 登记）的逐件计量
        专用：掩码关闭某内容物后，该件不计入 n（= 该件对计数的边际消融），
        其余盘面逐位不变。结构面（`get_items_inside`/
        `get_affected_items_inside`/`get_num_affected_inside`）不受掩码
        影响（S5.564 结构不变口径）；无掩码（常规路径）恒等于
        `get_affected_items_inside`（零影响）。
        """
        return [it for it in self.get_affected_items_inside()
                if self._delivery_allowed(it)]

    # ---------------------------------------------------- 交付掩码（S5.564）
    def _delivery_allowed(self, item: ItemBase) -> bool:
        """本袋→该内容物的 contains 边是否可交付（受控消融掩码）。

        掩码由装配装置写入（`ablation.SideMask.edge_off` → `SimSetup.exp_mask`
        → `SimEngine._instantiate` 写实例 `_exp_mask`/`_exp_index`；S5.564
        起 kind=`contains`）——命中则本条边关闭，仅跳过对该 dst 的交付；
        结构面（`get_items_inside`/`get_affected_items_inside`/计数
        `get_num_affected_inside`）照常。无掩码（常规路径）恒 True——
        默认路径零影响。
        """
        blocked = getattr(self, "_exp_edge_blocked", None)
        if blocked is None:
            return True
        return not blocked(item, CONTAINS_EDGE_KIND)

    def _deliver_items(self) -> list:
        """交付遍历源（结构面 `get_items_inside` + contains 掩码过滤）。

        仅用于「袋→内容物效果交付」的循环（Ranger/Fanny/Berserker/…）；
        计数类消费（`get_num_affected_inside`/`len(get_affected_items_inside)`）
        不得使用本方法——结构不变是掩码语义的一部分。
        """
        return [it for it in self.get_items_inside()
                if self._delivery_allowed(it)]

    def _deliver_affected_items(self) -> list:
        """交付遍历源（`get_affected_items_inside` + contains 掩码过滤）。"""
        return [it for it in self.get_affected_items_inside()
                if self._delivery_allowed(it)]


# ---------------------------------------------------------------- 纯容器（inert）
@register
class LeatherBagItem(BagFamilyItem):
    """Leather Bag（LeatherBag.tscn 场景直挂 Items/Bag.gd）：纯容器 inert——
    无 canApplyEffect 无战斗 hook（真游戏战斗零效果，注册=覆盖计数即等效）。"""

    NAME = "Leather Bag"


@register
class StaminaSackItem(BagFamilyItem):
    """Stamina Sack（StaminaSack.gd）：onPrepare 若库存含 Bagtacular →
    giveStaminaRegeneration(bagtacular.stamina 7/100=0.07)。
    addToInventory/onRemoveFromInventory 的 changeBaseMaxStamina 为商店
    耐力面（不在战斗结算面）。"""

    NAME = "Stamina Sack"

    def on_prepare(self) -> None:
        super().on_prepare()
        if _is_bagtacular_in_inventory(self):
            self.character().give_stamina_regeneration(
                _bagtacular_param("stamina") / 100.0)


@register
class EngineerBag2Item(BagFamilyItem):
    """Engineer Bag 2（EngineerBag2.gd Exclusive）：商店面（onShopEntered
    送 Cog/onItemRoll 权重清零）——战斗 inert。"""

    NAME = "Engineer Bag 2"


# ------------------------------------------------- 背包类物品内生效面（canApplyEffect 判据）
@register
class FannyPackItem(BagFamilyItem):
    """Fanny Pack（FannyPack.gd）：onCombatStart 给背包类物品内可激活内容物（has
    Cooldown 且非背包类物品）+speed（p1/100=0.10；库存含 Bagtacular 时
    += bagtacular.speed 7/100）。"""

    NAME = "Fanny Pack"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_cooldown() and not item.is_bag()

    def on_combat_start(self) -> None:
        speed = self.get_p(0) / 100.0
        if _is_bagtacular_in_inventory(self):
            speed += _bagtacular_param("speed") / 100.0
        active = False
        for item in self._deliver_items():
            if self.can_apply_effect(item):
                item.add_speed(speed)
                active = True
        if active:
            self.activate()


@register
class ProtectivePurseItem(BagFamilyItem):
    """Protective Purse（ProtectivePurse.gd）：onCombatStart giveBlock
    （自身 block=CSV 15；库存含 Bagtacular 时 += bagtacular.block 15）
    + activate。"""

    NAME = "Protective Purse"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        total_block = self.get_block()
        if _is_bagtacular_in_inventory(self):
            total_block += _bagtacular_param("block")
        self.give_block(total_block)
        self.activate()


@register
class PortableAltarItem(BagFamilyItem):
    """Portable Altar（PortableAltar.gd Exclusive）：onCombatStart
    giveEmpower（p1=1:empower）+ activate。合成（fusing/bond）与商店面裁剪。"""

    NAME = "Portable Altar"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_empower(self.get_p_m("empower"))
        self.activate()


@register
class RelicCaseItem(BagFamilyItem):
    """Relic Case（RelicCase.gd Exclusive）：自身 cd=2.2 周期 doCooldownEffect
    → 背包类物品内武器（isWeapon）：canBeEmpowered → +bonusdam/100（0.05）dam factor；
    每件 changeStaminaFactor(-stamina 原值 5)；activate。"""

    NAME = "Relic Case"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.is_weapon()

    def do_cooldown_effect(self) -> None:
        factor = self.get_p_m("bonusdam") / 100.0
        stamina = self.get_p_m("stamina")
        for item in self._deliver_affected_items():
            if item.can_be_empowered():
                item.add_bonus_damage_factor(factor)
            item.change_stamina_factor(-stamina)
        self.activate()


@register
class PotionBeltItem(BagFamilyItem):
    """Potion Belt（PotionBelt.gd）：onPrepare 连接背包类物品内药水（type=Potion）
    的 potion_emptied；onPotionEmptied：第 1 瓶喝光 → giveRandomBuffs(1)；
    第 4 瓶 → cleanseRandomDebuffs(p1=10)；库存含 Bagtacular 时
    numBuffs += int(bagtacular.buffs 2) 且 active=True；均 activate。"""

    NAME = "Potion Belt"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._num_consumed = 0

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def on_prepare(self) -> None:
        self._num_consumed = 0
        for item in self._deliver_affected_items():
            self.connect_for_combat(item, "potion_emptied",
                                    "on_potion_emptied")

    def on_potion_emptied(self, _potion) -> None:
        num_buffs = 0
        active = False
        self._num_consumed += 1
        if self._num_consumed == 1:
            num_buffs = 1
            active = True
        elif self._num_consumed == 4:
            self.cleanse_random_debuffs(int(self.get_p(0)))
            active = True
        if _is_bagtacular_in_inventory(self):
            num_buffs += int(_bagtacular_param("buffs"))
            active = True
        if num_buffs > 0:
            self.give_random_buffs(num_buffs)
        if active:
            self.activate()


@register
class StorageCoffinItem(BagFamilyItem):
    """Storage Coffin（StorageCoffin.gd）：onPrepare 连接全部几何内容物的
    activated 事件；onItemActivated → rollChance()（chance=22%）→
    inflict_poison(1)（毒对手）+ activate。"""

    NAME = "Storage Coffin"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.can_activate() and not item.is_bag()

    def on_prepare(self) -> None:
        for item in self._deliver_items():
            self.connect_for_combat(item, "activated", "on_item_activated")

    def on_item_activated(self, _event) -> None:
        if self.roll_chance():
            self.inflict_poison(1)
            self.activate()


@register
class RangerBagItem(BagFamilyItem):
    """Ranger Bag（RangerBag.gd）：onPrepare 给全部内容物
    changeCritChancePercent(getChance()=12%)；character lucky 变化时
    （Buff Lucky signal=character_lucky_changed，sim buff.py 已直译）
    每内容物再按 change=amount*getChance2()（3%）。"""

    NAME = "Ranger Bag"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        if self.get_items_inside():
            self.connect_for_combat(
                self.character(), "character_lucky_changed",
                "on_lucky_changed")
        for item in self._deliver_items():
            item.change_crit_chance_percent(self.get_chance())

    def on_lucky_changed(self, amount, _event) -> None:
        change = amount * self.get_chance2()
        for item in self._deliver_items():
            item.change_crit_chance_percent(change)


@register
class BagOfGivingItem(BagFamilyItem):
    """Bag of Giving（BagofGiving.gd Exclusive）：背包类物品内 isClassItem 内容物激活
    → giveMaxStaminaTemporary(p1=0.1:stamina)。canApplyEffect（:11-12）=
    toItem.isClassItem()（ItemDescriptor.gd:163-165 classes 非 Neutral/None，
    item.is_class_item 与商店职业位同源）。onPrepare 连背包类物品内生效物
    "activated" → onItemInsideActivated；onAdd/RemoveToInventory 的
    ItemBook.updateClass 为商店展示面。"""

    NAME = "Bag of Giving"

    def can_apply_effect(self, item: ItemBase) -> bool:
        """canApplyEffect（BagofGiving.gd:11-12）= toItem.isClassItem()。"""
        return item.is_class_item()

    def on_prepare(self) -> None:
        for item in self._deliver_affected_items():
            self.connect_for_combat(item, "activated",
                                    "on_item_inside_activated")

    def on_item_inside_activated(self, event=None) -> None:
        """onItemInsideActivated（BagofGiving.gd:17-19）：背包类物品内职业物激活
        → giveMaxStaminaTemporary(stamina 0.1) + miniActivate。"""
        self.character().gain_max_stamina_temporary(
            self.get_p_m("stamina"), self, event)
        self.mini_activate()


# ======================================================================
# P1-2a Amulet 饰物被动（S5.152 B7 亚批 1；Items/Exclusive/Amuletof*.gd
# 直译；受影响=星位几何邻居（M4 spec.affected）→ can_affect 过滤）
# ======================================================================

class AmuletFamilyItem(ItemBase):
    """Amulet 饰物族模板（表现面 specificDragParticles/动画剪）。"""


@register
class AmuletOfSteelItem(AmuletFamilyItem):
    """Amulet of Steel（AmuletofSteel.gd）：onPrepare 连接受影响挡格物
    （canBlock=block>0）gave_block → blockAcc 累计，每集满 blockt(40) →
    giveEmpower(溢出*empower=1)+activate；onCombatStart giveBlock（自身
    CSV block=30）+ activate。"""

    NAME = "Amulet of Steel"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.block_acc = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def on_prepare(self) -> None:
        self.block_acc = 0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "gave_block", "on_item_gave_block")

    def on_combat_start(self) -> None:
        self.give_block()
        self.activate()

    def on_item_gave_block(self, amount, event) -> None:
        block_for_empower = int(self.get_p_m("blockt"))
        empower_for_block = int(self.get_p_m("empower"))
        # blockAcc:int（AmuletofSteel.gd:5）→ 逐次累加即截断
        self.block_acc = int(self.block_acc + amount)
        empower = self.block_acc // block_for_empower
        self.block_acc %= block_for_empower
        if empower > 0:
            self.give_empower(empower * empower_for_block, event)
            self.activate()


@register
class AmuletOfLightItem(AmuletFamilyItem):
    """Amulet of Light（AmuletofLight.gd）：onPrepare 连接角色
    regeneration_changed + 受影响可激活物（canActivate）的 activated：
    激活物带 Holy 词 → rollChance2（chance2=30）否则 rollChance
    （chance=10）成功 → giveRegeneration(regen=1)+mini（表现剪）；
    onRegenChanged(amount>0) → giveMaxHealth(amount*maxhealth(3))。"""

    NAME = "Amulet of Light"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        regen = self.character().buffs[EventType.Regeneration]
        self.connect_for_combat(self.character(), regen.signal_name,
                                "on_regen_changed")
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated")

    def on_item_activated(self, event) -> None:
        regen = int(self.get_p_m("regen"))
        if event.origin.has_item_type("Holy"):
            if self.roll_chance2():
                self.give_regeneration(regen, event)
                self.mini_activate()
        elif self.roll_chance():
            self.give_regeneration(regen, event)
            self.mini_activate()

    def on_regen_changed(self, amount, event) -> None:
        if amount > 0:
            self.give_max_health(amount * self.get_p_m("maxhealth"), event)


@register
class AmuletOfAgilityItem(AmuletFamilyItem):
    """Amulet of Agility（AmuletofAgility.gd）：onCombatStart 受影响
    hasCooldown 物 +speed（speed=100 → 1.0）并在 dur(1)s 后还原
    （BuffTimer → ctx.loop 一次性调度）；buff 消耗（amount<0 且
    event.used）按 refund(25%) 折算退层（逐型浮点累积、整层退）；
    onCombatEnd 停 timer。"""

    NAME = "Amulet of Agility"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.bonus_speed = 0.0
        self.refund = 0.0
        self.used_stacks: dict[int, float] = {}
        self._timer_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.bonus_speed = self.get_p_m("speed") / 100.0
        self.refund = self.get_p_m("refund") / 100.0
        self.used_stacks = {}
        for buff_type in range(EventType.Lucky, EventType.Heat + 1):
            self.used_stacks[buff_type] = 0.0
            buff = self.character().buffs[buff_type]
            self.connect_for_combat(self.character(), buff.signal_name,
                                    "on_buff_changed")

    def _stop_timer(self) -> None:
        if self._timer_handle is not None:
            self.ctx.loop.cancel(self._timer_handle)
            self._timer_handle = None

    def on_combat_start(self) -> None:
        self._stop_timer()
        self._timer_handle = self.ctx.register(
            self.get_p_m("dur"), self.on_buff_timeout)
        for item in self.get_affected_items():
            item.add_speed(self.bonus_speed)
        self.activate()

    def on_buff_timeout(self) -> None:
        self._timer_handle = None
        for item in self.get_affected_items():
            item.reduce_speed(self.bonus_speed)

    def on_buff_changed(self, amount, event) -> None:
        if amount < 0 and event.get_param("used", False):
            buff_type = event.type
            used = -amount
            self.used_stacks[buff_type] += used * self.refund
            to_refund = int(round(self.used_stacks[buff_type]))
            if to_refund > 0:
                self.used_stacks[buff_type] -= to_refund
                self.give_stacks(self.character(), buff_type, to_refund,
                                 event)
                self.mini_activate()

    def on_combat_end(self) -> None:
        self._stop_timer()


@register
class AmuletOfFortuneItem(AmuletFamilyItem):
    """Amulet of Fortune（AmuletofFortune.gd）：onPrepare 受影响
    canModifyChance（base chance>0）物 +bonusChance(chance=15)；cd=5
    doCooldownEffect → giveMostBuffs(buffs=2)（现有层数最高型随机挑一
    +2）→ onAfterEffectFinished（Item.gd:5314-5319=deactivateCooldown
    +consume）——**单次触发后停**（S5.162 校准，同 B4 宝石语义）；
    触发序 getTriggerPriority=High+5（Item.gd:987 直译）。"""

    NAME = "Amulet of Fortune"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_modify_chance()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_chance(self.get_p_m("chance"))

    def do_cooldown_effect(self) -> None:
        self.give_most_buffs(int(self.get_p_m("buffs")))
        self.deactivate_cooldown()  # onAfterEffectFinished（Item.gd:5314-5319）首步
        self.consume()

    def get_trigger_priority(self) -> int:
        return 1005  # Priority.High(1000)+5


@register
class AmuletOfAlchemyItem(AmuletFamilyItem):
    """Amulet of Alchemy（AmuletofAlchemy.gd）：onCombatStart
    giveRandomBuffs(buffs=3)+activate；onPrepare 连接受影响
    （has_item_type Potion）药水 potion_emptied：rollChance（chance=70）
    命中 → 入触发队列并起 delay(2.5s) 定时器（重启语义），到期
    triggerNextPotion：队列首瓶 trigger_potion（二次效果）+
    miniActivate + activate；onCombatEnd 停表清队。"""

    NAME = "Amulet of Alchemy"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self._potions_to_trigger: list = []
        self._timer_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def on_prepare(self) -> None:
        self._potions_to_trigger = []
        for item in self.get_affected_items():
            self.connect_for_combat(item, "potion_emptied",
                                    "on_potion_emptied")

    def _stop_timer(self) -> None:
        if self._timer_handle is not None:
            self.ctx.loop.cancel(self._timer_handle)
            self._timer_handle = None

    def on_combat_start(self) -> None:
        self.give_random_buffs(int(self.get_p_m("buffs")))
        self.activate()

    def on_potion_emptied(self, potion) -> None:
        if self.roll_chance():
            self._potions_to_trigger.append(potion)
            self._stop_timer()
            self._timer_handle = self.ctx.register(
                self.get_p_m("delay"), self.trigger_next_potion)

    def trigger_next_potion(self) -> None:
        self._timer_handle = None
        if not self._potions_to_trigger:
            return
        potion = self._potions_to_trigger.pop(0)
        if not potion.is_empty():
            return  # 防御：队列期间被再喝空等竞态（真机 Timer 同态）
        potion.trigger_potion()
        potion.mini_activate()
        self.activate()

    def on_combat_end(self) -> None:
        self._stop_timer()
        self._potions_to_trigger.clear()


@register
class AmuletOfLifeItem(AmuletFamilyItem):
    """Amulet of Life（AmuletofLife.gd，S5.205 补）：onPrepare 治疗效率
    +healamp/100（CSV 20:healamp → +0.2）；onCombatStart giveMaxHealth()
    （20:maxhealth → 临时 maxHP 增益乘算）+ activate。"""

    NAME = "Amulet of Life"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_prepare(self) -> None:
        self.character().add_healing_efficiency(
            self.get_p_m("healamp") / 100.0)

    def on_combat_start(self) -> None:
        self.give_max_health()
        self.activate()


@register
class AmuletOfFeastingItem(AmuletFamilyItem):
    """Amulet of Feasting（AmuletofFeasting.gd，S5.205 补）：canAffect=
    Type.Food；onPrepare 受影响食物 +foodspeed/100（40:foodspeed）；
    购买面食物替换链 getReplaceDescriptor=ItemBook.getFoodOfRarity
    （Shop.gd:860-866；shop.py _food_of_rarity 消费）。"""

    NAME = "Amulet of Feasting"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        speed = self.get_p_m("foodspeed") / 100.0
        for item in self.get_affected_items():
            item.add_speed(speed)


@register
class AmuletOfDarknessItem(AmuletFamilyItem):
    """Amulet of Darkness（AmuletofDarkness.gd，S5.205 补）：_ready
    damageSource=DamageSource.setItem(self)；canAffect=canActivate；
    onPrepare 连对手 character_attacked（**效果伤害**累计：damageAcc 每
    damt(22) → inflictRandomDebuffs(proccs)+mini）与受影响物 activated
    （rollChance(30) → dealEffectDamage(minDam 7)+activate）。"""

    NAME = "Amulet of Darkness"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_source = DamageSource().set_item(self)
        self.damage_acc = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        self.damage_acc = 0
        self.connect_for_combat(self.opponent(), "character_attacked",
                                "on_opponent_damaged")
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated")

    def on_item_activated(self, event) -> None:  # noqa: ARG002
        if self.roll_chance():
            self.deal_effect_damage(int(self.spec.min_dam))
            self.activate()

    def on_opponent_damaged(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if not damage_res.damage_source.is_effect_damage():
            return
        # damageAcc:int（AmuletofDarkness.gd:7）→ 逐次累加即截断
        self.damage_acc = int(self.damage_acc + damage_res.damage)
        threshold = int(self.get_p_m("damt"))
        proccs = self.damage_acc // threshold
        if proccs > 0:
            self.damage_acc %= threshold
            self.inflict_random_debuffs(proccs)
            self.mini_activate()


@register
class AmuletOfTheWildItem(AmuletFamilyItem):
    """Amulet of the Wild（AmuletoftheWild.gd，cd=5，S5.205 补）：
    canAffect=Type.Pet；onPrepare 远近尖刺上限 +spikedam/100（50 → +0.5）；
    doCooldownEffect → giveSpikes(spikes 4) + 受影响宠物逐个
    doCooldownEffect() + onAfterEffectFinished()（一次性：停 cd + consume）。"""

    NAME = "Amulet of the Wild"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        limit = self.get_p_m("spikedam") / 100.0
        self.character().change_ranged_spikes_limit(limit)
        self.character().change_melee_spikes_limit(limit)

    def do_cooldown_effect(self) -> None:
        self.give_spikes(self.get_p_m("spikes"))
        for item in self.get_affected_items():
            item.do_cooldown_effect()
        self.on_after_effect_finished()


# ======================================================================
# P1-2b B7 器物 14 种（S5.152 B7 亚批 2；Items/Exclusive/{ShinyShell,Cog,
# Battery,LeafBadge,TwineBadge,StarofCourage,LuckyCat,OilLamp,
# Recombobulator}.gd + Items/{CursedHairComb,ManaOrb,DjinnLamp,AcornCollar,
# BoxofRiches}.gd 直译；受影响=星位几何邻居（M4 spec.affected）→
# can_affect 过滤；crafted 判定=CSV recipes 产物近似）
# ======================================================================


@register
class ShinyShellItem(ItemBase):
    """Shiny Shell（ShinyShell.gd）：首触发 cd=5 → heal(heal 5 + 受影响
    Holy 物数×heal_bonus 3) → onAfterEffectFinished()（Item.gd:5314-5319：
    deactivateCooldown+consume）——**单次使用**（S5.171 事件对账：真机
    每枚恒 1 次激活/场，408 场中位时长 19s ≫ cd=5）。"""

    NAME = "Shiny Shell"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def do_cooldown_effect(self) -> None:
        amount = (self.get_p_m("heal")
                  + self.get_num_affected_items()
                  * self.get_p_m("heal_bonus"))
        self.heal(amount)
        self.deactivate_cooldown()  # onAfterEffectFinished 首步
        self.consume()              # _consume=true 默认 → 单次


@register
class CursedHairCombItem(ItemBase):
    """Cursed Hair Comb（CursedHairComb.gd）：onPrepare 治疗效率
    +healamp(30)%（P3 位置值，desc 命名同名）；受影响（canBeEmpowered）
    武器每次出手命中（attacked，DamageResult.hasHit）→ 吸血
    heal=ceil(damage*(lifesteal 25 + 次级 Vampiric 物数
    ×lifesteal_scaling 8)/100)；onCombatStart giveVampirism(6)+activate。
    次级受影响（canAffect_secondary=hasType Vampiric）=次级星（tile6，
    S5.207 几何）命中名单内 Vampiric 词物计数。"""

    NAME = "Cursed Hair Comb"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.vampiric_items: list = []

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        """CursedHairComb.gd:6-7：hasType(Type.Vampiric)。"""
        return item.has_item_type("Vampiric")

    def on_prepare(self) -> None:
        self.character().add_healing_efficiency(
            self.get_p_m("healamp") / 100.0)
        # S5.207：次级星几何（tile6）名单（= canAffect_secondary Vampiric 过滤）
        self.vampiric_items = list(self.get_affected_items_secondary())
        for weapon in self.get_affected_items():
            self.connect_for_combat(weapon, "attacked",
                                    "_on_affected_attacked")

    def on_combat_start(self) -> None:
        self.give_vampirism(self.get_p_m("vampirism"))
        self.activate()

    def _on_affected_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            bonus = (len(self.vampiric_items)
                     * self.get_p_m("lifesteal_scaling"))
            heal_amount = math.ceil(
                damage_res.damage
                * (self.get_p_m("lifesteal") + bonus) / 100.0)
            self.heal(heal_amount, damage_res.event)


@register
class ManaOrbItem(ItemBase):
    """Mana Orb（ManaOrb.gd）：受影响（canActivate）物 activated →
    rollChance(50) → +mana(1)+mini；角色 mana 净增且达到 manat(35)（一次）
    → 耗 35 mana + giveRandomBuffs(20+bonus)+activate。stackTypes=Game
    .getBuffs 除 Mana——sim give_random_buffs avail=Lucky..Heat 同源。
    灯显/onStateChanged/onShopEntered 剪。"""

    NAME = "Mana Orb"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.bonus_buffs = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        self.activated = False
        self.bonus_buffs = 0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "_on_item_activated")
        mana_sig = self.character().buffs[EventType.Mana].signal_name
        self.connect_for_combat(self.character(), mana_sig,
                                "_on_mana_changed")

    def _on_item_activated(self, event) -> None:
        if self.roll_chance():
            self.mini_activate()
            self.give_mana(self.get_p(0), event)

    def _on_mana_changed(self, amount, event) -> None:
        ch = self.character()
        if not self.activated and amount > 0 and ch.get_mana() >= \
                self.get_p_m("manat"):
            self.activated = True
            self.use_mana(self.get_p_m("manat"), event)
            # stackTypes=Game.getBuffs() erase Mana（ManaOrb.gd _ready）
            no_mana = tuple(t for t in range(EventType.Lucky,
                                             EventType.Heat + 1)
                            if t != EventType.Mana)
            self.give_random_buffs(
                int(self.get_p_m("buffs")) + self.bonus_buffs, event,
                no_mana)
            self.activate()

    def add_bonus_random_buffs(self, amount: int) -> None:
        """addBonusRandomBuffs（ManaOrb.gd）：外界（宝石等）增量。"""
        self.bonus_buffs += amount


@register
class DjinnLampItem(ItemBase):
    """Djinn Lamp（DjinnLamp.gd）：受影响（canBeEmpowered）首件=weapon；
    角色 5 成分（block/spikes/mana/lucky/hp-1）比例均摊进度 ≥0.9999 且
    任一净增触发 → 各 useStacks(7) + loseHealth(27) + 武器
    addBonusDamage(27)（DamageBuff 事件日志剪）+ activate；周期 cd=1.6 →
    给最稀缺 lucky/spikes/mana 之一 1 层（源码 if 序直译）+ activate。"""

    NAME = "Djinn Lamp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.weapon: ItemBase | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.activated = False
        self.weapon = None
        affected = self.get_affected_items()
        if affected:
            self.weapon = affected[0]
            buffs = self.character().buffs
            for bt in (EventType.Block, EventType.Spikes,
                       EventType.Mana, EventType.Lucky):
                self.connect_for_combat(self.character(),
                                        buffs[bt].signal_name,
                                        "_check_stacks")
            self.connect_for_combat(self.character(), "character_damaged",
                                    "_check_stacks")
            self.connect_for_combat(self.character(), "character_healed",
                                    "_check_stacks")

    def _check_stacks(self, amount, event) -> None:
        if self.activated or amount <= 0:
            return
        need = int(self.get_p(0))      # stacksNeeded 7
        hp_need = int(self.get_p(1))   # healthNeeded 27
        ch = self.character()
        progress = (min(ch.get_block(), need) / need
                    + min(ch.get_spikes(), need) / need
                    + min(ch.get_mana(), need) / need
                    + min(ch.get_lucky(), need) / need
                    + min(max(ch.get_current_health() - 1, 0), hp_need)
                    / hp_need) / 5.0
        if progress >= 0.9999:
            self.activated = True
            ch.use_stacks(EventType.Block, need, self, event)
            ch.use_stacks(EventType.Spikes, need, self, event)
            ch.use_stacks(EventType.Mana, need, self, event)
            ch.use_stacks(EventType.Lucky, need, self, event)
            ch.lose_health(hp_need, self, event)
            self.weapon.add_bonus_damage(int(self.get_p(2)))  # bonus 27
            self.activate()

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        num_lucky = ch.get_lucky()
        num_spikes = ch.get_spikes()
        num_mana = ch.get_mana()
        if num_lucky < num_spikes:
            if num_lucky < num_mana:
                self.give_lucky(1)
            else:
                self.give_mana(1)
        else:
            if num_spikes < num_mana:
                self.give_spikes(1)
            else:
                self.give_mana(1)
        self.activate()


@register
class CogItem(ItemBase):
    """Cog（Cog.gd Exclusive）：onCombatStart 受影响（crafted 物，canAffect=
    isCrafted）>0 → giveBlock(自身 block 5×数量)+activate。onSold/fuse
    商店面剪。crafted 数据面=CSV recipes 产物近似（注记）。"""

    NAME = "Cog"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_crafted()

    def on_combat_start(self) -> None:
        num_affected = self.get_num_affected_items()
        if num_affected > 0:
            self.give_block(self.get_block() * num_affected)
            self.activate()


@register
class LeafBadgeItem(ItemBase):
    """Leaf Badge（LeafBadge.gd）：受影响（canDamage）存在时连角色 lucky
    变化 → 各受影响物 crit chance += amount*chance(2%)；周期 cd=2.2 →
    giveLucky(1)+activate。onAdd/onRemoveInventory（ItemBook 职业面）剪。"""

    NAME = "Leaf Badge"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        if self.get_affected_items():
            lucky_sig = self.character().buffs[EventType.Lucky].signal_name
            self.connect_for_combat(self.character(), lucky_sig,
                                    "_on_lucky_changed")

    def _on_lucky_changed(self, amount, _event) -> None:
        change = amount * self.get_chance()
        for item in self.get_affected_items():
            item.change_crit_chance_percent(change)

    def do_cooldown_effect(self) -> None:
        self.give_lucky(1)
        self.activate()


# Ranger Collar 族基类共享常量（RangerCollar.gd:4 acornAceDescriptor）
ACORN_ACE_NAME = "Acorn Ace"


class RangerCollarItem(ItemBase):
    """Ranger Collar 基类（RangerCollar.gd:1-13；Acorn/Magic/Holy/Vampiric
    Collar extends）：prepare() 先取受影响名单，再按**己方库存 Acorn Ace
    数量**逐件 changeStaminaFactor(numAces × −acornAce.stamina 10)（每
    Ace 使受影响物耐力消耗 −10%；descriptor.getP 基值，不做参数修正），
    最后走基类 prepare（=super.prepare → onPrepare）。"""

    def prepare(self) -> None:
        aces = [it for it in self.character().items
                if it.get_name() == ACORN_ACE_NAME]
        if aces:
            ace_stamina = aces[0].spec.desc_named.get("stamina", 0.0)
            reduction = -len(aces) * ace_stamina
            for item in self.get_affected_items():
                item.change_stamina_factor(reduction)
        super().prepare()


@register
class AcornCollarItem(RangerCollarItem):
    """Acorn Collar（AcornCollar.gd extends RangerCollar）：受影响
    （canDamage）存在时连角色 lucky → 各受影响物 crit chance
    += amount*chance(5%)；Acorn Ace 耐力减免链在基类 prepare。"""

    NAME = "Acorn Collar"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        if self.get_affected_items():
            lucky_sig = self.character().buffs[EventType.Lucky].signal_name
            self.connect_for_combat(self.character(), lucky_sig,
                                    "_on_lucky_changed")

    def _on_lucky_changed(self, amount, _event) -> None:
        change = amount * self.get_chance()
        for item in self.get_affected_items():
            item.change_crit_chance_percent(change)


@register
class TwineBadgeItem(ItemBase):
    """Twine Badge（TwineBadge.gd）：onPrepare 受影响（crafted 且
    （hasCooldown 或 gainsBuffs））物 +speed(speed 20/100) +
    全 buff 增益放大几率 +chance(20%)。onAdd/onRemoveInventory 剪。"""

    NAME = "Twine Badge"

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_crafted() and (
            item.has_cooldown() or item.gains_buffs())

    def on_prepare(self) -> None:
        bonus_speed = self.get_p_m("speed") / 100.0
        for item in self.get_affected_items():
            item.add_speed(bonus_speed)
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())


@register
class StarOfCourageItem(ItemBase):
    """Star of Courage（StarofCourage.gd）：onPrepare 全己方武器
    changeStaminaFactor(-5)（耐力消耗 -5%；全棋盘非星位）。uniques p1
    合成面不消费。"""

    NAME = "Star of Courage"

    def on_prepare(self) -> None:
        reduction = -self.get_p_m("stamina")
        for item in self.ctx._all_items:
            if item.owner_character is not self.owner_character:
                continue
            if item.is_weapon():
                item.change_stamina_factor(reduction)


@register
class LuckyCatItem(ItemBase):
    """Lucky Cat（LuckyCat.gd）：onPrepare 受影响价值计数（canAffect 全收；
    真机 nocache 几何受影响区 v0=受影响名单）→ gold>gold1(20) 角色
    crit resistance +chance(15%)；>gold2(40) 再全体己方 Godly 且
    hasCooldown 物 +speed(speed 15/100)。销售面见 sim/shop.py。"""

    NAME = "Lucky Cat"

    def can_affect(self, item: ItemBase) -> bool:  # noqa: ARG002
        return True

    def _affected_gold_value(self) -> float:
        return sum(it.get_price() for it in self.get_affected_items())

    def on_prepare(self) -> None:
        gold = self._affected_gold_value()
        if gold > self.get_p_m("gold1"):
            guard(self, "crit_res", self.character().change_crit_resistance, self.get_chance())
            if gold > self.get_p_m("gold2"):
                bonus_speed = self.get_p_m("speed") / 100.0
                for item in self.ctx._all_items:
                    if item.owner_character is not self.owner_character:
                        continue
                    if item.spec.rarity == "Godly" and item.has_cooldown() and not off(self, "godly_speed"):
                        guard(self, "godly_speed", item.add_speed, bonus_speed)


@register
class OilLampItem(ItemBase):
    """Oil Lamp（OilLamp.gd）：onCombatStart giveHeat(heat 2)+activate；
    周期 cd=3.4 → 受影响（canBeEmpowered）物 addBonusDamage(dam 1)+
    addAccuracy(accuracy 5)+activate。"""

    NAME = "Oil Lamp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_combat_start(self) -> None:
        self.give_heat(self.get_p_m("heat"))
        self.activate()

    def do_cooldown_effect(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(self.get_p_m("dam"))
            item.add_accuracy(self.get_p_m("accuracy"))
        self.activate()


@register
class BoxOfRichesItem(ItemBase):
    """Box of Riches（BoxofRiches.gd）：onShopEntered（宝石生成）/gate 融合
    面全在商店——战斗结算零 hook，注册=覆盖计数即等效。"""

    NAME = "Box of Riches"


@register
class RecombobulatorItem(ItemBase):
    """Unstable Recombobulator（Recombobulator.gd，stable=false）：

    - 战斗面：周期 cd=4 → giveRandomBuffs(1)+cleanseRandomDebuffs(1)+
      activate；
    - 合成面（Recombobulator.gd:14-15/31-35/37-72）：canAffect=非背包类物品且可
      开新配方；星环 bond 由 crafting 星格步建立（Item.gd:6522-6541），
      onFusingFinished 池生成见 `recombobulator_generate`（unstable 含
      自身价且熔后自毁）。"""

    NAME = "Unstable Recombobulator"
    STABLE = False

    def can_affect(self, item: ItemBase) -> bool:
        """canAffect（Recombobulator.gd:14-15）：not isBag and
        (canStartNewRecipe or bondedBaseItem==self)——合成面（bonded）由
        crafting.BoardItem 侧承担，此处只留非背包类物品判据。"""
        return not item.is_bag()

    def do_cooldown_effect(self) -> None:
        self.give_random_buffs(1)
        self.cleanse_random_debuffs(1)
        self.activate()


@register
class StableRecombobulatorItem(RecombobulatorItem):
    """Stable Recombobulator（同 Recombobulator.gd，stable=true）：
    cd=2.5 战斗面同 unstable；合成面 stable 过滤器（Crafted|Gated|
    OtherClasses|AnyRarity）且熔后保留自身（activate 而非自毁）。"""

    NAME = "Stable Recombobulator"
    STABLE = True

    def do_cooldown_effect(self) -> None:
        self.give_random_buffs(1)
        self.cleanse_random_debuffs(1)
        self.activate()


# ======================================================================
# P1-3 B2 武器覆写面 9 种（S5.152 P1-3；825/历史-设计/sim-spec-legacy-20260908.md §11.3 序 3；decrypted
# Items/{WoodenSword,Broom,HolySpear,Crossblades,DeathScythe,HeroLongsword,
# HeroSword}.gd + Exclusive/SerpentStaff.gd；Shortbow 直挂 Weapon.gd）
# 受影响=星位几何邻居（M4 spec.affected 名单）→ can_affect 过滤。
# 微类（Wooden Sword/Shortbow）=显式化注册；覆写类=attack/钩子直译。
# ======================================================================


@register
class WoodenSwordItem(Weapon):
    """Wooden Sword（WoodenSword.gd extends Item：doCooldownEffect=
    useStamina→dealDamage→activate == sim Weapon 基类同构）——
    注册微类零覆写（显式化）。"""

    NAME = "Wooden Sword"


@register
class ShortbowItem(Weapon):
    """Shortbow（tscn 直挂 Items/Weapon.gd）：零覆写微类（显式化）。"""

    NAME = "Shortbow"


@register
class BroomItem(Weapon):
    """Broom（Broom.gd）：onPrepare 连 character_attacked（本角色出手
    settle）——未命中（hasHit false）→ addBonusDamage(p1=2 每 miss)+
    积累；attack 覆写先父类攻击再 reduce 积累（removable False——
    本击后清）。命中且 rollChance(33%) → inflictBlind(1)。"""

    NAME = "Broom"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.broom_bonus_dam = 0
        self.bonus_dam_per_miss = int(self.get_p(0))
        self.has_dealt_damage_effect = True

    def on_prepare(self) -> None:
        self.broom_bonus_dam = 0
        self.ctx.event_bus.connect_event(
            self.character(), "character_attacked", self._on_attacked)

    def _on_attacked(self, damage_res) -> None:
        if not damage_res.has_hit():
            self.add_bonus_damage(self.bonus_dam_per_miss)
            self.broom_bonus_dam += self.bonus_dam_per_miss

    def attack(self, trigger_event=None):
        res = super().attack(trigger_event)
        if self.broom_bonus_dam != 0:
            self.reduce_bonus_damage(self.broom_bonus_dam, False)
            self.broom_bonus_dam = 0
        return res

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.inflict_blind(1, damage_res.event)


@register
class HolySpearItem(Weapon):
    """Holy Spear（HolySpear.gd，Godly）：受影响=Holy 物（canAffect=
    hasType Holy；affectsEmpty=true → sim v0 slots=受影响物数，空格
    剪）；onPrepare blockRemoval=p1 10×slots、cleanses=slots；命中
    （onPreDealDamage_late，block 结算前）→ removeBlock+cleanse 各
    slots 量；状态机：mana≥p2 10 且未无敌（isVulnerable=not
    invulnerable）→ makeInvulnerable(dur_invu 3s)+useMana+speed
    +p3/100（3s 后还原，Used 单发/场）。"""

    NAME = "Holy Spear"

    INACTIVE, ACTIVE, USED = 0, 1, 2

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_late_effect = True
        self.spear_state = self.INACTIVE

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        num_slots = len(self.get_affected_items())
        self.block_removal = int(self.get_p(0)) * num_slots
        self.cleanses = num_slots
        self.spear_state = self.INACTIVE
        mana_sig = self.character().buffs[EventType.Mana].signal_name
        self.ctx.event_bus.connect_event(
            self.character(), mana_sig, self._check_trigger)
        self.ctx.event_bus.connect_event(
            self.character(), "character_invulnerable_end",
            self._on_invul_ended)

    def on_pre_deal_damage_late(self, damage_res) -> None:
        if damage_res.has_hit():
            self.remove_block(self.block_removal, damage_res.event)
            self.cleanse_random_debuffs(self.cleanses, damage_res.event)

    def _check_trigger(self, _amount, trigger_event) -> None:
        ch = self.character()
        if (self.spear_state == self.INACTIVE and not ch.invulnerable
                and self.check_mana(self.get_p(1))):
            self.spear_state = self.ACTIVE
            dur = self.get_p_m("dur_invu")
            ch.make_invulnerable(dur, self, trigger_event)
            self.use_mana(self.get_p(1), trigger_event)
            self.buffed_speed = self.get_p(2) / 100.0
            self.add_speed(self.buffed_speed)
            self.ctx.register(dur, self._buff_ended)

    def _buff_ended(self) -> None:
        self.spear_state = self.USED
        self.reduce_speed(self.buffed_speed)

    def _on_invul_ended(self, event) -> None:
        self._check_trigger(0, event)


@register
class CrossbladesItem(Weapon):
    """Crossblades（Crossblades.gd，Godly，S5.208 补全）：onCombatStart 主
    受影响（canAffect=canBeEmpowered）物 addBonusDamage(p1=10)、次级受影响
    （canAffect_secondary=hasCooldown）物 addSpeed(p2/100)；命中
    （onPreDealDamage_early）→ 自身 addBonusDamage(p3)+addSpeed(p4/100)。
    getCraftingOffset 合成面剪。"""

    NAME = "Crossblades"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.has_pre_deal_damage_early_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        """Crossblades.gd:6-7：hasCooldown。"""
        return item.has_cooldown()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(int(self.get_p(0)))
        for item in self.get_affected_items_secondary():
            item.add_speed(self.get_p(1) / 100.0)
        self.activate()

    def on_pre_deal_damage_early(self, damage_res) -> None:
        """Crossblades.gd:18-21：命中 → 自身 +P3 伤害/+P4% 速度。"""
        if damage_res.has_hit():
            self.add_bonus_damage(int(self.get_p(2)))
            self.add_speed(self.get_p(3) / 100.0)


@register
class DeathScytheItem(Weapon):
    """Death Scythe（DeathScythe.gd，Legendary）：受影响（gainsStack
    Poison）物 giveBuffPower(Poison,1)；对手毒 stacks ≥ p1 25（一次
    门控，onPrepare 重置）→ crit chance +chance 65%。"""

    NAME = "Death Scythe"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Poison")

    def on_prepare(self) -> None:
        self.crit_bonus_active = False
        poison_sig = self.opponent().buffs[EventType.Poison].signal_name
        self.ctx.event_bus.connect_event(
            self.opponent(), poison_sig, self._on_poison_changed)
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Poison, 1)

    def _on_poison_changed(self, _amount, _event) -> None:
        if (not self.crit_bonus_active
                and self.opponent().get_poison() >= int(self.get_p(0))):
            self.crit_bonus_active = True
            self.change_crit_chance_percent(self.get_chance())


@register
class HeroLongswordItem(Weapon):
    """Hero Longsword（HeroLongsword.gd，Legendary）：onCombatStart
    受影响（canBeEmpowered）物 addBonusDamage(p1=3)+activate。
    getCraftingOffset 合成面剪。"""

    NAME = "Hero Longsword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(int(self.get_p(0)))
        self.activate()


@register
class HeroSwordItem(Weapon):
    """Hero Sword（HeroSword.gd，Epic）：同 Hero Longsword（dam p1=1；
    activate 表现参差剪）。"""

    NAME = "Hero Sword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(int(self.get_p(0)))
        self.activate()


@register
class SerpentStaffItem(Weapon):
    """Serpent Staff（SerpentStaff.gd，Legendary）：onPrepare 对手毒
    resist chance -chance 40；命中前 tryUseMana(p1=4) 成功 → 本击
    +dam(p2=2) 并记录；命中（有记录）→ damage 累计每
    damforpoison(p4=4) → inflictPoison（余数保留）；poison/p5 数据面
    源码未用。"""

    NAME = "Serpent Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.has_dealt_damage_effect = True

    def on_prepare(self) -> None:
        self.mana_use_events = []
        self.damage_acc = 0
        self.opponent().change_resist_chance(EventType.Poison,
                                             -self.get_chance())

    def on_pre_deal_damage_early(self, damage_res) -> None:
        event = self.try_use_mana(self.get_p_m("mana"), damage_res.event)
        if event is not None:
            self.add_bonus_damage(self.get_p_m("dam"))
            self.mana_use_events.append(event)

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.mana_use_events:
            # damageAcc 未注类型（SerpentStaff.gd:8）→ 浮点累积不截断；
            # curPoison=damageAcc/damageForPoison 为浮点除法
            self.damage_acc += damage_res.damage
            divisor = int(self.get_p_m("damforpoison"))
            cur_poison = self.damage_acc / divisor
            if cur_poison > 0:
                self.damage_acc %= divisor
                self.inflict_poison(cur_poison, damage_res.event)
            self.mana_use_events.pop()


# ======================================================================
# P1-4 B10 经济/杂件 2 种（S5.152 P1-4；825/历史-设计/sim-spec-legacy-20260908.md §11.3 序 4；decrypted
# Items/{Piggybank,BagofStones}.gd）。受影响=星位几何邻居（M4
# spec.affected 名单）+ can_affect 过滤。完成即 m5p2 193/237 = 81.4%
# ≥80% 验收线。
# ======================================================================


@register
class PiggybankItem(StartOfBattleItem):
    """Piggybank（Piggybank.gd）：onCombatStart giveMaxHealth(p2
    maxhealth 2 × 受影响数)+consume()；canAffect=受影响物
    hasStartofBattle（has_method("onCombatStart") ↔ sim
    _has_on_combat_start）。商店面（onShopEntered giveGold(p1 1)+
    explodeRandomly）与 Pinata/合成 explode 面剪（非战斗）。"""

    NAME = "Piggybank"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_start_of_battle()

    def apply_start_of_battle(self) -> None:
        self.give_max_health(self.get_p_m("maxhealth")
                             * len(self.get_affected_items()))
        self.consume()


@register
class StoneItem(Weapon):
    """Stone（Items/Stone.gd 全 35 行直译）：弹药=1/场——doCooldownEffect
    `if ammunition>=1 and useStamina()==Sufficient: ammunition-=1;
    res=dealDamage(); if ammunition==0: onAfterEffectFinished(false)
    （=deactivateCooldown）+consume(res) else activate(res)`；命中链
    onPreDealDamage_late→preHit()→removeBlock(getP1()=4)，调用点=Character
    .gd:591-596（**无 hasHit 门控**，miss 也卸 block）。combatEnd 复位 1
    （Stone.gd:20-23）；setBagOfStones→9000（Stone.gd:14-15，Bag of
    Stones onPrepare 调用）。真机实证（S5.197）：无 Bag 每石恒 1 激活/场，
    有 Bag 时 1 石 2–16 次——弹药语义即此。"""

    NAME = "Stone"

    AMMO_DEFAULT = 1
    AMMO_BAG = 9000

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.ammunition = self.AMMO_DEFAULT
        self.has_pre_deal_damage_late_effect = True

    def set_bag_of_stones(self) -> None:
        """Stone.setBagOfStones（Stone.gd:14-15）：ammunition=9000。"""
        self.ammunition = self.AMMO_BAG

    def on_combat_end(self) -> None:
        """Stone.combatEnd（Stone.gd:20-23）：ammunition=1。"""
        self.ammunition = self.AMMO_DEFAULT

    def do_cooldown_effect(self) -> None:
        """Stone.doCooldownEffect（Stone.gd:25-35）。"""
        if self.ammunition >= 1 and self.use_stamina() == 0:
            self.ammunition -= 1
            res = self.deal_damage()
            if self.ammunition == 0:
                self.deactivate_cooldown()  # onAfterEffectFinished(false)
                self.consume(res)
            else:
                self.activate(res)

    def on_pre_deal_damage_late(self, damage_res) -> None:
        """Stone.onPreDealDamage_late（Stone.gd:18-20）：preHit()。"""
        self.pre_hit()

    def pre_hit(self) -> None:
        """Stone.preHit（Stone.gd:23-24）：removeBlock(getP1())。"""
        self.remove_block(self.get_p(0))


@register
class ArtifactStoneColdItem(StoneItem):
    """Artifact Stone Cold（Exclusive/ArtifactStoneCold.gd，extends
    Stone）：canAffect=canBeEmpowered；onPrepare 连受影武器 attacked→
    onAffectedWeaponAttacked（hasHit→inflictCold(getP2())+miniActivate）；
    preHit→inflictCold(getP1())。弹药面同 Stone（1/场，Bag 可拉 9000）。"""

    NAME = "Artifact Stone Cold"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        for weapon in self.get_affected_items():
            self.connect_for_combat(weapon, "attacked",
                                    "_on_affected_weapon_attacked")

    def _on_affected_weapon_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            self.inflict_cold(self.get_p(1))
            self.mini_activate()

    def pre_hit(self) -> None:
        self.inflict_cold(self.get_p(0))


@register
class BagOfStonesItem(ItemBase):
    """Bag of Stones（BagofStones.gd）：onPrepare 受影响（canAffect=
    hasTag(Stone)）物 setBagOfStones()（真机 Stone.gd:14 →
    ammunition=9000 无限弹药）。canActivate=no 非武器；星位几何
    （getAffectedCellsAfterRotate_primary=上行一行）→ M4 动态 affected
    格（board_parse.
    dynamic_affected_offsets）合并入 stars；Stone 族弹药已实装（StoneItem）。
    Artifact Stone Heat/Death 未注册（Heat 需 character_heat_changed 信号、
    Death 需 fatigue 链——sim 缺，r1–3 无出现）。"""

    NAME = "Bag of Stones"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_tag("Stone")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.set_bag_of_stones()


# ======================================================================
# P1-5 B3 火/燃烧链 2 种（S5.152 P1-5；vanilla Items/Exclusive/
# {Flame,FirePit}.gd——Fire Pit type=Bag 容纳/关联 Flame（extraTypes=
# Fire），火链面=Flame giveHeat(1)（角色 Heat 堆，Item.gd:3743-3744 冷却
# 速度 +2%/堆）+ Fire Pit onPreCombatStart 背包类物品内 Fire 数×p1 maxhealth。
# ======================================================================


@register
class FlameItem(StartOfBattleItem):
    """Flame（Exclusive/Flame.gd）：onCombatStart giveHeat(1)+consume()
    ——给己方角色 1 Heat 堆（giveHeat → giveStacks(character(),Heat,1)，
    Item.gd:5091；Heat 效果=冷却速度 mods（Item.gd:3743-3744 getStackSpeed
    Mods=(heat-cold)*0.02），sim buff.py Heat stack 面现成）。csv
    gain=Heat 词与 giveHeat 一致。Accessory 无 cd/damage。"""

    NAME = "Flame"

    def apply_start_of_battle(self) -> None:
        self.give_heat(1)
        self.consume()


@register
class FirePitItem(BagFamilyItem):
    """Fire Pit（Exclusive/FirePit.gd，type=Bag Unique）：onPreCombatStart
    giveMaxHealth(p1 5:maxhealth × 背包类物品内 Fire 型物数)——temporary 面
    （Item.gd:4219）+ activate()（Bag 激活=动画/音效，Item.gd:4670
    isBag 跳过 event——剪）。canApplyEffect=toItem.hasType(Type.Fire)
    （csv type/extraTypes 词 ↔ sim has_item_type）；onShopEntered 花 1
    金币产 Flame（商店面剪）；getBagMultiplicity=UI 多重性面剪。
    火链输出=Heat 堆（Item.giveHeat/useHeat，item.py:1347/1354）；
    消耗 Heat 的火武器/法物件已实装（本文件 use_heat 12 处：Phoenix
    4030 / ChargeSplitter 7368 / Molten 系 7791/8255/16777/17843 /
    Bazooka 17951 / Staff of Fire 18521 等）。"""

    NAME = "Fire Pit"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def on_pre_combat_start(self) -> None:
        n = len(self.get_scaled_affected_inside())
        if n > 0:
            self.give_max_health(self.get_p_m("maxhealth") * n)


# ======================================================================
# P1-6 Chili Pepper Food heal 族（S5.152 P1-6；decrypted
# Items/Exclusive/ChiliPepper.gd + Food.gd——cd 周期 heal/heat 面；
# m5g-288~416 收敛验证批）。
# ======================================================================


@register
class ChiliPepperItem(FoodFamilyItem):
    """Chili Pepper（Exclusive/ChiliPepper.gd，Food 族）：cd 4.5 周期
    giveHeat(p1=1:heat)+heal(named heal=5)+（heat≥p3=10:heatt →
    cleanseRandomDebuffs(1)）+activate。Food 面（Food.gd）：canAffect=
    星格命中（hasType(Food) 且异型）；prepare 加速网=FoodFamilyItem 模板。
    真机参数按位置取（getP1/getP3），csv p1..p3 带名同值。"""

    NAME = "Chili Pepper"

    def apply_periodic_effect(self) -> None:
        self.give_heat(self.get_p(0))
        self.heal()
        if self.character().get_heat() >= self.get_p(2):
            self.cleanse_random_debuffs(1)


# ======================================================================
# B4 socket 宝石族（S5.160；vanilla Items/Gems/{Gem,Emerald,Ruby,
# Sapphire,LumpofCoal}.gd + Item.gd socket 面）
# ======================================================================
class GemFamilyItem(ItemBase):
    """宝石族模板（Items/Gems/Gem.gd 战斗面直译子集；S5.160 B4）。

    模式（Gem.gd getGemMode:60-75）：socket 宿主 isWeapon → 'weapon'；
    socket 宿主非武器 → 'armor'；无 socket 且 placed（棋盘平铺=装配表
    直接成员）→ 'inventory'。

    - inventory 模式：cd 周期触发 do_cooldown_effect（Gem.gd:235-240
      hasCooldown 覆写：Inventory/Inactive 回退 Item.hasCooldown）→ 效果
      后 consume（Gem 各文件 doCooldownEffect 尾 onAfterEffectFinished
      （Item.gd:5314-5319：deactivateCooldown+consume）语义=**单次触发
      后停 cd**，非周期物品 activate 语义——Ruby/Emerald/Sapphire/Coal
      全部单次型）；
    - weapon/armor 模式：宿主三 pass 递归（Item.gd:3351 gem.prepare /
      3396 gem.combatStart）→ on_prepare / combat_start dispatch
      （Gem.gd:257-282：prepareWeapon→connectForCombat 宿主信号，
      prepareArmor→character 静态面，combatStartArmor→combat 开始面）。

    数值面=CSV desc_params/desc_named（catalog 解析，get_p/get_p_m 消费）；
    gem_power=1.0（Gem.gd:90-96 getGemPower=max(0,power)；外部
    changeGemPower 源=Exclusive rune 面 v1 剪）。socket 宝石不入
    all_items/character.items（Gem.gd addToSocket reparent 宿主子级语义
    ——不参与战斗序/受影响物名单；Inventory.getItems 面不 double-count）。
    """

    gem_power = 1.0

    def __init__(self, ctx: GameContext, spec: ItemSpec,
                 owner: Character, host: ItemBase | None = None) -> None:
        super().__init__(ctx, spec, owner)
        if host is not None:
            if owner.items and owner.items[-1] is self:
                owner.items.pop()
            host.socket_gems.append(self)  # Gem.gd addToSocket 宿主子级
        self.host = host

    def is_gem(self) -> bool:
        return True

    def gem_mode(self) -> str:
        """Gem.gd getGemMode（60-75）：socket → Weapon/Armor（宿主武器判）；
        平铺（placed）→ Inventory。"""
        if self.host is None:
            return "inventory"
        return "weapon" if self.host.spec.types else "armor"

    def has_cooldown(self) -> bool:
        """Gem.gd hasCooldown 覆写（235-240）：Weapon/Armor 模式无独立 cd
        （宿主触发面）；Inventory/Inactive 回退 Item.hasCooldown。"""
        if self.host is not None:
            return False
        return super().has_cooldown()

    def can_modify_chance(self) -> bool:
        """canModifyChance 覆写（Gem.gd:376-377）恒 false；TigerRune.gd:
        11-12 再覆写 true。"""
        return False

    def get_gem_power(self) -> float:
        """Gem.gd getGemPower（90-96）=max(0, gem_power)。"""
        return max(0.0, self.gem_power)

    def change_gem_power(self, amount: float) -> None:
        """changeGemPower（Gem.gd:88-89）：gem_power+=amount（King Goobert
        prepare 给宿主 socket 宝石 +gempower/100）。"""
        self.gem_power += amount

    # ------------------------------------------------------ 模式 dispatch
    def on_prepare(self) -> None:
        """Gem.gd onPrepare（257-266）：mode dispatch prepare*。"""
        mode = self.gem_mode()
        if mode == "weapon":
            self.prepare_weapon()
        elif mode == "armor":
            self.prepare_armor()
        else:
            self.prepare_inventory()

    def prepare_inventory(self) -> None:
        pass

    def prepare_weapon(self) -> None:
        pass

    def prepare_armor(self) -> None:
        pass

    def combat_start(self) -> None:
        """Gem.gd combatStart（268-282）：父 combatStart（宝石无
        onCombatStart → 空）+ mode dispatch combatStart*。"""
        super().combat_start()
        mode = self.gem_mode()
        if mode == "weapon":
            self.combat_start_weapon()
        elif mode == "armor":
            self.combat_start_armor()
        else:
            self.combat_start_inventory()

    def combat_start_inventory(self) -> None:
        pass

    def combat_end(self) -> None:
        """Gem.combatEnd（Gem.gd:334-342）：super + mode dispatch combatEnd*。"""
        super().combat_end()
        mode = self.gem_mode()
        if mode == "weapon":
            self.combat_end_weapon()
        elif mode == "armor":
            self.combat_end_armor()
        else:
            self.combat_end_inventory()

    def combat_end_inventory(self) -> None:
        pass

    def combat_end_weapon(self) -> None:
        pass

    def combat_end_armor(self) -> None:
        pass

    def combat_start_weapon(self) -> None:
        pass

    def combat_start_armor(self) -> None:
        pass

    def can_affect(self, item: ItemBase) -> bool:
        return False  # 宝石非星位受影响物源面（v0 无 gem 外溢 affected）

    def mini_activate(self) -> None:
        """Gem.miniActivate（Gem.gd:280-283）=表现动画 → no-op（同基类）。"""
        return None


class _RubyGemMixin:
    """Ruby 模板（Ruby.gd 全效果面直译）。"""

    def do_cooldown_effect(self) -> None:
        """Ruby.gd doCooldownEffect：stealLife(p3, p4/100) → onAfterEffect
        Finished（单次）。p3=flatsteal 4、p4=lifesteal_factor 150%。"""
        self.steal_life(self.get_p(2),
                        self.get_p_m("lifesteal_factor") / 100.0)
        self.deactivate_cooldown()  # onAfterEffectFinished（Item.gd:5314-5319）首步
        self.consume()

    def prepare_weapon(self) -> None:
        """Ruby.gd prepareWeapon：宿主 attacked → onAttack。"""
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        """Ruby.gd onAttack：命中 → heal(ceil(dmg*lifesteal_weapon/100))。"""
        if damage_res.has_hit():
            amount = math.ceil(
                damage_res.damage
                * self.get_p_m("lifesteal_weapon") / 100.0)
            if amount > 0:
                self.heal(float(amount), damage_res.event)
            self.mini_activate()

    def prepare_armor(self) -> None:
        """Ruby.gd prepareArmor：healing efficiency +power*p2/100（p2 10
        → +0.1）。"""
        self.character().add_healing_efficiency(
            self.get_gem_power() * self.get_p(1) / 100.0)


@register
class ChippedRubyItem(_RubyGemMixin, GemFamilyItem):
    """Chipped Ruby（Items/Gems/Ruby.gd 参数变体，覆盖表行 10：86）。
    csv：cd=5、p1=7:lifesteal_weapon、p2=10:healamp、p3=4:flatsteal、
    p4=150:lifesteal_factor、tags=Lifesteal。"""

    NAME = "Chipped Ruby"


class _EmeraldGemMixin:
    """Emerald 模板（Emerald.gd 全效果面直译）。"""

    def do_cooldown_effect(self) -> None:
        """Emerald.gd doCooldownEffect：giveRegeneration(p3) →
        onAfterEffectFinished（单次）。p3=regen 1。"""
        self.give_regeneration(self.get_p(2))
        self.deactivate_cooldown()  # onAfterEffectFinished（Item.gd:5314-5319）首步
        self.consume()

    def prepare_weapon(self) -> None:
        """Emerald.gd prepareWeapon：宿主 attacked → onAttack。"""
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        """Emerald.gd onAttack：命中 rollChance（csv chance=35/50）→
        inflictPoison(p1)。"""
        if damage_res.has_hit() and self.roll_chance():
            self.inflict_poison(self.get_p(0), damage_res.event)
            self.mini_activate()

    def prepare_armor(self) -> None:
        """Emerald.gd prepareArmor：Poison resist chance +power*p2
        （p2=resist 10）。"""
        self.character().change_resist_chance(
            EventType.Poison, self.get_gem_power() * self.get_p(1))


@register
class ChippedEmeraldItem(_EmeraldGemMixin, GemFamilyItem):
    """Chipped Emerald（Emerald.gd 参数变体，覆盖表行 10：101）。
    csv：cd=3、chance=35、p1=1:poisononhit、p2=10:resist、p3=1:regen、
    gain=Regeneration。"""

    NAME = "Chipped Emerald"


@register
class FlawedEmeraldItem(_EmeraldGemMixin, GemFamilyItem):
    """Flawed Emerald（Emerald.gd 参数变体，覆盖表行 10：102）。
    csv：cd=4、chance=50、p1=1:poisononhit、p2=15:resist、p3=2:regen。"""

    NAME = "Flawed Emerald"


class _SapphireGemMixin:
    """Sapphire 模板（Sapphire.gd 全效果面直译）。"""

    def __init__(self, ctx, spec, owner, host=None) -> None:
        super().__init__(ctx, spec, owner, host=host)
        self.spectral = False
        self.mana_counter = 0.0

    def do_cooldown_effect(self) -> None:
        """Sapphire.gd doCooldownEffect：inflictCold(p5) →
        onAfterEffectFinished（单次）。p5=cold 2。"""
        self.inflict_cold(self.get_p(4))
        self.deactivate_cooldown()  # onAfterEffectFinished（Item.gd:5314-5319）首步
        self.consume()

    def prepare_weapon(self) -> None:
        """Sapphire.gd prepareWeapon：spectral 复位；宿主 pre_deal_damage
        _late → preAttack、attacked → onAttack。"""
        self.spectral = False
        self.connect_for_combat(self.host, "pre_deal_damage_late",
                                "pre_attack")
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def pre_attack(self, damage_res) -> None:
        """Sapphire.gd preAttack：rollChance（csv chance=15）→ spectral
        （damageSource.makeSpectral）。"""
        self.spectral = self.roll_chance()
        if self.spectral:
            damage_res.damage_source.make_spectral()

    def on_attack(self, damage_res) -> None:
        """Sapphire.gd onAttack：spectral 且命中 → giveMana(p1) +
        inflictCold(p4)。"""
        if self.spectral and damage_res.has_hit():
            self.give_mana(self.get_p(0), damage_res.event)
            self.inflict_cold(self.get_p(3), damage_res.event)
   


    def prepare_armor(self) -> None:
        """Sapphire.gd prepareArmor：mana 累计 → block（character_mana
        _changed 事件；manaNeeded=p2 5；每满一段 block=rel*p3=rel*2）。"""
        self.mana_counter = 0.0
        mana_buff = self.character().buffs[EventType.Mana]
        self.connect_for_combat(self.character(), mana_buff.signal_name,
                                "on_mana_changed")

    def on_mana_changed(self, amount, event) -> None:
        if amount > 0:
            mana_needed = int(self.get_p(1))
            self.mana_counter += amount
            rel_mana = self.mana_counter / mana_needed
            block = rel_mana * self.get_p(2)
            self.mana_counter %= mana_needed
            if block > 0:
                self.give_block(self.get_gem_power() * block, True, event)


@register
class ChippedSapphireItem(_SapphireGemMixin, GemFamilyItem):
    """Chipped Sapphire（Sapphire.gd 参数变体，覆盖表行 10：91）。
    csv：cd=4.5、chance=15、p1=1:manaonhit、p2=5:manaforblock、
    p3=2:block、p4=1:coldonhit、p5=2:cold、gain=Cold。"""

    NAME = "Chipped Sapphire"


class _LumpOfCoalMixin:
    """Lump of Coal 模板（LumpofCoal.gd 全效果面直译）。"""

    def can_block(self) -> bool:
        """LumpofCoal.gd canBlock()=false（csv block=8 仅 armor mode
        combatStart 面消费，LumpofCoal.gd combatStartArmor）。"""
        return False

    def do_cooldown_effect(self) -> None:
        """LumpofCoal.gd doCooldownEffect：giveRandomBuffs(1)+
        inflictRandomDebuffs(1) → onAfterEffectFinished（单次）。"""
        self.give_random_buffs(1)
        self.inflict_random_debuffs(1)
        self.deactivate_cooldown()  # onAfterEffectFinished（Item.gd:5314-5319）首步
        self.consume()

    def prepare_weapon(self) -> None:
        """LumpofCoal.gd prepareWeapon：宿主 pre_deal_damage_early →
        preAttack。"""
        self.connect_for_combat(self.host, "pre_deal_damage_early",
                                "pre_attack")

    def pre_attack(self, damage_res) -> None:
        """LumpofCoal.gd preAttack：命中 rollChance（csv chance=70）→
        damage += p1（1）。p1 是 float（getP→float）⇒ 写入 `damage:int`
        字段时向零截断（S5.650）。"""
        if damage_res.has_hit() and self.roll_chance():
            damage_res.damage = gd_int(damage_res.damage + self.get_p(0))
            self.mini_activate()

    def prepare_armor(self) -> None:
        """LumpofCoal.gd prepareArmor：debuff resist stacks +round(power)。"""
        self.character().change_debuff_resist_stacks(
            int(round(self.get_gem_power())))

    def combat_start_armor(self) -> None:
        """LumpofCoal.gd combatStartArmor：giveBlock(round(power*block))
        （csv block=8 → combat 开始 8 block）。"""
        self.give_block(float(round(
            self.get_gem_power() * self.get_block())))


@register
class LumpOfCoalItem(_LumpOfCoalMixin, GemFamilyItem):
    """Lump of Coal（覆盖表行 10：191）。csv：cd=3、chance=70、block=8、
    p1=1、gain=Buff,Debuff。"""

    NAME = "Lump of Coal"

# ============================================================================
# Part 8：15+ 补族批（S5.162；vanilla Items/{Crown,CustomerCard,Fanfare,
# RubyEgg}.gd + Items/Exclusive/{Toad,PoisonFrog,Snake,StoneGloves,StoneBadge,
# ManaMastery,SmithingForDummies,DivinePotion,AmuletofFortune}.gd 直译）。
# 受影响=星位几何邻居（M4 spec.affected）→ can_affect 过滤（同 P1-2b
# 纪律）。本批注册=246~175 收敛（B5 卡片/B6 技能/B8 宠物/B9 头饰护甲/
# B11 药水 12 种 + Amulet of Fortune 单次校准）。
# ============================================================================


class BuffThresholdPetFamilyItem(ItemBase):
    """宠物阈值族模板（Toad/PoisonFrog 同构子集）：connectToCharacterBuffs=
    连己方 getBuffs（Game.gd:4934-4936=Lucky..Heat 7 型）signal；onBuffs
    Changed（Event.getOrigin ∈ 受影响字典——星命中 ∩ canAffect(gainsBuffs
    /usesBuffs)，源码 Toad.gd:18-19/PoisonFrog.gd:17-18）→ 累积 gained/
    used 计数；ticks=累计/threshold（源码 Godot 浮点除，任意正量即触发），
    触发子类 hook 后累计 %= threshold（余数保留继续累）。"""

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.gained_acc = 0.0
        self.used_acc = 0.0
        self._affected_dict: dict = {}

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_buffs() or item.uses_buffs()

    def on_prepare(self) -> None:
        self.gained_acc = 0.0
        self.used_acc = 0.0
        self._affected_dict = {it: True
                               for it in self.get_affected_items()}
        for bt in range(EventType.Lucky, EventType.Heat + 1):
            sig = self.character().buffs[bt].signal_name
            self.connect_for_combat(self.character(), sig,
                                    "_on_buffs_changed")

    def _on_buffs_changed(self, amount, event) -> None:
        origin = event.origin
        if origin not in self._affected_dict:
            return
        if amount > 0:
            self.gained_acc += amount
            ticks = self.gained_acc / self.get_p_m("gained")
            if ticks > 0:
                self.on_gain_threshold(ticks, event)
                self.gained_acc %= self.get_p_m("gained")
        else:
            self.used_acc += int(abs(amount))
            ticks = self.used_acc / self.get_p_m("used")
            if ticks > 0:
                self.on_use_threshold(ticks, event)
                self.used_acc %= self.get_p_m("used")

    def on_gain_threshold(self, ticks: float, event) -> None:
        pass

    def on_use_threshold(self, ticks: float, event) -> None:
        pass


@register
class ToadItem(BuffThresholdPetFamilyItem):
    """Toad（Exclusive/Toad.gd，Pet Epic cd=3.8）：cd 周期 doCooldownEffect
    （Toad.gd:48-51）giveLucky(luck2)+giveMana(mana2)+activate（S5.171 补：
    此前误作“无覆写空转”）；阈值输出（Toad.gd:30-38）=gained 阈值（p1 10）
    到点 heal(trunc(ticks×heal 12))+mini；used 阈值（p3 10）到点
    giveLucky(trunc(ticks×luck 1))+giveMana(trunc(ticks×mana 1))+mini。
    csv：cd=3.8、p1=10:gained、p2=12:heal、p3=10:used、p4=1:luck、p5=1:
    mana、p6=1:luck2、p7=1:mana2。"""

    NAME = "Toad"

    def on_gain_threshold(self, ticks: float, event) -> None:
        self.heal(int(ticks * self.get_p_m("heal")), event)
        self.mini_activate()

    def on_use_threshold(self, ticks: float, event) -> None:
        self.give_lucky(int(ticks * self.get_p_m("luck")), event)
        self.give_mana(int(ticks * self.get_p_m("mana")), event)
        self.mini_activate()

    def do_cooldown_effect(self) -> None:
        """Toad.gd doCooldownEffect：luck2+mana2+activate（Activation 事件）。"""
        self.give_lucky(int(self.get_p_m("luck2")))
        self.give_mana(int(self.get_p_m("mana2")))
        self.activate()


@register
class PoisonFrogItem(BuffThresholdPetFamilyItem):
    """Poison Frog（Exclusive/PoisonFrog.gd，Pet Legendary cd=2.1）：
    threshold 面=PoisonFrog.gd:32-55——gained（p1 10）到点 heal()（默认
    命名 heal 12）+mini；used（p6 10）到点 inflictPoison(trunc(ticks×
    poison p3 2))+giveMana(trunc(ticks×mana p2 1))+mini；cd 周期
    doCooldownEffect（47-50）inflictPoison(poison2 p5 2)+giveMana(mana2
    p4 1)+activate。csv：cd=2.1、p1=10:gained、p2=1:mana、p3=2:poison、
    p4=1:mana2、p5=2:poison2、p6=10:used、p7=12:heal。"""

    NAME = "Poison Frog"

    def on_gain_threshold(self, ticks: float, event) -> None:
        self.heal()
        self.mini_activate()

    def on_use_threshold(self, ticks: float, event) -> None:
        self.inflict_poison(int(ticks * self.get_p_m("poison")), event)
        self.give_mana(int(ticks * self.get_p_m("mana")), event)
        self.mini_activate()

    def do_cooldown_effect(self) -> None:
        self.inflict_poison(int(self.get_p_m("poison2")))
        self.give_mana(int(self.get_p_m("mana2")))
        self.activate()


@register
class SnakeItem(ItemBase):
    """Snake（Exclusive/Snake.gd，Pet Unique cd=2.2）：onCombatStart
    受影响 pet 数（canAffect=hasType Pet）→ giveLucky(数×luck p1 4)+
    giveMaxHealth(数×maxhealth p3 38)+activate；onLuckyChanged（己方
    Lucky 型变化）→ 对手 Poison 净化保护 chance += amount×chance(4)
    （Snake.gd:28-30；cleansed 保护 % 面）；cd 周期 doCooldownEffect
    inflictPoison(poison p2 2)+activate。csv：cd=2.2、chance=4、
    p1=4:luck、p2=2:poison、p3=38:maxhealth。"""

    NAME = "Snake"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        lucky_sig = self.character().buffs[EventType.Lucky].signal_name
        self.connect_for_combat(self.character(), lucky_sig,
                                "_on_lucky_changed")

    def on_combat_start(self) -> None:
        n_pets = self.get_num_affected_items()
        self.give_lucky(n_pets * self.get_p_m("luck"))
        self.give_max_health(n_pets * self.get_p_m("maxhealth"))
        self.activate()

    def _on_lucky_changed(self, amount, event) -> None:
        protect = amount * self.get_chance()
        self.opponent().change_protection_chance(EventType.Poison,
                                                 protect)

    def do_cooldown_effect(self) -> None:
        self.inflict_poison(int(self.get_p_m("poison")))
        self.activate()


@register
class RubyEggItem(ItemBase):
    """Ruby Egg（RubyEgg.gd extends DragonEgg，Pet Fire）：onPreCombatStart
    giveReflectStacks(reflects p1 3)（debuff 反射层）；onCombatStart
    doCooldownEffect(false)——giveHeat(heat p3 4)+activate（无 cd 无反射
    重给）。孵化在商店面（DragonEggShopHook 5207：roundsToHatch → whelp；
    战斗内不孵）。
    csv：p1=3:reflect、p2=2:hatch、p3=4:heat、gain=Heat。"""

    NAME = "Ruby Egg"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_pre_combat_start(self) -> None:
        self.give_reflect_stacks(int(self.get_p(0)))

    def on_combat_start(self) -> None:
        self.give_heat(int(self.get_p(2)))
        self.activate()


@register
class CrownItem(ItemBase):
    """Crown（Crown.gd，Helmet Godly cd=2.4）：doCooldownEffect cleanseBlind
    (1)+heal()（命名 heal 5）+activate；状态机（Crown.gd:24-57）：
    onPrepare 连己方 mana_changed + invulnerable_end；checkTrigger——
    Inactive 且己方可伤（not invulnerable）且 mana≥p1 10 →
    makeInvulnerable(dur_invu p2 2s)+useMana(10)+activate，dur 后
    buffEnded→Used（单发/场；跨场 onPrepare 重置 Inactive）。周期性
    覆写随 cd 2.4 循环。csv：cd=2.4、p1=10:mana、p2=2:dur_invu、p3=5:
    heal、use=Mana、remove=Blind。"""

    NAME = "Crown"

    INACTIVE, ACTIVE, USED = 0, 1, 2

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.state = self.INACTIVE

    def on_prepare(self) -> None:
        self.state = self.INACTIVE
        mana_sig = self.character().buffs[EventType.Mana].signal_name
        self.connect_for_combat(self.character(), mana_sig,
                                "_check_trigger")
        self.connect_for_combat(self.character(),
                                "character_invulnerable_end",
                                "_on_invul_ended")

    def _check_trigger(self, _amount, trigger_event) -> None:
        if (self.state == self.INACTIVE
                and not self.character().invulnerable
                and self.check_mana(self.get_p_m("mana"))):
            self.state = self.ACTIVE
            dur = self.get_p_m("dur_invu")
            self.character().make_invulnerable(dur, self, trigger_event)
            self.use_mana(self.get_p_m("mana"), trigger_event)
            self.ctx.register(dur, self._buff_ended)
            self.activate()

    def _buff_ended(self) -> None:
        self.state = self.USED

    def _on_invul_ended(self, event) -> None:
        self._check_trigger(0, event)

    def do_cooldown_effect(self) -> None:
        self.cleanse_blind(1)
        self.heal()
        self.activate()


@register
class StoneGlovesItem(ItemBase):
    """Stone Gloves（Exclusive/StoneGloves.gd，Gloves Legendary）：无 cd；
    onPrepare 连受影响（canAffect=canBeEmpowered）武器 attacked；
    onCombatStart 受影响武器 reduceSpeed(speedreduction 10/100)+
    addBonusDamageFactor(dambonus 20/100)+activate；受影响武器每次命中
    （hasHit）→ giveBlock(getBlock()=block 7)+mini。csv：block=7、
    p1=20:dambonus、p2=10:speedreduction。"""

    NAME = "Stone Gloves"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        for weapon in self.get_affected_items():
            self.connect_for_combat(weapon, "attacked",
                                    "_on_weapon_attacked")

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p_m("speedreduction") / 100.0)
            item.add_bonus_damage_factor(
                self.get_p_m("dambonus") / 100.0)
        self.activate()

    def _on_weapon_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_block(self.get_block(), True, damage_res.event)
            self.mini_activate()


@register
class StoneBadgeItem(ItemBase):
    """Stone Badge（Exclusive/StoneBadge.gd，Accessory Unique cd=3）：
    doCooldownEffect giveBlock()（descriptor block 4）+activate；
    onShopEntered 赠礼/onAddToInventory 商店面剪。csv：cd=3、block=4、
    p1=1:goldvalue。"""

    NAME = "Stone Badge"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.activate()


@register
class CustomerCardItem(ItemBase):
    """Customer Card（CustomerCard.gd，Accessory）：仅 onCalcTradeChance
    （商店交易机率面）——战斗面零行为（canActivate=no）。注册=覆盖计数
    即等效（同 Leather Bag inert 纪律）。"""

    NAME = "Customer Card"


@register
class FanfareItem(ItemBase):
    """Fanfare（Fanfare.gd，Accessory Godly cd=3）：onPrepare addSpeed
    (p5 10/100×受影响数)（canAffect=true 全收，星命中名单由几何）；
    doCooldownEffect=Util.pickRandomElement([0,1,2])（每 cd 全等重随）：
    0→giveEmpower(p1 1)；1→giveMana(p2 3)+removeMana(p3 2)（抽对手
    mana）；2→drainStamina(p4 1)（抽对手耐力）→activate。源码 activate
    后 options erase+重建=下一 cd 全等重随。csv：cd=3、p1=1、p2=3、
    p3=2、p4=1、p5=10。"""

    NAME = "Fanfare"

    def can_affect(self, item: ItemBase) -> bool:
        return True

    def on_prepare(self) -> None:
        n = len(self.get_affected_items())
        if n > 0:
            self.add_speed(self.get_p(4) / 100.0 * n)

    def do_cooldown_effect(self) -> None:
        pick = self.ctx.rng.pick_random_element([0, 1, 2])
        if pick == 0:
            self.give_empower(self.get_p(0))
        elif pick == 1:
            self.give_mana(self.get_p(1))
            self.remove_mana(self.get_p(2))
        else:
            self.drain_stamina(self.get_p(3))
        self.activate()


@register
class ManaMasteryItem(ItemBase):
    """Mana Mastery（Exclusive/ManaMastery.gd，Skill Magic cd=4.5）：
    onPrepare 受影响（canAffect=hasType Magic）数>0 → addSpeed(speed 25/
    100×数)；onPreCombatStart 全盘 Mana Orb（getAllInInventoryOfType）
    → addBonusRandomBuffs(buffs 20)；cd 周期 doCooldownEffect giveMana
    (mana 3)+activate；onItemRoll/onBought boosted 商店面剪。
    csv：cd=4.5、p1=20:buffs、p2=3:mana、p3=25:speed、gain=Mana。"""

    NAME = "Mana Mastery"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Magic")

    def on_prepare(self) -> None:
        n = len(self.get_affected_items())
        if n > 0:
            self.add_speed(self.get_p_m("speed") / 100.0 * n)

    def on_pre_combat_start(self) -> None:
        for item in self.ctx._all_items:
            if (item is not self and item.character()
                    is self.character()
                    and item.get_name() == "Mana Orb"):
                item.add_bonus_random_buffs(int(self.get_p_m("buffs")))

    def do_cooldown_effect(self) -> None:
        self.give_mana(int(self.get_p_m("mana")))
        self.activate()


@register
class SmithingForDummiesItem(ItemBase):
    """Smithing For Dummies（Exclusive/SmithingForDummies.gd，Skill
    canActivate=no）：onCombatStart 受影响（canAffect=isWeapon and
    isCrafted）武器 → changeStaminaFactor(−stamina p2 40)（消耗 −40%）
    + canDamage → addBonusDamage(dam p1 1)+activate；onBought/onItemRoll
    Whetstone 商店面剪。csv：p1=1:dam、p2=40:stamina。"""

    NAME = "Smithing For Dummies"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_weapon() and item.is_crafted()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.change_stamina_factor(-self.get_p_m("stamina"))
            if item.can_damage():
                item.add_bonus_damage(int(self.get_p_m("dam")))
        self.activate()


@register
class DivinePotionItem(PotionFamilyItem):
    """Divine Potion（Exclusive/DivinePotion.gd extends Potion，Holy）：
    触发=己方 debuff（connectToCharacterDebuffs=Poison/Blind/Cold）变化
    后总 debuff 层 ≥ debuffsNeeded（p1 10）→ consumePotion() →
    onTriggerPotion cleanseRandomDebuffs(cleanses p2 10)；邻瓶联动/
    is_full 战斗内一次=PotionFamily 模板。触发面（血量阈值→debuff 阈值）
    为族内差异点。csv：p1=10:debufft、p2=10:cleanses、remove=Debuff。"""

    NAME = "Divine Potion"

    def on_prepare(self) -> None:
        for bt in (EventType.Poison, EventType.Blind, EventType.Cold):
            sig = self.character().buffs[bt].signal_name
            self.connect_for_combat(self.character(), sig,
                                    "_on_debuff_changed")

    def _on_debuff_changed(self, _amount, _event) -> None:
        if self.is_empty():
            return
        ch = self.character()
        total = (ch.get_stacks(EventType.Poison)
                 + ch.get_stacks(EventType.Blind)
                 + ch.get_stacks(EventType.Cold))
        if total >= int(self.get_p(0)):
            self.consume_potion()

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.cleanse_random_debuffs(int(self.get_p(1)), trigger_event)


# ============================================================================
# S5.177-B 复活面族（Phoenix / Phoenix2 / Dark Lantern）——P0-6
# ============================================================================
#
# 对照源码（vanilla；机制事实见 `825/权威/复活与整局持久面.md` §一）：
#   - Character.reincarnate（Core/Character.gd:781-791）：抬血到 healAmount
#     （min(maxHealth) clamp）+ EventType.Reincarnate(23) + item Heal metric
#     + "reincarnated" 信号；**无 isDead 复位**、isHeal 死参。
#   - 触发窗口 = character_damaged 早于 death()（Character.gd:640/650、
#     854-868）→ 处理器内抬血可阻止死亡，战斗继续。
#   - Phoenix（Items/Exclusive/Phoenix.gd:13-32）：heat>0 时一次性
#     （deathPrevented 门控）+ 消耗全部 heat，恢复 reincarnate_health×heat。
#   - Phoenix2（Phoenix2.gd:1-16）：extends Phoenix，canAffect 限 Fire +
#     getTypeMultiplicity(Fire)=fire + onPrepare 追加 crit chance。
#   - Dark Lantern（DarkLantern.gd:20-61）：无条件一次性 + 无敌窗 +
#     onCombatStart 自伤可自触 + onReincarnate 反打/上 debuff，priority High。
#
# 表现层裁剪：resurrectionPulse 粒子 / 灰烬贴图 / InvuTimer 图标计时 /
# onShopEntered 贴图复位（deathPrevented 每场 onPrepare 已复位）。


@register
class PhoenixItem(Weapon):
    """Phoenix（Phoenix.gd）：onPrepare setState(false)+连接
    character_damaged→onDamaged；onDamaged：deathPrevented 早退；否则
    curHealth<=0 且 getHeat()>0 → setState(true)+reincarnate(
    reincarnate_health×heat,false,self,event)+useHeat(heat,event2)+
    activate()。heat==0 不触发且 deathPrevented 保持 false（若后续致死伤
    时已有 heat 仍可触发）；每场一次由 deathPrevented 门控。
    doCooldownEffect=useStamina 门控 + curHealth>selfDam 时
    loseHealth(selfDam,self)+dealDamage+activate(res)。
    参数=命名参数 selfdam / reincarnate_health（getP(name) 原始值）。"""

    NAME = "Phoenix"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.death_prevented = False
        self.self_damage = int(self.spec.desc_named.get("selfdam", 0.0))
        self.reincarnate_health = int(
            self.spec.desc_named.get("reincarnate_health", 0.0))

    def on_prepare(self) -> None:
        self.set_state(False)
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, event) -> None:
        if self.death_prevented:
            return
        if self.character().get_current_health() <= 0:
            heat = self.character().get_heat()
            if heat > 0:
                self.set_state(True)
                event2 = self.character().reincarnate(
                    self.reincarnate_health * heat, False, self, event)
                self.use_heat(heat, event2)
                self.activate()

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            if self.character().get_current_health() > self.self_damage:
                self.character().lose_health(self.self_damage, self)
                res = self.deal_damage()
                self.activate(res)

    def on_state_changed(self, death_prevented) -> None:
        self.death_prevented = bool(death_prevented)


@register
class Phoenix2Item(PhoenixItem):
    """Phoenix2（Phoenix2.gd）：extends Phoenix；canAffect 限 Fire；
    getTypeMultiplicity(Fire)=fire 参数；onPrepare 追加
    addCritChancePercent(getChance()×受影响 Fire 数)。"""

    NAME = "Phoenix2"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.fire_multiplicity = int(self.spec.desc_named.get("fire", 0.0))

    def get_type_multiplicity(self, type_name: str) -> int:
        if type_name == "Fire":
            return self.fire_multiplicity
        return super().get_type_multiplicity(type_name)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def on_prepare(self) -> None:
        super().on_prepare()
        self.add_crit_chance_percent(
            self.get_chance() * self.get_num_affected_type("Fire"))


@register
class DarkLanternItem(ItemBase):
    """Dark Lantern（DarkLantern.gd）：onPrepare setState(false)+连接
    character_damaged→onDamaged 与 reincarnated→onReincarnate；onDamaged：
    deathPrevented 早退；否则 curHealth<=0 → setState(true)+
    makeInvulnerable(dur_invu)+reincarnate(round(p2/100×maxHealth))+
    activate()。onCombatStart loseHealth(p1/100×maxHealth,self)+activate()
    ——自伤经 loseHealth 的 character_damaged 窗口可自触（致死自伤当场
    复活）。onReincarnate：dealEffectDamage(getMinDamage()×受影响 Fire 数)
    +inflictRandomDebuffs(p5×次级 Dark 数)。priority High。
    参数=位置 p1/p2 + 命名 dur_invu（p3）/ debuffs（p5；CSV p4 空 → sim
    desc_params 紧凑化无占位，位置索引不可用，取命名等价）。"""

    NAME = "Dark Lantern"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.death_prevented = False
        self.secondary_items: list = []
        # _ready（DarkLantern.gd:15-16）：damageSource=DamageSource.setItem
        self.damage_source = DamageSource()
        self.damage_source.set_item(self)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        self.set_state(False)
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")
        self.connect_for_combat(self.character(), "reincarnated",
                                "on_reincarnate")
        # S5.207：次级星几何（tile6）名单（替代 v0 主名单近似）
        self.secondary_items = list(self.get_affected_items_secondary())

    def on_damaged(self, _damage, event) -> None:
        if self.death_prevented:
            return
        if self.character().get_current_health() <= 0:
            self.set_state(True)
            duration = self.get_p_m("dur_invu")
            self.character().make_invulnerable(duration, self, event)
            heal_amount = gd_round(
                self.get_p(1) / 100.0 * self.character().get_max_health())
            self.character().reincarnate(heal_amount, False, self, event)
            self.activate()

    def on_combat_start(self) -> None:
        self.character().lose_health(
            self.get_p(0) / 100.0 * self.character().get_max_health(), self)
        self.activate()

    def on_reincarnate(self, event) -> None:
        dam = self.get_min_damage() * self.get_num_affected_type("Fire")
        if dam > 0:
            self.deal_effect_damage(dam, event)
        num_debuffs = int(
            self.get_p_m("debuffs") * len(self.secondary_items))
        self.inflict_random_debuffs(num_debuffs, event)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH  # Priority.High（DarkLantern.gd:60-61）

    def on_state_changed(self, death_prevented) -> None:
        self.death_prevented = bool(death_prevented)


# ============================================================================
# S5.176b 进店钩子（shopEntered / onShopEntered）——跨轮效果族
# ============================================================================
#
# 对照源码（vanilla，行号实测；机制事实见
# `825/权威/跨轮物品状态与shopEntered.md`）：
#   - Core/Game.gd:3606-3702 startRound：PLAYER.shopEntered → gainRoundGold
#     （金先于物品效果）→ 熔炼检测 → PLAYER.INVENTORY.getItems() duplicate +
#     sort_ShopPriority 降序 → 逐件 item.shopEntered(craft) → startFusing；
#     仅 "CombatToShop"（每战后）或 "TitleToShop" 且 runState.incombat=true
#     触发（Game.gd:3563-3576）→ **首店不触发**。
#   - Items/Item.gd:3433-3470 基类 shopEntered：24 字段重置 + 条件入熔炼
#     队列 + socket 宝石递归（sim 每轮重建战斗实例即等价，见 §基类等价性）。
#   - 22 个覆写类（A 产金 3 / B 生成宝石 2 / C 生成物品 12 / D 金币开关 1 /
#     E 孵化 1（4 descriptor）/ F 充能 13+翻面 8 / G 宝石态 34）。
#
# 设计：`BoardItem.state` 持久位（= vanilla getData/setData pd 位）+
# 族类 `on_shop_entered(ctx)`（ctx=ShopEnterContext，run 级环境）；
# `run_engine._open_round` 在轮金后、熔炼/商店掷取前按优先级降序调用。
#
# **基类等价性**（§3.2 纯战斗态重置族 50 类）：sim 每场战斗由 BoardItem
# 重新装配战斗实例，战斗期累积（cooldown/buff/onStateChanged 等）不跨轮
# 残留 → 基类 shopEntered 的重置面天然成立，无需逐字段搬运。
#
# RNG 口径：vanilla 双流（Util.rng + 引擎 shuffle）在 sim 单流模型下统一走
# `ctx.rng`（口径见 825/权威/随机数与消费面.md §一；消费序=钩子先于当轮
# 商店掷取，本模块调用点保证）。

SHOP_PRIORITY_NORMAL = 0
SHOP_PRIORITY_LOW_PLUS1 = -999    # Present（Present.gd:77-78）
SHOP_PRIORITY_LOW = -1000         # Bag of Giving（BagofGiving.gd:78-79）
SHOP_PRIORITY_LOWEST = -10000     # Piggybank / Investment Opportunity

# ItemBook.Filter 位与生成表由 `sim/generate.py` 单源提供（本模块只写钩子族的
# 过滤器组合）。
_RARITY_INDEX = {"Common": 0, "Rare": 1, "Epic": 2, "Legendary": 3,
                 "Godly": 4, "Unique": 5}
_RARITY_GODLY = 4
_SKILL_ROUND1 = 3     # Game.gd: SKILL_ROUND1（Chess Master 权重基准轮）
_DRAGON_EGG_NAMES = ("Ruby Egg", "Emerald Egg", "Sapphire Egg",
                     "Amethyst Egg")
_EGG_WHELPS = {"Ruby Egg": "Ruby Whelp", "Emerald Egg": "Emerald Whelp",
               "Sapphire Egg": "Sapphire Whelp",
               "Amethyst Egg": "Amethyst Whelp"}
# Robodog/Shovel 挖掘表（Robodog.gd:11-37 / Shovel.gd:12-38，插入序）
_DIG_TABLE: tuple[tuple[str, float], ...] = (
    ("Stone", 4), ("Garlic", 3), ("Blueberries", 2), ("Lump of Coal", 3),
    ("Pocket Sand", 3), ("Chipped Ruby", 1), ("Chipped Sapphire", 1),
    ("Chipped Emerald", 1), ("Chipped Topaz", 1), ("Chipped Amethyst", 1),
    ("Healing Herbs", 0.5), ("Bag of Stones", 0.5), ("Walrus Tusk", 0.2),
    ("Whetstone", 0.2), ("Piggybank", 0.2), ("Pan", 0.2),
    ("Customer Card", 0.2), ("Gloves of Haste", 0.2), ("Dagger", 0.2),
    ("Protective Purse", 0.1), ("Flawed Ruby", 0.2), ("Flawed Sapphire", 0.2),
    ("Flawed Emerald", 0.2), ("Flawed Topaz", 0.2), ("Flawed Amethyst", 0.2))
_DIG_FILTERS = (FILTER_GEMS | FILTER_AMULETS | FILTER_OTHER_CLASSES
                | FILTER_CRAFTED)
_GIFT_FILTERS = FILTER_OTHER_CLASSES | FILTER_GATED | FILTER_CRAFTED
_PRESENT_FILTERS = (_GIFT_FILTERS | FILTER_ANY_RARITY | FILTER_IGNORE_WEIGHT)
_STONE_FILTERS = _GIFT_FILTERS | FILTER_ANY_RARITY
_CHESS_PIECES = ("Pawn", "Knight", "Bishop", "Rook", "Queen", "King")


# ---------------------------------------------------------------- 注册表
SHOP_ENTERED: dict[str, type["ShopEnteredHook"]] = {}


def register_shop_entered(name: str):
    """单 descriptor 族登记。"""
    def deco(cls):
        SHOP_ENTERED[name] = cls
        return cls
    return deco


def shop_entered_hook(identifier: str) -> "type[ShopEnteredHook] | None":
    """identifier → 进店钩子类（无跨轮副作用 → None）。"""
    _ensure_type_family_hooks()
    return SHOP_ENTERED.get(identifier)


_TYPE_FAMILY_HOOKS_DONE = False


def _ensure_type_family_hooks() -> None:
    """类型族钩子注册（Potion/Card/Gem——经继承生效的 descriptor 面）。

    显式名单族已由 `@register_shop_entered` 装饰器登记，不覆盖；生成表本身由
    `sim/generate.py` 单源构建，本函数只登记「按类型生效」的三族。"""
    global _TYPE_FAMILY_HOOKS_DONE
    if _TYPE_FAMILY_HOOKS_DONE:
        return
    for desc in _gen_list():
        if desc.name in SHOP_ENTERED:
            continue
        if desc.has_type("Potion"):
            SHOP_ENTERED[desc.name] = PotionShopHook
        elif desc.has_type("Card"):
            SHOP_ENTERED[desc.name] = CardShopHook
        elif desc.has_type("Gem"):
            SHOP_ENTERED[desc.name] = GemShopHook
    _TYPE_FAMILY_HOOKS_DONE = True


def _rotated_star_cells(name: str, rot: int) -> tuple[tuple[int, int], ...]:
    """星格随形状旋转（layout.row_geom.rotate_star_cells 同变换，局部实现
    避免 families↔board_parse 循环导入）。返回 (r, c) 相对坐标。"""
    from layout.item_data_csv import row_by_name
    from layout.item_master import shape as master_shape
    from layout.item_master import stars as master_stars
    row = row_by_name(name)
    if row is None:
        return ()
    gid = int(row["id"])
    grid = master_shape(gid)
    height = len(grid)
    width = len(grid[0]) if grid else 0
    cells = master_stars(gid)
    if rot == 0:
        return cells
    out = []
    for (r, c) in cells:
        if rot == 90:
            out.append((c, height - 1 - r))
        elif rot == 180:
            out.append((height - 1 - r, width - 1 - c))
        else:
            out.append((width - 1 - c, r))
    return tuple(out)


# ---------------------------------------------------------------- 钩子基类
class ShopEnteredHook:
    """进店钩子族类基类（NAME=descriptor 键；PRIORITY=getShopPriority）。"""

    NAME = ""
    PRIORITY = SHOP_PRIORITY_NORMAL

    def __init__(self, item) -> None:
        self.item = item

    # ---- descriptor 参数面（getP1/getP2/getP("名")）
    def _desc(self) -> GenDescriptor | None:
        return _gen_descriptor(self.item.identifier)

    def param(self, index: int, default: float = 0.0) -> float:
        desc = self._desc()
        if desc is None or index >= len(desc.params):
            return float(default)
        return float(desc.params[index])

    def named(self, key: str, default: float = 0.0) -> float:
        desc = self._desc()
        if desc is None:
            return float(default)
        return float(desc.named.get(key, default))

    def shop_chance(self, default: float = 0.0) -> float:
        desc = self._desc()
        return desc.shop_chance if desc is not None else float(default)

    def state(self, key: str, default):
        st = self.item.state
        if key not in st:
            st[key] = default
        return st[key]

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------- A 产金
@register_shop_entered("Piggybank")
class PiggybankShopHook(ShopEnteredHook):
    """Piggybank（Piggybank.gd:10-12）：giveGold(getP1()=1)+explodeRandomly；
    priority Lowest（82-83）→ 在花光金币类之后产金。Lucky Piggy 继承本类
    （LuckyPiggy.gd:1 extends Piggybank；explodeRandomly 覆写为空）。"""

    NAME = "Piggybank"
    PRIORITY = SHOP_PRIORITY_LOWEST
    _explodes = True

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        ctx.give_gold(int(self.param(0, 1)))
        self._explode_randomly(ctx)

    def _explode_randomly(self, ctx: ShopEnterContext) -> None:
        # explodeRandomly（14-20）：非 base/非 bonded 料 + 棋盘有 Piggy Pinata
        # → flipPercent(piggyPinataDescriptor.shopChance=30)——掷骰源是 Piñata
        # 描述符（`Piggybank.gd:6、16`），不是 Piggybank 自身的 shopChance。
        # 生成面与尾部移除自身（:18-19）单源在 `sim/generate.py`。
        if self.item.is_base or self.item.is_bound_as_ingredient:
            return
        explode_on_shop_entered(ctx.host, self.item.identifier, enabled=self._explodes)


@register_shop_entered("Gold Armor")
class GoldArmorShopHook(ShopEnteredHook):
    """Gold Armor（GoldArmor.gd:9-10）：giveGold(namedParam gold=3)。"""

    NAME = "Gold Armor"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        ctx.give_gold(int(self.named("gold", 3)))


@register_shop_entered("Lucky Piggy")
class LuckyPiggyShopHook(PiggybankShopHook):
    """Lucky Piggy（LuckyPiggy.gd extends Piggybank）：继承 onShopEntered
    = giveGold(getP1()=1)；`explodeRandomly()` 覆写为空（15-16）→ 不炸开。"""

    NAME = "Lucky Piggy"
    _explodes = False


@register_shop_entered("Investment Opportunity")
class InvestmentOpportunityShopHook(ShopEnteredHook):
    """Investment Opportunity（InvestmentOpportunity.gd:7-8）：
    giveGold(getP1()=1)；priority Lowest（29-30）。"""

    NAME = "Investment Opportunity"
    PRIORITY = SHOP_PRIORITY_LOWEST

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        ctx.give_gold(int(self.param(0, 1)))


# ---------------------------------------------------------------- B 生成宝石
@register_shop_entered("Box of Riches")
class BoxOfRichesShopHook(ShopEnteredHook):
    """Box of Riches（BoxofRiches.gd:13-23）：numGems(=1) 次
    getGemOfRarity(Common) → 邻格放置（无位 → storage）。
    Piggy of Riches 继承本类（PiggyofRiches.gd:3-4 _ready 设 numGems=2）。"""

    NAME = "Box of Riches"
    NUM_GEMS = 1

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        for _ in range(self.NUM_GEMS):
            gem = ctx.gem_of_rarity(0)
            if gem is None:
                break
            ctx.place_adjacent(gem, self.item)


@register_shop_entered("Piggy of Riches")
class PiggyOfRichesShopHook(BoxOfRichesShopHook):
    """Piggy of Riches（PiggyofRiches.gd extends BoxofRiches）：_ready 设
    numGems=2（3-4）→ 每店 2 颗 Common 宝石。"""

    NAME = "Piggy of Riches"
    NUM_GEMS = 2


@register_shop_entered("Box of Prosperity")
class BoxOfProsperityShopHook(ShopEnteredHook):
    """Box of Prosperity（BoxofProsperity.gd:10-18）：背包类物品内
    canApplyEffect（rarity>=Godly=4）物品数 ≥ insideitems(=2) →
    1 颗 Common 宝石入 storage。"""

    NAME = "Box of Prosperity"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        needed = int(self.named("insideitems", 2))
        num = sum(1 for it in ctx.items_inside(self.item)
                  if ctx.rarity_of(it.identifier) >= _RARITY_GODLY)
        if num >= needed:
            gem = ctx.gem_of_rarity(0)
            if gem is not None:
                ctx.add_to_storage(gem)


# ---------------------------------------------------------------- C 生成物品
@register_shop_entered("Cog Badge")
class CogBadgeShopHook(ShopEnteredHook):
    """Cog Badge（CogBadge.gd:21-26）：生成 1 Cog → 邻格。"""

    NAME = "Cog Badge"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        ctx.place_adjacent("Cog", self.item)


@register_shop_entered("Engineer Bag 2")
class EngineerBag2ShopHook(ShopEnteredHook):
    """Engineer Bag 2（EngineerBag2.gd:5-9）：生成 1 Cog → 容器格。"""

    NAME = "Engineer Bag 2"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        ctx.place_generated("Cog", list(self.item.occ))


@register_shop_entered("Fire Pit")
class FirePitShopHook(ShopEnteredHook):
    """Fire Pit（FirePit.gd:25-31）：gold≥1 → 生成 Flame（容器格，无位
    →storage）+ spendGold(1)。"""

    NAME = "Fire Pit"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        if ctx.gold >= 1:
            ctx.place_generated("Flame", list(self.item.occ))
            ctx.spend_gold(1)


@register_shop_entered("Flame Badge")
class FlameBadgeShopHook(ShopEnteredHook):
    """Flame Badge（FlameBadge.gd:13-19）：gold≥1 且 rollShopChance
    （shopChance=65）→ 生成 Flame（自身格已占 → storage）+ spendGold(1)。"""

    NAME = "Flame Badge"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        if ctx.gold >= 1 and ctx.rng.flip_percent(self.shop_chance(65.0)):
            ctx.place_generated("Flame", list(self.item.occ))
            ctx.spend_gold(1)


@register_shop_entered("Mushroom Farm")
class MushroomFarmShopHook(ShopEnteredHook):
    """Mushroom Farm（MushroomFarm.gd:31-35）：isActive（棋盘
    Fly Agaric+Doom Cap ≥ num=2）→ 1 Fly Agaric 入 storage。"""

    NAME = "Mushroom Farm"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        num = (ctx.inventory_count("Fly Agaric")
               + ctx.inventory_count("Doom Cap"))
        if num >= int(self.named("num", 2)):
            ctx.add_to_storage("Fly Agaric")


@register_shop_entered("Mega Clover")
class MegaCloverShopHook(ShopEnteredHook):
    """Mega Clover（MegaClover.gd:16-22）：生成 2 Lucky Clover → 邻格。"""

    NAME = "Mega Clover"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        for _ in range(2):
            ctx.place_adjacent("Lucky Clover", self.item)


@register_shop_entered("Chess Master")
class ChessMasterShopHook(ShopEnteredHook):
    """Chess Master（ChessMaster.gd:15-38）：持 Chess Board 时按轮权重
    掷棋子 → 邻格。权重 roundsPassed=curRound-SKILL_ROUND1(3)：
    兵恒 1；骑士 (rp-1)*2（rp>1）；车 (rp-5)*2（rp>5）；王后 5（rp≥13）。
    颜色：源码 `if Util.roll():`（Util.gd:1007 返回 float）→ 非 0 即真 →
    恒黑棋（源码忠实直译）。"""

    NAME = "Chess Master"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        boards = [it for it in ctx.placed_items()
                  if it.identifier == "Chess Board"]
        if not boards:
            return
        rounds_passed = ctx.round - _SKILL_ROUND1
        weights = [0.0] * 6
        weights[0] = 1.0
        weights[1] = ((rounds_passed - 1) * 2
                      if rounds_passed > 1 else 0.0)
        weights[2] = weights[1]
        weights[3] = ((rounds_passed - 5) * 2
                      if rounds_passed > 5 else 0.0)
        weights[4] = 5.0 if rounds_passed >= 13 else 0.0
        weights[5] = weights[3]
        index = ctx.rng.flip_weighted(weights)
        color = "Black" if ctx.rng.roll() != 0.0 else "White"
        piece = _CHESS_PIECES[min(index, 5)]
        ctx.place_adjacent(f"{color} {piece}", self.item)


class _DigShopHook(ShopEnteredHook):
    """Shovel/Robodog 共用挖掘面（onShopEntered 主体同构）。"""

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        dug = self._dig_up(ctx)
        if dug is not None:
            ctx.add_to_storage(dug)

    def _dig_up(self, ctx: ShopEnterContext) -> str | None:
        if ctx.has_in_inventory("Dig Deeper"):
            # Dig Deeper 分支（Shovel.gd:59-68）：价格池 =
            # flipWeighted([1,2,2,0.5])+3，filters=Gems+Amulets+
            # OtherClasses+Crafted；ItemPool 不排序（CSV 序）
            value = ctx.rng.flip_weighted([1, 2, 2, 0.5]) + 3
            pool = [d for d in _gen_list()
                    if d.price == value
                    and ctx.can_be_generated(d, _DIG_FILTERS)]
            pool_obj = ItemPool(pool, ctx.rng)
            pool_obj.reset_price()
            desc = pool_obj.get_random_item()
            return desc.name if desc is not None else None
        table = dict(_DIG_TABLE)
        if self._class_dig:
            if ctx.class_name == "Ranger":       # Shovel.gd:42-45
                table["Carrot"] = 2
                table["Lucky Clover"] = 2
            elif ctx.class_name == "Reaper":
                table["Fly Agaric"] = 2
            if ctx.load_exclusive:               # showExclusiveContent
                table["Shiny Shell"] = 3
        index = ctx.rng.flip_weighted(list(table.values()))
        names = list(table.keys())
        return names[index] if 0 <= index < len(names) else None

    _class_dig = False


@register_shop_entered("Shovel")
class ShovelShopHook(_DigShopHook):
    """Shovel（Shovel.gd:57-79）：挖掘 → storage；职业/独占追加见 _ready。"""

    NAME = "Shovel"
    _class_dig = True


@register_shop_entered("Robodog")
class RobodogShopHook(_DigShopHook):
    """Robodog（Robodog.gd:47-69）：同 Shovel 挖掘（表固定，无职业追加）。"""

    NAME = "Robodog"


@register_shop_entered("Bag of Giving")
class BagOfGivingShopHook(ShopEnteredHook):
    """Bag of Giving（BagofGiving.gd:40-76）：spendGold(全部) →
    giftValue=ceil(g*value=1.3)，循环赠物（≤1 次 18% 产出背包类物品）入 storage；
    priority Low（78-79）→ 先于产金类。"""

    NAME = "Bag of Giving"
    PRIORITY = SHOP_PRIORITY_LOW
    _bag_chance = 0.18
    _value_key = "value"
    _value_default = 1.3
    _filters = _GIFT_FILTERS

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        pool = ItemPool(ctx.gen_pool(self._filters), ctx.rng)
        pool.sort_items()
        gold = ctx.gold
        ctx.spend_gold(gold)
        gift_value = math.ceil(gold * self.named(self._value_key,
                                                 self._value_default))
        pool.set_price(gift_value)
        bag_given = False
        guard = 0
        while gift_value > 0 and guard < 200:
            guard += 1
            if not bag_given and ctx.rng.flip(self._bag_chance):
                desc = ctx.random_bag_descriptor()
            else:
                desc = pool.get_random_item()
            if desc is None:
                break
            if desc.is_bag:
                bag_given = True
            gift_value -= desc.price
            pool.set_price(gift_value)
            ctx.add_to_storage(desc.name)


@register_shop_entered("Present")
class PresentShopHook(BagOfGivingShopHook):
    """Present（Present.gd:31-75）：同 Bag of Giving 赠物面，value=getP2()
    =1.7、产出背包类物品概率 6%、filters +AnyRarity+IgnoreWeight；
    priority Low+1（77-78）。"""

    NAME = "Present"
    PRIORITY = SHOP_PRIORITY_LOW_PLUS1
    _bag_chance = 0.06
    _value_key = "p2"
    _value_default = 1.7
    _filters = _PRESENT_FILTERS

    def named(self, key: str, default: float = 0.0) -> float:
        if key == "p2":
            return self.param(1, default)   # getP2()（Present.gd:56）
        return super().named(key, default)


@register_shop_entered("Stone Badge")
class StoneBadgeShopHook(ShopEnteredHook):
    """Stone Badge（StoneBadge.gd:27-45）：goldValue(=1) 虚拟预算循环：
    40% Stone，否则价格 ≤ 余额池 pick_random（引擎流）→ storage；
    gold 不变。"""

    NAME = "Stone Badge"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        to_spend = int(self.named("goldvalue", 1))
        guard = 0
        while to_spend > 0 and guard < 100:
            guard += 1
            if ctx.rng.flip(0.4):
                desc = _gen_descriptor("Stone")
            else:
                candidates = [
                    d for d in _gen_list()
                    if d.price <= to_spend
                    and ctx.can_be_generated(d, _STONE_FILTERS)]
                desc = (candidates[ctx.rng.randi_range(0, len(candidates) - 1)]
                        if candidates else None)
            if desc is None:
                break
            to_spend -= int(desc.price)
            ctx.add_to_storage(desc.name)


# ---------------------------------------------------------------- D 金币开关
@register_shop_entered("Furcifer Prime")
class FurciferPrimeShopHook(ShopEnteredHook):
    """Furcifer Prime（FurciferPrime.gd:20-29）：gold≥goldCost → spendGold +
    active=true；否则 active=false（pd 位持久）；开战
    onSwitchToCombat 置 false（12-16）。"""

    NAME = "Furcifer Prime"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        cost = int(self.named("gold", 2))
        if ctx.gold >= cost:
            ctx.spend_gold(cost)
            self.item.state["active"] = True
        else:
            self.item.state["active"] = False
        ctx.sync_furcifer_active()

    def on_switch_to_combat(self, ctx: ShopEnterContext) -> None:
        self.item.state["active"] = False
        ctx.sync_furcifer_active()


# ---------------------------------------------------------------- E 孵化
@register_shop_entered("Ruby Egg")
@register_shop_entered("Emerald Egg")
@register_shop_entered("Sapphire Egg")
@register_shop_entered("Amethyst Egg")
class DragonEggShopHook(ShopEnteredHook):
    """Dragon Egg 系（DragonEgg.gd:44-62）：craft 守卫（bonded 非催化料
    跳过）→ roundsToHatch−=1（pd 位，初值 getP2=2）→ canHatch
    （==0 或 ==1 且邻 Dragon Nest）→ 换 whelp。"""

    NAME = "Ruby Egg"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        if (ctx.craft and self.item.is_bound_as_ingredient
                and not ctx.is_catalyst_ingredient(self.item)):
            return
        rounds = int(self.state("rounds_to_hatch", int(self.param(1, 2))))
        rounds -= 1
        self.item.state["rounds_to_hatch"] = rounds
        if rounds == 0 or (rounds == 1 and ctx.is_next_to_nest(self.item)):
            ctx.hatch_egg(self.item)


# ---------------------------------------------------------------- F 充能/翻面
class PotionShopHook(ShopEnteredHook):
    """Potion 系（Potion.gd:96-99）：`if not isFull: fill()`——战斗喝空
    的药水每店回满（isFull 持久位）。sim 战斗实例每轮重建 → 等价；
    本钩子保留 state['full'] 复位位面（S5.176b 持久位约定）。"""

    NAME = "Potion"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        self.item.state["full"] = True


class CardShopHook(ShopEnteredHook):
    """Card 系（Card.gd:119-121）：setFaceUp()——战斗打出翻面的卡每店
    翻回正面（faceUp 持久位）。"""

    NAME = "Card"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        self.item.state["face_up"] = True


class GemShopHook(ShopEnteredHook):
    """Gem 系（Gem.gd:344-346）：gemPower=1.0——战斗中累积的宝石强度
    每店归 1（gemPower 持久位；socket 宝石由宿主递归触发，sim 战斗实例
    每轮重建 → 等价）。"""

    NAME = "Gem"

    def on_shop_entered(self, ctx: ShopEnterContext) -> None:
        self.item.state["gem_power"] = 1.0


# ---------------------------------------------------------------- 状态初始化
def init_item_state(item) -> None:
    """BoardItem 创建时初始化跨轮持久位（= vanilla _ready/getData 初值）。

    覆盖：DragonEgg roundsToHatch=getP2、FurciferPrime active=false、
    Potion full=true、Card faceUp=true、Gem gemPower=1.0。其余物品无
    私有持久位（state 保持空）。
    """
    name = getattr(item, "identifier", None)
    if not name or not hasattr(item, "state"):
        return
    desc = _gen_descriptor(name)
    if desc is None:
        return
    if name in _DRAGON_EGG_NAMES:
        item.state.setdefault("rounds_to_hatch",
                              int(desc.params[1]) if len(desc.params) > 1
                              else 2)
    elif name == "Furcifer Prime":
        item.state.setdefault("active", False)
    elif desc.has_type("Potion"):
        item.state.setdefault("full", True)
    elif desc.has_type("Card"):
        item.state.setdefault("face_up", True)
    elif desc.has_type("Gem"):
        item.state.setdefault("gem_power", 1.0)


# ============================================================================
# S5.177-C 注册批 C1：技能 Top10（real1 频次序；vanilla
# Items/Exclusive/{JustStats,EnchantedWeapons,SealtheDeal,MushroomFarm,
# BloodManipulation,SpeakwithAnimals,NoRushPlease,HeavyDrinking,Stoned,
# FortunasKiss}.gd 直译）
# ============================================================================


def _give_least_buffs(item: ItemBase, num_buffs: int,
                      trigger_event=None) -> None:
    """giveLeastBuffs（Item.gd:5539-5545 + getLeastStacks 5513-5536 直译）：
    Game.getBuffs()（Lucky..Heat）逐层挑当前层数最少者（并列随机）。"""
    target = item.character()
    available = list(range(EventType.Lucky, EventType.Heat + 1))
    prior = {t: target.get_stacks(t) for t in available}
    for _ in range(int(num_buffs)):
        least = min(prior.values())
        candidates = [t for t in available if prior[t] == least]
        chosen = item.ctx.rng.pick_random_element(candidates)
        prior[chosen] += 1
        item.give_stacks(target, chosen, 1, trigger_event)


@register
class JustStatsItem(ItemBase):
    """Just Stats（Exclusive/JustStats.gd，Skill 轮 1，Priority.Low）：
    onCombatStart giveMaxHealth(round(p1/100×maxHealth)) + 角色耐力回复
    +p2/100。csv：p1=12:maxhealth、p2=10:stamina。"""

    NAME = "Just Stats"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_max_health(gd_round(
            self.get_p_m("maxhealth") / 100.0
            * self.character().get_max_health()))
        self.character().give_stamina_regeneration(
            self.get_p_m("stamina") / 100.0)
        self.activate()

    def get_trigger_priority(self) -> int:
        return -1000  # Priority.Low（Item.gd:69-76）


@register
class EnchantedWeaponsItem(ItemBase):
    """Enchanted Weapons（Exclusive/EnchantedWeapons.gd，Skill cd=5.2）：
    canAffect=hasAttackEffect（Item.gd:4127-4130）；onPrepare 受影响物
    giveDoubleAttackEffectChance(chance=25)；cd 周期 giveLeastBuffs
    (p1=1)+activate。csv：p1=1:buffs、chance=25。"""

    NAME = "Enchanted Weapons"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_attack_effect()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.give_double_attack_effect_chance(self.get_chance())

    def do_cooldown_effect(self) -> None:
        _give_least_buffs(self, int(self.get_p_m("buffs")))
        self.activate()


@register
class SealTheDealItem(ItemBase):
    """Seal the Deal（Exclusive/SealtheDeal.gd，Skill cd=5.2）：cd 周期
    三条阈值兑换（regen→vampirism / lucky→spikes / mana→empower）+activate；
    onCalcTradeChance 商店面剪（交易面非本批文件面）。
    csv：p2=2:regent、p3=3:vamp、p4=2:luckt、p5=3:spikes、p6=2:manat、
    p7=2:empower。"""

    NAME = "Seal the Deal"

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        if ch.get_regeneration() >= int(self.get_p_m("regent")):
            event = self.use_regeneration(int(self.get_p_m("regent")))
            self.give_vampirism(int(self.get_p_m("vamp")), event)
        if ch.get_lucky() >= int(self.get_p_m("luckt")):
            event = self.use_lucky(int(self.get_p_m("luckt")))
            self.give_spikes(int(self.get_p_m("spikes")), event)
        if ch.get_mana() >= int(self.get_p_m("manat")):
            event = self.use_mana(int(self.get_p_m("manat")))
            self.give_empower(int(self.get_p_m("empower")), event)
        self.activate()


@register
class MushroomFarmItem(ItemBase):
    """Mushroom Farm（Exclusive/MushroomFarm.gd，Skill 无 cd）：
    canAffect=Fly Agaric/Doom Cap；onCombatStart 受影响蘑菇 addSpeed
    (p2/100=0.5)+activate。商店面（onShopEntered isActive 产 Fly Agaric、
    onItemRoll 加权）非战斗面——本批剪，见报告未完成清单。
    csv：p1=2:num、p2=50:speed。"""

    NAME = "Mushroom Farm"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in ("Fly Agaric", "Doom Cap")

    def _mushroom_count(self) -> int:
        return sum(1 for it in self.character().items
                   if it.get_name() in ("Fly Agaric", "Doom Cap"))

    def is_active(self) -> bool:
        return self._mushroom_count() >= int(self.get_p_m("num"))

    def on_combat_start(self) -> None:
        speed = self.get_p_m("speed") / 100.0
        for mushroom in self.get_affected_items():
            mushroom.add_speed(speed)
        self.activate()


@register
class BloodManipulationItem(ItemBase):
    """Blood Manipulation（Exclusive/BloodManipulation.gd，Skill cd=4）：
    canAffect=hasType(Vampiric)；onPrepare 角色 giveUnhealing(p1/100) +
    addSpeed(p3/100×受影响数)；cd 周期 giveVampirism(p2)+activate。
    csv：p1=15:unhealing、p2=1:vampirism、p3=30:speed。"""

    NAME = "Blood Manipulation"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Vampiric")

    def on_prepare(self) -> None:
        self.character().give_unhealing(self.get_p_m("unhealing") / 100.0)
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        self.give_vampirism(int(self.get_p_m("vampirism")))
        self.activate()


@register
class SpeakWithAnimalsItem(ItemBase):
    """Speak with Animals（Exclusive/SpeakwithAnimals.gd，Skill cd=3）：
    canAffect=hasType(Pet)；cd 周期受影响物 giveDoubleActivationChance
    (chance=10)+activate。商店面（onSaleRoll 宠物销售加权、getRelatedItems
    图鉴）剪。csv：p1=25:sale、chance=10。"""

    NAME = "Speak with Animals"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def do_cooldown_effect(self) -> None:
        for item in self.get_affected_items():
            item.give_double_activation_chance(self.get_chance())
        self.activate()


@register
class NoRushPleaseItem(LeatherHelmItem):
    """No Rush Please（Exclusive/NoRushPlease.gd extends LeatherHelm，
    Skill 无 cd）：onPrepare 覆写为空（不给 crit/stun 抵抗）；
    onPreCombatStart 父类窗口 + opponent().changeDamageResistance
    (damReduction)（对对手同样给抗性——直译）；buffEnded 父类 +
    对手移除；onCombatStart inflictCold(p3=5) 后父类 activate。
    csv：p1=35:damreduction、p2=10:dur、p3=5:cold。"""

    NAME = "No Rush Please"

    def on_prepare(self) -> None:
        pass

    def on_pre_combat_start(self) -> None:
        super().on_pre_combat_start()
        self.opponent().change_damage_resistance(self.get_p(0))

    def buff_ended(self) -> None:
        super().buff_ended()
        self.opponent().change_damage_resistance(-self.get_p(0))

    def on_combat_start(self) -> None:
        self.inflict_cold(self.get_p(2))
        super().on_combat_start()


@register
class HeavyDrinkingItem(ItemBase):
    """Heavy Drinking（Exclusive/HeavyDrinking.gd，Skill cd=10）：
    canAffect=Potion；onPrepare addSpeed(p1/100×受影响数) + 收集全背包
    药水；cd 周期随机触发一瓶药水（triggerPotion+miniActivate）+activate。
    商店面（onBought boostedPotions/onItemRoll 加权）剪。
    csv：p1=90:speed。"""

    NAME = "Heavy Drinking"

    def is_affecting_distinct(self, color: int = 0) -> bool:
        """isAffectingDistinct（HeavyDrinking.gd:19-20）：仅主名单去重。"""
        return color == 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def on_prepare(self) -> None:
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())
        self.all_potions = [
            it for it in self.character().items
            if it is not self and it.has_item_type("Potion")]

    def do_cooldown_effect(self) -> None:
        potions = getattr(self, "all_potions", [])
        if potions:
            potion = self.ctx.rng.pick_random_element(potions)
            trigger = getattr(potion, "trigger_potion", None)
            if trigger is not None:
                trigger()
            potion.mini_activate()
        self.activate()


@register
class StonedItem(ItemBase):
    """Stoned（Exclusive/Stoned.gd，Skill 无 cd）：canBlock=true；
    canAffect_global=hasTag(Stone) 或 Stone Golem；onPrepare 连接
    character_block_changed/character_damaged + 逐个 Stone 物 attacked→
    onStoneAttacked（命中 giveBlock(ceil(dam×p1/100))）；checkBlock 在
    block 由 0→>0 / →0 时加/减 damageResistance(p2=22)。
    csv：p1=65:blockfordam、p2=22:damreduction。"""

    NAME = "Stoned"

    def can_block(self) -> bool:
        return True

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.has_tag("Stone") or item.get_name() == "Stone Golem"

    def on_prepare(self) -> None:
        self.protection_active = False
        self.dam_reduction_given = 0.0
        ch = self.character()
        self.connect_for_combat(ch, ch.buffs[EventType.Block].signal_name,
                                "on_block_changed")
        self.connect_for_combat(ch, "character_damaged", "on_damaged")
        for item in ch.items:
            if item is not self and self.can_affect_global(item):
                self.connect_for_combat(item, "attacked",
                                        "on_stone_attacked")

    def on_stone_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_block(math.ceil(damage_res.damage
                                      * self.get_p_m("blockfordam") / 100.0),
                            True, damage_res.event)
            self.mini_activate()

    def on_damaged(self, _health_change, _event) -> None:
        self.check_block()

    def on_block_changed(self, _amount, _event) -> None:
        self.check_block()

    def check_block(self) -> None:
        dam_reduction = self.get_p_m("damreduction")
        if self.protection_active:
            if self.character().get_block() == 0:
                self.protection_active = False
                self.character().change_damage_resistance(-dam_reduction)
                self.dam_reduction_given -= dam_reduction
        elif self.character().get_block() > 0:
            self.protection_active = True
            self.character().change_damage_resistance(dam_reduction)
            self.dam_reduction_given += dam_reduction


@register
class FortunasKissItem(ItemBase):
    """Fortunas Kiss（Exclusive/FortunasKiss.gd，Skill cd=3.5，
    Priority.High+5）：canAffect=canModifyChance（baseChance>0）；onPrepare
    受影响物 addBonusChance(p1=35)；cd 周期 lucky≥p2(5) →
    giveRandomBuffs(1, 候选=Game.getBuffs() 去掉 Lucky)，否则 giveLucky(1)
    +activate。csv：p1=35:chance、p2=5:luckt。"""

    NAME = "Fortunas Kiss"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_modify_chance()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_chance(self.get_p(0))

    def do_cooldown_effect(self) -> None:
        if self.character().get_lucky() >= int(self.get_p_m("luckt")):
            stack_types = [t for t in range(EventType.Lucky, EventType.Heat + 1)
                           if t != EventType.Lucky]
            self.give_random_buffs(1, None, stack_types)
        else:
            self.give_lucky(1)
        self.activate()

    def get_trigger_priority(self) -> int:
        return 1005  # Priority.High(1000)+5


# ============================================================================
# S5.177-C 注册批 C2：宠物 Top7（real1 未注册频次序；vanilla
# Items/{Goobert,SteelGoobert,Jynxtorquilla}.gd + Items/Exclusive/{Shelly,
# FireShelly,Squirrel,ForestFriend,ThornElemental}.gd 直译）
# ============================================================================


def _steal_random_buff(item: ItemBase, num_buffs: int,
                       trigger_event=None) -> None:
    """stealRandomBuff（Item.gd:5485-5497）：从对手随机偷 num 层 buff。"""
    item.steal_random_buff(int(num_buffs), trigger_event)


# ============================================================================
# S5.193：起始套对称登记（vanilla 逐件直译：Food/Accessory/Weapon 效果面）
# 覆盖库=real2 events r1-3 未登记激活清单（unreg_stats_r13.json）按激活量排序；
# 每条类注记源码出处 + CSV 参数面。
# ============================================================================
@register
class FlyAgaricItem(FoodFamilyItem):
    """Fly Agaric（Reaper 起始件；Items/FlyAgaric.gd extends Food）：
    周期 inflictPoison(p1=1) + activate。csv：cd=3.5、p1=1（毒）。
    加速网=FoodFamilyItem 模板（Food.gd:7-9）。"""

    NAME = "Fly Agaric"

    def apply_periodic_effect(self) -> None:
        self.inflict_poison(self.get_p(0))


@register
class WandItem(PeriodicFamilyItem):
    """Wand（Mage 起始件；Items/Exclusive/Wand.gd）：周期
    giveLeastBuffs(1, character, null, [Mana, Lucky, Regeneration])，随后
    mana/luck/regen 任一 ≥ 阈值（p1=10/p2=10/p3=10）→
    removeMostBuffs(p5=1:use, use=true, 同候选) → giveEmpower(p4=1) +
    activate。csv：cd=3.3。"""

    NAME = "Wand"
    _BUFFS = (EventType.Mana, EventType.Lucky, EventType.Regeneration)

    def apply_periodic_effect(self) -> None:
        self.give_least_buffs(1, self.character(), None, self._BUFFS)
        character = self.character()
        # 条件在 giveLeastBuffs 之后读取（Wand.gd:14-20 顺序）
        if (character.get_mana() >= int(self.get_p(0))
                or character.get_lucky() >= int(self.get_p(1))
                or character.get_regeneration() >= int(self.get_p(2))):
            event = self.remove_most_buffs(int(self.get_p(4)), None, True,
                                           self._BUFFS)
            self.give_empower(int(self.get_p(3)), event)


@register
class BookofBasicsItem(PeriodicFamilyItem):
    """Book of Basics（Mage 起始件；Items/Exclusive/BookofBasics.gd）：
    onPrepare 计受影响（Spell）数——crafted +2 否则 +1 →
    bonusHealthFactor；周期 mana ≥ p1=1:manat → useMana →
    giveMaxHealth(p2=8:maxhealth + p3=3:maxhealth_spell × factor) +
    activate。csv：cd=5。剪：onSaleRoll 商店面（addBonusSalesChance）。"""

    NAME = "Book of Basics"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.bonus_health_factor = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Spell")

    def on_prepare(self) -> None:
        self.bonus_health_factor = 0
        for item in self.get_affected_items():
            self.bonus_health_factor += 2 if item.is_crafted() else 1

    def apply_periodic_effect(self) -> None:
        if self.character().get_mana() >= int(self.get_p(0)):
            event = self.use_mana(int(self.get_p(0)))
            self.give_max_health(
                self.get_p_m("maxhealth")
                + self.get_p_m("maxhealth_spell") * self.bonus_health_factor,
                event)


@register
class TwineItem(ItemBase):
    """Twine（Adventurer 起始件；Items/Exclusive/Twine.gd）：
    canAffect=canActivate；canAffect_secondary=isNeutral；onPrepare 逐一连接
    受影响物 activated → onTriggerItemActivated：
    chance = baseChance(chance 列=20) + 受影响 Secondary（Neutral 物）数 ×
    baseChance2(chance2 列=20) → giveMaxHealth(p1=2:health) + activate。"""

    NAME = "Twine"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.is_neutral()

    def on_prepare(self) -> None:
        for trigger_item in self.get_affected_items():
            self.connect_for_combat(trigger_item, "activated",
                                    "on_trigger_item_activated")

    def on_trigger_item_activated(self, event) -> None:
        total_chance = (self.get_base_chance()
                        + self.get_num_affected_items_secondary()
                        * self.get_base_chance2())
        if self.roll_chance(total_chance):
            self.give_max_health(self.get_p_m("health"), event)
            self.activate()


@register
class SliceofToastItem(FoodFamilyItem):
    """Slice of Toast（Fire*> 产物；Items/Exclusive/SliceofToast.gd）：
    周期 当前耐力 < p1=2.5:staminat → giveStamina(p2=0.5) 否则
    giveRegeneration(p3=1:regen) → activate。csv：cd=5。"""

    NAME = "Slice of Toast"

    def apply_periodic_effect(self) -> None:
        if self.character().get_current_stamina() < self.get_p(0):
            self.give_stamina(self.get_p(1))
        else:
            self.give_regeneration(self.get_p(2))


@register
class SliceofBreadItem(FoodFamilyItem):
    """Slice of Bread（Engineer 起始件；Items/Exclusive/SliceofBread.gd）：
    周期 当前耐力 < p1=2.5:staminat → giveStamina(p2=0.5) + activate。
    csv：cd=5。"""

    NAME = "Slice of Bread"

    def apply_periodic_effect(self) -> None:
        if self.character().get_current_stamina() < self.get_p(0):
            self.give_stamina(self.get_p(1))


@register
class BroccoliItem(FoodFamilyItem):
    """Broccoli（Adventurer 起始件；Items/Exclusive/Broccoli.gd）：
    周期 lucky ≥ p2=5:luckt → giveRegeneration(p3=2:regen) 否则
    giveLucky(p1=2:luck) + activate。csv：cd=6。"""

    NAME = "Broccoli"

    def apply_periodic_effect(self) -> None:
        if self.character().get_lucky() >= int(self.get_p(1)):
            self.give_regeneration(self.get_p(2))
        else:
            self.give_lucky(self.get_p(0))


@register
class CarrotItem(FoodFamilyItem):
    """Carrot（Ranger；Items/Carrot.gd）：周期 cleanseRandomDebuffs(1)，
    lucky ≥ p2=4:luckt 且 rollChance（chance=55）→ giveEmpower(1) +
    activate。csv：cd=2.7。"""

    NAME = "Carrot"

    def apply_periodic_effect(self) -> None:
        self.cleanse_random_debuffs(1)
        if (self.character().get_lucky() >= int(self.get_p(1))
                and self.roll_chance()):
            self.give_empower(1)


@register
class ShellTotemItem(ItemBase):
    """Shell Totem（Items/Exclusive/ShellTotem.gd，extends Item；csv
    type=Weapon 无伤害）：canAffect=hasType(Holy)；onPrepare
    changeStaminaFactor(-p3=15:stamina × 受影响 Holy 数)；周期
    useStamina()==Sufficient → 相对生命 > p1=70:healtht/100 →
    giveEmpower(1) 否则 heal(p2=8:heal) → activate。csv：cd=3.6、
    staminaCost=2。"""

    NAME = "Shell Totem"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        self.change_stamina_factor(-self.get_p(2)
                                   * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:          # StaminaResult.Sufficient
            if (self.character().get_relative_health()
                    > self.get_p(0) / 100.0):
                self.give_empower(1)
            else:
                self.heal()
            self.activate()


@register
class Whetstone2Item(WhetstoneItem):
    """Whetstone2（Crafting 产物 Forging Hammer*>Whetstone2；反编译源无
    独立脚本，同族场景变体脚本面=Items/Whetstone.gd（Whetstone3.gd 亦
    extends Whetstone.gd）：onCombatStart 给可强化（canBeEmpowered）受影响
    物 addBonusDamage(p1=1:dam) + activate。"""

    NAME = "Whetstone2"


@register
class ForgingHammerItem(Weapon):
    """Forging Hammer（Berserker 起始件；Items/Exclusive/ForgingHammer.gd）：
    onPrepare 连接 character_empower_changed →
    changeVaryingDamage(amount × p1=1)（empower 增量永久转攻）。
    csv：cd=3.5、staminaCost=0。"""

    NAME = "Forging Hammer"

    def on_prepare(self) -> None:
        self.ctx.event_bus.connect_event(
            self.character(), "character_empower_changed",
            self.on_empower_changed)

    def on_empower_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p(0))


@register
class TorchItem(EarlyHitWeaponItem):
    """Torch（Fire*> 产物；Items/Torch.gd）：命中且 rollChance（chance=25）
    → addBonusDamage(p1=1)（永久累加，本击伤害链已含）。csv：cd=1.4、
    staminaCost=1。"""

    NAME = "Torch"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.add_bonus_damage(self.get_p(0))


@register
class AxeItem(EarlyHitWeaponItem):
    """Axe（Berserker；Items/Exclusive/Axe.gd）：命中 →
    addBonusDamage(p1=1)（无 rollChance）。csv：cd=2、staminaCost=1.4。"""

    NAME = "Axe"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.add_bonus_damage(self.get_p(0))


@register
class DaggerItem(Weapon):
    """Dagger（Items/Dagger.gd）：prepare 连接对手 character_stunned →
    onStun → attack（对手被晕眩即额外攻击一次）。csv：cd=3.5、
    staminaCost=0。（CursedDagger/PoisonDagger 等源码同族继承。）"""

    NAME = "Dagger"

    def prepare(self) -> None:
        super().prepare()
        self.connect_for_combat(self.opponent(), "character_stunned",
                                "on_stun")

    def on_stun(self, trigger_event) -> None:
        self.attack(trigger_event)


@register
class PoisonDaggerItem(DaggerItem):
    """Poison Dagger（PoisonDagger.gd，extends Dagger）：命中即
    inflictPoison(p1=2)——毒 tick 每 2s 造成 stacks 伤害（Character 侧）；
    prepare/onStun 继承 Dagger（Dagger.gd:4-9，对手晕眩 → 额外攻击）。"""

    NAME = "Poison Dagger"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.inflict_poison(self.get_p(0), damage_res.event)


@register
class ShovelItem(OnHitWeaponItem):
    """Shovel（Items/Shovel.gd）：命中且 rollChance（chance=40）→
    inflictBlind(1)。csv：cd=2.4、staminaCost=1.7。剪：onShopEntered 挖掘
    生成物面（商店侧，战斗回放无消费方）。"""

    NAME = "Shovel"

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.inflict_blind(1, damage_res.event)


@register
class BoomerangItem(EarlyHitWeaponItem):
    """Boomerang（Items/Exclusive/Boomerang.gd extends Weapon）：
    onPreDealDamage_early 命中 → changeStaminaFactor(-p1=20:stamina)，
    rollChance（chance=50）→ stealRandomBuff(1)。csv：cd=2、
    staminaCost=1.7（Ranged）。"""

    NAME = "Boomerang"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.change_stamina_factor(-self.get_p(0))
            if self.roll_chance():
                self.steal_random_buff(1)


# ---------------------------------------------------------------------------
# S5.193 批二：起始套职业背包类物品（Bag 族战斗面直译；背包类物品内生效面 canApplyEffect）
# ---------------------------------------------------------------------------
@register
class BerserkerBagItem(BagFamilyItem):
    """Berserker Bag（Berserker 起始件；Exclusive/BerserkerBag.gd extends
    Bag）：canApplyEffect=item.hasCooldown()；onPrepare 连 character_damaged /
    battle_rage_started / battle_rage_ended；受击且未触发且相对生命 <
    p1=50:healtht/100-0.0001 → startBattleRage(self, p2=5.5:dur_rage, event)
    + activate（一局一次）；rage 开始 → 伤害抗性 +p4=25:damresistance、
    背包类物品内 cd 物 speed +p3=35:speed_rage/100；rage 结束反向。
    getTriggerPriority=Priority.High+10。"""

    NAME = "Berserker Bag"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")

    def on_damaged(self, _damage, event) -> None:
        if self.activated:
            return
        threshold = self.get_p_m("healtht") / 100.0 - 0.0001
        if self.character().get_relative_health() < threshold:
            self.activated = True
            self.character().start_battle_rage(self, self.get_p_m("dur_rage"),
                                               event)
            self.activate()

    def on_battle_rage_started(self, _event) -> None:
        self.character().change_damage_resistance(
            self.get_p_m("damresistance"))
        for item in self._deliver_items():
            if self.can_apply_effect(item):
                item.add_speed(self.get_p_m("speed_rage") / 100.0)

    def on_battle_rage_ended(self, _event) -> None:
        self.character().change_damage_resistance(
            -self.get_p_m("damresistance"))
        for item in self._deliver_items():
            if self.can_apply_effect(item):
                item.reduce_speed(self.get_p_m("speed_rage") / 100.0)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 10


@register
class ToolboxItem(BagFamilyItem):
    """Toolbox（Berserker；Exclusive/Toolbox.gd extends Bag，cd=5）：
    canApplyEffect=canBeEmpowered；onPrepare 连对手 character_attacked →
    onOpponentDamaged；onCombatStart 背包类物品内可强化物 reduceSpeed(p2=30:
    speedreduction/100) + addBonusDamageFactor(p1=30:dambonus/100)；
    自身狂暴中且命中且 damageSource.canApplyLifesteal → heal(ceil(p4=35:
    lifesteal/100×damage))；cd 周期 startBattleRage(p3=5.5:dur_rage) +
    onAfterEffectFinished（消费）。"""

    NAME = "Toolbox"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.connect_for_combat(self.opponent(), "character_attacked",
                                "on_opponent_damaged")

    def on_combat_start(self) -> None:
        for item in self._deliver_items():
            if self.can_apply_effect(item):
                item.reduce_speed(self.get_p_m("speedreduction") / 100.0)
                item.add_bonus_damage_factor(self.get_p_m("dambonus") / 100.0)

    def on_opponent_damaged(self, damage_res) -> None:
        if not self.character().is_battle_raging():
            return
        if (damage_res.has_hit()
                and damage_res.damage_source.can_apply_lifesteal()):
            amount = math.ceil(self.get_p_m("lifesteal") / 100.0
                               * damage_res.damage)
            self.heal(amount, damage_res.event)

    def do_cooldown_effect(self) -> None:
        self.character().start_battle_rage(self, self.get_p_m("dur_rage"))
        # S5.364：vanilla Toolbox.gd doCooldownEffect 尾=onAfterEffectFinished()
        # （Item.gd:5314-5318 = deactivateCooldown + consume）——旧译法只 consume，
        # 冷却被 rearm 无限续期 ⇒ 战怒每 5s 重启、抗性 +8 无界累积（疲劳僵局）。
        self.on_after_effect_finished()


@register
class ScholarBagItem(BagFamilyItem):
    """Scholar Bag（Mage 起始件；Exclusive/ScholarBag.gd extends Bag）：
    canApplyEffect=gainsStack(Mana)；onPrepare 背包类物品内生效物
    changeAmplificationChancePercent(Mana, chance=40:manadup) + 角色
    changeProtectionChance(Mana, chance2=50)；onCombatStart giveMana
    (p1=5:mana) + activate。"""

    NAME = "Scholar Bag"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.gains_stack("Mana")

    def on_prepare(self) -> None:
        for item in self._deliver_affected_items():
            item.change_amplification_chance_percent(EventType.Mana,
                                                     self.get_chance())
        self.character().change_protection_chance(EventType.Mana,
                                                  self.spec.chance2)

    def on_combat_start(self) -> None:
        self.give_mana(self.get_p_m("mana"))
        self.activate()


@register
class PuzzleboxItem(BagFamilyItem):
    """Puzzlebox（Mage；Exclusive/Puzzlebox.gd extends Bag，cd=5）：
    canApplyEffect=hasCooldown；onPrepare 背包类物品内生效物 reduceSpeed(p1=20:
    speed/100)；cd 触发一次 addSpeed((p1+p2)=20+50:speed2/100) +
    onAfterEffectFinished（deactivate+consume）。"""

    NAME = "Puzzlebox"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        for item in self._deliver_affected_items():
            item.reduce_speed(self.get_p_m("speed") / 100.0)

    def do_cooldown_effect(self) -> None:
        for item in self._deliver_affected_items():
            item.add_speed((self.get_p_m("speed")
                            + self.get_p_m("speed2")) / 100.0)
        # S5364A：vanilla Puzzlebox.gd:18 尾=onAfterEffectFinished()（旧译法只
        # consume → 缺 deactivateCooldown → cd 被 rearm 重触）。
        self.on_after_effect_finished()


@register
class SewingCaseItem(BagFamilyItem):
    """Sewing Case（Adventurer 起始件；Exclusive/SewingCase.gd extends Bag）：
    canApplyEffect=crafted 且（hasCooldown 或 gainsBuffs）；onPrepare 生效物
    addSpeed(p1=15:speed/100) + changeAmplificationChancePercent_allBuffs
    (chance=15:buffs)。"""

    NAME = "Sewing Case"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.is_crafted() and (item.has_cooldown()
                                      or item.gains_buffs())

    def on_prepare(self) -> None:
        for item in self._deliver_affected_items():
            item.add_speed(self.get_p_m("speed") / 100.0)
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())


@register
class VineweaveBasketItem(BagFamilyItem):
    """Vineweave Basket（Ranger 起始件；Exclusive/VineweaveBasket.gd extends
    Bag）：canApplyEffect=hasType(Nature)；onPrepare
    healAmp=p1=12:healamp + p2=5:ampbonus × 背包类物品内生效物数 →
    character.addHealingEfficiency(healAmp/100)。剪：onShopOpened/onSaleRoll
    商店促销面（战斗无消费方）。"""

    NAME = "Vineweave Basket"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        heal_amp = (self.get_p_m("healamp")
                    + self.get_p_m("ampbonus")
                    * len(self.get_scaled_affected_inside()))
        self.character().add_healing_efficiency(heal_amp / 100.0)


@register
class EngineerBoxItem(BagFamilyItem):
    """Engineer Box（Engineer 起始件；Exclusive/EngineerBox.gd extends Bag）：
    canApplyEffect=有 emitCharge 的背包类物品内容物（Battery 族）；onPrepare 连接生效物
    charge_emitted → onItemInsideEmittedCharge（入队 + ChargeTimer.start(delay
    =p1=5)）；表到点 → 出队首 emitCharge(p2=150:speed/100=1.5)；onCombatEnd
    停表清队。

    **ChargeTimer = Utility/MultiTimer.gd（S5.197）**：非重复计时器而是时间
    戳队列——正在计时中再 start(t) 只把 `now+t` 入队（不重置当前倒计时）；
    超时先发 multi_timeout（弹首发射器 emitCharge）再取下一时间戳：到期
    （≤0.05s）立即递归发多一个，否则按剩余差重定表。真机实证（real2 r1–3，
    23 场）：每次 emitCharge（cd 触发）后 ~5.05s 被重发一次（Generator
    真实激活≈自身 cd 流 ×2）；直接 emitCharge 不再发 charge_emitted
    → 重发不二次入队（与真机电池总激活=2 一致）。"""

    NAME = "Engineer Box"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.queued_emitters: list = []
        self.timestamps: list[float] = []      # MultiTimer 待处理时间戳
        self._charge_timer = None

    def can_apply_effect(self, item: ItemBase) -> bool:
        return hasattr(item, "emit_charge")

    def on_prepare(self) -> None:
        for item in self._deliver_affected_items():
            self.connect_for_combat(item, "charge_emitted",
                                    "on_item_inside_emitted_charge")

    def on_item_inside_emitted_charge(self, item) -> None:
        """onItemInsideEmittedCharge：入队 + ChargeTimer.start(delay)。"""
        self.queued_emitters.append(item)
        self._multi_start(self.get_p_m("delay"))

    def _multi_start(self, time_sec: float) -> None:
        """MultiTimer.start：计时中 → 只累积时间戳（不重置倒计时）。"""
        if self._charge_timer is None:
            self._charge_timer = self.ctx.register(
                time_sec, self.on_charge_timer_timeout)
        else:
            self.timestamps.append(self.ctx.loop.now + time_sec)

    def on_charge_timer_timeout(self) -> None:
        """MultiTimer.onTimeout：multi_timeout（弹首发射器）→ 下一时间戳。"""
        self._charge_timer = None
        if self.queued_emitters:
            emitter = self.queued_emitters.pop(0)
            emitter.emit_charge(self.get_p_m("speed") / 100.0)
        if self.timestamps:
            next_ts = self.timestamps.pop(0)
            dif = next_ts - self.ctx.loop.now
            if dif > 0.05:  # noqa: PLR2004 —— MultiTimer 到期容差
                self._multi_start(dif)
            else:
                self.on_charge_timer_timeout()

    def on_combat_end(self) -> None:
        if self._charge_timer is not None:
            self.ctx.loop.cancel(self._charge_timer)
            self._charge_timer = None
        self.queued_emitters.clear()
        self.timestamps.clear()


@register
class GooblingItem(GoobertFamilyItem):
    """Goobling（Items/Goobert.gd 参数变体，Pet Common）：星位激活计数
    p1=3 触发 heal(p2=4)；csv：p1=3:activations、p2=4:heal。"""

    NAME = "Goobling"


@register
class SteelGoobertItem(GoobertFamilyItem):
    """Steel Goobert（Items/SteelGoobert.gd extends Goobert，Pet Legendary
    block=16）：canAffect_secondary=canBeEmpowered；onPrepare（源码经
    Goobert.prepare → Item.prepare → onPrepare）收集次级受影响武器
    （getAffectedItems(Affected.Secondary)）；触发=Goobert 激活计数
    primary 邻居 activated 累计 p1=6（descriptor.cd=0 → hasCooldown 假）；
    doCooldownEffect 给次级受影响武器 addBonusDamage(p2=2) + giveBlock()；
    onCombatEnd 清名单。csv：p1=6:activations、p2=2:dam、block=16。"""

    NAME = "Steel Goobert"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_weapons: list[ItemBase] = []

    def can_affect_secondary(self, item: ItemBase) -> bool:
        """canAffect_secondary（SteelGoobert.gd:7-8）= item.canBeEmpowered()。"""
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        # Goobert.gd prepare()：重置计数 + 连接 primary activated（super），
        # 随后 SteelGoobert.onPrepare（SteelGoobert.gd:9-11）收集次级武器。
        super().on_prepare()
        self.affected_weapons = list(self.get_affected_items_secondary())

    def do_cooldown_effect(self) -> None:
        for item in self.affected_weapons:
            item.add_bonus_damage(self.get_p(1))
        self.give_block()

    def on_combat_end(self) -> None:
        self.affected_weapons.clear()


@register
class JynxTorquillaItem(ItemBase):
    """Jynx torquilla（Items/Jynxtorquilla.gd，Pet Legendary cd=3）：
    canAffect=hasCooldown；onPrepare numActivations=0；cd 周期（未达 p2=10
    次前）受影响物 addSpeed(p1/100=0.05) 并计数；对手 lucky>0 时
    removeLucky(p3=1)；activate。csv：p1=5:speed、p2=10:max、p3=1:luck。"""

    NAME = "Jynx torquilla"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.num_activations = 0

    def do_cooldown_effect(self) -> None:
        if self.num_activations < int(self.get_p_m("max")):
            speed = self.get_p_m("speed") / 100.0
            for item in self.get_affected_items():
                item.add_speed(speed)
            self.num_activations += 1
        if self.opponent().get_lucky() > 0:
            self.remove_lucky(int(self.get_p(2)))
        self.activate()


@register
class ShellyItem(ItemBase):
    """Shelly（Exclusive/Shelly.gd，Pet Rare cd=13，Priority.High）：
    canAffect=Potion；onPrepare 角色 debuff 保护概率 -chance(25) +
    addSpeed(p3/100×受影响数)；cd 周期 cleanseRandomDebuffs(p1=6) +
    heal(p2=40) + activate。csv：chance=25:cleanse、p1=6:debuffs、
    p2=40:heal、p3=20:speed。"""

    NAME = "Shelly"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def on_prepare(self) -> None:
        self.character().change_debuff_protection_chance(-self.get_chance())
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        self.cleanse_random_debuffs(int(self.get_p_m("debuffs")))
        self.heal()
        self.activate()

    def get_trigger_priority(self) -> int:
        return 1000  # Priority.High


@register
class FireShellyItem(ShellyItem):
    """Fire Shelly（Exclusive/FireShelly.gd extends Shelly，Pet Epic
    cd=12）：doCooldownEffect 先 giveHeat(p4=2) 再父类效果。"""

    NAME = "Fire Shelly"

    def do_cooldown_effect(self) -> None:
        self.give_heat(int(self.get_p(3)))
        super().do_cooldown_effect()


@register
class SquirrelItem(ItemBase):
    """Squirrel（Exclusive/Squirrel.gd extends ForestFriend，Pet Rare
    cd=4）：canAffect=Pet/Food；combatStart 受影响数>0 → addSpeed(数×
    p1/100=0.15)；cd 周期 stealRandomBuff(1)+activate。
    csv：p1=15:petspeed、p2=1:buffsteal。"""

    NAME = "Squirrel"

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Pet") or item.has_item_type("Food"))

    def combat_start(self) -> None:
        super().combat_start()
        n = self.get_num_affected_items()
        if n > 0:
            self.add_speed(n * self.get_p(0) / 100.0)

    def do_cooldown_effect(self) -> None:
        _steal_random_buff(self, 1)
        self.activate()


@register
class ThornElementalItem(ItemBase):
    """Thorn Elemental（Exclusive/ThornElemental.gd，Pet Unique cd=3）：
    canAffect=hasType(Nature)；onPrepare 角色 effect/ranged spikesLimit
    +p1/100(0.5)、spikesCritChancePercent +chance(10)×受影响数；cd 周期
    giveSpikes(p2=3)+activate。csv：chance=10:crit、p1=50:spikedam、
    p2=3:spikes。"""

    NAME = "Thorn Elemental"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        limit = self.get_p_m("spikedam") / 100.0
        self.character().change_effect_spikes_limit(limit)
        self.character().change_ranged_spikes_limit(limit)
        self.character().change_spikes_crit_chance_percent(
            self.get_chance() * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        self.give_spikes(int(self.get_p(1)))
        self.activate()


# ============================================================================
# S5.177-C 注册批 C3：宝石变体（real1 频次序；vanilla Items/Gems/{Topaz,
# Amethyst,BurningCoal,CorruptedCrystal,Ruby,Sapphire,Emerald}.gd 直译；
# 品阶共享脚本，Ruby/Sapphire/Emerald 余下变体补全）
# ============================================================================


def _remove_random_buffs(item: ItemBase, num_buffs: int,
                         trigger_event=None) -> None:
    """removeRandomBuffs（Item.gd:5478-5483）：从对手随机移除 num 层 buff。"""
    available = list(range(EventType.Lucky, EventType.Heat + 1))
    picked = item.pick_random_stacks(available, int(num_buffs),
                                     item.opponent())
    for buff, count in picked.items():
        item.opponent().lose_stacks(buff, count, item, trigger_event)


class _TopazGemMixin:
    """Topaz 模板（Topaz.gd 全效果面直译；无 cd，纯静态增益）。"""

    def prepare_inventory(self) -> None:
        """Topaz.gd prepareInventory：角色耐力回复 +p2/100。"""
        self.character().give_stamina_regeneration(self.get_p(1) / 100.0)

    def prepare_weapon(self) -> None:
        """Topaz.gd prepareWeapon：宿主 addSpeed(p1/100)。"""
        self.host.add_speed(self.get_p(0) / 100.0)

    def prepare_armor(self) -> None:
        """Topaz.gd prepareArmor：stun 抵抗 +power×chance、crit 抵抗
        +power×chance2。"""
        self.character().change_stun_resistance(
            self.get_gem_power() * self.get_chance())
        self.character().change_crit_resistance(
            self.get_gem_power() * self.get_chance2())


@register
class ChippedTopazItem(_TopazGemMixin, GemFamilyItem):
    """Chipped Topaz（Topaz.gd 参数变体）：chance=10、chance2=5:critresist、
    p1=10:attackspeed、p2=8:staminaregen。"""

    NAME = "Chipped Topaz"


@register
class FlawedTopazItem(_TopazGemMixin, GemFamilyItem):
    """Flawed Topaz（Topaz.gd 参数变体）：chance=15、chance2=7、
    p1=15、p2=12。"""

    NAME = "Flawed Topaz"


@register
class RegularTopazItem(_TopazGemMixin, GemFamilyItem):
    """Regular Topaz（Topaz.gd 参数变体）：chance=20、chance2=10、
    p1=20、p2=20。"""

    NAME = "Regular Topaz"


@register
class FlawlessTopazItem(_TopazGemMixin, GemFamilyItem):
    """Flawless Topaz（Topaz.gd 参数变体）：chance=30、chance2=15、
    p1=25、p2=30。"""

    NAME = "Flawless Topaz"


@register
class PerfectTopazItem(_TopazGemMixin, GemFamilyItem):
    """Perfect Topaz（Topaz.gd 参数变体）：chance=50、chance2=30、
    p1=40、p2=50。"""

    NAME = "Perfect Topaz"


class _AmethystGemMixin:
    """Amethyst 模板（Amethyst.gd 全效果面直译）。"""

    def do_cooldown_effect(self) -> None:
        """Amethyst.gd doCooldownEffect：cleanseRandomDebuffs(1)+activate
        （周期型，非单次）。"""
        self.cleanse_random_debuffs(1)
        self.activate()

    def prepare_weapon(self) -> None:
        """Amethyst.gd prepareWeapon：宿主 attacked → onAttack。"""
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        """Amethyst.gd onAttack：命中 rollChance → removeRandomBuffs(p2)。"""
        if damage_res.has_hit() and self.roll_chance():
            _remove_random_buffs(self, int(self.get_p(1)), damage_res.event)
            self.mini_activate()

    def prepare_armor(self) -> None:
        """Amethyst.gd prepareArmor：对手 reduceHealingEfficiency
        (power×p1/100)。"""
        self.opponent().reduce_healing_efficiency(
            self.get_gem_power() * self.get_p(0) / 100.0)


@register
class ChippedAmethystItem(_AmethystGemMixin, GemFamilyItem):
    """Chipped Amethyst（Amethyst.gd 参数变体）：cd=3.2、chance=25、
    p1=12:healingreduction、p2=1:buffs。"""

    NAME = "Chipped Amethyst"


@register
class FlawedAmethystItem(_AmethystGemMixin, GemFamilyItem):
    """Flawed Amethyst（Amethyst.gd 参数变体）：cd=2.5、chance=35、
    p1=18、p2=1:buffs。"""

    NAME = "Flawed Amethyst"


@register
class RegularAmethystItem(_AmethystGemMixin, GemFamilyItem):
    """Regular Amethyst（Amethyst.gd 参数变体）：cd=2、chance=50、
    p1=25、p2=1:buffs。"""

    NAME = "Regular Amethyst"


@register
class FlawlessAmethystItem(_AmethystGemMixin, GemFamilyItem):
    """Flawless Amethyst（Amethyst.gd 参数变体）：cd=1.6、chance=75、
    p1=30、p2=1:buffs。"""

    NAME = "Flawless Amethyst"


@register
class PerfectAmethystItem(_AmethystGemMixin, GemFamilyItem):
    """Perfect Amethyst（Amethyst.gd 参数变体）：cd=1、chance=70、
    p1=45、p2=2:buffs。"""

    NAME = "Perfect Amethyst"


@register
class FlawedRubyItem(_RubyGemMixin, GemFamilyItem):
    """Flawed Ruby（Ruby.gd 参数变体）：cd=5、p1=10、p2=15、p3=6、
    p4=150:lifesteal_factor。"""

    NAME = "Flawed Ruby"


@register
class RegularRubyItem(_RubyGemMixin, GemFamilyItem):
    """Regular Ruby（Ruby.gd 参数变体）：p1=15、p2=20、p3=10。"""

    NAME = "Regular Ruby"


@register
class FlawlessRubyItem(_RubyGemMixin, GemFamilyItem):
    """Flawless Ruby（Ruby.gd 参数变体）：p1=20、p2=25、p3=15。"""

    NAME = "Flawless Ruby"


@register
class PerfectRubyItem(_RubyGemMixin, GemFamilyItem):
    """Perfect Ruby（Ruby.gd 参数变体）：p1=35、p2=40、p3=35。"""

    NAME = "Perfect Ruby"


@register
class FlawedSapphireItem(_SapphireGemMixin, GemFamilyItem):
    """Flawed Sapphire（Sapphire.gd 参数变体）：cd=4.5、chance=25、
    p1=1、p2=5、p3=3、p4=1、p5=3。"""

    NAME = "Flawed Sapphire"


@register
class RegularSapphireItem(_SapphireGemMixin, GemFamilyItem):
    """Regular Sapphire（Sapphire.gd 参数变体）：cd=4、chance=40、
    p3=4、p5=4。"""

    NAME = "Regular Sapphire"


@register
class FlawlessSapphireItem(_SapphireGemMixin, GemFamilyItem):
    """Flawless Sapphire（Sapphire.gd 参数变体）：cd=3.5、chance=60、
    p3=5、p5=5。"""

    NAME = "Flawless Sapphire"


@register
class PerfectSapphireItem(_SapphireGemMixin, GemFamilyItem):
    """Perfect Sapphire（Sapphire.gd 参数变体）：cd=3、chance=100、
    p3=8、p5=8。"""

    NAME = "Perfect Sapphire"


@register
class RegularEmeraldItem(_EmeraldGemMixin, GemFamilyItem):
    """Regular Emerald（Emerald.gd 参数变体）：cd=4、chance=80、
    p1=1、p2=20:resist、p3=3:regen。"""

    NAME = "Regular Emerald"


@register
class FlawlessEmeraldItem(_EmeraldGemMixin, GemFamilyItem):
    """Flawless Emerald（Emerald.gd 参数变体）：cd=3.5、chance=80、
    p1=2、p2=25、p3=4。"""

    NAME = "Flawless Emerald"


@register
class PerfectEmeraldItem(_EmeraldGemMixin, GemFamilyItem):
    """Perfect Emerald（Emerald.gd 参数变体）：cd=3、chance=80、
    p1=4、p2=40、p3=7。"""

    NAME = "Perfect Emerald"


class _BurningCoalMixin:
    """Burning Coal 模板（BurningCoal.gd 全效果面直译）。"""

    def can_block(self) -> bool:
        """BurningCoal.gd canBlock()=false（block=12 仅 combatStartArmor 面）。"""
        return False

    def prepare_weapon(self) -> None:
        """BurningCoal.gd prepareWeapon：宿主 pre_deal_damage_early → preAttack。"""
        self.connect_for_combat(self.host, "pre_deal_damage_early",
                                "pre_attack")

    def pre_attack(self, damage_res) -> None:
        """BurningCoal.gd preAttack：命中 rollChance(12) → damage += p1(6)
        + giveHeat(p2=1)。p1 是 float ⇒ 写 `damage:int` 字段时向零截断（S5.650）。"""
        if damage_res.has_hit() and self.roll_chance():
            damage_res.damage = gd_int(damage_res.damage + self.get_p(0))
            self.give_heat(self.get_p(1))
            self.mini_activate()

    def prepare_armor(self) -> None:
        """BurningCoal.gd prepareArmor：Cold 抵抗层 +round(p3×power)
        （p3=7:coldresist）。"""
        self.character().buffs[EventType.Cold].change_resist_stacks(
            gd_round(self.get_p(2) * self.get_gem_power()))

    def combat_start_armor(self) -> None:
        """BurningCoal.gd combatStartArmor：giveBlock(block×power)。"""
        self.give_block(self.get_block() * self.get_gem_power())
        self.mini_activate()

    def do_cooldown_effect(self) -> None:
        """BurningCoal.gd doCooldownEffect：giveHeat(p4=2) +
        cleanseRandomDebuffs(p5=3) → onAfterEffectFinished（单次）。"""
        self.give_heat(self.get_p(3))
        self.cleanse_random_debuffs(int(self.get_p(4)))
        self.deactivate_cooldown()
        self.consume()


@register
class BurningCoalItem(_BurningCoalMixin, GemFamilyItem):
    """Burning Coal（BurningCoal.gd，Gem Rare cd=5）：chance=12、block=12、
    p1=6、p2=1、p3=7:coldresist、p4=2、p5=3。"""

    NAME = "Burning Coal"


@register
class CorruptedCrystalItem(GemFamilyItem):
    """Corrupted Crystal（Gems/CorruptedCrystal.gd，Gem Epic cd=3.9）：
    weapon 模式对手相对血量 <p1/100-0.0001 时宿主 addBonusDamageFactor
    (p2/100=0.5)（回血则撤回）；armor 模式对手 debuff 层累计每 p3=7 层
    giveBlock(power×p4=6)；cd 周期对手 addFatigueDamage(1)+
    takeFatigueDamage(self)+activate。csv：p1=30、p2=50、p3=7、p4=6。"""

    NAME = "Corrupted Crystal"

    def prepare_weapon(self) -> None:
        self.damage_bonus_applied = False
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "on_opponent_damaged")

    def on_opponent_damaged(self, _health_change, _event) -> None:
        threshold = self.get_p(0) / 100.0 - 0.0001
        factor = self.get_p(1) / 100.0
        if self.opponent().get_relative_health() < threshold:
            if not self.damage_bonus_applied:
                self.damage_bonus_applied = True
                self.host.add_bonus_damage_factor(factor)
        elif self.damage_bonus_applied:
            self.damage_bonus_applied = False
            self.host.reduce_bonus_damage_factor(factor)

    def prepare_armor(self) -> None:
        self.debuffs_inflicted = 0
        for debuff in (EventType.Poison, EventType.Blind, EventType.Cold):
            self.connect_for_combat(
                self.opponent(),
                self.opponent().buffs[debuff].signal_name,
                "on_opponent_debuffs_changed")

    def on_opponent_debuffs_changed(self, amount, event) -> None:
        if amount <= 0:
            return
        origin = event.origin
        ch = getattr(origin, "character", None)
        if ch is None or ch() is not self.character():
            return
        self.debuffs_inflicted += amount
        needed = int(self.get_p(2))
        activations = int(self.debuffs_inflicted / needed)
        self.debuffs_inflicted %= needed
        if activations > 0:
            self.give_block(self.get_gem_power() * self.get_p(3)
                            * activations, True, event)
            self.mini_activate()

    def do_cooldown_effect(self) -> None:
        self.opponent().add_fatigue_damage(1)
        self.opponent().take_fatigue_damage(self)
        self.activate()


# ============================================================================
# S5.177-C 注册批 C4：子类 Top5（real1 未注册频次序；vanilla
# Items/Exclusive/{SpiritBells,Turtle,CursedDagger,BrassKnuckles}.gd 直译；
# Mana Crystal（charge 传播面）拆到下一批）
# ============================================================================


def _multiply_buffs_limit(item: ItemBase, fraction: float, limit: int,
                          trigger_event=None) -> None:
    """multiplyBuffsLimit（Item.gd:5637-5646 + getStackFraction 5593-5634）：
    按 fraction 放大**自身**全部 buff 层数，总额封顶 limit；小数部分按
    overflow 降序补齐（Util.sortDict(dict, true) = 洗牌后降序）。算法体在
    ItemBase.get_stack_fraction（S5.204 起共享，charge 接收器的
    steal/removeBuffsFraction 同源）。"""
    table = item.get_stack_fraction(fraction, limit, target=item.character())
    if table is None:
        return
    target = item.character()
    for buff, count in table.items():
        if count > 0:
            item.give_stacks(target, buff, count, trigger_event)


@register
class SpiritBellsItem(LeatherHelmItem):
    """Spirit Bells（Exclusive/SpiritBells.gd extends LeatherHelm，
    Accessory Unique cd=8）：canAffect=Pet；getBuffDur=dur_base(p2=2) +
    dur_bonus(p3=1)×受影响数；cd 周期 multiplyBuffsLimit(p4/100=0.3,
    1000) → onAfterEffectFinished（单次）。商店面（onBought/onItemRoll
    灵伴加权）剪。"""

    NAME = "Spirit Bells"

    def is_affecting_distinct(self, color: int = 0) -> bool:
        """isAffectingDistinct（SpiritBells.gd:19-20）：仅主名单去重。"""
        return color == 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def get_buff_dur(self) -> float:
        return (self.get_p_m("dur_base")
                + self.get_p_m("dur_bonus") * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        _multiply_buffs_limit(self, self.get_p_m("buffs") / 100.0, 1000)
        self.deactivate_cooldown()
        self.consume()


@register
class TurtleItem(LeatherHelmItem):
    """Turtle（Exclusive/Turtle.gd extends LeatherHelm，Pet Unique cd=13）：
    canAffect=Shield；onPrepare 受影响盾 modifyParam(damblock,
    p2/100=1.0)；onPreCombatStart 父类窗 + 对手 changeDamageResistance
    (p1=35)；buffEnded 父类 + 对手移除；cd 周期 giveBlock(自身 block=60
    + maxHealth×p4/100=0.2) + activate。"""

    NAME = "Turtle"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Shield")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.modify_param("damblock", self.get_p(1) / 100.0)

    def on_pre_combat_start(self) -> None:
        super().on_pre_combat_start()
        self.opponent().change_damage_resistance(self.get_p(0))

    def buff_ended(self) -> None:
        super().buff_ended()
        self.opponent().change_damage_resistance(-self.get_p(0))

    def do_cooldown_effect(self) -> None:
        block_amount = (self.get_block()
                        + self.character().get_max_health()
                        * self.get_p(3) / 100.0)
        self.give_block(block_amount)
        self.activate()


@register
class CursedDaggerItem(DaggerItem):
    """Cursed Dagger（Exclusive/CursedDagger.gd extends Dagger，
    Melee Weapon Unique cd=2.8）：canAffect=canDamage；继承 Dagger
    眩晕额外攻击（Dagger.gd:4-9）；onPrepare 连对手
    debuff 信号；onPreDealDamage_early 命中 → inflictRandomDebuffs(p1=2)；
    onOpponentDebuffsChanged 自加 crit(chance=1×层)+accuracy(p2=1×层)，
    受影响物同加（武器额外 accuracy）。csv：chance=1:crit、p1=2:debuffs、
    p2=1:accuracy。"""

    NAME = "Cursed Dagger"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        for debuff in (EventType.Poison, EventType.Blind, EventType.Cold):
            self.connect_for_combat(
                self.opponent(),
                self.opponent().buffs[debuff].signal_name,
                "on_opponent_debuffs_changed")

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.inflict_random_debuffs(int(self.get_p(0)))

    def on_opponent_debuffs_changed(self, amount, _event) -> None:
        extra_crit = amount * self.get_chance()
        extra_accuracy = amount * self.get_p(1)
        self.add_crit_chance_percent(extra_crit)
        self.add_accuracy(extra_accuracy)
        for item in self.get_affected_items():
            item.add_crit_chance_percent(extra_crit)
            if item.is_weapon():
                item.add_accuracy(extra_accuracy)


@register
class BrassKnucklesItem(Weapon):
    """Brass Knuckles（Exclusive/BrassKnuckles.gd extends Weapon，
    Melee Weapon Unique cd=2.6）：canAffect=canDamage；onDealtDamage 命中
    → 自加 crit(chance2=5)+accuracy(p2=5)，受影响物同加（武器额外
    accuracy），rollChance(50) → stun(p1=0.3:dur_stun)；onPrepare 连
    角色 battle_rage_started/ended → 自身速度 ±p4/100=0.5。"""

    NAME = "Brass Knuckles"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        crit = self.get_chance2()
        accuracy = self.get_p(1)
        self.add_crit_chance_percent(crit)
        self.add_accuracy(accuracy)
        for item in self.get_affected_items():
            item.add_crit_chance_percent(crit)
            if item.is_weapon():
                item.add_accuracy(accuracy)
        if self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), damage_res.event)

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")

    def on_battle_rage_started(self, _event) -> None:
        # 注：csv p3 为空、p4=50:ragespeed —— sim catalog.parse_params 跳过
        # 空列（descriptor 固定长度数组语义差异）→ 位置 get_p(3) 取不到，
        # 此处用命名参数（坑候选 S5177C-1）。
        self.add_speed(self.get_p_m("ragespeed") / 100.0)

    def on_battle_rage_ended(self, _event) -> None:
        self.reduce_speed(self.get_p_m("ragespeed") / 100.0)


# ======================================================================
# S5.178：装配面复刻（P1-15 续）——Magic Ring pd 持久位 + ElectricalCharge
# 传播面。源码：Items/Exclusive/{MagicRing,Battery,Generator,CogBadge,
# ChargeSplitter,ManaCrystal,Resistor,Coil,PoisonGrenade}.gd +
# Items/ElectricalCharge.gd + Item.gd:5131-5168（sendCharge/chargeReceived/
# chargeLeft/changeChargedItemStat）。
# ======================================================================

# MagicRing.TriggerType（MagicRing.gd:10-15）
RING_START_OF_BATTLE = 0
RING_EVERY = 1
RING_PLAYER_LOW = 2
RING_OPPO_LOW = 3

# Game.eventTypeKeys 小写（CSV 参数名口径；MagicRing.gd:92 stackName）
RING_STACK_KEYS = {
    EventType.Lucky: "lucky",
    EventType.Regeneration: "regeneration",
    EventType.Vampirism: "vampirism",
    EventType.Spikes: "spikes",
    EventType.Mana: "mana",
    EventType.Empower: "empower",
    EventType.Heat: "heat",
    EventType.Poison: "poison",
    EventType.Blind: "blind",
    EventType.Cold: "cold",
}

# pd 消费面（combat_prepare._attach_pd_specs 用）
PD_RING_NAMES = ("Magic Ring", "Superior Ring")


def ring_decode_pd(pd: str, num_effects: int) -> list[tuple[int, int]]:
    """BitStream.fromGodotString + RingEffect.setFromEncoded 等价（S5.178）。

    MagicRing.getDataPersistentBits()=numEffects*6 bit（每 effect 2 bit
    trigger + 4 bit normalizedStack）；BitStream.toGodotString 每 6 bit 一组
    +62 → **每 effect 恰 1 字符**（6*numEffects 恒为 6 倍数，无末组补零）。
    """
    out: list[tuple[int, int]] = []
    for i in range(int(num_effects)):
        if i >= len(pd):
            raise ValueError(f"pd 串长度不足: {pd!r} < {num_effects}")
        v = ord(pd[i]) - 62
        if not 0 <= v < 64:
            raise ValueError(f"pd 字符非法: {pd[i]!r}")
        out.append(((v >> 4) & 0b11, (v & 0b1111) + EventType.Lucky))
    return out


def ring_encode_pd(effects) -> str:
    """RingEffect.push(triggerType,4)+push(normalizedStack,16) → pd 串。"""
    return "".join(chr(62 + ((int(t) << 4) | (int(s) - EventType.Lucky)))
                   for t, s in effects)


def roll_ring_pd(rng, num_effects: int) -> str:
    """环「新实例」randEffects 掷点（MagicRing.gd:180-190）。

    真机语义：非 just-crafted 环实例进场景 `_ready`（:167-178）→
    randEffects()，逐效果 `triggerType=Util.rng.randi_range(0,3)` +
    `stackType=Util.rng.randi_range(Lucky, Cold)`（序：trigger→stack）
    → getData 位流串。消费方（S5.324 批 4）：商店报价生成点 /
    生成物创建点——均在 run rng 流上按源码时刻消费（RNG 序变更=
    用户已批准 (b)）。

    机会节点判决点：逐效果两掷登记（`ring.pd_trigger`／`ring.pd_stack`，
    结果集与概率＝等概率区间），熔炼产物与购买触发的变体可枚举。"""
    from . import chance as chance_probe
    from .events import EventType as _ET
    eff = []
    for _ in range(int(num_effects)):
        t = int(rng.randi_range(0, 3))
        t = chance_probe.site_int("ring.pd_trigger", 0, 3, t)
        s = int(rng.randi_range(_ET.Lucky, _ET.Cold))
        s = chance_probe.site_int("ring.pd_stack", int(_ET.Lucky), int(_ET.Cold), s)
        eff.append((t, s))
    return ring_encode_pd(eff)


# ---------------------------------------------------------------- 类型面
# Item.Stack 位（Item.gd:96-107）：位 = 1<<(EventType-100)，与
# MagicRing.sortEffects 的 `gainedStacks|=2<<(stackType-Lucky)` 同构。
RING_STACK_BUFF_MASK = 254       # Stack.Buff = 2+4+..+128（Lucky..Heat 7 项）
RING_STACK_DEBUFF_MASK = 1792    # Stack.Debuff = 256+512+1024（Poison..Cold）
# stackToTypes（MagicRing.gd:16-27）
RING_STACK_TO_TYPE = {
    EventType.Lucky: "Nature", EventType.Spikes: "Nature",
    EventType.Regeneration: "Holy", EventType.Heat: "Fire",
    EventType.Vampirism: "Vampiric", EventType.Empower: "Holy",
    EventType.Mana: "Magic", EventType.Blind: "Dark",
    EventType.Cold: "Ice", EventType.Poison: "Nature",
}


def stack_bit(stack: int) -> int:
    """Item.Stack 位（Item.gd:96-107）：Block=1，Lucky=2，..，Cold=1024。"""
    return 1 << (int(stack) - 100)


@register
class MagicRingItem(ItemBase):
    """Magic Ring（MagicRing.gd Exclusive）：numEffects=getP("effects") 个
    (trigger, stack) 随机效果；装配时 RunData tuple["pd"] → setData 恢复。

    - hasCooldown()=Every in effectDict；hasStartofBattle()=StartOfBattle in
      effectDict（MagicRing.gd:58-62）；
    - onPrepare 重置两 low 标志并连 character_damaged（相对 HP 阈值
      healtht/healtht_opp ÷100，MagicRing.gd:26-27、64-85）；
    - giveStacksFromEffect：isBuff(stack)→自己，否则对手；量=round(getP(
      stack名)*getP("scale"+str(trigger+1)))，giveStacks 走 buffPowers 乘算；
    - pd 存在时 setData 恢复（Game.gd:2893-2896；S5.324 批 4：pd 在创建点
      定型，装配不再 randEffects——无本场 rng 消费）。
    剪：ringTypes/getTypes 类型面、gainedStacks 位图、表现层（MagicRing.gd:
    118-171 stone/symbol/textEffect）。
    """

    NAME = "Magic Ring"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.num_effects = int(self.get_p_m("effects"))
        self.effects: list[tuple[int, int]] = []
        self.effect_dict: dict[int, list[tuple[int, int]]] = {}
        self.player_low_triggered = False
        self.oppo_low_triggered = False
        self.gained_stacks = 0                 # sortEffects 汇总（类型面）
        self.ring_types: list[str] = []
        pd = spec.desc_named.get("pd")
        if isinstance(pd, str) and pd:
            self.set_data(pd)                  # Game.gd:2893-2896
            # S5.324 批 4 (b)：pd 已定型（报价/合成/数据面）→ 不再 randEffects
            # ——真机本场不再擩数（_ready 已在创建点发生过，消费在 run rng）。
        else:
            for _ in range(self.num_effects):  # 新建实例 _ready → randEffects
                t = int(ctx.rng.randi_range(0, 3))
                s = int(ctx.rng.randi_range(EventType.Lucky, EventType.Cold))
                self.effects.append((t, s))
        self.sort_effects()

    # ------------------------------------------------------------- pd 面
    def get_data(self) -> str:
        return ring_encode_pd(self.effects)

    def get_data_persistent_bits(self) -> int:
        return self.num_effects * 6

    def set_data(self, data: str) -> None:
        self.effects = ring_decode_pd(data, self.num_effects)

    def sort_effects(self) -> None:
        self.effect_dict = {}
        self.gained_stacks = 0                 # MagicRing.gd:116
        self.ring_types = []                   # MagicRing.gd:118
        for eff in self.effects:
            self.effect_dict.setdefault(eff[0], []).append(eff)
            self.gained_stacks |= stack_bit(eff[1])        # gd:132
            t = RING_STACK_TO_TYPE.get(eff[1])             # gd:134-136
            if t is not None and t not in self.ring_types:
                self.ring_types.append(t)

    # ------------------------------------------------------------- 类型面
    def gains_stack(self, stack_name: str) -> bool:
        """gainsStack（MagicRing.gd:155-156：gainedStacks & stackType 位）。"""
        try:
            t = int(EventType[stack_name])
        except KeyError:
            return False
        if not EventType.Block <= t <= EventType.Cold:
            return False
        return bool(self.gained_stacks & stack_bit(t))

    def gains_buffs(self) -> bool:
        """gainsBuffs（MagicRing.gd:158-159：gainedStacks & Stack.Buff）。"""
        return bool(self.gained_stacks & RING_STACK_BUFF_MASK)

    def inflicts_debuffs(self) -> bool:
        """inflictsDebuffs（MagicRing.gd:161-162：& Stack.Debuff）。"""
        return bool(self.gained_stacks & RING_STACK_DEBUFF_MASK)

    def has_item_type(self, type_name: str) -> bool:
        """hasType（MagicRing.gd:149-150）：ringTypes 或原 descriptor 类型。"""
        return type_name in self.ring_types or super().has_item_type(type_name)

    def get_types(self) -> list[str]:
        """getTypes（MagicRing.gd:146-147）：super.getTypes()+ringTypes。"""
        return super().get_types() + list(self.ring_types)

    def get_num_static_types(self) -> int:
        """getNumStaticTypes（MagicRing.gd:152-153）。"""
        return super().get_num_static_types() + len(self.ring_types)

    # ------------------------------------------------------------- 触发面
    def has_cooldown(self) -> bool:
        return RING_EVERY in self.effect_dict

    def has_start_of_battle(self) -> bool:
        return RING_START_OF_BATTLE in self.effect_dict

    def on_prepare(self) -> None:
        self.player_low_triggered = False
        self.oppo_low_triggered = False
        if RING_PLAYER_LOW in self.effect_dict:
            self.connect_for_combat(self.character(), "character_damaged",
                                    "on_damaged")
        if RING_OPPO_LOW in self.effect_dict:
            self.connect_for_combat(self.opponent(), "character_damaged",
                                    "on_oppo_damaged")

    def on_combat_start(self) -> None:
        for eff in self.effect_dict.get(RING_START_OF_BATTLE, []):
            self.give_stacks_from_effect(eff)

    def do_cooldown_effect(self) -> None:
        for eff in self.effect_dict.get(RING_EVERY, []):
            self.give_stacks_from_effect(eff)

    def on_damaged(self, _health_change, event=None) -> None:
        if self.player_low_triggered:
            return
        if self.get_relative_health() < self.get_p_m("healtht") / 100.0:
            self.player_low_triggered = True
            for eff in self.effect_dict.get(RING_PLAYER_LOW, []):
                self.give_stacks_from_effect(eff, event)

    def on_oppo_damaged(self, _health_change, event=None) -> None:
        if self.oppo_low_triggered:
            return
        if self.get_relative_opponent_health() < \
                self.get_p_m("healtht_opp") / 100.0:
            self.oppo_low_triggered = True
            for eff in self.effect_dict.get(RING_OPPO_LOW, []):
                self.give_stacks_from_effect(eff, event)

    def give_stacks_from_effect(self, effect, trigger_event=None) -> None:
        trigger, stack = effect
        target = (self.character() if is_buff(stack) else self.opponent())
        amount = gd_round(self.get_p_m(RING_STACK_KEYS[stack]) *
                          self.get_p_m("scale" + str(int(trigger) + 1)))
        self.give_stacks(target, stack, amount, trigger_event)
        self.activate()


@register
class SuperiorRingItem(MagicRingItem):
    """Superior Ring（同 MagicRing.gd 场景；effects=3 / scale 面见 CSV）。"""

    NAME = "Superior Ring"


# ----------------------------------------------------------------------
# ElectricalCharge 传播面（ElectricalCharge.gd + Item.gd:5131-5168）
# ----------------------------------------------------------------------

_CHARGE_COUNTS: dict[int, int] = {}   # ItemBase 直例（__slots__ 无 __dict__）兜底


def get_num_charges(item: ItemBase) -> int:
    """Item.numCharges（Item.gd:5140-5148）。"""
    n = getattr(item, "_num_charges", None)
    if n is None:
        return int(_CHARGE_COUNTS.get(id(item), 0))
    return int(n)


def _set_num_charges(item: ItemBase, n: int) -> None:
    try:
        item._num_charges = int(n)
    except AttributeError:            # __slots__ 直例（无 __dict__）
        _CHARGE_COUNTS[id(item)] = int(n)


def reacts_to_charges(item: ItemBase) -> bool:
    """Item.reactsToCharges（Item.gd:5147-5148）。"""
    return bool(getattr(item, "has_on_charge_received_effect", False)
                or getattr(item, "has_on_charge_left_effect", False))


#: charge 交付断标记字段（S5.493；spec.desc_named 内，值 = 目标 charge_id 集合）
CHARGE_CUT_FIELD = "charge_cut_ids"
#: charge 步级交付断标记字段（S5.521；spec.desc_named 内，值 = {(path, step)} 集合）
CHARGE_STEP_CUT_FIELD = "charge_cut_steps"


def charge_delivery_cut(charge, item: ItemBase) -> bool:
    """charge 交付断标记命中？（S5.493 运行期断算子；默认关闭零影响）。

    标记 = 发射器实例 `_charge_cut_ids`（装配期由装置写 spec.desc_named
    `charge_cut_ids`；口径 = 目标 charge_id = 归属基址 + 目标装配序，与
    `lightning_affects`/`charge_item_at` 同源）。命中的 (emitter, target)
    关系在目标侧交付入口（chargeReceived / chargeLeft）被跳过；无标记、
    非发射器 charge 参数（如 ThunderDrake 直调面传 self）→ False（常规
    路径逐位一致）。
    """
    emitter = getattr(charge, "emitter", None)
    if emitter is None:
        return False
    cut = getattr(emitter, "_charge_cut_ids", None)
    if not cut:
        return False
    cid = getattr(item, "_charge_id", None)
    return cid is not None and int(cid) in cut


def charge_received(item: ItemBase, charge) -> None:
    """Item.chargeReceived（Item.gd:5140-5143）。"""
    if charge_delivery_cut(charge, item):
        return
    _set_num_charges(item, get_num_charges(item) + 1)
    if getattr(item, "has_on_charge_received_effect", False):
        item.on_charge_received(charge)


def charge_left(item: ItemBase, charge) -> None:
    """Item.chargeLeft（Item.gd:5145-5148）。"""
    if charge_delivery_cut(charge, item):
        return
    _set_num_charges(item, get_num_charges(item) - 1)
    if getattr(item, "has_on_charge_left_effect", False):
        item.on_charge_left(charge)


class ElectricalCharge:
    """ElectricalCharge.gd 时间轴直译（表现层剪）。

    start()：duration=durPerTile*(n-1)（n=cells.size()）；t=0 进入 cells[1]；
    t=(k-1)*durPerTile 进入 cells[k]（k=2..n）；t=duration 进入 k=n（离开末
    格 → cur=null）。**cells[0] 是轨迹起点格，永不进入**（Battery 的
    (-1,-1)/Mana Crystal 的自身格即此语义）。每次进入：last=cur；
    cur=getItemInCell(该格)（非背包类物品碰撞格）；emitter.onChargeEnteredCell；
    cur!=last → last.chargeLeft + cur.chargeReceived。
    """

    def __init__(self, ctx: GameContext, emitter: "ChargeEmitterItem",
                 dur_per_tile: float, cells, speed_factor: float = 1.0,
                 path_index: int | None = None) -> None:
        self.ctx = ctx
        self.emitter = emitter
        self.cells = list(cells)
        # 路径下标（S5.521 步级交付断靶面；emit_charge 逐 path 枚举写入；
        # 直调 send_charge 未给 → None = 不参与步级断）
        self.path_index = (int(path_index) if path_index is not None
                           else None)
        self.dur_per_tile = float(dur_per_tile) / float(speed_factor)
        self.duration = self.dur_per_tile * (len(self.cells) - 1)
        self.last_charged_item = None
        self.cur_charged_item = None
        if len(self.cells) < 2:
            return
        self._enter(1)
        for k in range(2, len(self.cells) + 1):
            ctx.register((k - 1) * self.dur_per_tile, self._enter_fn(k))

    def _enter_fn(self, k: int):
        def fn() -> None:
            self._enter(k)
        return fn

    def _enter(self, cell_index: int) -> None:
        self.last_charged_item = self.cur_charged_item
        if cell_index >= len(self.cells):
            self.cur_charged_item = None
        else:
            cur = self.emitter.charge_item_at(self.cells[cell_index])
            # S5.493 交付断（源侧 onChargeEnteredCell 入口）：被标记的目标对该
            # 次进入不可见（= 不交付）；无标记 → 短路（常规路径逐位一致）。
            if cur is not None and self.emitter.charge_delivery_cut(cur):
                cur = None
            # S5.521 步级交付断（同入口，靶面 = (path, step)）：命中步该次进入
            # 不可见；无标记 → 短路（常规路径逐位一致）。
            if cur is not None and self.emitter.charge_step_cut(self.path_index,
                                                                cell_index):
                cur = None
            self.cur_charged_item = cur
        self.emitter.on_charge_entered_cell(self, cell_index)
        if self.cur_charged_item is not self.last_charged_item:
            if self.last_charged_item is not None:
                charge_left(self.last_charged_item, self)
            if self.cur_charged_item is not None:
                charge_received(self.cur_charged_item, self)


def _charge_cut_ids_from_spec(spec) -> frozenset:
    """spec.desc_named 的交付断标记 → frozenset[int]（缺省空集；非法硬错）。

    非发射器（无标记）与常规路径同价：空集只在成员查询前一次短路。
    """
    raw = (getattr(spec, "desc_named", None) or {}).get(CHARGE_CUT_FIELD)
    if raw is None:
        return frozenset()
    try:
        return frozenset(int(c) for c in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "spec %r 的 %s 非法（须为 charge_id 可迭代）: %r"
            % (getattr(spec, "name", "?"), CHARGE_CUT_FIELD, raw)) from exc


def _charge_step_cuts_from_spec(spec) -> frozenset:
    """spec.desc_named 的步级交付断标记 → frozenset[(path, step)]。

    缺省空集（非发射器/未打标记与常规路径同价：空集只在成员查询前一次
    短路）；元素非法 → 硬错（不静默）。
    """
    raw = (getattr(spec, "desc_named", None) or {}).get(CHARGE_STEP_CUT_FIELD)
    if raw is None:
        return frozenset()
    try:
        return frozenset((int(p), int(s)) for p, s in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "spec %r 的 %s 非法（须为 (path, step) 可迭代）: %r"
            % (getattr(spec, "name", "?"), CHARGE_STEP_CUT_FIELD, raw)
        ) from exc


class ChargeEmitterItem(ItemBase):
    """charge 发射器基类（Item.gd:5131-5138 sendCharge + 5151-5167 统计）。

    路径坐标系（S5.204 修正）：`CHARGE_PATHS` 为 **topLeft 相对**格（rot 0），
    首格=自身实体格 (0,0)。vanilla 常量是 collisionMap 局部格（如 Battery
    (-1,-1)），经 `getGlobalPointsForCells`（Item.gd:1040-1046）→
    `Inventory.getCellsForGlobalPositions` 映射到棋盘格；棋盘 topLeft
    （`getTopLeftCell` = occ 最小格）即 body 最小格 → 相对偏移 = 局部格 −
    body min。装配期 `combat_prepare._attach_charge_specs` 按 rot 旋转后写入
    spec.desc_named["charge_paths"]（战斗内无几何，见该函数）。

    charge 交付断（S5.493）：`_charge_cut_ids`（spec.desc_named
    `charge_cut_ids`，默认空集）——装置标记的 (emitter, target) 关系在
    `_enter`（源侧）/`chargeReceived`/`chargeLeft`（目标侧）三入口短路，
    其余 charge 行为不变。
    """

    CHARGE_PATHS: list = []          # 子类覆写：list[list[(dx,dy)]] topLeft 相对

    def get_charge_paths(self):
        """本实例应发路径：装配期旋转结果优先，未装配（单测手工面）回退类常量。"""
        pre = self.spec.desc_named.get("charge_paths")
        if pre:
            return pre
        return self.CHARGE_PATHS

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        # S5.493 交付断标记（装置写入 spec.desc_named；缺省空集=零影响）
        self._charge_cut_ids = _charge_cut_ids_from_spec(spec)
        # S5.521 步级交付断标记（同上；缺省空集=零影响）
        self._charge_cut_steps = _charge_step_cuts_from_spec(spec)

    def charge_step_cut(self, path_index: int | None, cell_index: int) -> bool:
        """本发射器在第 `path_index` 条路径第 `cell_index` 步的交付是否被断。

        默认（装置未打标记）空集 → 恒 False；`path_index=None`（直调
        `send_charge` 未给路径下标）→ 不参与步级断。
        """
        cut = self._charge_cut_steps
        if not cut or path_index is None:
            return False
        return (int(path_index), int(cell_index)) in cut

    def charge_delivery_cut(self, item: ItemBase) -> bool:
        """本发射器 → item 的 charge 交付是否被断（实例级标记；S5.493）。

        默认（装置未打标记）`_charge_cut_ids` 为空集 → 恒 False。
        """
        cut = self._charge_cut_ids
        if not cut or item is None:
            return False
        cid = getattr(item, "_charge_id", None)
        return cid is not None and int(cid) in cut

    def charge_item_at(self, offset):
        """inventory.getItemInCell（Inventory.gd:740-746）：该格物品实例。

        S5.452 T2 补齐：消融掩码 M_edge(i,j,"lightning")（发射器→充能目标）
        在充电链查找层过滤——被掩码的目标对充电不可见（等价 getItemInCell
        找不到）；无掩码（常规路径）恒不命中，默认路径零影响。
        """
        cell = (int(self._charge_origin[0]) + int(offset[0]),
                int(self._charge_origin[1]) + int(offset[1]))
        cid = self._charge_cells.get(cell)
        if cid is None:
            return None
        for it in self.character().items:
            if getattr(it, "_charge_id", None) == cid:
                if self._exp_edge_blocked(it, "lightning"):
                    return None
                return it
        return None

    def send_charge(self, dur_per_tile: float, cells,
                    speed_factor: float = 1.0, event=None,
                    path_index: int | None = None) -> None:
        ElectricalCharge(self.ctx, self, dur_per_tile, cells, speed_factor,
                         path_index=path_index)

    def emit_charge(self, speed_factor: float = 1.0, paths=None) -> None:
        """Item.emitCharge（各发射器覆写）：activate + sendCharge（**不含**
        charge_emitted 信号——真机该信号由调用点各自 emitSignal，
        EngineerBox 直调 emitCharge 时不得重入队；S5.197）。"""
        event = self.activate()
        dur = self.get_p_m("dur")
        for pi, path in enumerate(self.get_charge_paths() if paths is None
                                  else paths):
            self.send_charge(dur, path, speed_factor, event, path_index=pi)

    def emit_charge_announce(self, speed_factor: float = 1.0,
                             paths=None) -> None:
        """发射器自身调用点模式（Battery/Generator onCombatStart 等）：
        `emitCharge(); EventBus.emitSignal(self,"charge_emitted",[self])`。"""
        self.emit_charge(speed_factor, paths)
        self.ctx.event_bus.emit_signal(self, "charge_emitted", [self])

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        pass

    def change_charged_item_stat(self, charge, cell_index: int,
                                 flat_val: float, val_per_tile: float) -> None:
        """Item.changeChargedItemStat（Item.gd:5152-5168）。"""
        previous_val = flat_val + (cell_index - 2) * val_per_tile
        new_val = previous_val + val_per_tile
        last = charge.last_charged_item
        cur = charge.cur_charged_item
        if last is not None:
            if cur is None:
                self.charged_item_stat_change(last, -previous_val)
            elif cur is last:
                self.charged_item_stat_change(cur, val_per_tile)
            else:
                self.charged_item_stat_change(last, -previous_val)
                self.charged_item_stat_change(cur, new_val)
        elif cur is not None:
            self.charged_item_stat_change(cur, new_val)

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        pass


@register
class BatteryItem(ChargeEmitterItem):
    """Battery（Battery.gd Exclusive）：onCombatStart emitCharge（activate +
    charge_emitted）；路径自身格起向上 5 格（chargeCells 局部 (-1,-1)..
    (-1,-5)，topLeft 相对 (0,0)..(0,-4)；首格起点不充能）；每进入格
    addSpeed(speed/100 + (cellIndex-1)*speed2/100)（changeChargedItemStat
    flat=speed/100、perTile=speed2/100）。Priority.High+5。"""

    NAME = "Battery"
    CHARGE_PATHS = [[(0, 0), (0, -1), (0, -2), (0, -3), (0, -4)]]

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.has_cooldown() or reacts_to_charges(item)

    def on_combat_start(self) -> None:
        self.emit_charge_announce()

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index,
                                      self.get_p_m("speed") / 100.0,
                                      self.get_p_m("speed2") / 100.0)

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.add_speed(value)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 5


@register
class GeneratorItem(ChargeEmitterItem):
    """Generator（Generator.gd Exclusive）：onCombatStart + 周期（useStamina
    成功才发）emitCharge；路径 chargeCells 局部 (-1,-1),(-1,-2),(-2,-3),
    (-2,-4),(-1,-5),(0,-5) → topLeft 相对 (0,0),(0,-1),(-1,-2),(-1,-3),
    (0,-4),(1,-4)；同 Battery 的 speed 面。Priority.High+5。"""

    NAME = "Generator"
    CHARGE_PATHS = [[(0, 0), (0, -1), (-1, -2), (-1, -3), (0, -4),
                     (1, -4)]]

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.has_cooldown() or reacts_to_charges(item)

    def on_combat_start(self) -> None:
        self.emit_charge_announce()

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:      # StaminaResult.Sufficient
            self.emit_charge_announce()

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index,
                                      self.get_p_m("speed") / 100.0,
                                      self.get_p_m("speed2") / 100.0)

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.add_speed(value)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 5


@register
class CogBadgeItem(ChargeEmitterItem):
    """Cog Badge（CogBadge.gd Exclusive）：cd=4 触发 emitCharge 一次后停 cd
    （onAfterEffectFinished(false)=deactivate 不 consume）；14 格环形
    路径（chargeCells 局部 (-1,-1)..(2,-1) 环，topLeft 相对同形平移 (+1,+1)）；
    同 Battery 的 speed 面。Priority.High+5。
    剪：onShopEntered 产 Cog（商店跨轮面，S5.176b 域）/onAdd-remove
    Inventory 职业面/getRelatedItems。"""

    NAME = "Cog Badge"
    CHARGE_PATHS = [[(0, 0), (0, -1), (0, -2), (0, -3), (-1, -2),
                     (-2, -1), (-3, 0), (-2, 1), (-1, 2), (0, 3), (1, 2),
                     (2, 1), (3, 0), (2, -1)]]

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.has_cooldown() or reacts_to_charges(item)

    def do_cooldown_effect(self) -> None:
        self.emit_charge_announce()
        # S5364A：vanilla CogBadge.gd:34 尾=onAfterEffectFinished(false)
        # （Item.gd:5314-5318 = deactivateCooldown + 不 consume）——整场仅发射一次。
        self.on_after_effect_finished(False)

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index,
                                      self.get_p_m("speed") / 100.0,
                                      self.get_p_m("speed2") / 100.0)

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.add_speed(value)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 5


@register
class ChargeSplitterItem(ChargeEmitterItem):
    """Charge Splitter（ChargeSplitter.gd Exclusive）：onChargeReceived 首次
    触发 emitCharge（两条 7 格路径）；cd=5 触发一次：heat>=heatt → useHeat +
    giveLucky + giveBlock，收尾 onAfterEffectFinished（无条件一次性）；
    每进入格 changeAmplificationChancePercent_allBuffs(
    getChance() + (cellIndex-1)*getChance2())。"""

    NAME = "Charge Splitter"
    # has_method("onChargeReceived") 实例链（Item.gd:500-503；ChargeSplitter.gd:
    # 29-33）——reactsToCharges 判据（Item.gd:5147-5148）。
    has_on_charge_received_effect = True
    CHARGE_PATHS = [
        [(0, 0), (-1, 0), (-1, 1), (-1, 2), (-2, 2), (-3, 2), (-3, 1)],
        [(0, 0), (1, 0), (1, -1), (1, -2), (2, -2), (3, -2), (3, -1)],
    ]

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False

    def on_prepare(self) -> None:
        self.has_activated = False

    def can_affect_lightning(self, item: ItemBase) -> bool:
        """canAffect_lightning（ChargeSplitter.gd:26-27）= item.gainsBuffs()
        or item.reactsToCharges()。"""
        return item.gains_buffs() or reacts_to_charges(item)

    def do_cooldown_effect(self) -> None:
        if self.character().get_heat() >= int(self.get_p_m("heatt")):
            event = self.use_heat(int(self.get_p_m("heatt")))
            self.give_lucky(self.get_p_m("luck"), event)
            self.give_block(self.get_block(), True, event)
        # S5364A：vanilla ChargeSplitter.gd:20 尾=onAfterEffectFinished()
        # （无条件，1 空格缩进=函数体层级）——整场仅触发一次（heat 不足也停）。
        self.on_after_effect_finished()

    def on_charge_received(self, _charge) -> None:
        if not self.has_activated:
            self.has_activated = True
            self.emit_charge_announce()

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index, self.get_chance(),
                                      self.get_chance2())

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.change_amplification_chance_percent_all_buffs(value)


@register
class ManaCrystalItem(ChargeEmitterItem):
    """Mana Crystal（ManaCrystal.gd Exclusive）：周期 cd=5.5 → 4 条路径各发
    charge（左 3 格/上 2 格/右 3 格/下 2 格，起点=自身格；chargeCells 局部
    坐标 body min=(0,0) → topLeft 相对同值）；每进入格且 cur!=last → 对
    Magic 类型物 giveMana(mana2)，否则 giveMana(mana1)。"""

    NAME = "Mana Crystal"
    CHARGE_PATHS = [
        [(0, 0), (-1, 0), (-2, 0), (-3, 0)],
        [(0, 0), (0, -1), (0, -2)],
        [(0, 0), (1, 0), (2, 0), (3, 0)],
        [(0, 0), (0, 1), (0, 2)],
    ]

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return True

    def do_cooldown_effect(self) -> None:
        self.emit_charge_announce()

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        cur = charge.cur_charged_item
        if cur is not None and cur is not charge.last_charged_item:
            if cur.has_item_type("Magic"):
                self.give_mana(self.get_p_m("mana2"))
            else:
                self.give_mana(self.get_p_m("mana1"))


@register
class ResistorItem(ItemBase):
    """Resistor（Resistor.gd Exclusive）：onChargeReceived → 己方 heat 未达
    heatt 时 giveHeat(heat)+miniActivate（否则 Failed 动画，表现层剪）。"""

    NAME = "Resistor"
    has_on_charge_received_effect = True

    def on_charge_received(self, _charge) -> None:
        if self.character().get_heat() < int(self.get_p_m("heatt")):
            self.give_heat(int(self.get_p_m("heat")))
            self.mini_activate()


@register
class CoilItem(ItemBase):
    """Coil（Coil.gd Exclusive）：onChargeReceived → 激活数 < max 时
    stealRandomBuff(buffs) + miniActivate；达 max → consumed。"""

    NAME = "Coil"
    has_on_charge_received_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.num_activations = 0

    def on_prepare(self) -> None:
        self.num_activations = 0

    def on_charge_received(self, _charge) -> None:
        max_act = int(self.get_p_m("max"))
        if self.num_activations < max_act:
            self.num_activations += 1
            _steal_random_buff(self, int(self.get_p_m("buffs")))
            if self.num_activations == max_act:
                self.consumed = True
            self.mini_activate()


@register
class PoisonGrenadeItem(ItemBase):
    """Poison Grenade（PoisonGrenade.gd Exclusive）：cd=10 触发一次 →
    inflictPoison(poison)+selfInflictPoison(poison2) 后 onAfterEffectFinished
    （deactivate+consume）；onChargeReceived →
    advanceCooldownSeconds(cdadvance)+miniActivate。
    剪：onLuckChanged 毒暴击几率面（character_lucky_changed 连接）。"""

    NAME = "Poison Grenade"
    has_on_charge_received_effect = True

    def do_cooldown_effect(self) -> None:
        self.inflict_poison(self.get_p_m("poison"))
        self.self_inflict_poison(self.get_p_m("poison2"))
        # S5364A：vanilla PoisonGrenade.gd:22 尾=onAfterEffectFinished()
        # （Item.gd:5314-5318 = deactivateCooldown + consume）——整场仅触发一次。
        self.on_after_effect_finished()

    def on_charge_received(self, _charge) -> None:
        self.advance_cooldown_seconds(self.get_p_m("cdadvance"))
        self.mini_activate()


# ============================================================================
# S5.200 B1 G7-W 武器批（vanilla 逐件直译：9 件武器，按 real2 r1-3 激活量
# 降序；CSV 面=ItemData_e.csv（f6 键控），行内注记列名参数）
# ============================================================================


@register
class SpearItem(Weapon):
    """Spear（Items/Spear.gd）：affectsEmpty(color)=true、canAffect=false
    （无受影响物名单）；onPrepare：totalBlockRemoval=blockRemoval ×
    getNumEmptyAffectedCells()（受影响星孔中背包类物品内空格数）；
    onPreDealDamage_late（命中分支内）：removeBlock(totalBlockRemoval)。
    空格数=布局装配期几何输入（board_parse.assemble → ItemSpec.
    empty_affected_cells；isCellEmpty=容器格且未占据，Inventory.gd:716）。
    csv：id14 cd=1.5 dam 3-8 accuracy=85 stamina=1、p1=4:blockremoval。"""

    NAME = "Spear"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_late_effect = True
        self.total_block_removal = 0

    def affects_empty(self, color: int = 0) -> bool:  # noqa: ARG002
        return True

    def can_affect(self, item: ItemBase) -> bool:  # noqa: ARG002
        return False

    def on_prepare(self) -> None:
        self.total_block_removal = (int(self.get_p_m("blockremoval"))
                                    * self.get_num_empty_affected_cells())

    def on_pre_deal_damage_late(self, damage_res) -> None:
        self.remove_block(self.total_block_removal)


@register
class BurningSwordItem(Weapon):
    """Burning Sword（Items/Exclusive/BurningSword.gd）：canAffect=
    canBeEmpowered；onPrepare 连 character_heat_changed → onHeatChanged
    （amount>0 才计）：heatCounter+=amount → bonus=heatCounter//heatt
    （GDScript3 int/int 整数除法）→ bonus>0 时 bonusDamage=p3:bonusdam×bonus
    逐受影响物 addBonusDamage + 自身 addBonusDamage；末尾 heatCounter%=heatt
    （余数留到下轮，粒子剪）。onPreDealDamage_early：命中且 rollChance
    （chance=60）→ giveHeat(p1:heat=1)。
    csv：id228 cd=1.6 dam 2-4 accuracy=90 stamina=1。"""

    NAME = "Burning Sword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.heat_counter = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.heat_counter = 0
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")

    def on_heat_changed(self, amount, _event) -> None:
        if amount <= 0:
            return
        self.heat_counter += int(amount)
        heat_needed = int(self.get_p_m("heatt"))
        if heat_needed <= 0:
            return
        bonus = self.heat_counter // heat_needed
        if bonus > 0:
            bonus_damage = self.get_p(2) * bonus
            for item in self.get_affected_items():
                item.add_bonus_damage(bonus_damage)
            self.add_bonus_damage(bonus_damage)
        self.heat_counter %= heat_needed

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.give_heat(int(self.get_p_m("heat")))


@register
class HungryBladeItem(Weapon):
    """Hungry Blade（Items/HungryBlade.gd）：onPrepare 连
    character_vampirism_changed → onVampirismChanged：addMaxDamage(amount)
    （只加 max 面）；onCombatStart：giveVampirism(p1=1)+activate(null,false,
    false)（表现跳动画剪）；onPreDealDamage_early：命中且
    getRegeneration()≥p2(=1) → event=useRegeneration(p2) +
    giveVampirism(p3,event)。
    csv：id28 cd=1.6 dam 3-6 accuracy=90 stamina=1、p1/p2/p3=1。"""

    NAME = "Hungry Blade"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self._has_on_combat_start = True

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_vampirism_changed",
                                "on_vampirism_changed")

    def on_combat_start(self) -> None:
        self.give_vampirism(int(self.get_p(0)))
        self.activate(None, False, False)

    def on_vampirism_changed(self, amount, _event) -> None:
        self.add_max_damage(amount)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        regen_needed = int(self.get_p(1))
        if self.character().get_regeneration() >= regen_needed:
            event = self.use_regeneration(regen_needed)
            self.give_vampirism(int(self.get_p(2)), event)


@register
class DaggerangItem(DaggerItem):
    """Daggerang（Items/Exclusive/Daggerang.gd，extends Dagger——prepare 连
    对手 character_stunned→attack 语义继承 DaggerItem）；早钩子：命中 →
    changeStaminaFactor(-stamina(=20))（下击耐力消耗 -20%）+ rollChance
    （chance=70:steal）→ stealRandomBuff(1)。
    csv：id418 Ranged cd=2 dam 4-5 accuracy=90 stamina=1.5、p1=20:stamina。"""

    NAME = "Daggerang"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.change_stamina_factor(-self.get_p_m("stamina"))
        if self.roll_chance():
            self.steal_random_buff(1)


@register
class OnionCutterItem(EarlyHitWeaponItem):
    """Onion Cutter（Items/Exclusive/OnionCutter.gd）：canAffect=
    hasType(Food)；onPrepare：addSpeed(speed/100 × getNumAffectedItems())
    （受影响 Food 数 × 15% 速度）；onPreDealDamage_early：命中 →
    opponent().changeDamageResistance(-dam(=2))。
    csv：id513 cd=1.4 dam 2-4 accuracy=90 stamina=0.5、p1=2:dam
    p2=15:speed。"""

    NAME = "Onion Cutter"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.opponent().change_damage_resistance(-self.get_p_m("dam"))


@register
class ThornWhipItem(EarlyHitWeaponItem):
    """Thorn Whip（Items/ThornWhip.gd）：onPrepare 连
    character_spikes_changed → onSpikesChanged：changeVaryingDamage(
    p1(=1)×amount)（=addBonusDamage(d, removable=false)，正负都进 bonus
    伤害面）；onPreDealDamage_early：命中 → giveSpikes(1)（自增尖刺，
    经信号回路叠加自身伤害）。
    csv：id27 cd=2.2 dam 4-9 accuracy=80 stamina=2.2、p1=1。"""

    NAME = "Thorn Whip"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_spikes_changed",
                                "on_spikes_changed")

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_spikes(1)

    def on_spikes_changed(self, amount, _event) -> None:
        self.change_varying_damage(self.get_p(0) * amount)


@register
class RibSawBladeItem(EarlyHitWeaponItem):
    """Rib Saw Blade（Items/RibSawBlade.gd）：onPrepare 收集对手
    INVENTORY.getItems() 中 canBeEmpowered 者（sim=opponent().items，
    快照序）；onPreDealDamage_early：命中 → 逐武器 purgeDamage(dam(=1))
    （只清可移除 bonus 伤害，removableDam 上限内三字段同扣）+ 自身
    addBonusDamage(bonusdam(=0.5))（久战削对方武器、自身累积）。
    csv：id43 cd=1.8 dam 8-10 accuracy=90 stamina=1.5、p1=1:dam
    p2=0.5:bonusdam。"""

    NAME = "Rib Saw Blade"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.opponent_weapons: list = []

    def on_prepare(self) -> None:
        self.opponent_weapons = [it for it in self.opponent().items
                                 if it.can_be_empowered()]

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        for weapon in self.opponent_weapons:
            weapon.purge_damage(self.get_p_m("dam"))
        self.add_bonus_damage(self.get_p_m("bonusdam"))


@register
class WrenchItem(OnHitWeaponItem):
    """Wrench（Items/Exclusive/Wrench.gd）：canAffect=gainsBuffs、
    canAffect_secondary=canDamage；onDealtDamage（命中）：主名单首件
    changeAmplificiationChancePercent_allBuffs(chance(=10)) + 次级名单首件
    changeCritChancePercent(chance2(=10))（源码拼写 Amplificiation）。
    次级名单几何（tile6 次级星）该版 item_master 未收录 → v0 沿用同
    affected 名单 + can_affect_secondary 过滤（Twine/Dark Lantern 同约定）。
    csv：id447 cd=2.2 dam 3-7 accuracy=85 stamina=1、chance=10:duplicate
    chance2=10:crit。"""

    NAME = "Wrench"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_buffs()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        item1 = self.get_first_affected_item(0)  # Affected.Primary
        if item1 is not None:
            item1.change_amplification_chance_percent_all_buffs(
                self.get_chance())
        item2 = self.get_first_affected_item(2)  # Affected.Secondary
        if item2 is not None:
            item2.change_crit_chance_percent(self.get_chance2())


@register
class ClawsofAttackItem(EarlyHitWeaponItem):
    """Claws of Attack（Items/ClawsofAttack.gd）：onPrepare 连
    character_spikes_changed → onSpikesChanged：clawsBonus=min(p1=5 ×
    getSpikes(), p2=1000)/100.0，addSpeed(clawsBonus-lastSpeedBonus)（增量
    式更新，避免重复计速度）；onPreDealDamage_early：命中 → attackCounter+1，
    满 p3(=4) 击 giveEmpower(1)+清零。（onShopEntered 重置计数——sim 每场
    重建实例，跨商店状态天然隔离。）
    csv：id118 cd=1.6 dam 4-5 accuracy=90 stamina=0.5、p1=5:speedperspike
    p2=1000:maxspeed p3=4:attackst。"""

    NAME = "Claws of Attack"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.attack_counter = 0
        self.last_speed_bonus = 0.0

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_spikes_changed",
                                "on_spikes_changed")

    def on_spikes_changed(self, _amount, _event) -> None:
        claws_bonus = min(self.get_p(0) * self.character().get_spikes(),
                          self.get_p(1)) / 100.0
        self.add_speed(claws_bonus - self.last_speed_bonus)
        self.last_speed_bonus = claws_bonus

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.attack_counter += 1
        if self.attack_counter == int(self.get_p(2)):
            self.give_empower(1)
            self.attack_counter = 0


# ============================================================================
# S5.202 B1b 剩余武器批（vanilla 逐件直译：委派清单 26 件，其中
# Artifact Stone Cold 已由 S5.197 落地（StoneItem 子类）→ 本段 25 件；
# CSV 面=ItemData_e.csv（f6 键控），行内注记列名参数）。组 A=无新基建直译件。
# ============================================================================


@register
class MoltenDaggerItem(DaggerItem):
    """Molten Dagger（Exclusive/MoltenDagger.gd，extends Dagger）：命中且
    自热 ≥ heatt(p1=1) → addBonusDamage(bonusDam=p2=2) + useHeat(1)
    （early 钩子在伤害滚动前 → 本击伤害即含新 bonus）。继承 Dagger 眩晕
    额外攻击（prepare 连对手 character_stunned）。csv：cd=3.5 dam 3-7
    acc=95 stamina=0。"""

    NAME = "Molten Dagger"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        heat_needed = int(self.get_p(0))
        if self.character().get_heat() >= heat_needed:
            self.add_bonus_damage(self.get_p(1))
            self.use_heat(heat_needed)


@register
class SpectralDaggerItem(DaggerItem):
    """Spectral Dagger（SpectralDagger.gd，extends Dagger）：命中 →
    tryUseMana(manacost=p1=1) 成功 → 本击 damage += p2:dam=6 +
    damageSource.makeSpectral（清 CanBeBlocked → 无视格挡）。继承 Dagger
    眩晕额外攻击。csv：cd=2.5 dam 2-3 acc=95 stamina=0、Magic。"""

    NAME = "Spectral Dagger"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        event = self.try_use_mana(self.get_p(0), damage_res.event)
        if event is not None:
            damage_res.damage += int(self.get_p(1))
            damage_res.damage_source.make_spectral()


@register
class MagicStaffItem(Weapon):
    """Magic Staff（MagicStaff.gd）：onPreDealDamage_early（无命中门控 ——
    miss 也耗 mana）→ tryUseMana(manat=p1=3) 成功 → 本击 damage +=
    dam_temp(p2=6) + addBonusDamage(dam_perm=p3=2)（bonus 亦入本击）。
    csv：cd=1.8 dam 6-8 acc=90 stamina=1、Ranged Magic。"""

    NAME = "Magic Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        event = self.try_use_mana(self.get_p_m("manat"), damage_res.event)
        if event is not None:
            damage_res.damage += int(self.get_p_m("dam_temp"))
            self.add_bonus_damage(self.get_p_m("dam_perm"))


@register
class SnowStickItem(EarlyHitWeaponItem):
    """Snow Stick（Exclusive/SnowStick.gd）：命中 → inflictCold(cold=p1=3)
    + 自冷 giveStacks(character(), Cold, cold2=p2=2)。csv：cd=2.1 dam 6-9
    acc=95 stamina=1.2、Ice。"""

    NAME = "Snow Stick"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.inflict_cold(self.get_p_m("cold"))
        self.give_stacks(self.character(), EventType.Cold,
                         self.get_p_m("cold2"))


@register
class DarksaberItem(EarlyHitWeaponItem):
    """Darksaber（Darksaber.gd）：onPrepare connectToOpponentDebuffs（
    Poison/Blind/Cold 三信号）→ 对手 debuff 变化 changeVaryingDamage
    (damperdebuff=p1=0.5 × amount)；early（无命中门控）→ tryUseMana
    (mana=p2=1) 成功 → inflictBlind(blind=p3=1)。csv：cd=1.5 dam 12-17
    acc=95 stamina=1、Dark。"""

    NAME = "Darksaber"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_prepare(self) -> None:
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.connect_for_combat(self.opponent(),
                                    self.opponent().buffs[debuff].signal_name,
                                    "_on_debuffs_changed")

    def _on_debuffs_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p(0))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        event = self.try_use_mana(self.get_p(1), damage_res.event)
        if event is not None:
            self.inflict_blind(self.get_p(2), event)


@register
class ManathirstItem(Weapon):
    """Manathirst（Manathirst.gd）：onPrepare 连 character_mana_changed →
    获 mana（amount>0）累计 manaGained；每满 manat=p1=30 → 扣 30 +
    stealLife(dam=p2=10 + 自身 vampirism, lifesteal=p3=100/100)；
    onDealtDamage 命中 → giveMana(mana=p4=2)。csv：cd=1.4 dam 5-7
    acc=200 stamina=0.5、Magic Vampiric。"""

    NAME = "Manathirst"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        self.mana_gained = 0

    def on_prepare(self) -> None:
        self.mana_gained = 0
        self.connect_for_combat(self.character(), "character_mana_changed",
                                "_on_mana_changed")

    def _on_mana_changed(self, amount, event) -> None:
        if amount <= 0:
            return
        self.mana_gained += int(amount)
        needed = int(self.get_p(0))
        if self.mana_gained >= needed:
            self.mana_gained -= needed
            self.steal_life(self.get_p(1)
                            + self.character().get_vampirism(),
                            self.get_p(2) / 100.0, event)

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_mana(int(self.get_p(3)), damage_res.event)


@register
class RubyWhelpItem(Weapon):
    """Ruby Whelp（RubyWhelp.gd）：onPreCombatStart giveReflectStacks
    (reflect=p2=3)；onCombatStart giveHeat(heat=p1=5) + activate(null,false)。
    csv：cd=2.1 dam 5-10 acc=90 stamina=0、Ranged Pet Fire。"""

    NAME = "Ruby Whelp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_pre_combat_start(self) -> None:
        self.give_reflect_stacks(int(self.get_p(1)))

    def on_combat_start(self) -> None:
        self.give_heat(int(self.get_p(0)))
        self.activate(None, False)


@register
class BloodyDaggerItem(DaggerItem):
    """Bloody Dagger（BloodyDagger.gd，extends Dagger）：canAffect=
    hasType(Vampiric)；命中 → vampirism 累计未满上限(p2=5) 时
    giveVampirism(vampirism=p1=1) 并累计；受影响物非空 → heal(受影响数 ×
    heal=4)。继承 Dagger 眩晕额外攻击。csv：cd=2.1 dam 5-7 acc=95
    stamina=0、Vampiric。"""

    NAME = "Bloody Dagger"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.vampirism_stacks = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Vampiric")

    def on_prepare(self) -> None:
        self.vampirism_stacks = 0

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if self.vampirism_stacks < int(self.get_p(1)):
            self.give_vampirism(self.get_p(0))
            self.vampirism_stacks += int(self.get_p(0))
        num_affected = self.get_num_affected_items()
        if num_affected > 0:
            self.heal(num_affected * self.get_p_m("heal"))


@register
class BloodthorneItem(EarlyHitWeaponItem):
    """Bloodthorne（Bloodthorne.gd）：onPrepare 连 character
    _vampirism_changed / character_spikes_changed → 各自
    changeVaryingDamage(amount)（正负同路）；命中 → 再生 ≥ regenNeeded
    (p1=1) → useRegeneration(1) + giveVampirism(p2=1) + giveSpikes(p3=1)。
    csv：cd=1.6 dam 4-8 acc=90 stamina=1.5、Vampiric Nature。"""

    NAME = "Bloodthorne"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_vampirism_changed",
                                "_on_stat_changed")
        self.connect_for_combat(self.character(), "character_spikes_changed",
                                "_on_stat_changed")

    def _on_stat_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        needed = int(self.get_p(0))
        if self.character().get_regeneration() >= needed:
            event = self.use_regeneration(needed)
            self.give_vampirism(self.get_p(1), event)
            self.give_spikes(self.get_p(2), event)


@register
class WarScytheItem(EarlyHitWeaponItem):
    """War Scythe（Exclusive/WarScythe.gd）：canAffect=gainsStack(Poison)；
    onPrepare 受影响物 giveBuffPower(Poison,1)；命中且对手毒 ≥ poisont=5
    → 对手 losePoison(5,self) + addCritChancePercent(chance=10) +
    addCritSeverity(critdam=20/100)。csv：cd=1.4 dam 10-14 acc=90
    stamina=0.8、Dark。"""

    NAME = "War Scythe"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Poison")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Poison, 1)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        needed = int(self.get_p(0))
        if self.opponent().get_poison() >= needed:
            self.opponent().lose_poison(needed, self)
            self.add_crit_chance_percent(self.get_chance())
            self.add_crit_severity(self.get_p(1) / 100.0)


@register
class VampiricScytheItem(Weapon):
    """Vampiric Scythe（VampiricScythe.gd）：canAffect=gainsStack
    (Vampirism)；onPrepare 受影响物 giveBuffPower(Vampirism,1) + 连
    character_vampirism_changed → 速度增量 min(p1=5 × vampirism, p2=200)
    /100（增量式更新避免重复计速）。csv：cd=4 dam 10-16 acc=90
    stamina=0、Vampiric。"""

    NAME = "Vampiric Scythe"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.last_speed_bonus = 0.0

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Vampirism")

    def on_prepare(self) -> None:
        self.last_speed_bonus = 0.0
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Vampirism, 1)
        self.connect_for_combat(self.character(),
                                "character_vampirism_changed",
                                "_on_vampirism_changed")

    def _on_vampirism_changed(self, _amount, _event) -> None:
        bonus = min(self.get_p(0) * self.character().get_vampirism(),
                    self.get_p(1)) / 100.0
        self.add_speed(bonus - self.last_speed_bonus)
        self.last_speed_bonus = bonus


@register
class FrostbiteItem(EarlyHitWeaponItem):
    """Frostbite（Exclusive/Frostbite.gd）：onPrepare 连自身
    character_vampirism_changed（→变动伤害）与对手 character_cold_changed
    （→变动伤害 dam=p2=0.4 × amount；对手 cold ≥ coldNeeded=p3=30 且未给过
    → giveVampirism(vampirism=p4=12)）；命中且 rollChance（chance=45）→
    inflictCold(cold=p1=1)。csv：cd=1.7 dam 4-7 acc=90 stamina=1、Ice
    Vampiric。"""

    NAME = "Frostbite"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.gave_vampirism = False

    def on_prepare(self) -> None:
        self.gave_vampirism = False
        self.connect_for_combat(self.character(),
                                "character_vampirism_changed",
                                "_on_vampirism_changed")
        self.connect_for_combat(self.opponent(), "character_cold_changed",
                                "_on_opponent_cold_changed")

    def _on_vampirism_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount)

    def _on_opponent_cold_changed(self, amount, event) -> None:
        self.change_varying_damage(self.get_p(1) * amount)
        if (not self.gave_vampirism
                and self.opponent().get_cold() >= int(self.get_p(2))):
            self.gave_vampirism = True
            self.give_vampirism(int(self.get_p(3)), event)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.inflict_cold(self.get_p(0))


@register
class ThornbloomItem(EarlyHitWeaponItem):
    """Thornbloom（Exclusive/Thornbloom.gd）：onPrepare 连 character
    _empower_changed / character_spikes_changed；尖刺变化 →
    changeVaryingDamage(damperspike=1 × amount)；empower 变化(amount>0) →
    giveMaxHealth(maxhealth=11 × amount)；命中 → giveSpikes(spikes=1)，
    rollChance（chance=60）再 giveEmpower(empower=1)。csv：cd=2.1
    dam 7-12 acc=80 stamina=2.1、Nature。"""

    NAME = "Thornbloom"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_empower_changed",
                                "_on_empower_changed")
        self.connect_for_combat(self.character(), "character_spikes_changed",
                                "_on_spikes_changed")

    def _on_spikes_changed(self, amount, _event) -> None:
        self.change_varying_damage(self.get_p_m("damperspike") * amount)

    def _on_empower_changed(self, amount, event) -> None:
        if amount > 0:
            self.give_max_health(self.get_p_m("maxhealth") * amount, event)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.give_spikes(self.get_p_m("spikes"))
        if self.roll_chance():
            self.give_empower(self.get_p_m("empower"))


@register
class ThornShortbowItem(OnHitWeaponItem):
    """Thorn Shortbow（Exclusive/ThornShortbow.gd）：命中且 rollChance
    （chance=50）→ giveSpikes(1)（带 damageRes.event）。csv：cd=1.7
    dam 2-3 acc=85 stamina=0.7、Bow Nature。"""

    NAME = "Thorn Shortbow"

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.give_spikes(1, damage_res.event)


@register
class LuckyShortbowItem(EarlyHitWeaponItem):
    """Lucky Shortbow（Exclusive/LuckyShortbow.gd）：命中且 rollChance
    （chance=90）→ giveLucky(1)（无 event）。csv：cd=1.7 dam 3-4
    acc=100 stamina=0.7、Bow Nature。"""

    NAME = "Lucky Shortbow"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.give_lucky(1)


@register
class PandamoniumItem(Weapon):
    """Pandamonium（Pandamonium.gd）：canAffect=hasType(Food)；onPrepare
    逐件受影响 Food 连 activated 信号 + 对手毒暴击率
    changePoisonCritChancePercent(受影响数 × chance=4)；Food 激活 →
    inflictPoison(p1=1)。getCraftingOffset（合成位移）为商店/合成面，sim
    无合成位移消费方，剪（注记）。csv：cd=2 dam 9-11 acc=90 stamina=0.7、
    Dark。"""

    NAME = "Pandamonium"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "_on_food_activated")
        self.opponent().change_poison_crit_chance_percent(
            self.get_num_affected_items() * self.get_chance())

    def _on_food_activated(self, _event) -> None:
        self.inflict_poison(self.get_p(0))


@register
class ArtifactStoneHeatItem(StoneItem):
    """Artifact Stone Heat（Exclusive/ArtifactStoneHeat.gd，extends Stone）：
    canAffect=canBeEmpowered；onPrepare 连 character_heat_changed；自热 ≥
    阈值(p2=10) 且未触发 → 受影响武器逐件 addBonusDamage(p3=8)（一次）；
    preHit（late 钩子，覆盖 Stone 的卸格挡）→ giveHeat(p1=3)。弹药面继承
    Stone（1/场，Bag of Stones 可拉 9000）。csv：cd=4 dam 4-6 acc=90
    stamina=0、Ranged Fire。"""

    NAME = "Artifact Stone Heat"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.dmg_bonus_active = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.dmg_bonus_active = False
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "_on_heat_changed")

    def _on_heat_changed(self, amount, _event) -> None:
        if self.dmg_bonus_active or amount <= 0:
            return
        if self.character().get_heat() >= int(self.get_p(1)):
            self.dmg_bonus_active = True
            for weapon in self.get_affected_items():
                weapon.add_bonus_damage(self.get_p(2))

    def pre_hit(self) -> None:
        self.give_heat(self.get_p(0))


# ============================================================================
# S5.202 B1b 组 B：格挡/空格/热机制件（blockremoval 系 + 对手 buff 监听）
# ============================================================================


@register
class MoltenSpearItem(Weapon):
    """Molten Spear（Exclusive/MoltenSpear.gd）：affectsEmpty=true；
    canAffect=hasType(Fire)；onPrepare totalBlockRemoval=blockremoval(p1=5) ×
    (受影响 Fire 数 + 空格数)；early：未命中且自热 ≥ heatt=1 → 本击
    damage += missdam=5、hit=true（miss 转命中）+ useHeat(1)；late（命中
    分支，Character.gd:593）：removeBlock(totalBlockRemoval)。csv：cd=1.5
    dam 3-8 acc=65 stamina=1、Fire。"""

    NAME = "Molten Spear"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.has_pre_deal_damage_late_effect = True
        self.total_block_removal = 0

    def affects_empty(self, color: int = 0) -> bool:  # noqa: ARG002
        return True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def on_prepare(self) -> None:
        self.total_block_removal = int(
            self.get_p_m("blockremoval")
            * (self.get_num_affected_type("Fire")
               + self.get_num_empty_affected_cells()))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            return
        heat_needed = int(self.get_p_m("heatt"))
        if self.character().get_heat() >= heat_needed:
            damage_res.damage += int(self.get_p_m("missdam"))
            damage_res.hit = True
            self.use_heat(heat_needed)

    def on_pre_deal_damage_late(self, damage_res) -> None:  # noqa: ARG002
        self.remove_block(self.total_block_removal)


@register
class PoisonSpearItem(Weapon):
    """Poison Spear（Exclusive/PoisonSpear.gd）：affectsEmpty=true；
    canAffect=hasType(Nature)；onPrepare blockRemoval=blockremoval(p1=6) ×
    (空格数 + 受影响物数)；late（命中分支）→ inflictPoison(poison=3) +
    selfInflictPoison(poison2=2) + removeBlock(blockRemoval)。csv：cd=1.5
    dam 9-14 acc=85 stamina=1。"""

    NAME = "Poison Spear"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_late_effect = True
        self.block_removal = 0

    def affects_empty(self, color: int = 0) -> bool:  # noqa: ARG002
        return True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.block_removal = int(
            self.get_p_m("blockremoval")
            * (self.get_num_empty_affected_cells()
               + self.get_num_affected_items()))

    def on_pre_deal_damage_late(self, damage_res) -> None:  # noqa: ARG002
        self.inflict_poison(self.get_p_m("poison"))
        self.self_inflict_poison(self.get_p_m("poison2"))
        self.remove_block(self.block_removal)


@register
class HalberdItem(Weapon):
    """Halberd（Exclusive/Halberd.gd）：canBlock=true；affectsEmpty=true；
    canAffect=canBlock（受影响物 block>0）；onPrepare totalBlockRemoval=
    blockremoval(p2=4) × (受影响物数 + 空格数) + 受影响物逐件
    giveBuffPower(Block, blockfactor=35/100)；early 命中 →
    addBonusDamage(dam=1)（亦入本击）；late：卸对手 block
    min(当前 block, total)，溢出部分 giveBlock(toGive, true)。csv：cd=2
    dam 3-6 acc=85 stamina=1.4。"""

    NAME = "Halberd"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.has_pre_deal_damage_late_effect = True
        self.total_block_removal = 0

    def can_block(self) -> bool:
        return True

    def affects_empty(self, color: int = 0) -> bool:  # noqa: ARG002
        return True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def on_prepare(self) -> None:
        self.total_block_removal = int(
            self.get_p_m("blockremoval")
            * (self.get_num_affected_items()
               + self.get_num_empty_affected_cells()))
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block,
                                 self.get_p_m("blockfactor") / 100.0)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.add_bonus_damage(self.get_p_m("dam"))

    def on_pre_deal_damage_late(self, damage_res) -> None:
        cur_block = self.opponent().get_block()
        to_remove = min(cur_block, self.total_block_removal)
        self.remove_block(to_remove, damage_res.event)
        to_give = self.total_block_removal - to_remove
        if to_give > 0:
            self.give_block(to_give, True, damage_res.event)


@register
class ChainWhipItem(EarlyHitWeaponItem):
    """Chain Whip（Exclusive/ChainWhip.gd）：onPrepare connectToOpponentBuffs
    （Lucky..Heat 七信号）→ 对手 buff 减少（amount<0）且 origin=己方 Item
    → buffsPurged 累计 + addBonusDamage(-amount × bonusdam=p3=1)；命中 →
    removeRandomBuffs(purge=p1=2)；自身 BattleRage 中 → heal(heal=p2=17)。
    csv：cd=2.4 dam 4-9 acc=85 stamina=2.1、Holy。"""

    NAME = "Chain Whip"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.buffs_purged = 0

    def on_prepare(self) -> None:
        self.buffs_purged = 0
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.connect_for_combat(self.opponent(),
                                    self.opponent().buffs[buff].signal_name,
                                    "_on_opponent_buffs_changed")

    def _on_opponent_buffs_changed(self, amount, event) -> None:
        if amount >= 0:
            return
        origin = event.origin
        if (isinstance(origin, ItemBase)
                and origin.character() is self.character()):
            self.buffs_purged += -amount
            self.add_bonus_damage(-amount * self.get_p(2))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        _remove_random_buffs(self, int(self.get_p(0)), damage_res.event)
        if self.character().is_battle_raging():
            self.heal()


# ============================================================================
# S5.202 B1b 组 C：新基建件（Bow 族攻击钩子 / Food 攻击 / 耀眼之光）
# ============================================================================


class BowFamilyItem(Weapon):
    """弓族模板（Items/Bow.gd 直译）：canAffect=isWeapon；prepare 取受影响
    首件武器（Affected.Primary 名单）连接其 attacked 信号 → onWeaponAttacked
    （攻击结算钩子由**受影响的武器**攻击时触发，非本弓自身出招）；combatEnd
    清引用。剪：activationParticles/light 表现面。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_weapon: ItemBase | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_weapon()

    def prepare(self) -> None:
        self.affected_weapon = self.get_first_affected_item()
        if self.affected_weapon is not None:
            self.connect_for_combat(self.affected_weapon, "attacked",
                                    "on_weapon_attacked")
        super().prepare()

    def on_weapon_attacked(self, damage_res) -> None:  # noqa: ARG002
        pass

    def combat_end(self) -> None:
        super().combat_end()
        self.affected_weapon = None


@register
class PoisonBowItem(BowFamilyItem):
    """Poison Bow（PoisonBow.gd，extends Bow）：受影响**首件武器**命中
    （Bow.prepare 连接其 attacked → onWeaponAttacked）时按
    attackEffectCount=1+rollDoubleAttackEffect() 重复计次累积**那件武器**的
    命中伤害 damage_acc；出招（doCooldownEffect）先按
    damage_acc/p1=5:damforpoison 给对手毒（余数保留）再打伤害；
    对手毒 stacks 变化 → changeVaryingDamage(amount×p2=0.5)（永久加攻）。
    onPrepare=damageAcc 清零 + 连对手毒信号；setState/粒子=表现剪。
    弓族注册修正（S5.486）：本类继承 BowFamilyItem（受影响武器连接与
    prepare 由族模板提供；原实现误沿自身命中钩子累积）。"""

    NAME = "Poison Bow"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_acc = 0

    def has_attack_effect(self) -> bool:
        """hasAttackEffect（PoisonBow.gd:6-7）覆写恒 true（Enchanted Weapons
        canAffect 消费）。"""
        return True

    def on_prepare(self) -> None:
        self.damage_acc = 0
        self.ctx.event_bus.connect_event(
            self.opponent(), "character_poison_changed",
            self._on_opponent_poison_changed)

    def on_weapon_attacked(self, damage_res) -> None:
        """onWeaponAttacked（PoisonBow.gd:11-17）：受影响武器命中 →
        attackEffectCount=1+rollDoubleAttackEffect 次累加 damageRes.damage
        （damageAcc:int（PoisonBow.gd:4）→ 逐次累加即截断）。"""
        if damage_res.has_hit():
            count = 1 + self.roll_double_attack_effect()
            for _ in range(count):
                self.damage_acc = int(self.damage_acc + damage_res.damage)

    def do_cooldown_effect(self):
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            per = int(self.get_p(0))    # damagePerPoison:int（PoisonBow.gd:3）
            poison_stacks = self.damage_acc // per
            self.inflict_poison(poison_stacks, None)
            self.damage_acc %= per
            res = self.deal_damage()
            self.activate(res)

    def _on_opponent_poison_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p(1))


@register
class BowandArrowItem(BowFamilyItem):
    """Bow and Arrow（BowandArrow.gd，extends Bow）：受影响武器命中时
    onWeaponAttacked（受 attackEffectCount=1+rollDoubleAttackEffect 重复
    计次）→ 每次 bonusDmg += bonusDmgPerHit(p1=1)（上限 maxDmg=p2=7）+
    addBonusDamage(1)；本次有加 → setState。onPrepare bonusDmg=0。
    csv：id? cd=3 dam 6-9 acc=85 stamina=1.2、Bow。"""

    NAME = "Bow and Arrow"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.bonus_dmg = 0

    def has_attack_effect(self) -> bool:
        """hasAttackEffect（BowandArrow.gd:6-7）覆写恒 true（Enchanted
        Weapons canAffect 消费）。"""
        return True

    def on_prepare(self) -> None:
        self.bonus_dmg = 0

    def on_weapon_attacked(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        dmg_added = False
        count = 1 + self.roll_double_attack_effect()
        for _ in range(count):
            if self.bonus_dmg < int(self.get_p(1)):
                self.bonus_dmg += int(self.get_p(0))
                self.add_bonus_damage(self.get_p(0))
                dmg_added = True
        if dmg_added:
            self.set_state(self.bonus_dmg, False, damage_res.event)


@register
class LuckyBowItem(BowFamilyItem):
    """Lucky Bow（LuckyBow.gd，extends Bow）：onCombatStart giveLucky
    (luck=p1=5) + activate(null,false)；受影响武器暴击（onWeaponAttacked
    wasCriticalHit）→ setState(true)（extraAttack 置位）；doCooldownEffect
    覆写：useStamina 门控 → dealDamage + activate；extraAttack 时再
    dealDamage(res.event) + activate + setState(false)。csv：cd=2.8
    dam 6-9 acc=85 stamina=1.2、Bow Nature。"""

    NAME = "Lucky Bow"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.extra_attack = False

    def on_prepare(self) -> None:
        self.extra_attack = False

    def on_state_changed(self, new_state) -> None:
        self.extra_attack = bool(new_state)

    def on_combat_start(self) -> None:
        self.give_lucky(self.get_p(0))
        self.activate(None, False)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            res = self.deal_damage()
            self.activate(res)
            if self.extra_attack:
                res2 = self.deal_damage(res.event)
                self.activate(res2)
                self.set_state(False, False, res2.event)

    def on_weapon_attacked(self, damage_res) -> None:
        if damage_res.was_critical_hit():
            self.set_state(True, False, damage_res.event)


@register
class PumpkinItem(FoodFamilyItem):
    """Pumpkin（Pumpkin.gd，extends Food）：doCooldownEffect 覆写=攻击
    （useStamina 门控 → dealDamage + activate）；onPrepare 连 Game
    .combatTimer 的 fatigue_start → giveHeat(heat=10) + activate；命中且
    rollChance（chance=50）→ stun(dur_stun=0.5)。Food 族 prepare
    （受影响 Food 数 × 0.1 速度）与 canAffect 继承。_ready 自建
    damageSource（Food 非 Weapon 类，同 Pumpkin.gd:10）。
    csv：cd=5 dam 6-12 acc=90 stamina=0、Ranged Food Nature。"""

    NAME = "Pumpkin"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True

    def _make_damage_source(self) -> None:
        """Pumpkin._ready（Pumpkin.gd:10）：damageSource=DamageSource
        .new().setItem(self)（Food 非 Weapon，需自建）。"""
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            res = self.deal_damage()
            self.activate(res)

    def on_prepare(self) -> None:
        self.connect_for_combat(self.ctx.combat_timer, "fatigue_start",
                                "_on_fatigue_started")

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), damage_res.event)

    def _on_fatigue_started(self) -> None:
        self.give_heat(int(self.get_p_m("heat")))
        self.activate()


@register
class LightsaberItem(Weapon):
    """Lightsaber（Lightsaber.gd）：onPrepare 连自身 blinding_light_ended /
    对手 character_blind_changed / 自身 character_regeneration_changed；
    再生变化（amount<0 直接返回）且未在耀眼之光中且再生 ≥ regent=3 →
    startBlindingLight + useRegeneration(3) + 给对手 Blind(blind=8,
    dur_blind=6s, 临时) + activate + BlindingLightTimer(6s)；到期 →
    setState(false) + endBlindingLight（源码 callNextFrame，sim 同步）→
    blinding_light_ended → 复检再生（可循环复触发）；对手 Blind 变化 →
    changeVaryingDamage(dam_blind=1 × amount)。onCombatEnd 停表。
    csv：cd=1.5 dam 8-12 acc=95 stamina=1、Holy、use Regeneration。"""

    NAME = "Lightsaber"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._bl_timer_handle: int | None = None

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "blinding_light_ended",
                                "_on_blinding_light_ended")
        self.connect_for_combat(self.opponent(), "character_blind_changed",
                                "_on_opponent_blind_changed")
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "_on_regen_changed")

    def inflict(self, duration, trigger_event=None) -> None:
        """inflict（Lightsaber.gd:18-20）：给对手临时 Blind（子类覆写点）。"""
        self.give_stacks_temporary(self.opponent(), EventType.Blind,
                                   self.get_p_m("blind"), duration,
                                   trigger_event)

    def _on_regen_changed(self, amount, trigger_event) -> None:
        if amount < 0:
            return
        ch = self.character()
        needed = int(self.get_p_m("regent"))
        if ch.blinding_light_active or ch.get_regeneration() < needed:
            return
        ch.start_blinding_light()
        event = self.use_regeneration(needed, trigger_event)
        duration = self.get_p_m("dur_blind")
        self.inflict(duration, event)
        self.activate(None, False)
        if self._bl_timer_handle is not None:
            self.ctx.loop.cancel(self._bl_timer_handle)
        self._bl_timer_handle = self.ctx.register(duration,
                                                  self._on_blinding_timeout)

    def _on_blinding_timeout(self) -> None:
        self._bl_timer_handle = None
        self.set_state(False)
        # 源码 Util.callNextFrame(character(),"endBlindingLight")：下一帧收尾
        # （sim DES 同步调用——同刻后续事件与下一帧窗口差异记录）
        self.character().end_blinding_light()

    def _on_blinding_light_ended(self, event) -> None:
        self._on_regen_changed(0, event)

    def _on_opponent_blind_changed(self, amount, _event) -> None:
        self.change_varying_damage(self.get_p_m("dam_blind") * amount)

    def on_combat_end(self) -> None:
        if self._bl_timer_handle is not None:
            self.ctx.loop.cancel(self._bl_timer_handle)
            self._bl_timer_handle = None


# ============================================================================
# S5.203 B2：技能批（30 种 vanilla 直译；源码 Items/Exclusive/*.gd）
# 商店面（onItemRoll/onSaleRoll/onBought/gate/getRestockItem）中
# SHOP_HOOKS / ON_BOUGHT_COUNTERS / ON_BOUGHT_GENERATORS 已覆盖项不重复
# 实现（S5.176-S5.186 基建）；本节补战斗/整局面。
# ============================================================================

# Item.gd:157-162 FaceDirection：UP=0/RIGHT=1/DOWN=2/LEFT=3（Spin to Win 用）
FACE_UP, FACE_RIGHT, FACE_DOWN, FACE_LEFT = 0, 1, 2, 3

# Dagger.gd 族（`item is Dagger` 判定；extends Dagger 子类清单）
DAGGER_NAMES: frozenset[str] = frozenset((
    "Dagger", "Poison Dagger", "Bloody Dagger", "Spectral Dagger",
    "Cursed Dagger", "Molten Dagger", "Daggerang"))

# ItemBook.gd 描述符名常量（getDescriptor 键）
MOON_ARMOR = "Moon Armor"
MOON_SHIELD = "Moon Shield"
MAGIC_RING = "Magic Ring"
SUPERIOR_RING = "Superior Ring"
CRITWOOD_STAFF = "Critwood Staff"
BURNING_SWORD = "Burning Sword"
BURNING_BLADE = "Burning Blade"
GOOBERT_NAMES: frozenset[str] = frozenset((
    "Goobert", "Goobling", "Light Goobert", "Poison Goobert",
    "Steel Goobert", "King Goobert", "Blood Goobert", "Carrot Goobert",
    "Chili Goobert", "Cheese Goobert", "Cupcake Goobert", "Toast Goobert",
    "Broccoli Goobert", "Rainbow Goobert", "Rainbow Goobert Ranger",
    "Rainbow Goobert Pyromancer", "Rainbow Goobert Berserker",
    "Rainbow Goobert Mage", "Rainbow Goobert Adventurer",
    "Rainbow Goobert Engineer"))


@register
class MarkswomanItem(ItemBase):
    """Markswoman（Exclusive/Markswoman.gd，Skill 无 cd）：canAffect=
    descriptor.isRangedWeapon（ItemDescriptor.gd:314-315：Ranged∈types 且
    isWeapon）；onPrepare 受影响物逐件 addSpeed(speed p2 40/100) +
    canBeEmpowered → addBonusDamageFactor(dam p1 20/100) + addAccuracy(acc
    p3 15)。csv：p1=20:dam、p2=40:speed、p3=15:acc。"""

    NAME = "Markswoman"

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_ranged_weapon()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p_m("speed") / 100.0)
            if item.can_be_empowered():
                item.add_bonus_damage_factor(self.get_p_m("dam") / 100.0)
                item.add_accuracy(self.get_p_m("acc"))


@register
class PiggyPinataItem(ItemBase):
    """Piggy Pinata（Exclusive/PiggyPinata.gd，Skill 无 cd）：canAffect=
    canDamage（Item.gd:5357-5358：baseMinDamage>0 或 Lifesteal tag）；
    onPrepare 受影响物逐件 addCritChancePercent(getChance())。
    onItemRoll Piggybank ×1.5 已由 SHOP_HOOKS 覆盖。"""

    NAME = "Piggy Pinata"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_crit_chance_percent(self.get_chance())


@register
class ShieldedItem(ItemBase):
    """Shielded（Exclusive/Shielded.gd，Skill 无 cd）：canAffect=hasType
    (Shield) 或（hasType(Armor) 且 hasCooldown）；onPrepare Shield →
    addBonusChance_additive(shieldChance p1 30, 0)，Armor → addSpeed
    (armorSpeed p2 60/100)。onBought boostedShields / onItemRoll Shield of
    Valor ×1.5 已由 ON_BOUGHT_COUNTERS / SHOP_HOOKS 覆盖。"""

    NAME = "Shielded"

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Shield")
                or (item.has_item_type("Armor") and item.has_cooldown()))

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            if item.has_item_type("Shield"):
                item.add_bonus_chance_additive(self.get_p_m("chance"), 0)
            else:
                item.add_speed(self.get_p_m("speed") / 100.0)


@register
class ArcaneIntellectItem(ItemBase):
    """Arcane Intellect（Exclusive/ArcaneIntellect.gd，Skill 无 cd）：
    canAffect=hasType(Magic) 且 hasCooldown；onPrepare 受影响物逐件
    addSpeed(magicSpeed p1 30/100)。商店面（getReplaceDescriptor 卷轴/书
    rollShopChance bookchance=50）已由 shop.get_replace_descriptor 覆盖。"""

    NAME = "Arcane Intellect"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Magic") and item.has_cooldown()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p_m("speed") / 100.0)


@register
class UniquelyUniqueItem(ItemBase):
    """Uniquely Unique（Exclusive/UniquelyUnique.gd，Skill 无 cd）：
    canAffect=hasCooldown；canAffect_secondary=Rarity.Unique 或 Platin
    Customer Card / Customer Card；onPrepare 受影响首件 addSpeed(baseSpeed
    p1 20/100 + 次级数×bonusSpeed p2 12/100)。onBought boosted=2 /
    onItemRoll Customer Card ×1.5 已由 ON_BOUGHT_COUNTERS / SHOP_HOOKS
    覆盖。"""

    NAME = "Uniquely Unique"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return (item.get_rarity() == "Unique"
                or item.get_name() in ("Platin Customer Card",
                                       "Customer Card"))

    def on_prepare(self) -> None:
        affected = self.get_affected_items()
        if affected:
            affected[0].add_speed(
                self.get_p_m("speed") / 100.0
                + self.get_num_affected_items_secondary()
                * self.get_p_m("speed2") / 100.0)


@register
class KnifeToMeetYouItem(ItemBase):
    """Knife to Meet You（Exclusive/KnifetoMeetYou.gd，Skill cd=12）：
    canAffect=`item is Dagger`（Dagger.gd 及 extends Dagger 子类）；
    onPrepare 全盘 Dagger addSpeed(daggerSpeed p1 40/100) + 自身
    addSpeed(speedPerDagger p3 75/100×受影响数)；cd 周期全盘 canBeEmpowered
    物 addBonusDamageFactor(damFactor p2 50/100) → onAfterEffectFinished
    （一次性）。onBought boosted=3 / onItemRoll Dagger ×1.7 已覆盖。"""

    NAME = "Knife to Meet You"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in DAGGER_NAMES

    def on_prepare(self) -> None:
        for item in self.character().items:
            if item.get_name() in DAGGER_NAMES:
                item.add_speed(self.get_p_m("speed") / 100.0)
        self.add_speed(self.get_p_m("speed2") / 100.0
                       * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        for item in self.character().items:
            if item.can_be_empowered():
                item.add_bonus_damage_factor(self.get_p_m("dam") / 100.0)
        self.on_after_effect_finished()


@register
class MoreStatsItem(ItemBase):
    """More Stats（Exclusive/MoreStats.gd，Skill 轮 1，Priority.Low）：
    canAffect_global=canBeEmpowered；onCombatStart 全盘 canBeEmpowered 物
    addBonusDamageFactor(dam p1 5/100) + giveMaxHealth(round(maxhealth p2
    12/100×maxHealth)) + activate。getSalesMultiplier=0.2（商店售价乘区，
    sim 售价面无消费方——裁剪注记）。"""

    NAME = "More Stats"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_combat_start(self) -> None:
        for item in self.character().items:
            if self.can_affect_global(item):
                item.add_bonus_damage_factor(self.get_p_m("dam") / 100.0)
        self.give_max_health(gd_round(
            self.get_p_m("maxhealth") / 100.0
            * self.character().get_max_health()))
        self.activate()

    def get_trigger_priority(self) -> int:
        return -1000  # Priority.Low（Item.gd:69-76）


@register
class GirlPowerItem(ItemBase):
    """Girl Power（Exclusive/GirlPower.gd，Skill cd=7）：
    canAffect=isClassItem（职业位非 Neutral/None）；onPrepare
    addSpeed(speed p3 35/100×distinct 受影响物数)；cd 周期比较
    empower/regen：regen<empower → giveRegeneration(regen p1 2)；
    regen>empower → giveEmpower(empower p2 2)；相等 → Util.flip 二选一
    → activate。onItemRoll 职业物 ×1.2 已由 SHOP_HOOKS 覆盖。
    isAffectingDistinct 覆写（GirlPower.gd:7-8）= 主名单（Primary）按
    descriptor 去重（Inventory.gd:326/347-351 isDistinct：同名只收先见一件；
    onPrepare 的 getNumDistinctAffectedItems 与 getAffectedItems 同值）。"""

    NAME = "Girl Power"

    def is_affecting_distinct(self, color: int = 0) -> bool:
        """isAffectingDistinct（GirlPower.gd:7-8）：仅主名单去重。"""
        return color == 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_class_item()

    def on_prepare(self) -> None:
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_distinct_affected_items())

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        cur_empower = ch.get_empower()
        cur_regen = ch.get_regeneration()
        if cur_regen < cur_empower:
            self.give_regeneration(int(self.get_p_m("regen")))
        elif cur_regen > cur_empower:
            self.give_empower(int(self.get_p_m("empower")))
        elif self.ctx.rng.flip():
            self.give_regeneration(int(self.get_p_m("regen")))
        else:
            self.give_empower(int(self.get_p_m("empower")))
        self.activate()


@register
class KingOfTheBlingItem(ItemBase):
    """King of the Bling（Exclusive/KingoftheBling.gd，Skill 无 cd）：
    canAffect=Magic Ring / Superior Ring；onPrepare 受影响物逐件
    changeAmplificiationChancePercent_allBuffs(getChance()) +
    allDebuffs(getChance())。商店面（onBought 生成 Common 宝石 /
    onItemRoll Amulet ×1.7 amuletsBoosted / onSaleRoll amulet+blood amulet
    bonusSalesChance / getRestockItem WeightedBag / rollShopChance
    chanceAcc 保底）已由 ON_BOUGHT_GENERATORS / SHOP_HOOKS /
    shop.get_replace_descriptor / shop._roll_king_shop_chance 覆盖。"""

    NAME = "King of the Bling"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in (MAGIC_RING, SUPERIOR_RING)

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())
            item.change_amplification_chance_percent_all_debuffs(
                self.get_chance())


@register
class CriticalPoisonItem(ItemBase):
    """Critical Poison（Exclusive/CriticalPoison.gd，Skill 无 cd）：
    canAffect=canBeEmpowered；onPrepare 连接受影响武器 attacked 信号 +
    己方 character_lucky_changed；命中累计伤害每满 damagePerPoison(p1 5)
    → inflictPoison(层数×poison p2 1)（余数保留）+ miniActivate；幸运变化
    → 对手 changePoisonCritChancePercent(amount×getChance())。"""

    NAME = "Critical Poison"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.damage_acc = 0
        for weapon in self.get_affected_items():
            self.connect_for_combat(weapon, "attacked", "on_weapon_attacked")
        self.connect_for_combat(self.character(), "character_lucky_changed",
                                "on_luck_changed")

    def on_weapon_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            # damageAcc:int（CriticalPoison.gd:5）→ 逐次累加即截断
            self.damage_acc = int(self.damage_acc + damage_res.damage)
            per = int(self.get_p_m("damt"))
            if per <= 0:
                return
            poison_stacks = self.damage_acc // per
            if poison_stacks > 0:
                self.inflict_poison(poison_stacks * self.get_p_m("poison"),
                                    damage_res.event)
                self.damage_acc %= per
                self.mini_activate()

    def on_luck_changed(self, amount, _event) -> None:
        self.opponent().change_poison_crit_chance_percent(
            amount * self.get_chance())


@register
class ExtraBagsItem(ItemBase):
    """Extra Bags（Exclusive/ExtraBags.gd，Skill 无 cd）：canAffect=
    hasCooldown；affectsEmpty 仅 Secondary（源码 :13-14）；canAffect_
    secondary 恒 false；onPrepare 次级空格数×freeSlotSpeed(p1 15/100)
    >0 → 受影响物逐件 addSpeed(总速)。商店面（onSaleRoll isBag
    bonusSalesChance / onItemRoll descr.isBag ×bagweight）已由 SHOP_HOOKS
    覆盖。sim 空格计数=ItemSpec.empty_affected_cells（星孔背包类物品空格，
    board_parse.assemble 几何输入）。"""

    NAME = "Extra Bags"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return False

    def affects_empty(self, color: int = 0) -> bool:
        return color != 0  # Affected.Secondary（源码 :13-14）

    def on_prepare(self) -> None:
        total = (self.get_num_empty_affected_cells(2)
                 * self.get_p_m("speed") / 100.0)
        if total > 0:
            for item in self.get_affected_items():
                item.add_speed(total)


@register
class DigDeeperItem(ItemBase):
    """Dig Deeper（Exclusive/DigDeeper.gd，Skill 无 cd）：onCombatStart
    inflictBlind(blind p1 2)（无 activate——源码点）；canAffect_global=
    Shovel / Robodog（star 判定面，sim 无消费点——注记）。"""

    NAME = "Dig Deeper"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.inflict_blind(int(self.get_p_m("blind")))

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.get_name() in ("Shovel", "Robodog")


@register
class InvestmentOpportunityItem(ItemBase):
    """Investment Opportunity（Exclusive/InvestmentOpportunity.gd，Skill
    无 cd）：onShopEntered giveGold(getP1()=1) 已由
    InvestmentOpportunityShopHook 覆盖（Priority.Lowest）；canAffect=
    usesBuffs；onPrepare 受影响字典 + connectToCharacterBuffs（7 buff
    信号）；buff 变化且 origin∈受影响 且 amount<0 且 param used →
    healthAcc += |amount|×maxhealth(p2 7)；取 round 整 → giveMaxHealth
    (health) + miniActivate（余额保留小数）。"""

    NAME = "Investment Opportunity"

    def can_affect(self, item: ItemBase) -> bool:
        return item.uses_buffs()

    def on_prepare(self) -> None:
        self.health_acc = 0.0
        self.affected_dict = {it: True for it in self.get_affected_items()}
        ch = self.character()
        for bt in range(EventType.Lucky, EventType.Heat + 1):
            self.connect_for_combat(ch, ch.buffs[bt].signal_name,
                                    "on_buff_changed")

    def on_buff_changed(self, amount, event) -> None:
        if event.origin not in self.affected_dict:
            return
        if amount < 0 and event.get_param("used", False):
            self.health_acc += abs(amount) * self.get_p_m("maxhealth")
            health = gd_round(self.health_acc)
            self.health_acc -= health
            self.give_max_health(health, event)
            self.mini_activate()


@register
class AcornAceItem(ItemBase):
    """Acorn Ace（Exclusive/AcornAce.gd，Skill 无 cd）：canAffect_global=
    Acorn/Magic/Holy/Vampiric Collar + Critwood Staff；onPrepare 全盘
    Critwood Staff changeStaminaFactor(−stamina2 75)。RangerCollar 扩展受
    影响格（activate/deactivateExtendedAffectedCells，tile8；Acorn Ace
    在场时并入主星区）由布局几何面接线（item_master.stars_extension →
    board_parse 注入）。onBought boostedCollars / onItemRoll Acorn Collar
    ×1.5 已覆盖。"""

    NAME = "Acorn Ace"

    _COLLARS = ("Acorn Collar", "Magic Collar", "Holy Collar",
                "Vampiric Collar")

    def can_affect_global(self, item: ItemBase) -> bool:
        return (item.get_name() in self._COLLARS
                or item.get_name() == CRITWOOD_STAFF)

    def on_prepare(self) -> None:
        for item in self.character().items:
            if item.get_name() == CRITWOOD_STAFF:
                item.change_stamina_factor(-self.get_p_m("stamina2"))


@register
class LevelUpItem(ItemBase):
    """Level Up（Exclusive/LevelUp.gd，Skill cd=5.3）：onPrepare
    roundsPassed=Game.curRound−buyRound(skillround p6 3) → addSpeed
    (roundsPassed×speedPerRound p5 10/100)；cd 周期 giveMaxHealth
    (maxhealth p1 10)+giveStamina(stamina p2 1)+giveMana(mana p3 1)+
    giveLucky(luck p4 1)+activate。ctx.round=Game.curRound（S5.203
    装配注入；M5 无轮信息默认 1）。"""

    NAME = "Level Up"

    def on_prepare(self) -> None:
        rounds_passed = self.ctx.round - int(self.get_p_m("skillround"))
        self.add_speed(rounds_passed * self.get_p_m("speed") / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_max_health(self.get_p_m("maxhealth"))
        self.give_stamina(self.get_p_m("stamina"))
        self.give_mana(int(self.get_p_m("mana")))
        self.give_lucky(int(self.get_p_m("luck")))
        self.activate()


@register
class InnerPowerItem(ItemBase):
    """Inner Power（Exclusive/InnerPower.gd，Skill 无 cd）：canAffect=
    hasCooldown 或 canHealOrLifesteal；onCombatStart giveLucky(luck p1 2)+
    giveEmpower(empower p2 1)+activate；onPrepare 连己方
    character_lucky_changed/character_empower_changed：幸运变化按
    healamp p3 2/100 累入 healAmpAcc（上限 max1 p5 100/100）→ 增量
    changeHealAmp(受影响物)；empower 变化按 speed p4 2/100 累入 speedAcc
    （上限 max2 p6 100/100）→ 增量 addSpeed。max1/max2 命名解析
    （Item.gd:3910-3912 paramBases 下划线基）。"""

    NAME = "Inner Power"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown() or item.can_heal_or_lifesteal()

    def on_combat_start(self) -> None:
        self.give_lucky(int(self.get_p_m("luck")))
        self.give_empower(int(self.get_p_m("empower")))
        self.activate()

    def on_prepare(self) -> None:
        self.heal_amp_acc = 0.0
        self.speed_acc = 0.0
        ch = self.character()
        self.connect_for_combat(ch, "character_lucky_changed",
                                "on_luck_changed")
        self.connect_for_combat(ch, "character_empower_changed",
                                "on_empower_changed")

    def on_luck_changed(self, amount, _event) -> None:
        heal_amp_max = self.get_p_m("max1") / 100.0
        before = min(self.heal_amp_acc, heal_amp_max)
        self.heal_amp_acc += amount * self.get_p_m("healamp") / 100.0
        to_give = min(self.heal_amp_acc, heal_amp_max) - before
        if to_give != 0:
            for item in self.get_affected_items():
                item.change_heal_amp(to_give)

    def on_empower_changed(self, amount, _event) -> None:
        speed_max = self.get_p_m("max2") / 100.0
        before = min(self.speed_acc, speed_max)
        self.speed_acc += amount * self.get_p_m("speed") / 100.0
        to_give = min(self.speed_acc, speed_max) - before
        if to_give != 0:
            for item in self.get_affected_items():
                item.add_speed(to_give)


@register
class SmellyBarrierItem(ItemBase):
    """Smelly Barrier（Exclusive/SmellyBarrier.gd，Skill 无 cd）：
    canAffect=Garlic 或 canBlock；onPrepare 对 Garlic addBonusBlock
    (blockbonus p1 5)、对 canBlock 物连接 gave_block；block 累计每满
    blockForPoison(p2 13) → inflictPoison(层数×poison p3 1)+activate
    （余数保留）。onBought boostedGarlic=3 / onItemRoll Garlic ×1.5 已由
    ON_BOUGHT_COUNTERS / SHOP_HOOKS 覆盖。"""

    NAME = "Smelly Barrier"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() == "Garlic" or item.can_block()

    def on_prepare(self) -> None:
        self.block_acc = 0
        for item in self.get_affected_items():
            if item.get_name() == "Garlic":
                item.add_bonus_block(self.get_p_m("blockbonus"))
            if item.can_block():
                self.connect_for_combat(item, "gave_block",
                                        "on_item_gave_block")

    def on_item_gave_block(self, amount, event) -> None:
        per = int(self.get_p_m("blockt"))
        if per <= 0:
            return
        self.block_acc += int(amount)
        poison = self.block_acc // per
        self.block_acc %= per
        if poison > 0:
            self.inflict_poison(poison * self.get_p_m("poison"), event)
            self.activate()


@register
class ThornburstItem(ItemBase):
    """Thornburst（Exclusive/Thornburst.gd，Skill cd=6.5）：
    onPrepare activationsLeft=uses(p3 5) + 连己方 character_spikes_changed；
    cd 周期 stun(dur_stun 0.3) + giveSpikes(spikes p2 2) +
    activationsLeft−1：用尽 → onAfterEffectFinished（停 cd 一次性），
    否则 activate；spike 变化 → addSpeed(spikeSpeed p4 5/100×amount)。
    csv：p1=5?（max 命名 5）、p2=2:spikes、p3=5:max、p4=5:speed。"""

    NAME = "Thornburst"

    def on_prepare(self) -> None:
        self.activations_left = int(self.get_p_m("max"))
        self.connect_for_combat(self.character(),
                                "character_spikes_changed",
                                "on_spikes_changed")

    def do_cooldown_effect(self) -> None:
        self.stun(self.get_p_m("dur_stun"))
        self.give_spikes(int(self.get_p_m("spikes")))
        self.activations_left -= 1
        if self.activations_left == 0:
            self.on_after_effect_finished()
        else:
            self.activate()

    def on_spikes_changed(self, amount, _event) -> None:
        self.add_speed(self.get_p_m("speed") / 100.0 * amount)


@register
class BurningSpikesItem(ItemBase):
    """Burning Spikes（Exclusive/BurningSpikes.gd，Skill 无 cd）：
    canAffect=gainsStack(Spikes)；onPrepare 受影响字典 + 连己方
    character_spikes_changed；spike 变化（amount>0 且 origin∈受影响物）
    累计每满 spikesNeeded(p3 5) → giveHeat(heatForSpikes p4 2×层数)+
    miniActivate（余数保留）；onCombatStart giveSpikes(spikes p1 5)+
    giveHeat(heat p2 3)+activate。csv 命名：spikes/heat/spikest/heat2。"""

    NAME = "Burning Spikes"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Spikes")

    def on_prepare(self) -> None:
        self.spikes_acc = 0
        self.affected_dict = {it: True for it in self.get_affected_items()}
        self.connect_for_combat(self.character(),
                                "character_spikes_changed",
                                "on_spikes_changed")

    def on_spikes_changed(self, amount, event) -> None:
        if amount <= 0 or event.origin not in self.affected_dict:
            return
        per = int(self.get_p_m("spikest"))
        if per <= 0:
            return
        # spikesAcc:=0 → int（BurningSpikes.gd:8）→ 逐次累加即截断
        self.spikes_acc = int(self.spikes_acc + amount)
        num_proccs = self.spikes_acc // per
        if num_proccs > 0:
            self.give_heat(self.get_p_m("heat2") * num_proccs)
            self.spikes_acc %= per
            self.mini_activate()

    def on_combat_start(self) -> None:
        self.give_spikes(int(self.get_p_m("spikes")))
        self.give_heat(int(self.get_p_m("heat")))
        self.activate()


@register
class SpicyBananaItem(ItemBase):
    """Spicy Banana（Exclusive/SpicyBanana.gd，Skill 无 cd）：canAffect=
    Banana/Mananana；onPrepare 受影响香蕉连 activated→onBananaActivated
    （rollChance → giveHeat(heat p1 2)+activate）+ 连己方
    character_used_stamina→onStaminaUsed（每消耗 stamina p2 1 累计 →
    heal(层数×heal p3 3)+miniActivate）；staminaUsed 余数保留。
    onBought boostedBananas=3 / onItemRoll Banana ×1.5 已由
    ON_BOUGHT_COUNTERS / SHOP_HOOKS 覆盖。"""

    NAME = "Spicy Banana"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in ("Banana", "Mananana")

    def on_prepare(self) -> None:
        for banana in self.get_affected_items():
            self.connect_for_combat(banana, "activated",
                                    "on_banana_activated")
        self.stamina_used = 0.0
        self.connect_for_combat(self.character(), "character_used_stamina",
                                "on_stamina_used")

    def on_banana_activated(self, event) -> None:
        if self.roll_chance():
            self.give_heat(int(self.get_p_m("heat")), event)
            self.activate()

    def on_stamina_used(self, amount) -> None:
        per = self.get_p_m("stamina")
        if per <= 0:
            return
        self.stamina_used += amount
        heal_ticks = math.floor(self.stamina_used / per)
        if heal_ticks > 0:
            self.heal(heal_ticks * self.get_p_m("heal"))
            self.stamina_used -= heal_ticks * per
            self.mini_activate()


@register
class FalseLifeItem(ItemBase):
    """False Life（Exclusive/FalseLife.gd，Skill cd=7）：canAffect=hasType
    (Dark)；canAffect_global=descriptor.hasParam("maxhealth")；onPrepare
    character().changeMaxHealthGain(healthamp p1 20/100) + 连己方
    character_overhealed；cd 周期 heal(heal p2 10 + heal_dark p3 4×
    受影响数)+activate；overheal → giveMaxHealth(overheal, healEvent)。"""

    NAME = "False Life"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.has_param("maxhealth")

    def on_prepare(self) -> None:
        self.character().change_max_health_gain(
            self.get_p_m("healthamp") / 100.0)
        self.connect_for_combat(self.character(), "character_overhealed",
                                "on_overheal")

    def do_cooldown_effect(self) -> None:
        heal_amount = (self.get_p_m("heal")
                       + self.get_p_m("heal_dark")
                       * self.get_num_affected_items())
        self.heal(heal_amount)
        self.activate()

    def on_overheal(self, overheal, heal_event) -> None:
        self.give_max_health(overheal, heal_event)


@register
class PowerOfTheMoonItem(ItemBase):
    """Power of the Moon（Exclusive/PoweroftheMoon.gd，Skill 无 cd）：
    canAffect=Moon Armor/Moon Shield；onBought boosted=1（已由
    ON_BOUGHT_COUNTERS 覆盖）；onPostCombatStart 战斗计时器
    advanceTime(time p1 6)；onPrepare 连 combatTimer.fatigue_start +
    受影响物（Moon Armor → onMoonArmorActivated 给对手 Blind(blind p2 2)；
    否则 onMoonShiedActivated → giveReflectStacks(1)）；
    onFatigueStarted giveMaxHealth(maxhealth p3 70/100×maxHealth)+
    activate。onItemRoll Mana Orb ×1.5（boosted）已覆盖。"""

    NAME = "Power of the Moon"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in (MOON_ARMOR, MOON_SHIELD)

    def on_post_combat_start(self) -> None:
        self.ctx.combat_timer.advance_time(self.get_p_m("time"))

    def on_prepare(self) -> None:
        self.connect_for_combat(self.ctx.combat_timer, "fatigue_start",
                                "on_fatigue_started")
        for item in self.get_affected_items():
            if item.get_name() == MOON_ARMOR:
                self.connect_for_combat(item, "activated",
                                        "on_moon_armor_activated")
            else:
                self.connect_for_combat(item, "activated",
                                        "on_moon_shield_activated")

    def on_fatigue_started(self) -> None:
        bonus_health = (self.get_p_m("maxhealth") / 100.0
                        * self.character().get_max_health())
        self.give_max_health(bonus_health)
        self.activate()

    def on_moon_armor_activated(self, event) -> None:
        self.inflict_blind(int(self.get_p_m("blind")), event)

    def on_moon_shield_activated(self, _event) -> None:
        self.give_reflect_stacks(1)


@register
class ExtraAngyItem(ItemBase):
    """Extra Angy（Exclusive/ExtraAngy.gd，Skill cd=0.5）：onPrepare 连
    己方 battle_rage_started/ended；preCombatStart 覆盖 → 额外
    deactivateCooldown()（开局不跑 cd，等 rage 结束才起）；rage 开始
    （未触发过）记 battleRageDur=param duration；rage 结束（未触发过）
    → activated=true + activateCooldown；cd 周期 startBattleRage(self,
    battleRageDur×dur p1 100/100, null, applyBonus=false) →
    onAfterEffectFinished（一次性）。"""

    NAME = "Extra Angy"

    def on_prepare(self) -> None:
        self.activated_flag = False
        self.battle_rage_dur = 0.0
        ch = self.character()
        self.connect_for_combat(ch, "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(ch, "battle_rage_ended",
                                "on_battle_rage_ended")

    def on_pre_combat_start(self) -> None:
        self.deactivate_cooldown()

    def on_battle_rage_started(self, event) -> None:
        if not self.activated_flag:
            self.battle_rage_dur = event.get_param("duration", 0)

    def on_battle_rage_ended(self, _event) -> None:
        if not self.activated_flag:
            self.activated_flag = True
            self.activate_cooldown()

    def do_cooldown_effect(self) -> None:
        dur = self.battle_rage_dur * self.get_p_m("dur") / 100.0
        self.character().start_battle_rage(self, dur, None, False)
        self.on_after_effect_finished()


@register
class EchoingBattlecryItem(ItemBase):
    """Echoing Battlecry（Exclusive/EchoingBattlecry.gd，Skill cd=14）：
    canAffect=hasStartofBattle；onPrepare 受影响物列表 shuffle + addSpeed
    (speedPerItem p1 65/100×件数)；cd 周期从尾弹出一件 →
    item.repeatCombatStart()（onPreCombatStart+onCombatStart+
    onPostCombatStart 重放）；弹空 → onAfterEffectFinished（一次性），
    否则 activate。"""

    NAME = "Echoing Battlecry"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_start_of_battle()

    def on_prepare(self) -> None:
        self.affected_items = self.get_affected_items()
        self.ctx.rng.shuffle(self.affected_items)
        self.add_speed(self.get_p_m("speed") / 100.0
                       * len(self.affected_items))

    def do_cooldown_effect(self) -> None:
        if not self.affected_items:
            return
        item = self.affected_items.pop()
        item.repeat_combat_start()
        if not self.affected_items:
            self.on_after_effect_finished()
        else:
            self.activate()


@register
class EverburningItem(ItemBase):
    """Everburning（Exclusive/Everburning.gd，Skill cd=7）：onPrepare
    numFlames=全盘 Flame 数 + 全盘 Burning Sword/Burning Blade
    changeStaminaFactor(−stamina p2 60)；cd 周期 numFlames>0 →
    giveHeat(heat p1 1×numFlames) → onAfterEffectFinished（一次性，
    无论是否有火焰）。canAffect_global=Flame/Burning Blade/Burning
    Sword（star 判定面，sim 无消费点——注记）。"""

    NAME = "Everburning"

    def on_prepare(self) -> None:
        self.num_flames = sum(
            1 for it in self.character().items
            if it.get_name() == "Flame")
        reduction = -self.get_p_m("stamina")
        for item in self.character().items:
            if item.get_name() in (BURNING_SWORD, BURNING_BLADE):
                item.change_stamina_factor(reduction)

    def do_cooldown_effect(self) -> None:
        if self.num_flames > 0:
            self.give_heat(self.get_p_m("heat") * self.num_flames)
        self.on_after_effect_finished()

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.get_name() in ("Flame", BURNING_BLADE, BURNING_SWORD)


def _count_types(items) -> dict[str, int]:
    """countTypes（Item.gd:6496-6505）：逐 Type 枚举累计（初始全 0）。

    sim：Type 词面 = spec 物类词 + 伤害 flags（get_types），未出现的键
    按 0 处理（Bewitchment 消费 Nature/Dark/Ice 三键）。"""
    out: dict[str, int] = {}
    for item in items:
        for type_name in item.get_types():
            out[type_name] = out.get(type_name, 0) + 1
    return out


@register
class BewitchmentItem(ItemBase):
    """Bewitchment（Exclusive/Bewitchment.gd，Skill cd=2.5，use Mana）：
    canAffect=Nature/Dark/Ice；onPrepare typesDict=countTypes(受影响物)；
    cd 周期 mana≥manat(p1 1) → useMana → leastStacks=getLeastStacks
    (numDebuffs p2 4, 对手, Game.getDebuffs=Poison..Cold)；按
    rollChance(getChance()×typesDict[Nature/Dark/Ice]) 分别叠加
    Poison(poison p3 2)/Blind(blind p4 1)/Cold(cold p5 1) → 逐型
    giveStacks(对手, 型, 层数)→ activate。"""

    NAME = "Bewitchment"

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Nature") or item.has_item_type("Dark")
                or item.has_item_type("Ice"))

    def on_prepare(self) -> None:
        self.types_dict = _count_types(self.get_affected_items())

    def do_cooldown_effect(self) -> None:
        if self.character().get_mana() >= int(self.get_p_m("manat")):
            event = self.use_mana(int(self.get_p_m("manat")))
            least_stacks = self.get_least_stacks(
                int(self.get_p_m("debuffs")), self.opponent(),
                list(range(EventType.Poison, EventType.Cold + 1)))
            if self.roll_chance(self.get_chance()
                                * self.types_dict.get("Nature", 0)):
                least_stacks[EventType.Poison] = (
                    least_stacks.get(EventType.Poison, 0)
                    + int(self.get_p_m("poison")))
            if self.roll_chance(self.get_chance()
                                * self.types_dict.get("Dark", 0)):
                least_stacks[EventType.Blind] = (
                    least_stacks.get(EventType.Blind, 0)
                    + int(self.get_p_m("blind")))
            if self.roll_chance(self.get_chance()
                                * self.types_dict.get("Ice", 0)):
                least_stacks[EventType.Cold] = (
                    least_stacks.get(EventType.Cold, 0)
                    + int(self.get_p_m("cold")))
            for debuff_type, amount in least_stacks.items():
                self.give_stacks(self.opponent(), debuff_type, amount, event)
        self.activate()


@register
class EnergyConversionItem(ItemBase):
    """Energy Conversion（Exclusive/EnergyConversion.gd，Skill cd=4.7）：
    canAffect=hasType(Food)；_ready stackTypes=Game.getBuffs() 去掉 Heat；
    onPrepare addSpeed(受影响 Food 数×speedPerFood p4 25/100)；cd 周期
    useStamina 充足时：heat≥heatt(p2 20) → giveRandomBuffs(buffs p3 5,
    候选=stackTypes)，否则 giveHeat(heat p1 4) → activate。"""

    NAME = "Energy Conversion"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items()
                       * self.get_p_m("speed") / 100.0)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            if self.character().get_heat() >= int(self.get_p_m("heatt")):
                stack_types = [t for t in range(EventType.Lucky,
                                                EventType.Heat + 1)
                               if t != EventType.Heat]
                self.give_random_buffs(int(self.get_p_m("buffs")), None,
                                       stack_types)
            else:
                self.give_heat(int(self.get_p_m("heat")))
            self.activate()


@register
class SpinToWinItem(ItemBase):
    """Spin to Win（Exclusive/SpintoWin.gd，Skill cd=3.8）：效果按
    faceDirection 四向分派（Item.gd:157-162 FaceDirection；ItemBase.
    face_direction=ItemSpec.face_direction=放置 rot/90，board_parse.
    assemble 注入）——UP giveHeat(heat 2)/RIGHT giveLucky(luck 3)/
    DOWN giveRegeneration(regen 3)/LEFT giveMana(mana 4) → activate；
    gainsStack 按方向命中对应 Stack（源码 :59-68）。表现面（frame/
    skillLight/specificDragParticles 颜色 + updateColor）裁剪。"""

    NAME = "Spin to Win"

    def do_cooldown_effect(self) -> None:
        if self.face_direction == FACE_UP:
            self.give_heat(int(self.get_p_m("heat")))
        elif self.face_direction == FACE_RIGHT:
            self.give_lucky(int(self.get_p_m("luck")))
        elif self.face_direction == FACE_DOWN:
            self.give_regeneration(int(self.get_p_m("regen")))
        else:
            self.give_mana(int(self.get_p_m("mana")))
        self.activate()

    def gains_stack(self, stack_name: str) -> bool:
        if self.face_direction == FACE_UP:
            return stack_name == "Heat"
        if self.face_direction == FACE_RIGHT:
            return stack_name == "Lucky"
        if self.face_direction == FACE_DOWN:
            return stack_name == "Regeneration"
        return stack_name == "Mana"


@register
class SlimeTimeItem(ItemBase):
    """Slime Time（Exclusive/SlimeTime.gd，Skill cd=1.7）：onBought 生成
    Goobling（ON_BOUGHT_GENERATORS 已覆盖）+ getGatedDescriptor 固定
    Goobling（SHOP_HOOKS gate fixed 已覆盖）；cd 周期对全盘 Goobert 类
    逐件 item.onItemActivated(null)（Goobert 族覆写计数）→ activate。
    canAffect_global=`item is Goobert`（Goobert.gd 族；sim 已注册
    Goobert/Goobling/Light/Poison/Steel 等子类，未注册 Goobert 变体走
    回退基类——on_item_activated 空实现，与未实装面同）。"""

    NAME = "Slime Time"

    def can_affect_global(self, item: ItemBase) -> bool:
        return isinstance(item, GoobertFamilyItem)

    def do_cooldown_effect(self) -> None:
        for item in self.character().items:
            if self.can_affect_global(item):
                item.on_item_activated(None)
        self.activate()


@register
class DoubleRainbowItem(ItemBase):
    """Double Rainbow（Exclusive/DoubleRainbow.gd，Skill cd=6上）：canAffect=
    gainsBuffs；canAffect_secondary=hasType(Holy)；cd 周期
    giveRandomBuffs(1)+activate；onPrepare 受影响物逐件
    changeAmplificiationChancePercent_allBuffs(getChance()) + addSpeed
    (speedPerHolyItem p1 35/100×次级数)。"""

    NAME = "Double Rainbow"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_buffs()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())
        self.add_speed(self.get_num_affected_items_secondary()
                       * self.get_p_m("speed") / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_random_buffs(1)
        self.activate()


# ======================================================================
# S5.204 B3（G5）低频宝石 6 件（Skull + Badger/Elephant/Hawk/Tiger Rune +
# Wisp）：Items/Gems/Skull.gd + Items/Exclusive/{BadgerRune,ElephantRune,
# HawkRune,TigerRune,Wisp}.gd 直译（Gem.gd 模式 dispatch 见 GemFamilyItem）。
# ======================================================================

@register
class SkullItem(GemFamilyItem):
    """Skull（Gems/Skull.gd，unique，chance=25 chance2=50 gain=Empower）：

    - inventory：对手受伤后（相对 HP ≤ p1/100−0.0001，一次性门控）→
      heal(p2 "heal"=50)+giveEmpower(p3=5)+activate；
    - weapon：宿主 attacked 命中且 rollChance2(50) → stealRandomBuff(1)；
    - armor：character changeDebuffResistChances(power*chance=25) +
      changeCritResistance(25)（getChance=chance 列）；
    - hasCooldown()=false（三模式均无 cd）。"""

    NAME = "Skull"

    def __init__(self, ctx: GameContext, spec, owner, host=None) -> None:
        super().__init__(ctx, spec, owner, host)
        self.activated = False

    def has_cooldown(self) -> bool:
        return False

    def prepare_inventory(self) -> None:
        self.activated = False
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "on_opponent_damaged")

    def on_opponent_damaged(self, _health_change, event=None) -> None:
        if self.activated:
            return
        if self.opponent().get_relative_health() <= \
                self.get_p(0) / 100.0 - 0.0001:
            self.activated = True
            self.heal(self.get_p_m("heal"), event)
            self.give_empower(self.get_p(2), event)
            self.activate()

    def prepare_weapon(self) -> None:
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance2():
            self.steal_random_buff(1)
            self.mini_activate()

    def prepare_armor(self) -> None:
        self.character().change_debuff_resist_chances(
            self.get_gem_power() * self.get_chance())
        self.character().change_crit_resistance(
            self.get_gem_power() * self.get_chance())


@register
class BadgerRuneItem(GemFamilyItem):
    """Badger Rune（Exclusive/BadgerRune.gd，GateItem=Shaman Mask）：

    - isBattleRageItem()=mode==Armor（battle-rage 自动起手候选面）；
    - weapon：宿主 attacked 命中 → 宿主 addSpeed(p1/100=0.03)；
    - armor：pre_take_damage 且 triggerOnAttacked 且 character 处于 battle
      rage → damageRes.applyDamageReduction(round(power*p2=7), self)；
    - inventory：全 inventory.getItems() changeStaminaFactor(−p3=10)
      （Item.gd:4101-4103 → staminaFactor += amount/100 = −0.10）；
    - hasCooldown()=false。"""

    NAME = "Badger Rune"

    def is_battle_rage_item(self) -> bool:
        return self.gem_mode() == "armor"

    def has_cooldown(self) -> bool:
        return False

    def prepare_weapon(self) -> None:
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        if damage_res.has_hit():
            self.host.add_speed(self.get_p_m("attackspeed") / 100.0)
            self.mini_activate()

    def prepare_armor(self) -> None:
        self.connect_for_combat(self.character(), "pre_take_damage",
                                "pre_take_damage")

    def pre_take_damage(self, damage_res) -> None:
        if damage_res.trigger_on_attacked() and \
                self.character().is_battle_raging():
            damage_res.apply_damage_reduction(
                gd_round(self.get_gem_power()
                         * self.get_p_m("damreduction")), self)
            self.mini_activate()

    def prepare_inventory(self) -> None:
        for item in self.character().items:
            item.change_stamina_factor(-self.get_p_m("stamina"))


@register
class ElephantRuneItem(GemFamilyItem):
    """Elephant Rune（Exclusive/ElephantRune.gd，cd=3，GateItem=Shaman Mask）：

    - weapon：宿主 attacked 命中且 rollChance(25) 且 now ≥ stunReady
      （stunReady=t+getBaseCooldown()=3）→ stun(p1 "dur_stun"=0.5)；
    - armor：debuffResist = power*chance2(40) → changeDebuffResistChances；
      combatStart 后 p2("dur_resist"=4)s 移除该抵抗（Timer → DES）；
      combatEnd 停表；
    - inventory：combatStart giveMaxHealth()（默认 p3 "maxhealth"=50）+
      consume（hasInventoryDuration=false）；
    - hasCooldown()=false（cd 列仅作 weapon 眩晕间隔面）。"""

    NAME = "Elephant Rune"

    def __init__(self, ctx: GameContext, spec, owner, host=None) -> None:
        super().__init__(ctx, spec, owner, host)
        self.stun_ready_time = 0.0
        self.debuff_resist_chance = 0.0
        self._resist_handle = None

    def has_cooldown(self) -> bool:
        return False

    def has_inventory_duration(self) -> bool:
        """hasInventoryDuration 覆写（ElephantRune.gd:48-49）恒 false。"""
        return False

    def prepare_weapon(self) -> None:
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            if self.ctx.loop.now >= self.stun_ready_time:
                self.stun_ready_time = self.ctx.loop.now + \
                    self.get_base_cooldown_index(0)
                self.stun(self.get_p_m("dur_stun"), damage_res.event)
                self.mini_activate()

    def prepare_armor(self) -> None:
        self.debuff_resist_chance = self.get_gem_power() * self.get_chance2()
        self.character().change_debuff_resist_chances(
            self.debuff_resist_chance)

    def combat_start_armor(self) -> None:
        self._resist_handle = self.ctx.register(
            self.get_p_m("dur_resist"), self.remove_debuff_resistance)

    def remove_debuff_resistance(self) -> None:
        self._resist_handle = None
        self.character().change_debuff_resist_chances(
            -self.debuff_resist_chance)

    def combat_end_armor(self) -> None:
        if self._resist_handle is not None:
            self.ctx.loop.cancel(self._resist_handle)
            self._resist_handle = None

    def combat_start_inventory(self) -> None:
        self.give_max_health()
        self.consume()


@register
class HawkRuneItem(GemFamilyItem):
    """Hawk Rune（Exclusive/HawkRune.gd，cd=2.4，chance=40，gain=Blind）：

    - weapon：宿主 addCritChancePercent(p1=12)+addCritSeverity(p2/100=0.15)；
    - armor：character.changeResistChance(Blind, power*chance=40)；
    - inventory：cd 周期 doCooldownEffect → inflictBlind(1)+activate()（无
      onAfterEffectFinished → 周期触发）。"""

    NAME = "Hawk Rune"

    def prepare_weapon(self) -> None:
        self.host.add_crit_chance_percent(self.get_p_m("critchance"))
        self.host.add_crit_severity(self.get_p_m("critdam") / 100.0)

    def prepare_armor(self) -> None:
        self.character().change_resist_chance(
            EventType.Blind, self.get_gem_power() * self.get_chance())

    def do_cooldown_effect(self) -> None:
        self.inflict_blind(1)
        self.activate()


@register
class TigerRuneItem(GemFamilyItem):
    """Tiger Rune（Exclusive/TigerRune.gd，chance=11，canActivate=no，
    GateItem=Shaman Mask）：

    - canModifyChance()=true（Amulet of Fortune/Fedora/Fortuna's Kiss/
      Lucky Piggy canAffect 面）；
    - inventory：全 items+gems changeAmplificationChancePercent_allBuffs(
      getChance()=11)；
    - weapon：宿主 pre_deal_damage_late 命中且 rollChance(p4 "chance_vamp"
      =50) → giveVampirism(p1=1)；
    - armor：connectToCharacterBuffs("onBuffsChanged") → amount>0 时累计
      buffCounter：relBuffs=buffCounter/p2(10)（GDScript int 整除）、
      block=relBuffs*p3(5)、buffCounter%=10、block>0 → giveBlock(power*block)；
    - 无 cd（cd 列空）。"""

    NAME = "Tiger Rune"

    def __init__(self, ctx: GameContext, spec, owner, host=None) -> None:
        super().__init__(ctx, spec, owner, host)
        self.buff_counter = 0

    def can_modify_chance(self) -> bool:
        return True

    def prepare_inventory(self) -> None:
        for item in self.character().get_items_and_gems():
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())

    def prepare_weapon(self) -> None:
        self.connect_for_combat(self.host, "pre_deal_damage_late", "pre_attack")

    def pre_attack(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance(
                self.get_p_m("chance_vamp")):
            self.give_vampirism(int(self.get_p_m("vampirism")))
            self.mini_activate()

    def prepare_armor(self) -> None:
        self.buff_counter = 0
        # connectToCharacterBuffs（Item.gd:5393-5395）：Game.getBuffs()
        # = Lucky..Heat 七个 buff（不含 Block，故 giveBlock 不回流本回调）
        for buff_type in range(EventType.Lucky, EventType.Heat + 1):
            self.connect_for_combat(
                self.character(),
                self.character().buffs[buff_type].signal_name,
                "on_buffs_changed")

    def on_buffs_changed(self, amount, event=None) -> None:
        if amount > 0:
            self.buff_counter += int(amount)
            needed = int(self.get_p_m("buffs"))
            if needed <= 0:
                return
            rel = self.buff_counter // needed        # GDScript int/int 整除
            block = rel * int(self.get_p_m("block"))
            self.buff_counter %= needed
            if block > 0:
                self.give_block(self.get_gem_power() * block,
                                trigger_event=event)


@register
class WispItem(GemFamilyItem):
    """Wisp（Exclusive/Wisp.gd，cd=12,5（extraCds），gain=Regeneration,
    Lucky，threshold=2）：

    - hasCooldown()=mode Inventory 或 Armor（weapon 无独立 cd）→ 覆写
      基类（socketed 恒 false 面）；
    - canAffect(item)=item.hasType(Nature)；
    - inventory：prepare addSpeed(getNumAffectedItems()*p3/100=0.1)
      （受影响 Nature 数；受影响格几何面=Visp stones，Wisp 自身 star 数据见
      S5.204 报告数据缺口注记）；
    - weapon：宿主 attacked 命中 → damageAcc += dmg；numProccs=damageAcc//
      p5(32)>0 → damageAcc%=32；giveSpikes(p6=1 * numProccs)；
    - combatStart：Inventory → baseCooldownOverride=getBaseCooldownIndex(0)
      (=12)；Armor → index(1)(=5)；
    - doCooldownEffect：Inventory → giveLucky(p1=10)+giveRegeneration(p2=10)
      +onAfterEffectFinished()；Armor → bonusHealth=p4/100*当前 HP*power →
      giveMaxHealth + 停 cd + consume。"""

    NAME = "Wisp"

    def __init__(self, ctx: GameContext, spec, owner, host=None) -> None:
        super().__init__(ctx, spec, owner, host)
        self.damage_acc = 0

    def has_cooldown(self) -> bool:
        return self.gem_mode() in ("inventory", "armor")

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def prepare_inventory(self) -> None:
        self.add_speed(self.get_num_affected_items()
                       * self.get_p_m("speed") / 100.0)

    def prepare_weapon(self) -> None:
        self.damage_acc = 0
        self.connect_for_combat(self.host, "attacked", "on_attack")

    def on_attack(self, damage_res) -> None:
        if damage_res.has_hit():
            # damageAcc:int（Wisp.gd:13）→ 逐次累加即截断
            self.damage_acc = int(self.damage_acc + damage_res.damage)
            for_spikes = int(self.get_p_m("dam"))
            if for_spikes <= 0:
                return
            num_proccs = self.damage_acc // for_spikes
            if num_proccs > 0:
                self.damage_acc %= for_spikes
                self.give_spikes(int(self.get_p_m("spikes")) * num_proccs)
                self.mini_activate()

    def combat_start_inventory(self) -> None:
        self.base_cooldown_override = self.get_base_cooldown_index(0)

    def combat_start_armor(self) -> None:
        self.base_cooldown_override = self.get_base_cooldown_index(1)

    def do_cooldown_effect(self) -> None:
        mode = self.gem_mode()
        if mode == "inventory":
            self.give_lucky(int(self.get_p_m("luck")))
            self.give_regeneration(int(self.get_p_m("regen")))
            self.on_after_effect_finished()
        elif mode == "armor":
            bonus = (self.get_p_m("maxhealth") / 100.0
                     * self.character().get_current_health())
            self.give_max_health(bonus * self.get_gem_power())
            self.on_after_effect_finished(False)
            self.consume()
            self.mini_activate()


# ======================================================================
# S5.204 B3（G3）charge 接收器 10 件：Items/Exclusive/{Eat-o-matic,Gigawatz,
# Robodog,MechaBat,ConTrapTron,LightningStaff,Chainsaw,ElectricTorch,
# TeslaCoil,ThunderDrake}.gd 直译。charge 面基建见上一段
# （ElectricalCharge/ChargeEmitterItem + combat_prepare._attach_charge_specs）。
# ======================================================================

# Robodog digUpItems 权重表（Robodog.gd:12-38；与 _DIG_TABLE（本文件
# 4203）同表——挖掘面已实装于 _DigShopHook/RobodogShopHook（5042/5088）；
# 本常量保留 S5.204 单测引用）
ROBODOG_DIG_POOL: tuple[tuple[str, float], ...] = (
    ("Stone", 4), ("Garlic", 3), ("Blueberries", 2), ("Lump of Coal", 3),
    ("Pocket Sand", 3), ("Chipped Ruby", 1), ("Chipped Sapphire", 1),
    ("Chipped Emerald", 1), ("Chipped Topaz", 1), ("Chipped Amethyst", 1),
    ("Healing Herbs", 0.5), ("Bag of Stones", 0.5), ("Walrus Tusk", 0.2),
    ("Whetstone", 0.2), ("Piggybank", 0.2), ("Pan", 0.2),
    ("Customer Card", 0.2), ("Gloves of Haste", 0.2), ("Dagger", 0.2),
    ("Protective Purse", 0.1), ("Flawed Ruby", 0.2), ("Flawed Sapphire", 0.2),
    ("Flawed Emerald", 0.2), ("Flawed Topaz", 0.2), ("Flawed Amethyst", 0.2),
)


@register
class EatOMaticItem(ItemBase):
    """Eat-o-matic（Exclusive/Eat-o-matic.gd，Accessory Godly canActivate=no）：

    - canAffect=Food；canAffect_global=Food 且不在主受影响名单（饥饿面）；
    - onPrepare：主受影响 Food addSpeed(p1/100=1.0)；otherFood=其余 Food；
    - onChargeReceived numCharges==1 → 主 affectedFood.addSpeed(p2/100−p1/100
      =0.5)、otherFood 各 addSpeed(p3/100=0.75)；
    - onChargeLeft numCharges==0 → 对称 reduce；
    - onCombatEnd/onShopEntered 状态复位（表现层剪）。"""

    NAME = "Eat-o-matic"
    has_on_charge_received_effect = True
    has_on_charge_left_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_food: ItemBase | None = None
        self.other_food: list = []

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def can_affect_global(self, item: ItemBase) -> bool:
        if not item.has_item_type("Food"):
            return False
        return item not in self.get_affected_items()

    def on_prepare(self) -> None:
        self.affected_food = self.get_first_affected_item()
        if self.affected_food is not None:
            self.affected_food.add_speed(self.get_p_m("speed") / 100.0)
        self.other_food = [it for it in self.character().items
                           if self.can_affect_global(it)
                           and it is not self.affected_food]

    def on_charge_received(self, _charge) -> None:
        if get_num_charges(self) != 1:
            return
        if self.affected_food is not None:
            self.affected_food.add_speed(
                (self.get_p_m("speed2") - self.get_p_m("speed")) / 100.0)
        for food in self.other_food:
            food.add_speed(self.get_p_m("speed3") / 100.0)

    def on_charge_left(self, _charge) -> None:
        if get_num_charges(self) != 0:
            return
        if self.affected_food is not None:
            self.affected_food.reduce_speed(
                (self.get_p_m("speed2") - self.get_p_m("speed")) / 100.0)
        for food in self.other_food:
            food.reduce_speed(self.get_p_m("speed3") / 100.0)


@register
class GigawatzItem(ItemBase):
    """Gigawatz（Exclusive/Gigawatz.gd，Skill Unique cd=7.5 minDam=10）：

    - onChargeReceived：numSpeedboosts < p4("max")=10 → addSpeed(p3/100=0.15)；
    - doCooldownEffect：inflictBlind(p1=3) + dealEffectDamage(minDam+
      curDamageBonus) + activate；curDamageBonus += p2(7)。"""

    NAME = "Gigawatz"
    has_on_charge_received_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.cur_damage_bonus = 0
        self.num_speedboosts = 0

    def on_prepare(self) -> None:
        self.cur_damage_bonus = 0
        self.num_speedboosts = 0

    def on_charge_received(self, _charge) -> None:
        if self.num_speedboosts < int(self.get_p_m("max")):
            self.add_speed(self.get_p_m("speed") / 100.0)
            self.num_speedboosts += 1

    def do_cooldown_effect(self) -> None:
        self.inflict_blind(int(self.get_p_m("blind")))
        self.deal_effect_damage(self.spec.min_dam + self.cur_damage_bonus)
        self.activate()
        self.cur_damage_bonus += int(self.get_p_m("damincrease"))


@register
class RobodogItem(ItemBase):
    """Robodog（Exclusive/Robodog.gd，Pet cd=1.9）：

    - onChargeReceived：resetBaseCooldown()（setBaseCooldown(descriptor.cd)）；
      numCharges==1 → setState(true)；
    - doCooldownEffect：giveLucky(p1=1)+giveHeat(p2=1)；numCharges==0 →
      setBaseCooldown(baseCooldownOverride + p3=0.5)；activate；
    - onChargeLeft numCharges==0 → setState(false)；
    - onShopEntered 挖掘（digUpItems 权重表 / 持 Dig Deeper 时按价格池
      flipWeighted([1,2,2,0.5])+3 + Gems/Amulets/OtherClasses/Crafted 过滤
      → generateAndStorageItem）：实装于 RobodogShopHook（本文件 5088 →
      _DigShopHook 5042 + _DIG_TABLE 4203）。"""

    NAME = "Robodog"
    has_on_charge_received_effect = True
    has_on_charge_left_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.charged_state = False

    def on_charge_received(self, _charge) -> None:
        self.set_base_cooldown(self.spec.cd)          # resetBaseCooldown
        if get_num_charges(self) == 1:
            self.charged_state = True

    def on_charge_left(self, _charge) -> None:
        if get_num_charges(self) == 0:
            self.charged_state = False

    def do_cooldown_effect(self) -> None:
        self.give_lucky(int(self.get_p_m("luck")))
        self.give_heat(int(self.get_p_m("heat")))
        if get_num_charges(self) == 0:
            self.set_base_cooldown(self.base_cooldown_override
                                   + self.get_p_m("cdincrease"))
        self.activate()


@register
class MechaBatItem(ItemBase):
    """Mecha Bat（Exclusive/MechaBat.gd，Pet cd=3 staminaCost=1.5）：

    - canAffect=canDamage；
    - doCooldownEffect：numVamp=0；Lucky≥p2("luckt")=10 → useLucky(p3=1)+
      numVamp+=p4("vampirism2")=3；useStamina()==Sufficient → numVamp+=
      p1("vampirism")=3；numVamp>0 → giveVampirism+activate；
    - onPrepare：state(false) + connect(opponent,"character_attacked",
      "onOpponentDamaged")；
    - onOpponentDamaged：lifestealActive 且命中 且 damageSource.canApplyLifesteal()
      且 damageSource.origin ∈ getAffectedItems() → heal(ceil(dmg*p5("lifesteal")/
      100))；
    - onChargeReceived numCharges==1 → state(true)；onChargeLeft ==0 →
      state(false)。"""

    NAME = "Mecha Bat"
    has_on_charge_received_effect = True
    has_on_charge_left_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.lifesteal_active = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        self.lifesteal_active = False
        self.connect_for_combat(self.opponent(), "character_attacked",
                                "on_opponent_damaged")

    def on_opponent_damaged(self, damage_res) -> None:
        if not self.lifesteal_active:
            return
        if not damage_res.has_hit():
            return
        source = damage_res.damage_source
        if source is None or not source.can_apply_lifesteal():
            return
        if source.origin in self.get_affected_items():
            self.heal(math.ceil(
                damage_res.damage * self.get_p_m("lifesteal") / 100.0),
                damage_res.event)

    def on_charge_received(self, _charge) -> None:
        if get_num_charges(self) == 1:
            self.lifesteal_active = True

    def on_charge_left(self, _charge) -> None:
        if get_num_charges(self) == 0:
            self.lifesteal_active = False

    def do_cooldown_effect(self) -> None:
        num_vamp = 0
        if self.character().get_lucky() >= int(self.get_p_m("luckt")):
            self.use_lucky(int(self.get_p_m("luck")))
            num_vamp += int(self.get_p_m("vampirism2"))
        if self.use_stamina() == 0:          # StaminaResult.Sufficient
            num_vamp += int(self.get_p_m("vampirism"))
        if num_vamp > 0:
            self.give_vampirism(num_vamp)
            self.activate()


@register
class ConTrapTronItem(ChargeEmitterItem):
    """Con-Trap-Tron（Exclusive/ConTrapTron.gd，Accessory Godly）：

    - canAffect=hasCooldown；canAffect_lightning=gainsBuffs or reactsToCharges；
    - onPrepare：hasActivated=false + 主受影响物 reduceSpeed(p1/100=0.1)
      + connect(character,"character_damaged","onDamaged")；
    - onDamaged：relHealth < p2/100−0.0001（一次性）→ emitCharge（**两条路径**
      chargeCells1/2）+ charge_emitted；主受影响物 advanceCooldownSeconds
      (p3=2，非武器再 +p4=3)；
    - onChargeEnteredCell → changeChargedItemStat(chance, chance2) →
      item.changeAmplificationChancePercent_allBuffs(value)。"""

    NAME = "Con-Trap-Tron"
    # chargeCells1/2 局部格 → topLeft 相对（body_min (-1,-1)）
    CHARGE_PATHS = [
        [(0, 0), (1, -1), (2, -2), (3, -1), (3, 0)],
        [(0, 1), (0, 2), (1, 3), (2, 2), (3, 2)],
    ]

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.gains_buffs() or reacts_to_charges(item)

    def on_prepare(self) -> None:
        self.has_activated = False
        first = self.get_first_affected_item()
        if first is not None:
            first.reduce_speed(self.get_p_m("speed") / 100.0)
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _health_change=None, event=None) -> None:
        if self.has_activated:
            return
        if self.character().get_relative_health() >= \
                self.get_p_m("healtht") / 100.0 - 0.0001:
            return
        self.has_activated = True
        self.emit_charge_announce()
        first = self.get_first_affected_item()
        if first is not None:
            advance = self.get_p_m("cdadvance_base")
            if not first.is_weapon():
                advance += self.get_p_m("cdadvance_bonus")
            first.advance_cooldown_seconds(advance)

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index, self.get_chance(),
                                      self.get_chance2())

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.change_amplification_chance_percent_all_buffs(value)


@register
class LightningStaffItem(ChargeEmitterItem, Weapon):
    """Lightning Staff（Exclusive/LightningStaff.gd，Ranged Weapon cd=1.6）：

    - onPreDealDamage_early：tryUseMana(p1=3) 成功 → addBonusDamage(p2=2)；
      attackCounter+1，达 p3=3 → emitCharge（dur=p4=1.5）+ charge_emitted、
      计数归零；
    - canAffect_lightning=canBeEmpowered or reactsToCharges；
    - onChargeEnteredCell → changeChargedItemStat(flat=p5=6, perTile=p6=2) →
      item.addBonusDamage(value,false)。

    继承面：vanilla extends Weapon（sendCharge 在 Item.gd:5131）→ sim 的
    charge 发送面在 ChargeEmitterItem → 双继承（emitter 语义 + Weapon 攻击面，
    MRO 解析到 ChargeEmitterItem.__init__ → Weapon.__init__ → ItemBase）。"""

    NAME = "Lightning Staff"
    CHARGE_PATHS = [[(0, 0), (1, 0), (2, 1), (3, 0), (4, 1), (5, 2), (4, 3)]]

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.attack_counter = 0

    def on_prepare(self) -> None:
        self.attack_counter = 0

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.can_be_empowered() or reacts_to_charges(item)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if self.try_use_mana(int(self.get_p_m("manat"))) is not None:
            self.add_bonus_damage(self.get_p_m("dam"))
        self.attack_counter += 1
        if self.attack_counter >= int(self.get_p_m("num")):
            self.emit_charge_announce()
            self.attack_counter = 0

    def on_charge_entered_cell(self, charge, cell_index: int) -> None:
        self.change_charged_item_stat(charge, cell_index,
                                      self.get_p_m("dam_flat"),
                                      self.get_p_m("dam_tile"))

    def charged_item_stat_change(self, item: ItemBase, value: float) -> None:
        item.add_bonus_damage(value, False)


@register
class ChainsawItem(Weapon):
    """Chainsaw（Exclusive/Chainsaw.gd，Melee Weapon cd=1.2）：

    - onPreDealDamage_early：命中时 numCharges>0 → stealBuffsFraction(p1/100
      =0.05, 1000)，否则 removeBuffsFraction(0.05, 1000)；reduceSpeed(p2/100
      =0.05)；
    - onChargeReceived numCharges==1 → state(true)；onChargeLeft ==0 →
      state(false)。"""

    NAME = "Chainsaw"
    has_on_charge_received_effect = True
    has_on_charge_left_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.charged_state = False

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        fraction = self.get_p_m("buffs") / 100.0
        if get_num_charges(self) > 0:
            self.steal_buffs_fraction(fraction, 1000)
        else:
            self.remove_buffs_fraction(fraction, 1000)
        self.reduce_speed(self.get_p_m("slow") / 100.0)

    def on_charge_received(self, _charge) -> None:
        if get_num_charges(self) == 1:
            self.charged_state = True

    def on_charge_left(self, _charge) -> None:
        if get_num_charges(self) == 0:
            self.charged_state = False


@register
class ElectricTorchItem(ItemBase):
    """Electric Torch（Exclusive/ElectricTorch.gd，Accessory Epic cd=5）：

    - canAffect=hasCooldown；
    - doCooldownEffect：giveStacksTemporary(opponent, Blind, p1=8, dur=p2=7)
      + onAfterEffectFinished（单次）；
    - onChargeReceived numCharges==1 → state(true) + 受影响物各 addSpeed(p3/100
      =0.45)；onChargeLeft ==0 → state(false) + 各 reduceSpeed(0.45)。"""

    NAME = "Electric Torch"
    has_on_charge_received_effect = True
    has_on_charge_left_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def do_cooldown_effect(self) -> None:
        self.give_stacks_temporary(self.opponent(), EventType.Blind,
                                   int(self.get_p_m("blind")),
                                   self.get_p_m("dur_blind"))
        self.on_after_effect_finished()

    def on_charge_received(self, _charge) -> None:
        if get_num_charges(self) != 1:
            return
        for item in self.get_affected_items():
            item.add_speed(self.get_p_m("speed") / 100.0)

    def on_charge_left(self, _charge) -> None:
        if get_num_charges(self) != 0:
            return
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p_m("speed") / 100.0)


@register
class TeslaCoilItem(ItemBase):
    """Tesla Coil（Exclusive/TeslaCoil.gd，Accessory Unique cd=5）：

    - canAffect=hasCooldown；
    - onPrepare：itemsToAdvance=受影响物(shuffle) + 其余 hasCooldown 物
      (shuffle)；collectCharges=true/num=0/counter=0；
    - onChargeReceived：collectCharges → num+=1+setState；否则 advanceItem()；
    - doCooldownEffect：collectCharges=false；逐 num 次 advanceItem()；
      done=(size<counter+1) → onAfterEffectFinished(done)，未 done 再 activate；
    - advanceItem：取下一个物品（越界返回）；counter+=1；isCooldownActive →
      advanceCooldownSeconds(p1=3)；越界 → consumed=true；
    - 商店面（onSaleRoll +sales(p2/100=0.8)、onItemRoll ×p3("weight")=1.5，
      Engineer 职业物）=SHOP_HOOKS 已配（S5.176）。"""

    NAME = "Tesla Coil"
    has_on_charge_received_effect = True

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.items_to_advance: list = []
        self.num_collected_charges = 0
        self.advance_item_counter = 0
        self.collect_charges = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.collect_charges = True
        self.num_collected_charges = 0
        self.advance_item_counter = 0
        self.items_to_advance = list(self.get_affected_items())
        self.ctx.rng.shuffle(self.items_to_advance)
        others = [it for it in self.character().items
                  if it is not self and it not in self.items_to_advance
                  and it.has_cooldown()]
        self.ctx.rng.shuffle(others)
        self.items_to_advance.extend(others)

    def on_charge_received(self, _charge) -> None:
        if self.collect_charges:
            self.num_collected_charges += 1
        else:
            self.advance_item()

    def do_cooldown_effect(self) -> None:
        self.collect_charges = False
        for _ in range(self.num_collected_charges):
            self.advance_item()
        done = len(self.items_to_advance) < self.advance_item_counter + 1
        self.on_after_effect_finished(done)
        if not done:
            self.activate()

    def advance_item(self) -> None:
        while True:
            if len(self.items_to_advance) < self.advance_item_counter + 1:
                return
            item = self.items_to_advance[self.advance_item_counter]
            self.advance_item_counter += 1
            if item.is_cooldown_active():
                item.advance_cooldown_seconds(self.get_p_m("cdadvance"))
            if len(self.items_to_advance) < self.advance_item_counter + 1:
                self.consumed = True
            self.mini_activate()
            return


@register
class ThunderDrakeItem(Weapon):
    """Thunder Drake（Exclusive/ThunderDrake.gd，Ranged Weapon cd=2.1）：

    - canAffect_lightning=hasCooldown or reactsToCharges；
    - onPrepare：state(false)+curHitCount=0+lightningMultiplicity=
      countItemsInAffectedCells_cached(Affected.Lightning)（tile 11 命中格
      数，同物多格重复计数）；
    - onDealtDamage 命中：curHitCount+1，达 p1=3 →
      active：受影响物 chargeLeft(self)+zap；否则 state(true)+各 addSpeed
      (p3/100=0.2 × multiplicity)+zap；buffTimer.start(p2=2)；
    - zapItem：item.chargeReceived(self)；
    - onBuffEnded：state(false)+各 reduceSpeed(0.2×mult)+chargeLeft(self)。"""

    NAME = "Thunder Drake"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        # has_method("onDealtDamage")（Item.gd:500-502；
        # ThunderDrake.gd:22）→ Enchanted Weapons canAffect 面。
        self.has_dealt_damage_effect = True
        self.active = False
        self.cur_hit_count = 0
        self.lightning_mult: dict = {}
        self._buff_handle = None

    def can_affect_lightning(self, item: ItemBase) -> bool:
        return item.has_cooldown() or reacts_to_charges(item)

    def on_prepare(self) -> None:
        self.active = False
        self.cur_hit_count = 0
        self.lightning_mult = self.count_items_in_affected_cells_lightning()

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.cur_hit_count += 1
        if self.cur_hit_count != int(self.get_p_m("hits")):
            return
        targets = self.get_affected_items_lightning()
        if self.active:
            for item in targets:
                charge_left(item, self)
                self.zap_item(item)
        else:
            self.active = True
            for item in targets:
                item.add_speed(self.get_p_m("speed") / 100.0
                               * self.lightning_mult.get(item, 0))
                self.zap_item(item)
        self._stop_buff_timer()
        self._buff_handle = self.ctx.register(self.get_p_m("dur"),
                                              self.on_buff_ended)
        self.cur_hit_count = 0

    def zap_item(self, item: ItemBase) -> None:
        charge_received(item, self)

    def on_buff_ended(self) -> None:
        self._buff_handle = None
        self.active = False
        for item in self.get_affected_items_lightning():
            item.reduce_speed(self.get_p_m("speed") / 100.0
                              * self.lightning_mult.get(item, 0))
            charge_left(item, self)

    def _stop_buff_timer(self) -> None:
        if self._buff_handle is not None:
            self.ctx.loop.cancel(self._buff_handle)
            self._buff_handle = None

    def on_combat_end(self) -> None:
        self._stop_buff_timer()


# ============================================================================
# S5.205 B4a：零效果高频 Item（A 档 act 降序，vanilla 直译 18 件）
# 源：825/work/decrypted_src_vanilla_1.1.9b/Items/**（行号见各类 docstring）
# ============================================================================
@register
class FluteItem(ItemBase):
    """Flute（Flute.gd:5-24，Accessory Magic Musical cd=4.7）：canAffect=
    全收；onPrepare addSpeed(p3=10/100×受影响数)；doCooldownEffect
    Util.pickRandomElement(options) → 0 giveBlock()（descriptor block=14）/
    1 giveStamina(p1=2)/ 2 giveLucky(p2=2) → activate；末尾 options=[0,1,2]
    erase(本次)（下一 cd 从余下两选项取，同项不连发）。
    csv：cd=4.7、p1=2、p2=2、p3=10、block=14。"""

    NAME = "Flute"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.options = [0, 1, 2]

    def can_affect(self, item: ItemBase) -> bool:
        return True

    def on_prepare(self) -> None:
        n = self.get_num_affected_items()
        if n > 0:
            self.add_speed(self.get_p(2) / 100.0 * n)
        self.options = [0, 1, 2]

    def _pick_option(self) -> int:
        """pickRandomElement(options) + 末尾重置 erase（Flute.gd:9-23）。"""
        pick = self.ctx.rng.pick_random_element(list(self.options))
        self.options = [o for o in (0, 1, 2) if o != pick]
        return pick

    def do_cooldown_effect(self) -> None:
        pick = self._pick_option()
        if pick == 0:
            self.give_block()
        elif pick == 1:
            self.give_stamina(self.get_p(0))
        else:
            self.give_lucky(self.get_p(1))
        self.activate()


@register
class CauldronItem(ItemBase):
    """Cauldron（Exclusive/Cauldron.gd:11-33，Accessory Magic cd=2.6）：
    canAffect=Food|Potion；onPrepare addSpeed(p4=15/100×受影响数) +
    options=[0,1,2]；doCooldownEffect pick → 0 heal()（p1=20:heal）/ 1
    giveMana(p2=6)/ 2 giveHeat(p3=5) → activate；末尾 options 重置 erase。"""

    NAME = "Cauldron"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.options = [0, 1, 2]

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Food") or item.has_item_type("Potion"))

    def on_prepare(self) -> None:
        n = self.get_num_affected_items()
        if n > 0:
            self.add_speed(self.get_p(3) / 100.0 * n)
        self.options = [0, 1, 2]

    def do_cooldown_effect(self) -> None:
        pick = self.ctx.rng.pick_random_element(list(self.options))
        self.options = [o for o in (0, 1, 2) if o != pick]
        if pick == 0:
            self.heal()
        elif pick == 1:
            self.give_mana(self.get_p(1))
        else:
            self.give_heat(self.get_p(2))
        self.activate()


@register
class ManananaItem(FoodFamilyItem):
    """Mananana（Exclusive/Mananana.gd:5-11，extends Food，Magic cd=5）：
    doCooldownEffect mana≥manat(2) → useMana(2) → heal(heal=10) +
    giveStamina(stamina=2)（同 event）→ activate。
    canAffect/速度网（Food.gd:4-9）随 FoodFamilyItem——G19（S5.486）：
    1.1.9b 存量中本件误注册为 ItemBase，缺星格命中 Food 速度网。"""

    NAME = "Mananana"

    def do_cooldown_effect(self) -> None:
        needed = int(self.get_p_m("manat"))
        if self.character().get_mana() >= needed:
            event = self.use_mana(needed)
            self.heal(self.get_p_m("heal"), event)
            self.give_stamina(self.get_p_m("stamina"), event)
        self.activate()


@register
class BookOfIceItem(ItemBase):
    """Book of Ice（Exclusive/BookofIce.gd:3-17，Book Ice Magic cd=2.8）：
    canAffect=Spell；onPrepare speed=Σ受影响（Ice → speed×2 否则 speed，
    speed=p3=10/100）；doCooldownEffect mana≥mana(1) → useMana(1) →
    inflictCold(cold=2) → activate。"""

    NAME = "Book of Ice"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Spell")

    def on_prepare(self) -> None:
        spell_speed = self.get_p_m("speed") / 100.0
        speed = 0.0
        for item in self.get_affected_items():
            speed += (spell_speed * 2 if item.has_item_type("Ice")
                      else spell_speed)
        if speed > 0:
            self.add_speed(speed)

    def do_cooldown_effect(self) -> None:
        needed = int(self.get_p_m("mana"))
        if self.character().get_mana() >= needed:
            event = self.use_mana(needed)
            self.inflict_cold(int(self.get_p_m("cold")), event)
        self.activate()


@register
class RainbowOrbItem(ItemBase):
    """Rainbow Orb（Exclusive/RainbowOrb.gd:3-23，Accessory Magic
    Vampiric Holy Dark cd=8）：canAffect=Vampiric|Magic|Holy|Dark；
    onCombatStart countTypes(受影响)（逐型计数）→ Vampiric>0 giveVampirism
    (n×vampirism=1)、Magic>0 giveMana(n×mana=2)、Holy>0 addHealingEfficiency
    (n×healamp=4/100)、Dark>0 inflictRandomDebuffs(n×debuffs=1) → activate；
    doCooldownEffect giveAllBuffs()（Game.getBuffs()=Lucky..Heat 各 +1）→
    activate。"""

    NAME = "Rainbow Orb"
    _TYPES = ("Vampiric", "Magic", "Holy", "Dark")

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return any(item.has_item_type(t) for t in self._TYPES)

    def on_combat_start(self) -> None:
        counts = {t: sum(1 for it in self.get_affected_items()
                         if it.has_item_type(t)) for t in self._TYPES}
        if counts["Vampiric"] > 0:
            self.give_vampirism(counts["Vampiric"]
                                * self.get_p_m("vampirism"))
        if counts["Magic"] > 0:
            self.give_mana(counts["Magic"] * self.get_p_m("mana"))
        if counts["Holy"] > 0:
            self.character().add_healing_efficiency(
                counts["Holy"] * self.get_p_m("healamp") / 100.0)
        if counts["Dark"] > 0:
            self.inflict_random_debuffs(int(counts["Dark"]
                                            * self.get_p_m("debuffs")))
        self.activate()

    def do_cooldown_effect(self) -> None:
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.give_stacks(self.character(), buff, 1)
        self.activate()


@register
class BloodAmuletItem(ItemBase):
    """Blood Amulet（BloodAmulet.gd:3-6，Accessory Vampiric）：
    onCombatStart giveVampirism(p1=2) + giveMaxHealth()（maxhealth=20）+
    activate。"""

    NAME = "Blood Amulet"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_vampirism(self.get_p(0))
        self.give_max_health()
        self.activate()


@register
class CheeseItem(FoodFamilyItem):
    """Cheese（Exclusive/Cheese.gd:3-6，extends Food，Nature cd=3.8）：
    doCooldownEffect giveMaxHealth()（maxhealth=10）+ giveRandomBuffs(p2=1)
    → activate。canAffect/速度网（Food.gd:4-9）随 FoodFamilyItem——G19
    （S5.486）：1.1.9b 存量中本件误注册为 ItemBase，缺星格命中 Food 速度网。"""

    NAME = "Cheese"

    def do_cooldown_effect(self) -> None:
        self.give_max_health()
        self.give_random_buffs(int(self.get_p(1)))
        self.activate()


@register
class FlameBadgeItem(ItemBase):
    """Flame Badge（Exclusive/FlameBadge.gd:9-11，Accessory）：
    onCombatStart giveHeat(heat=6) + consume()（=activate(consume)+consumed；
    进店面 FlameBadgeShopHook 已入库 S5.176-B）。"""

    NAME = "Flame Badge"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_heat(self.get_p_m("heat"))
        self.consume()


@register
class Whetstone3Item(WhetstoneItem):
    """Whetstone3（Exclusive/Whetstone3.gd:3-9，extends Whetstone）：
    canAffect=item.canBlock() or 基类 canBeEmpowered；onPrepare dui受影响
    物 giveBuffPower(Block, blockfactor=10/100)（基类 onCombatStart 仍给
    addBonusDamage(dam=2)）。csv：cd=0、p1=2:dam、p2=10:blockfactor。"""

    NAME = "Whetstone3"

    def can_affect(self, item: ItemBase) -> bool:
        return bool(item.can_block() or item.can_be_empowered())

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block,
                                 self.get_p_m("blockfactor") / 100.0)


@register
class ShepherdsCrookItem(ItemBase):
    """Shepherds Crook（Exclusive/ShepherdsCrook.gd:3-11，Accessory）：
    canAffect=canBeEmpowered；onPrepare 自身 buffProtectionChance += chance
    (35) + resi盲/cold += chance2(50)；onCombatStart 受影响物 addBonusDamage
    (p1=2) → activate。"""

    NAME = "Shepherds Crook"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.character().change_buff_protection_chance(self.get_chance())
        self.character().change_resist_chance(EventType.Blind,
                                              self.get_chance2())
        self.character().change_resist_chance(EventType.Cold,
                                              self.get_chance2())

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(self.get_p(0))
        self.activate()


@register
class WolfEmblemItem(ItemBase):
    """Wolf Emblem（Exclusive/WolfEmblem.gd:5-26，Accessory cd=2.3）：
    canAffect=canBeEmpowered；canAffect_secondary=Pet；onPrepare
    bonusCritChance=chance(10)+次级（Pet）数×chance2(12) → 受影响物
    changeCritChancePercent；doCooldownEffect block≥blockt(10) →
    giveEmpower(empower=1) 否则 giveBlock()（block=10）→ activate。"""

    NAME = "Wolf Emblem"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        bonus = self.get_chance()
        bonus += self.get_num_affected_items_secondary() * self.get_chance2()
        for item in self.get_affected_items():
            item.change_crit_chance_percent(bonus)

    def do_cooldown_effect(self) -> None:
        if self.character().get_block() >= self.get_p_m("blockt"):
            self.give_empower(self.get_p_m("empower"))
        else:
            self.give_block()
        self.activate()


@register
class HeartContainerItem(ItemBase):
    """Heart Container（HeartContainer.gd:3-23，Accessory Holy cd=3）：
    onPrepare 连 character_regeneration_changed；doCooldownEffect
    giveRegeneration(regen=1) → activate；regen 变化时 regen≥regent(7) 且
    未触发 → useRegeneration(7) + giveMaxHealth(maxhealth=100) +
    giveEmpower(empower=2) + addHealingEfficiency(healamp=15/100)。"""

    NAME = "Heart Container"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False

    def on_prepare(self) -> None:
        self.activated = False
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "on_regen_changed")

    def do_cooldown_effect(self) -> None:
        self.give_regeneration(self.get_p(0))
        self.activate()

    def on_regen_changed(self, amount, event) -> None:
        if self.activated or amount <= 0:
            return
        needed = int(self.get_p(1))
        if self.character().get_regeneration() >= needed:
            self.activated = True
            self.use_regeneration(needed, event)
            self.give_max_health(self.get_p_m("maxhealth"), event)
            self.give_empower(self.get_p(3), event)
            self.character().add_healing_efficiency(self.get_p(4) / 100.0)


@register
class StoneSkinPotionItem(PotionFamilyItem):
    """Stone Skin Potion（StoneSkinPotion.gd:3-14，Potion）：
    onTriggerPotion healthToBlock(p2=15, getBlock()=block=30)；onPrepare 连
    character_block_changed——block≥p1(45) 且未空 → consumePotion()。"""

    NAME = "Stone Skin Potion"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_block_changed",
                                "on_block_changed")

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.health_to_block(self.get_p(1), self.get_block(), trigger_event)

    def on_block_changed(self, _amount, _event) -> None:
        if self.is_empty():
            return
        if self.character().get_block() >= self.get_p(0):
            self.consume_potion()


@register
class DraconicOrbItem(ItemBase):
    """Draconic Orb（Exclusive/DraconicOrb.gd:3-22，Accessory Fire cd=3.8）：
    onPrepare counter=0 + 连 character_heat_changed；热度累计到 heatt(p1=15)
    且未到顶 → giveCritTokens(crits=p2=3)；doCooldownEffect 对手尖刺>0 →
    opponent.loseSpikes(p3=1, self) + giveHeat(min(尖刺,1)×p4=1, event) →
    activate。"""

    NAME = "Draconic Orb"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.counter = 0

    def on_prepare(self) -> None:
        self.counter = 0
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")

    def on_heat_changed(self, amount, _event) -> None:
        threshold = int(self.get_p(0))
        if self.counter < threshold:
            self.counter += amount
            if self.counter >= threshold:
                self.give_crit_tokens(int(self.get_p(1)))

    def do_cooldown_effect(self) -> None:
        oppo_spikes = self.opponent().get_spikes()
        removal = int(self.get_p(2))
        if oppo_spikes > 0:
            event = self.opponent().lose_spikes(removal, self)
            self.give_heat(min(oppo_spikes, removal) * int(self.get_p(3)),
                           event)
        self.activate()


@register
class DevouringSphereItem(ItemBase):
    """Devouring Sphere（Exclusive/DevouringSphere.gd:6-26，Spell Dark Ice
    Magic Vampiric cd=1.4）：onPrepare 连对手 character_cold_changed/
    character_blind_changed → addSpeed(amount×speed_cold=1/100 或
    speed_blind=2/100)；doCooldownEffect giveVampirism(vampirism=1) +
    stealLife(dam=10, lifesteal=100/100) → activate。"""

    NAME = "Devouring Sphere"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.opponent(), "character_cold_changed",
                                "on_opponent_cold_changed")
        self.connect_for_combat(self.opponent(), "character_blind_changed",
                                "on_opponent_blind_changed")

    def on_opponent_cold_changed(self, amount, _event) -> None:
        self.add_speed(amount * self.get_p_m("speed_cold") / 100.0)

    def on_opponent_blind_changed(self, amount, _event) -> None:
        self.add_speed(amount * self.get_p_m("speed_blind") / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_vampirism(self.get_p_m("vampirism"))
        self.steal_life(self.get_p_m("dam"),
                        self.get_p_m("lifesteal") / 100.0)
        self.activate()


@register
class PotItem(ItemBase):
    """Pot（Exclusive/Pot.gd:3-28，Accessory cd=15）：canAffect=Potion；
    canAffect_secondary=Food；onPrepare numFood=次级数 + addSpeed(speed=
    50/100×(主+次)) + 主受影响物连 potion_triggered；doCooldownEffect
    giveHeat(heat=6) + giveRegeneration(regen=6) + onAfterEffectFinished()
    （无 activate，同源码）；potion_triggered → heal(heal=10 +
    heal_food=3×numFood)。"""

    NAME = "Pot"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.num_food = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion")

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        self.num_food = self.get_num_affected_items_secondary()
        n = self.get_num_affected_items() + self.num_food
        if n > 0:
            self.add_speed(self.get_p_m("speed") / 100.0 * n)
        for item in self.get_affected_items():
            self.connect_for_combat(item, "potion_triggered",
                                    "on_potion_triggered")

    def do_cooldown_effect(self) -> None:
        self.give_heat(self.get_p_m("heat"))
        self.give_regeneration(self.get_p_m("regen"))
        self.on_after_effect_finished()

    def on_potion_triggered(self, _potion) -> None:
        self.heal(self.get_p_m("heal")
                  + self.get_p_m("heal_food") * self.num_food)


@register
class StoneArmorItem(ItemBase):
    """Stone Armor（Exclusive/StoneArmor.gd:3-28，Armor cd=4）：onPrepare
    activated=False + 连 character_damaged + 盘内全部物
    changeStaminaFactor(staminacost=20)；onCombatStart giveBlock()
    （block=120）→ activate；doCooldownEffect 对手 loseSpikes(spikes=1)
    + loseEmpower(empower=2) → activate；受击 relHealth<healtht(50/100)
    且未触发 → giveBlock(missingHealth×blockperhealth=40/100, true, event)
    + activate。"""

    NAME = "Stone Armor"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self._has_on_combat_start = True

    def on_prepare(self) -> None:
        self.activated = False
        self.ctx.event_bus.connect_event(
            self.character(), "character_damaged", self.on_damaged)
        reduction = self.get_p_m("staminacost")
        for item in self.character().items:
            item.change_stamina_factor(reduction)

    def on_combat_start(self) -> None:
        self.give_block()
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.opponent().lose_spikes(int(self.get_p_m("spikes")), self)
        self.opponent().lose_empower(int(self.get_p_m("empower")), self)
        self.activate()

    def on_damaged(self, _health_change, event) -> None:
        if self.activated:
            return
        if self.character().get_relative_health() < self.get_p_m("healtht") / 100.0:
            self.activated = True
            bl = (self.character().get_missing_health()
                  * self.get_p_m("blockperhealth") / 100.0)
            self.give_block(bl, True, event)
            self.activate()


@register
class SpellScrollNatureItem(ItemBase):
    """Spell Scroll Nature（Exclusive/SpellScrollNature.gd:3-24，Spell
    Nature Magic）：canAffect=canUseStamina；onPrepare staminaAcc=0 + 每个
    受影响物连其 used_stamina；累计≥staminat(4) 且 mana≥mana(1) → 循环
    useMana(1) → giveStamina(stamina=1) + activate，每次减 staminat。"""

    NAME = "Spell Scroll Nature"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.stamina_acc = 0.0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_use_stamina()

    def on_prepare(self) -> None:
        self.stamina_acc = 0.0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "used_stamina",
                                    "on_item_used_stamina")

    def on_item_used_stamina(self, amount) -> None:
        self.stamina_acc += amount
        needed = self.get_p_m("staminat")
        if needed <= 0:      # 防退化数据死循环（CSV 恒 4）
            return
        while self.stamina_acc >= needed - 0.0001:
            if self.character().get_mana() >= int(self.get_p_m("mana")):
                event = self.use_mana(int(self.get_p_m("mana")))
                self.give_stamina(self.get_p_m("stamina"), event)
                self.activate()
            self.stamina_acc -= needed



# ============================================================================
# S5.205b B4b-G1：低 act Item 批（A 档余量；vanilla Items/** 直译，行号=
# 825/work/decrypted_src_vanilla_1.1.9b/Items）。
# ============================================================================


@register
class ShieldOfValorItem(ShieldFamilyItem):
    """Shield of Valor（Exclusive/ShieldofValor.gd:1-15，extends Shield）：
    canAffect=canBlock（源码 Item.gd:3646-3648=descriptor.block 列>0——
    CSV 中盾族 block 列空、挡伤值在命名参数 damblock，故盾族 canBlock 恒
    false，本物受影响面=block 列物品如 Leather Armor/Stone Armor）；
    onPrepare 受影响物 giveBuffPower(Block,p3/100=0.30)；afterBlock
    drainStamina(p2=0.7)+activate。自身挡伤=ShieldFamilyItem.
    get_damage_block（getP_m("damblock")=14）。"""

    NAME = "Shield of Valor"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def on_prepare(self) -> None:
        super().on_prepare()
        factor = self.get_p(2) / 100.0
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block, factor)

    def after_block(self) -> None:
        self.drain_stamina(self.get_p(1),
                           getattr(self.blocked_damage_res, "event", None))
        self.activate()


@register
class SnowballItem(StartOfBattleItem):
    """Snowball（Exclusive/Snowball.gd:1-11）：onPrepare 对手
    changeMaxHealthGain(-p2/100=-0.15)；onCombatStart inflictCold(p1=2)+
    consume。"""

    NAME = "Snowball"

    def on_prepare(self) -> None:
        self.opponent().change_max_health_gain(
            -self.get_p_m("healthreduction") / 100.0)

    def apply_start_of_battle(self) -> None:
        self.inflict_cold(int(self.get_p_m("cold")))
        self.consume()


@register
class SpellScrollLightItem(ItemBase):
    """Spell Scroll Light（Exclusive/SpellScrollLight.gd:1-15，cd 2.4）：
    canAffect=Holy（extraTypes）；onPrepare addSpeed(p4/100×受影响数)；
    cd=cleanseRandomDebuffs(1)+自身 debuff 层和==0 时 heal(p1=8)；
    activate。"""

    NAME = "Spell Scroll Light"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        self.add_speed(self.get_p(3) / 100.0
                       * len(self.get_affected_items()))

    def do_cooldown_effect(self) -> None:
        self.cleanse_random_debuffs(1)
        if self.character().get_debuff_stacks() == 0:
            self.heal()
        self.activate()


@register
class IceArmorItem(ItemBase):
    """Ice Armor（Exclusive/IceArmor.gd:1-13，cd 4.7，block=100）：
    onCombatStart giveBlock(descriptor block 100)+inflictCold(p1=4)+
    activate；cd=heat≥p2(1) → useHeat(1)+inflictCold(p3=2)+
    giveBlock(p4=10)；activate（条件不足也 activate）。"""

    NAME = "Ice Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_block()
        self.inflict_cold(self.get_p(0))
        self.activate()

    def do_cooldown_effect(self) -> None:
        if self.character().get_heat() >= self.get_p(1):
            self.use_heat(int(self.get_p(1)))
            self.inflict_cold(self.get_p(2))
            self.give_block(self.get_p(3))
        self.activate()


@register
class PiggyOfRichesItem(StartOfBattleItem):
    """Piggy of Riches（Exclusive/PiggyofRiches.gd:1-12，extends
    BoxofRiches）：onCombatStart giveMaxHealth(inventory.countSocketedGems()
    ×p1=3)+consume；_ready numGems=2 属商店炸开面（已由 shop 钩子覆盖）。"""

    NAME = "Piggy of Riches"

    def apply_start_of_battle(self) -> None:
        self.give_max_health(self.character().count_socketed_gems()
                             * self.get_p_m("maxhealth"))
        self.consume()


@register
class TimeDilatorItem(ItemBase):
    """Time Dilator（Exclusive/TimeDilator.gd:1-41，Unique，cd 1）：
    onPrepare 双方全部武器 reduceSpeed(p1/100=0.30)；cd=己方冷却激活中
    物品里 getModifiedCooldown 最大者 addSpeed(p2/100=0.06)+activate。
    v0 剪：tickI/动画/音效（表现）；vanilla 对 slowestItem 无空值守卫
    （无目标时脚本错误中断），sim 以 None 守卫表达"无目标不加速"。"""

    NAME = "Time Dilator"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.tick_i = 0

    def on_prepare(self) -> None:
        self.tick_i = 0
        slow = self.get_p(0) / 100.0
        for item in list(self.ctx.player.items) + list(self.ctx.opponent.items):
            if item.is_weapon():
                item.reduce_speed(slow)

    def do_cooldown_effect(self) -> None:
        slowest = None
        slowest_cd = 0.0
        for item in self.character().items:
            if item.has_cooldown() and item.is_cooldown_active():
                cd = item.get_modified_cooldown()
                if cd > slowest_cd:
                    slowest_cd = cd
                    slowest = item
        if slowest is not None:
            slowest.add_speed(self.get_p(1) / 100.0)
        self.activate()
        self.tick_i += 1


@register
class WolfBadgeItem(ItemBase):
    """Wolf Badge（Exclusive/WolfBadge.gd:1-45，Unique）：canAffect=
    hasCooldown；onPrepare 连 character_damaged/battle_rage_started/
    battle_rage_ended；onDamaged：未触发且相对血量 <p1/100-0.0001(0.5) →
    startBattleRage(self,p2 dur=5.5,event)+activate；rage started：自身
    changeDamageResistance(p4=25)+受影响物 addSpeed(p3/100=0.35)；ended
    反向；priority High+10。"""

    NAME = "Wolf Badge"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")

    def on_damaged(self, _damage, event) -> None:
        if self.activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            self.activated = True
            self.character().start_battle_rage(self, self.get_p_m("dur"),
                                               event)
            self.activate()

    def on_battle_rage_started(self, _event) -> None:
        self.character().change_damage_resistance(self.get_p(3))
        for item in self.get_affected_items():
            item.add_speed(self.get_p(2) / 100.0)

    def on_battle_rage_ended(self, _event) -> None:
        self.character().change_damage_resistance(-self.get_p(3))
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p(2) / 100.0)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 10


@register
class PlatinCustomerCardItem(ItemBase):
    """Platin Customer Card（PlatinCustomerCard.gd:1-15）：canAffect=
    rarity≥Legendary；onPreCombatStart giveReflectStacks(受影响数×p2=2)+
    activate；onCombatStart 空覆写（hasStartofBattle=true，受影响面
    依赖）。交易概率面（onCalcTradeChance）已由 trade 表覆盖。"""

    NAME = "Platin Customer Card"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return (_RARITY_INDEX.get(item.get_rarity(), -1)
                >= _RARITY_INDEX["Legendary"])

    def on_pre_combat_start(self) -> None:
        self.give_reflect_stacks(len(self.get_affected_items())
                                 * int(self.get_p(1)))
        self.activate()

    def on_combat_start(self) -> None:
        pass


@register
class MagicBadgeItem(ItemBase):
    """Magic Badge（Exclusive/MagicBadge.gd:1-26，Unique，chance 30）：
    canAffect=gainsStack(Mana)；onPrepare 受影响物
    changeAmplificationChancePercent(Mana,getChance()=30)；
    onCombatStart giveMana(p1=5)+activate。"""

    NAME = "Magic Badge"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Mana")

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.change_amplification_chance_percent(EventType.Mana,
                                                     self.get_chance())

    def on_combat_start(self) -> None:
        self.give_mana(self.get_p_m("mana"))
        self.activate()


@register
class SandbagItem(LeatherHelmItem):
    """Sandbag（Exclusive/Sandbag.gd:1-28，extends LeatherHelm）：
    onPrepare 空覆写（不给 crit/stun 抗性）；onPreCombatStart：本场首个
    沙袋（Game.sandbagActive）→ 父类起窗 + 对手 changeDamageResistance
    (p1=25)，已有窗→ Util.changeTimer 语义（dur+time_left）延窗；
    onCombatStart inflictBlind(p3=3)+giveStacks(Blind,3)+activate；
    buffEnded：有窗时父类结算 + 对手 -25 + 清 sandbagActive。"""

    NAME = "Sandbag"

    def on_prepare(self) -> None:
        pass

    def on_pre_combat_start(self) -> None:
        if not self.ctx.sandbag_active:
            self.ctx.sandbag_active = True
            super().on_pre_combat_start()
            self.opponent().change_damage_resistance(self.get_p(0))
        elif self.buffs_active > 0:
            remaining = max(0.0, self._buff_end_at - self.ctx.loop.now)
            self._arm_buff_timer(self.get_buff_dur() + remaining)

    def on_combat_start(self) -> None:
        self.inflict_blind(self.get_p(2))
        self.give_stacks(self.character(), EventType.Blind, self.get_p(2))
        self.activate()

    def buff_ended(self) -> None:
        if self.buffs_active > 0:
            super().buff_ended()
            self.opponent().change_damage_resistance(-self.get_p(0))
            self.ctx.sandbag_active = False


@register
class SpikedWallItem(SpikedShieldItem):
    """Spiked Wall（Exclusive/SpikedWall.gd:1-15，extends SpikedShield）：
    canBlockDamageRes=triggerOnAttacked（任意攻击类型可挡）；onPrepare=
    父类 + addBattleRageDuration(p6 dur_rage=2)+changeRangedSpikesLimit/
    changeMeleeSpikesLimit(p7/100=0.30)+giveStaminaRegeneration
    (-p5/100×baseStaminaRegen)。"""

    NAME = "Spiked Wall"

    def can_block_damage_res(self, damage_res) -> bool:
        return damage_res.trigger_on_attacked()

    def on_prepare(self) -> None:
        super().on_prepare()
        self.character().add_battle_rage_duration(self.get_p_m("dur_rage"))
        limit = self.get_p(6) / 100.0
        self.character().change_ranged_spikes_limit(limit)
        self.character().change_melee_spikes_limit(limit)
        base = self.character().base_stamina_regen
        self.character().give_stamina_regeneration(
            -self.get_p(4) / 100.0 * base)


@register
class PineProtectorItem(SpikedShieldItem):
    """Pine Protector（Exclusive/PineProtector.gd:1-24，extends
    SpikedShield）：getDamageBlock=paramModified("damblock", p1=10+
    damblockIncrease)；canAffect=Food；onPrepare=父类 + 受影响食物连
    "activated"→onItemActivated + maxSpikes=p4 maxspikes(5)+
    maxspikes_food(1)×受影响数；onItemActivated：累计<maxblock(10) 时
    +=min(p5 damblock2=1,剩余)，每次 heal(p7=8)。"""

    NAME = "Pine Protector"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damblock_increase = 0.0

    def get_damage_block(self) -> float:
        raw = self.spec.desc_named.get("damblock", 0.0)
        return self.get_param_modified("damblock", raw + self.damblock_increase)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        super().on_prepare()
        self.damblock_increase = 0.0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated")
        self.max_spikes = int(self.get_p_m("maxspikes")
                              + self.get_p_m("maxspikes_food")
                              * len(self.get_affected_items()))

    def on_item_activated(self, event) -> None:
        maxblock = self.get_p(5)
        if self.damblock_increase < maxblock:
            self.damblock_increase += min(self.get_p(4),
                                          maxblock - self.damblock_increase)
        self.heal()


@register
class FrozenBucklerItem(ShieldFamilyItem):
    """Frozen Buckler（Exclusive/FrozenBuckler.gd:1-13）：onPrepare（父类
    连接 + coldInflicted=0——源码覆写的是 onPrepare，Shield.prepare 的连接
    仍在）；afterBlock drainStamina(p2=0.9)+coldInflicted<(p4=10) 时
    +1 并 inflictCold(p3=1,event)；activate。"""

    NAME = "Frozen Buckler"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.cold_inflicted = 0

    def on_prepare(self) -> None:
        super().on_prepare()
        self.cold_inflicted = 0

    def after_block(self) -> None:
        event = getattr(self.blocked_damage_res, "event", None)
        self.drain_stamina(self.get_p(1), event)
        if self.cold_inflicted < int(self.get_p(3)):
            self.cold_inflicted += 1
            self.inflict_cold(self.get_p(2), event)
        self.activate()


@register
class LuckyPiggyItem(ItemBase):
    """Lucky Piggy（LuckyPiggy.gd:1-18，extends Piggybank）：canAffect=
    canModifyChance；onPrepare 受影响物 addBonusChance(p3=12)；
    onCombatStart giveLucky(p2=2)+activate；priority High+5；
    explodeRandomly 空覆写（商店面已由 LuckyPiggyShopHook 覆盖）。"""

    NAME = "Lucky Piggy"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_modify_chance()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_chance(self.get_p(2))

    def on_combat_start(self) -> None:
        self.give_lucky(self.get_p(1))
        self.activate()

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 5


@register
class HeroicPotionItem(PotionFamilyItem):
    """Heroic Potion（HeroicPotion.gd:1-14）：onTriggerPotion
    giveStamina(p1=2,event)+giveEmpower(p2=1,event)；onPrepare 连自身
    character_pre_use_stamina→checkStamina：非空且
    current_stamina<amount → consumePotion()（无事件）。"""

    NAME = "Heroic Potion"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_pre_use_stamina",
                                "check_stamina")

    def check_stamina(self, amount) -> None:
        if self.is_empty():
            return
        if self.character().get_current_stamina() < amount:
            self.consume_potion()

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.give_stamina(self.get_p(0), trigger_event)
        self.give_empower(self.get_p(1), trigger_event)


@register
class StrongHeroicPotionItem(HeroicPotionItem):
    """Strong Heroic Potion（StrongHeroicPotion.tscn 的 script=
    HeroicPotion.gd 复用，参数 p1=4/p2=1）。"""

    NAME = "Strong Heroic Potion"


@register
class StrongManaPotionItem(ManaPotionItem):
    """Strong Mana Potion（Exclusive/StrongManaPotion.tscn 的 script=
    ManaPotion.gd 复用，参数 p1=50/p2=9 mana/p3=25 maxhealth）。"""

    NAME = "Strong Mana Potion"


@register
class StrongPestilenceFlaskItem(PestilenceFlaskItem):
    """Strong Pestilence Flask（StrongPestilenceFlask.gd:1-13，extends
    PestilenceFlask）：onTriggerPotion=父类 + poisonTimer.start(p3=3.5)；
    定时到 → inflictPoison(p4=3)；onCombatEnd 停表。"""

    NAME = "Strong Pestilence Flask"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._poison_handle: int | None = None

    def on_trigger_potion(self, trigger_event=None) -> None:
        super().on_trigger_potion(trigger_event)
        if self._poison_handle is not None:
            self.ctx.loop.cancel(self._poison_handle)

        def _on_poison_timeout() -> None:
            self._poison_handle = None
            self.inflict_poison(self.get_p(3))

        self._poison_handle = self.ctx.register(self.get_p(2),
                                                _on_poison_timeout)

    def on_combat_end(self) -> None:
        if self._poison_handle is not None:
            self.ctx.loop.cancel(self._poison_handle)
            self._poison_handle = None


@register
class DemonicFlaskItem(PotionFamilyItem):
    """Demonic Flask（DemonicFlask.gd:1-35，Godly）：_ready 建
    damageSource（setItem(self)）+canDamage=true；onTriggerPotion
    dealEffectDamage(ceil(对手 debuff 层和×p2=0.3))；onPrepare 连**对手**
    character_damaged→onDamaged：非空且对手相对血量 <p1/100-0.0001(0.5)
    → drink()（isFull=false）→triggerPotion(event)→affected[0].
    triggerPotion(event)+miniActivate→activate()（Potion.activate 覆写
    发 potion_emptied——与 consumePotion 的差别=邻瓶联动带 event、且
    withActivate 语义同）。"""

    NAME = "Demonic Flask"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_source = DamageSource()
        self.damage_source.set_item(self)

    def can_damage(self) -> bool:
        return True

    def on_prepare(self) -> None:
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _health_change, event) -> None:
        if self.is_empty():
            return
        if (self.opponent().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            self.is_full = False  # drink()→setState(false)
            self.trigger_potion(event)
            affected = self.get_affected_items()
            if affected:
                nxt = affected[0]
                trigger = getattr(nxt, "trigger_potion", None)
                if trigger is not None:
                    trigger(event)
            self.activate()
            self.ctx.event_bus.emit_signal(self, "potion_emptied", [self])

    def on_trigger_potion(self, trigger_event=None) -> None:
        dam = self.opponent().get_debuff_stacks() * self.get_p_m("dam")
        self.deal_effect_damage(math.ceil(dam), trigger_event)


@register
class WingedBootsItem(ItemBase):
    """Winged Boots（Exclusive/WingedBoots.gd:1-26，Godly）：onPrepare
    hasActivated=false+连 character_damaged；onDamaged：相对血量
    <healtht/100-0.0001(0.7) → giveEmpower(p2=1)+cleanseRandomDebuffs
    (p3=20)+changeDodgeStacks(p4=3)+consume；priority High+2。"""

    NAME = "Winged Boots"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False

    def on_prepare(self) -> None:
        self.has_activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p_m("healtht") / 100.0 - 0.0001):
            self.has_activated = True
            self.give_empower(self.get_p_m("empower"), event)
            self.cleanse_random_debuffs(int(self.get_p_m("cleanse")))
            self.character().change_dodge_stacks(int(self.get_p_m("dodge")))
            self.consume()

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 2


@register
class MageHatItem(ItemBase):
    """Mage Hat（Exclusive/MageHat.gd:1-26，block=10）：canAffect 三档=
    Common/Rare/Epic 稀有度；onCombatStart：nCommon/nRare/nEpic →
    giveBlock(block×nC) / giveMana(p1=4×nR) / 对手
    changeEffectDamageFactor(-p2/100×nE)；activate。"""

    NAME = "Mage Hat"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_rarity() == "Common"

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.get_rarity() == "Rare"

    def can_affect_tertiary(self, item: ItemBase) -> bool:
        return item.get_rarity() == "Epic"

    def on_combat_start(self) -> None:
        n_common = self.get_num_affected_items()
        n_rare = self.get_num_affected_items_secondary()
        n_epic = self.get_num_affected_items_tertiary()
        if n_common > 0:
            guard(self, "block_common", self.give_block, self.get_block() * n_common, n=n_common)
        if n_rare > 0:
            guard(self, "mana_rare", self.give_mana, self.get_p_m("mana") * n_rare, n=n_rare)
        if n_epic > 0:
            guard(self, "edf_epic", self.opponent().change_effect_damage_factor,
                  -self.get_p_m("damreduction") / 100.0 * n_epic, n=n_epic)
        self.activate()


@register
class GingerbreadManItem(FoodFamilyItem):
    """Gingerbread Man（GingerbreadMan.gd:1-29，extends Food，cd 3）：
    onCombatStart giveMaxHealth(p1=40)+activate；cd：lucky≥p2(1) 且
    heat≥p3(1) 且 mana≥p4(1) → useLucky/useHeat/useMana 各 1 +
    giveEmpower(p5=1)+giveRegeneration(p6=3)+giveMaxHealth
    (getP_m("maxhealth_use")=20)；activate（条件不足也 activate）。
    EventBus Delayed 日志模式=表现面剪。"""

    NAME = "Gingerbread Man"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_max_health()
        self.activate()

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        luck_needed = int(self.get_p(1))
        heat_needed = int(self.get_p(2))
        mana_needed = int(self.get_p(3))
        if ch.get_lucky() >= luck_needed:
            if ch.get_heat() >= heat_needed:
                if ch.get_mana() >= mana_needed:
                    self.use_lucky(luck_needed)
                    self.use_heat(heat_needed)
                    self.use_mana(mana_needed)
                    self.give_empower(self.get_p(4))
                    self.give_regeneration(self.get_p(5))
                    self.give_max_health(self.get_p_m("maxhealth_use"))
        self.activate()


@register
class SpikedCollarItem(ItemBase):
    """Spiked Collar（Exclusive/SpikedCollar.gd:1-11）：onPrepare 连
    battle_rage_started + addBattleRageDuration(p1 dur_rage=2)；
    onBattleRageStarted giveSpikes(p2=1,event)+activate。"""

    NAME = "Spiked Collar"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.character().add_battle_rage_duration(self.get_p_m("dur_rage"))

    def on_battle_rage_started(self, event) -> None:
        self.give_spikes(self.get_p(1), event)
        self.activate()


@register
class StoneShoesItem(ItemBase):
    """Stone Shoes（Exclusive/StoneShoes.gd:1-50，block=45）：onPrepare
    hasActivated=false+连 character_damaged；onDamaged：相对血量
    <p1/100-0.0001(0.7) → giveLucky(p2=1)+giveEmpower(p3=1)+
    giveBlock(block=45,canTrigger,event)+窗 p5 dur=7 + 对手
    changeTypedDamageFactor(Ranged,-p4/100=0.35)+
    changeEffectDamageFactor(-0.35)+consume；窗到反向；priority High+3。"""

    NAME = "Stone Shoes"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False
        self._buff_handle: int | None = None

    def on_prepare(self) -> None:
        self.has_activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            self.has_activated = True
            self.give_lucky(self.get_p(1), event)
            self.give_empower(self.get_p(2), event)
            self.give_block(self.get_block(), True, event)
            dam_red = self.get_p(3) / 100.0
            self.opponent().change_typed_damage_factor(
                DamageSource.Type["Ranged"], -dam_red)
            self.opponent().change_effect_damage_factor(-dam_red)

            def _on_buff_timeout() -> None:
                self._buff_handle = None
                self.opponent().change_typed_damage_factor(
                    DamageSource.Type["Ranged"], dam_red)
                self.opponent().change_effect_damage_factor(dam_red)

            if self._buff_handle is not None:
                self.ctx.loop.cancel(self._buff_handle)
            self._buff_handle = self.ctx.register(self.get_p_m("dur"),
                                                  _on_buff_timeout)
            self.consume()

    def on_combat_end(self) -> None:
        if self._buff_handle is not None:
            self.ctx.loop.cancel(self._buff_handle)
            self._buff_handle = None

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 3


@register
class MrStrugglesItem(ItemBase):
    """Mr Struggles（MrStruggles.gd:1-94，Unique，cd 3，chance 25）：
    canAffect=hasCooldown；onPrepare：3 个 debuff（Poison/Blind/Cold）
    信号→onDebuffed + hasActivated=false + 连 character_damaged；
    onDamaged：未触发且相对血量 <p2/100-0.0001(0.5) → 受影响物
    addSpeed(p3/100=1.0)+窗 p4 dur_speed=8；窗到 reduceSpeed；cd=
    inflictFatigueDamage(p1=1)+activate；onDebuffed：checkTriggerCount(10)
    且 rollChance(25) → giveStacksTemporary(opponent, event.type, amount,
    event.getParam("duration",-1), event)；priority High+3。"""

    NAME = "Mr Struggles"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False
        self._speed_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        ch = self.character()
        for debuff in (EventType.Poison, EventType.Blind, EventType.Cold):
            self.connect_for_combat(ch, ch.buffs[debuff].signal_name,
                                    "on_debuffed")
        self.has_activated = False
        self.connect_for_combat(ch, "character_damaged", "on_damaged")

    def on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(1) / 100.0 - 0.0001):
            self.has_activated = True
            bonus = self.get_p(2) / 100.0
            for item in self.get_affected_items():
                item.add_speed(bonus)

            def _on_speed_timeout() -> None:
                self._speed_handle = None
                for item in self.get_affected_items():
                    item.reduce_speed(bonus)

            if self._speed_handle is not None:
                self.ctx.loop.cancel(self._speed_handle)
            self._speed_handle = self.ctx.register(self.get_p_m("dur_speed"),
                                                   _on_speed_timeout)

    def on_debuffed(self, amount, event) -> None:
        if self.check_trigger_count(10):
            if self.roll_chance():
                dur = event.get_param("duration", -1)
                self.give_stacks_temporary(self.opponent(), event.type,
                                           amount, dur, event)

    def do_cooldown_effect(self) -> None:
        self.inflict_fatigue_damage(self.get_p(0))
        self.activate()

    def on_combat_end(self) -> None:
        if self._speed_handle is not None:
            self.ctx.loop.cancel(self._speed_handle)
            self._speed_handle = None

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 3


# ============================================================================
# S5.205b B4b-G2a：badges / 背包类物品 / 杂项 Item 批（vanilla Items/Exclusive/** 直译）
# ============================================================================


@register
class PuzzleBadgeItem(ItemBase):
    """Puzzle Badge（Exclusive/PuzzleBadge.gd:1-23，Unique，cd 5）：
    canAffect=hasCooldown；onPrepare 受影响物 reduceSpeed(p1/100=0.20)；
    cd=受影响物 addSpeed(p1/100+p2/100=0.70) + onAfterEffectFinished
    （用尽停表）。puzzlebags 列表=商店面（getReplaceDescriptor）。"""

    NAME = "Puzzle Badge"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        slow = self.get_p(0) / 100.0
        for item in self.get_affected_items():
            item.reduce_speed(slow)

    def do_cooldown_effect(self) -> None:
        gain = (self.get_p(0) + self.get_p(1)) / 100.0
        for item in self.get_affected_items():
            item.add_speed(gain)
        self.on_after_effect_finished()


@register
class RainbowBadgeItem(ItemBase):
    """Rainbow Badge（Exclusive/RainbowBadge.gd:1-14，Unique，cd 7）：
    cd=7 个 buff 各 +1 层（Game.getBuffs=Lucky..Heat）+ onAfterEffect
    Finished（用尽停表）。职业相关物品面=商店（updateClass）。"""

    NAME = "Rainbow Badge"

    def do_cooldown_effect(self) -> None:
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.give_stacks(self.character(), buff, 1)
        self.on_after_effect_finished()


@register
class SkullBadgeItem(ItemBase):
    """Skull Badge（Exclusive/SkullBadge.gd:1-10，Unique，cd 1.5）：
    cd=inflictRandomDebuffs(1)+activate。"""

    NAME = "Skull Badge"

    def do_cooldown_effect(self) -> None:
        self.inflict_random_debuffs(1)
        self.activate()


@register
class SpellScrollDarkItem(ItemBase):
    """Spell Scroll Dark（Exclusive/SpellScrollDark.gd:1-20，Godly，cd 3）：
    canAffect=hasCooldown、canAffect_secondary=Dark；onPrepare
    numActivations=0 + addSpeed(副档 Dark 数×p2/100=0.15)；cd=
    numActivations+=1 → 受影响物 addSpeed(p1/100=0.10) + 自 Blind+1 →
    次数==p3 max(10) 时 onAfterEffectFinished 否则 activate。"""

    NAME = "Spell Scroll Dark"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.num_activations = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        self.num_activations = 0
        self.add_speed(self.get_p(1) / 100.0
                       * self.get_num_affected_items_secondary())

    def do_cooldown_effect(self) -> None:
        self.num_activations += 1
        gain = self.get_p(0) / 100.0
        for item in self.get_affected_items():
            item.add_speed(gain)
        self.give_stacks(self.character(), EventType.Blind, 1)
        if self.num_activations == int(self.get_p(2)):
            self.on_after_effect_finished()
        else:
            self.activate()


@register
class IceFlowerItem(ItemBase):
    """Ice Flower（Exclusive/IceFlower.gd:1-25，Godly，block=17，
    chance=30/chance2=50）：canAffect=isWeapon、canAffect_secondary=
    Shield 或（Armor 且 canActivate）；onPrepare 连武器 "attacked" 与
    副档 "activated"；onWeaponAttacked：mana≥p1(1) 且 rollChance →
    useMana(1)+inflictCold(p2=3)+miniActivate；onShieldOrArmorActivated：
    rollChance2 → giveMana(p3=1)+giveBlock(17)+miniActivate。"""

    NAME = "Ice Flower"

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_weapon()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return (item.has_item_type("Shield")
                or (item.has_item_type("Armor") and item.can_activate()))

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "attacked", "on_weapon_attacked")
        for item in self.get_affected_items_secondary():
            self.connect_for_combat(item, "activated",
                                    "on_shield_or_armor_activated")

    def on_weapon_attacked(self, _damage_res) -> None:
        if (self.character().get_mana() >= self.get_p(0)
                and self.roll_chance()):
            event = self.use_mana(int(self.get_p(0)))
            self.inflict_cold(self.get_p(1), event)

    def on_shield_or_armor_activated(self, _event) -> None:
        if self.roll_chance2():
            self.give_mana(self.get_p(2))
            self.give_block()


@register
class DragonClawsItem(ItemBase):
    """Dragon Claws（Exclusive/DragonClaws.gd:1-18，Epic，chance 10）：
    canAffect=hasCooldown；onPrepare 连 battle_rage_started/ended +
    changeResistChance(Poison,getChance()=10)；rage started 受影响物
    addSpeed(p1/100=0.40)；ended 反向。"""

    NAME = "Dragon Claws"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")
        self.character().change_resist_chance(EventType.Poison,
                                              self.get_chance())

    def on_battle_rage_started(self, _event) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p(0) / 100.0)

    def on_battle_rage_ended(self, _event) -> None:
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p(0) / 100.0)


@register
class DragonskinBootsItem(ItemBase):
    """Dragonskin Boots（Exclusive/DragonskinBoots.gd:1-14，Epic，
    block=25，chance 20）：onPrepare 连 battle_rage_started +
    changeResistChance(Cold,20)；rage started →
    cleanseRandomDebuffs(p1=3)+giveEmpower(p2=1)+
    giveBlock(block=25,canTrigger,event)。"""

    NAME = "Dragonskin Boots"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.character().change_resist_chance(EventType.Cold, self.get_chance())

    def on_battle_rage_started(self, event) -> None:
        self.cleanse_random_debuffs(int(self.get_p(0)), event)
        self.give_empower(self.get_p(1), event)
        self.give_block(self.get_block(), True, event)


@register
class DragonscaleArmorItem(ItemBase):
    """Dragonscale Armor（Exclusive/DragonscaleArmor.gd:1-13，Epic，
    block=55）：onPrepare 连 battle_rage_started/ended；rage started →
    giveBlock(55,canTrigger,event)+changeDamageResistance(p1=8)+activate；
    ended → -8。"""

    NAME = "Dragonscale Armor"

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")

    def on_battle_rage_started(self, event) -> None:
        self.give_block(self.get_block(), True, event)
        self.character().change_damage_resistance(self.get_p(0))
        self.activate()

    def on_battle_rage_ended(self, _event) -> None:
        self.character().change_damage_resistance(-self.get_p(0))


@register
class LightningPotionItem(PotionFamilyItem):
    """Lightning Potion（Exclusive/LightningPotion.gd:1-36，Unique，
    cd 2..7 随机，minDam=10）：canAffect_secondary=Holy；onPrepare
    baseCooldownOverride=randf(cd,extraCd)（2..7 随机）；onTriggerPotion
    dealEffectDamage(descriptor.minDam=10) + 对手 Blind p1=10 临时 p2=5s +
    heal(p3=5×副档 Holy 数)；cd=consumePotion(null,false)+
    onAfterEffectFinished（用尽停表；fill/empty 动画剪）。"""

    NAME = "Lightning Potion"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_source = DamageSource()
        self.damage_source.set_item(self)

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        self.set_base_cooldown(self.ctx.rng.gen.randf_range(
            self.get_base_cooldown_index(0), self.get_base_cooldown_index(1)))

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.deal_effect_damage(self.spec.min_dam)
        self.give_stacks_temporary(self.opponent(), EventType.Blind,
                                   int(self.get_p(0)),
                                   self.get_p_m("dur_blind"), trigger_event)
        self.heal(self.get_p_m("heal")
                  * self.get_num_affected_items_secondary())

    def do_cooldown_effect(self) -> None:
        self.consume_potion(None, False)
        self.on_after_effect_finished()


@register
class PuzzlebagLItem(BagFamilyItem):
    """Puzzlebag L（Exclusive/PuzzlebagL.gd:1-19，Common 背包类物品）：
    canApplyEffect=canHealOrLifesteal；onPrepare 背包类物品内容物
    changeHealAmp(p1/100=0.20)；onCombatStart giveMaxHealth(p2=7)+activate。"""

    NAME = "Puzzlebag L"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.can_heal_or_lifesteal()

    def on_prepare(self) -> None:
        amp = self.get_p(0) / 100.0
        for item in self._deliver_affected_items():
            item.change_heal_amp(amp)

    def on_combat_start(self) -> None:
        self.give_max_health()
        self.activate()


@register
class PuzzlebagSItem(BagFamilyItem):
    """Puzzlebag S（Exclusive/PuzzlebagS.gd:1-8，Rare 背包类物品）：
    canApplyEffect=gainsBuffs；onPrepare 背包类物品内容物
    changeAmplificationChancePercent_allBuffs(getChance()=20)。"""

    NAME = "Puzzlebag S"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.gains_buffs()

    def on_prepare(self) -> None:
        chance = self.get_chance()
        for item in self._deliver_affected_items():
            item.change_amplification_chance_percent_all_buffs(chance)


@register
class PuzzlebagZItem(BagFamilyItem):
    """Puzzlebag Z（Exclusive/PuzzlebagZ.gd:1-8，Epic 背包类物品）：
    canApplyEffect=inflictsDebuffs；onPrepare 背包类物品内容物
    changeAmplificationChancePercent_allDebuffs(getChance()=25)。"""

    NAME = "Puzzlebag Z"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.inflicts_debuffs()

    def on_prepare(self) -> None:
        chance = self.get_chance()
        for item in self._deliver_affected_items():
            item.change_amplification_chance_percent_all_debuffs(chance)


@register
class PuzzlebagTItem(BagFamilyItem):
    """Puzzlebag T（Exclusive/PuzzlebagT.gd:1-29，Legendary 背包类物品）：
    canApplyEffect=usesBuffs；onPrepare 缓存背包类物品内容物 + connectToCharacter
    Buffs("onBuffChanged") + usedStacks 逐 buff=0；onBuffChanged：
    amount<0 且 event.getParam("used") 且 origin ∈ 背包类物品内容物 →
    usedStacks[type]+=used×p1/100(0.25)，取整>0 时回补 giveStacks
    (character,type,n,event)+miniActivate。"""

    NAME = "Puzzlebag T"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.used_stacks: dict[int, float] = {}
        self.affected_inside: list = []

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.uses_buffs()

    def on_prepare(self) -> None:
        self.affected_inside = self._deliver_affected_items()
        self.used_stacks = {}
        if self.affected_inside:
            self.connect_to_character_buffs("on_buff_changed")
            for buff in range(EventType.Lucky, EventType.Heat + 1):
                self.used_stacks[buff] = 0.0

    def on_buff_changed(self, amount, event) -> None:
        if amount >= 0 or not event.get_param("used", False):
            return
        if event.origin not in self.affected_inside:
            return
        buff_type = event.type
        self.used_stacks[buff_type] = (
            self.used_stacks.get(buff_type, 0.0)
            + (-amount) * self.get_p(0) / 100.0)
        refund = int(gd_round(self.used_stacks[buff_type]))
        if refund > 0:
            self.used_stacks[buff_type] -= refund
            self.give_stacks(self.character(), buff_type, refund, event)


@register
class HoldallItem(BagFamilyItem):
    """Holdall（Exclusive/Holdall.gd:1-11，Epic 背包类物品，block=8）：
    canApplyEffect=isNeutral；onCombatStart block=getBlock()×背包类物品内生效数>0
    时 giveBlock(block)+activate。"""

    NAME = "Holdall"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.is_neutral()

    def on_combat_start(self) -> None:
        block = self.get_block() * len(self.get_scaled_affected_inside())
        if block > 0:
            self.give_block(block)
            self.activate()


@register
class BoxOfProsperityItem(BagFamilyItem):
    """Box of Prosperity（Exclusive/BoxofProsperity.gd:6-34，Epic 背包类物品）：
    canApplyEffect=rarity≥Godly；战斗面无有效果（商店产宝石面已由
    BoxOfProsperityShopHook 覆盖）——注册=计数与背包类物品内判据同口径。"""

    NAME = "Box of Prosperity"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return _RARITY_INDEX.get(item.get_rarity(), -1) >= _RARITY_GODLY


@register
class FurciferPrimeItem(ItemBase):
    """Furcifer Prime（Exclusive/FurciferPrime.gd:1-60，Unique）：
    战斗 inert（onSwitchToCombat 置 active=false；onShopEntered 花 p1=2
    金置 active 与 onSaleRoll/getGatedDescriptor 生成面已由
    FurciferPrimeShopHook 覆盖）。"""

    NAME = "Furcifer Prime"


@register
class CoinsItem(ItemBase):
    """Coins（Items/Coins.tscn 无脚本=基类 Item；Rare，tags=Transient，
    canActivate=no）：战斗 inert（Transient 不入生成池）。"""

    NAME = "Coins"


# ============================================================================
# S5.205b B4b-G3：卡链（Deck of Cards + Card 家族 6 张 + Spell Scroll Ice）
# ============================================================================


class CardFamilyItem(ItemBase):
    """Card 族模板（Items/Card.gd 直译）：链式卡。

    链几何：卡星孔（item_master 星格，卡形 2×1 → 星=正上方格）命中上一张卡
    → 装配层已把该几何命中注入 spec.affected（board_parse.affected_names）
    → get_next_card() 直读原始命中集（不过 can_affect 过滤，对齐源码
    getItemsInAffectedCells_cached）。
    生命周期：prepare 置 faceUp=false（setState(false)）；preCombatStart
    deactivateCooldown（卡不自转，只由 Deck/上一张 startActivation 启动）；
    startActivation：iterationCooldown=getCooldown() + triggerTime=该值 +
    activateCooldown；cd 到点 → trigger 覆写（不进 doCooldownEffect）=
    推进链（下一张 startActivation）+ faceUp=true + deactivateCooldown +
    doRevealEffect。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.cur_activation_delay = 0.0
        self.face_up = True
        self.activating = False
        self.chain_position = -1
        self.deck = None

    def on_prepare(self) -> None:
        self.set_state(False)              # faceUp=false

    def on_pre_combat_start(self) -> None:
        self.deactivate_cooldown()

    def on_state_changed(self, face_up) -> None:
        self.face_up = face_up

    def set_face_up(self) -> None:
        if not self.face_up:
            self.face_up = True

    def set_face_down(self) -> None:
        if self.face_up:
            self.face_up = False

    def card_secondary_effect_active(self) -> bool:
        return False

    def get_next_card(self):
        """getNextCard（Card.gd:50-57）：星孔命中集首项为卡则返回。

        装配期注入 ``card_chain_next``（实例键，同名重复卡按占用格区分）
        优先；无注入（手搭场景）回退名匹配。查询域限同侧（S5.382：vanilla
        getNextCard 走 getItemsInAffectedCells_cached=getOwnOrPlayerInventory）。"""
        key = self.spec.desc_named.get("card_chain_next")
        if key:
            for it in self.ctx._all_items:
                if (it.is_same_side(self)
                        and it.spec.desc_named.get("card_key") == key):
                    return it
            return None
        affected = self.get_affected_items_raw()
        if affected and affected[0].has_item_type("Card"):
            return affected[0]
        return None

    def start_activation(self) -> None:
        """startActivation（Card.gd:59-68）：翻面前启动（首启=完整 cd）。"""
        if self.activating or self.face_up:
            return
        self.activating = True
        self.iteration_cooldown = self.get_cooldown()
        self.trigger_time = self.iteration_cooldown
        self.activate_cooldown()

    def trigger(self) -> None:
        """trigger 覆写（Card.gd:117-133）：推进链 + 翻面 + doRevealEffect。"""
        self.activating = False
        nxt = self.get_next_card()
        if nxt is not None:
            nxt.start_activation()
        self.trigger_time = self.iteration_cooldown
        self.set_state(True, True)
        self.deactivate_cooldown()
        self.do_reveal_effect()

    def do_reveal_effect(self) -> None:
        pass

    def notify_chain_position(self, deck, chain_pos: int,
                              chain_length: int) -> None:
        """notifyChainPosition（Card.gd:170-190）：链位/挂链（-1=未入链）。"""
        self.chain_position = chain_pos
        self.deck = deck if chain_pos >= 0 else None

    def can_affect(self, item: ItemBase) -> bool:
        """canAffect（Card.gd:33-39）placed 分支；未 placed 分支属
        storage/shop 面（v0 战斗装配恒 placed）。"""
        if self.deck is not None:
            return (item.has_item_type("Card")
                    and (item.chain_position > self.chain_position
                         or item.chain_position == -1))
        return item.has_item_type("Card") and item.deck is None

    def on_combat_end(self) -> None:
        self.activating = False


@register
class DeckOfCardsItem(ItemBase):
    """Deck of Cards（DeckofCards.gd:1-101）：链首启动器。

    canAffect=Type.Card；onPrepare chainStarted=false + updateCards
    （装配期建链：受影响首卡 → 沿 getNextCard 走到头）；onCombatStart
    giveLucky(p1=2) + 开机（chainStarted=true/cardActivations=0/
    cards[0].startActivation）+activate；countDuplicates（Reverse/Joker
    消费）=cards[0..until] 的重复张数（Util.countDuplicates=总数-去重数）；
    getGatedDescriptor 商店面已由 shop.py gate 规则覆盖。"""

    NAME = "Deck of Cards"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.cards: list = []
        self.card_activations = 0
        self.chain_started = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Card")

    def on_prepare(self) -> None:
        self.chain_started = False
        self.update_cards()

    def update_cards(self) -> None:
        """updateCards（DeckofCards.gd:28-52）：重建链并逐张通知链位。

        装配期注入 ``card_chain``（有序实例键表）优先；无注入回退
        名匹配 + getNextCard 走链。"""
        self.reset_chain()
        keys = self.spec.desc_named.get("card_chain")
        if keys is not None:
            by_key = {}
            for it in self.ctx._all_items:
                if not it.is_same_side(self):     # S5.382：链限同侧
                    continue
                k = it.spec.desc_named.get("card_key")
                if k:
                    by_key[k] = it
            for k in keys:
                if k in by_key:
                    self.cards.append(by_key[k])
        else:
            affected = self.get_affected_items()
            if affected:
                self.cards.append(affected[0])
                nxt = self.cards[0].get_next_card()
                guard = 0
                while nxt is not None and nxt not in self.cards:
                    guard += 1
                    if guard > 100:        # 防环（源码 while 无上限但 in 判据同）
                        break
                    self.cards.append(nxt)
                    nxt = nxt.get_next_card()
        length = len(self.cards)
        for i, card in enumerate(self.cards):
            card.notify_chain_position(self, i, length)

    def reset_chain(self) -> None:
        for card in self.cards:
            card.notify_chain_position(self, -1, len(self.cards))
        self.cards.clear()

    def count_duplicates(self, until_card_index: int) -> int:
        """countDuplicates（DeckofCards.gd:22-26）+ Util.countDuplicates
        （Util.gd:513-516）= 总数 − 去重数。"""
        descriptors = [c.get_name()
                       for c in self.cards[:until_card_index]]
        return len(descriptors) - len(set(descriptors))

    def on_combat_start(self) -> None:
        self.give_lucky(self.get_p(0))
        if not self.chain_started:
            self.chain_started = True
            self.card_activations = 0
            if self.cards:
                # vanilla call_deferred("startActivation")（帧延迟，DES 面折叠）
                self.cards[0].start_activation()
        self.activate()

    def notify_activation(self) -> None:
        """notifyActivation（DeckofCards.gd:79-80）：源码无调用点，保留面。"""
        self.card_activations += 1


@register
class AceOfSpadesItem(CardFamilyItem):
    """Ace of Spades（AceofSpades.gd:1-20，cd 1.5）：副效果=链位奇数
    （chainPosition%2==1）；reveal=giveCritTokens(1) + 副效果时
    giveLucky(p2=2)+giveSpikes(p3=3)；activate。"""

    NAME = "Ace of Spades"

    def card_secondary_effect_active(self) -> bool:
        return self.chain_position % 2 == 1

    def do_reveal_effect(self) -> None:
        self.give_crit_tokens(1)
        if self.card_secondary_effect_active():
            self.give_lucky(self.get_p_m("luck"))
            self.give_spikes(self.get_p_m("spikes"))
        self.activate()


@register
class TheLoversItem(CardFamilyItem):
    """The Lovers（TheLovers.gd:1-24，cd 1.5）：副效果=链位偶数
    （chainPosition%2==0）；reveal=副效果时 addHealingEfficiency
    (p4 healamp/100=0.06) → stealLife(p1 dam=7, p3 lifesteal/100=1.0) →
    副效果时 giveRegeneration(p2=2)；activate。"""

    NAME = "The Lovers"

    def card_secondary_effect_active(self) -> bool:
        return self.chain_position % 2 == 0

    def do_reveal_effect(self) -> None:
        if self.card_secondary_effect_active():
            self.character().add_healing_efficiency(
                self.get_p_m("healamp") / 100.0)
        self.steal_life(self.get_p_m("dam"),
                        self.get_p_m("lifesteal") / 100.0)
        if self.card_secondary_effect_active():
            self.give_regeneration(self.get_p_m("regen"))
        self.activate()


@register
class ReverseItem(CardFamilyItem):
    """Reverse（Exclusive/Reverse.gd:1-22，cd 1.5）：副效果=链中无重复
    （deck.countDuplicates(chainPosition)==0）；reveal=giveReflectStacks
    (p1 reflect=3) + 副效果时 stealRandomBuff(p2 steal=3)；activate。"""

    NAME = "Reverse"

    def card_secondary_effect_active(self) -> bool:
        return (self.deck is not None
                and self.deck.count_duplicates(self.chain_position) == 0)

    def do_reveal_effect(self) -> None:
        self.give_reflect_stacks(int(self.get_p_m("reflect")))
        if self.card_secondary_effect_active():
            self.steal_random_buff(int(self.get_p_m("steal")))
        self.activate()


@register
class HoloFireLizardItem(CardFamilyItem):
    """Holo Fire Lizard（HoloFireLizard.gd:1-19，cd 1.5，minDam=12）：
    reveal=character().changeEffectDamageFactor(p3 damfactor/100=0.08) +
    dealEffectDamage(minDam + p1 dampercard(4)×chainPosition) +
    giveHeat(p2 heat=4)；activate(res)。"""

    NAME = "Holo Fire Lizard"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_source = DamageSource()
        self.damage_source.set_item(self)

    def do_reveal_effect(self) -> None:
        self.character().change_effect_damage_factor(
            self.get_p_m("damfactor") / 100.0)
        dam = self.spec.min_dam + self.get_p(0) * self.chain_position
        res = self.deal_effect_damage(dam)
        self.give_heat(int(self.get_p(1)))
        self.activate(res)


@register
class WhiteEyesBlueDragonItem(CardFamilyItem):
    """White-Eyes Blue Dragon（White-EyesBlueDragon.gd:1-12，cd 1.5，
    block=12）：reveal=giveBlock(block + p1 blockpercard(6)×chainPosition) +
    inflictCold(p2 cold=4) + 对手 changeEffectDamageFactor(-p3 damfactor
    /100=0.10)；activate。"""

    NAME = "White-Eyes Blue Dragon"

    def do_reveal_effect(self) -> None:
        self.give_block(self.get_block()
                        + self.get_p(0) * self.chain_position)
        self.inflict_cold(int(self.get_p(1)))
        self.opponent().change_effect_damage_factor(
            -self.get_p(2) / 100.0)
        self.activate()


@register
class JokerItem(CardFamilyItem):
    """Joker（Exclusive/Joker.gd:1-65，cd 1.5）：countChain（含本卡之前的
    链上同名牌计数 → quads/triplets/pairs，整数除法）；reveal=
    giveRandomBuffs(p1 buffs=7) + pairs>0 → gainCritResistStacks(pairs) +
    triplets>0 → 全物品 changeStaminaFactor(-p2 stamina(25)×triplets) +
    quads>0 → 从本卡之外的链上卡随机重放 quads×p3 cards(2) 次
    doRevealEffect；activate。"""

    NAME = "Joker"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.quads = 0
        self.triplets = 0
        self.pairs = 0

    def count_chain(self) -> None:
        self.quads = 0
        self.triplets = 0
        self.pairs = 0
        if self.chain_position <= 0 or self.deck is None:
            return
        counter: dict[str, int] = {}
        for i in range(self.chain_position):
            name = self.deck.cards[i].get_name()
            counter[name] = counter.get(name, 0) + 1
        for count in counter.values():
            self.quads += count // 4
            rest = count % 4
            self.triplets += rest // 3
            rest = rest % 3
            self.pairs += rest // 2

    def notify_chain_position(self, deck, chain_pos: int,
                              chain_length: int) -> None:
        super().notify_chain_position(deck, chain_pos, chain_length)
        self.count_chain()

    def do_reveal_effect(self) -> None:
        guard(self, "rnd_buffs", self.give_random_buffs, int(self.get_p(0)))
        if self.pairs > 0 and not off(self, "crit_res_pairs"):
            guard(self, "crit_res_pairs", self.character().gain_crit_resist_stacks, self.pairs, n=self.pairs)
        if self.triplets > 0:
            factor = self.get_p_m("stamina") * self.triplets
            for item in targets(self, "chain_stamina", self.character().items):
                item.change_stamina_factor(-factor)
        if self.quads > 0 and not off(self, "quad_reveals"):
            legit = [self.deck.cards[i]
                     for i in range(self.chain_position)
                     if self.deck.cards[i].get_name() != self.get_name()]
            for _ in range(self.quads * int(self.get_p(2))):
                if not legit:
                    break
                card = self.ctx.rng.pick_random_element(legit)
                guard(self, "quad_reveals", card.do_reveal_effect)
                if len(legit) > 1:
                    legit.remove(card)
        self.activate()


@register
class SpellScrollIceItem(ItemBase):
    """Spell Scroll Ice（Exclusive/SpellScrollIce.gd:1-32，block=2，
    chance=30）：canAffect=Shield 或（Armor 且 canActivate）；onPrepare
    activated=false + 连 character pre_take_damage_late + 受影响物
    "activated"→onShieldOrArmorActivated + coldInflicted=0；
    onCharacterAttacked：未触发且该击致命（willBeLethal）且对手 Cold>0 →
    activated=true + 对手 loseCold(全部) + giveBlock(round(block×Cold),
    canTrigger,event) + consume；onShieldOrArmorActivated：
    coldInflicted<maxCold(7) 且 rollChance → coldInflicted=min(cold,
    maxCold-coldInflicted)（源码口径）+ inflictCold(cold=1,event)。"""

    NAME = "Spell Scroll Ice"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.cold_inflicted = 0

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Shield")
                or (item.has_item_type("Armor") and item.can_activate()))

    def on_prepare(self) -> None:
        self.activated = False
        self.cold_inflicted = 0
        self.connect_for_combat(self.character(), "pre_take_damage_late",
                                "on_character_attacked")
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated",
                                    "on_shield_or_armor_activated")

    def on_character_attacked(self, damage_res) -> None:
        if self.activated:
            return
        if not damage_res.will_be_lethal(self.character()):
            return
        opp_cold = self.opponent().get_cold()
        if opp_cold > 0:
            self.activated = True
            self.opponent().lose_cold(opp_cold, self,
                                      getattr(damage_res, "event", None))
            self.give_block(gd_round(self.get_block() * opp_cold), True,
                            getattr(damage_res, "event", None))
            self.consume()

    def on_shield_or_armor_activated(self, event) -> None:
        max_cold = int(self.get_p(1))
        if self.cold_inflicted < max_cold and self.roll_chance():
            self.cold_inflicted = min(int(self.get_p(0)),
                                      max_cold - self.cold_inflicted)
            self.inflict_cold(self.get_p(0), event)


# ============================================================================
# S5.206 B5b 宠物批（42 件；vanilla Items/Exclusive/*.gd + Items/*.gd 直译）
# A 档 9：Wolpertinger / Friendly Fire / Carrot Goobert / Cthulhu /
#   Blood Goobert / Little Mimic / Rat / Hedgehog / Chili Goobert
# B 档 32：Rat Chef / Badger Spirit / Owl Spirit / Cat Spirit / Paradise Birb /
#   Snowmaster / Armored Wisdom Puppy / Armored Power Puppy /
#   Mercury Elemental / Broccoli Goobert / Wisdom Puppy / Crow / Toast Goobert /
#   Ghost / Power Puppy / Evil Hat / Cheese Goobert / Cubert /
#   Cupcake Goobert / Hyper Hedgehog / King Goobert / Frog Prince /
#   Amethyst Egg / Emerald Egg / Sapphire Egg / Sloth /
#   Rainbow Goobert（gid74）/ RG Pyromancer / RG Berserker / RG Adventurer /
#   RG Ranger / RG Engineer
# N 档 1：Rainbow Goobert Mage（无出现路径；与既有 RG 变体同构，仍直译）
# 说明：Chess 族（B5a）勿重做；Robodog/Mecha Bat 已于早期注册。
# ============================================================================


class ForestFriendItem(ItemBase):
    """ForestFriend（Exclusive/ForestFriend.gd 基类）：

    - canAffect=hasType(Pet) or hasType(Food)；
    - combatStart 尾部（源码 combatStart 覆写：`.combatStart()` 之后）：
      numAffected>0 → addSpeed(numAffected×getP1()/100)。
    子类 Rat/Hedgehog 共用；Rat Chef 的 onCombatStart 先于本面执行
    （vanilla `combatStart` 内 `.combatStart()` 先跑 me.onCombatStart）。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Pet") or item.has_item_type("Food"))

    def combat_start(self) -> None:
        """combatStart 覆写（ForestFriend.gd:10-13）：`.combatStart()` 后
        追加 numAffected×getP1()/100 速度；本类无 onCombatStart →
        hasStartofBattle 假（子类 Rat Chef 自有 onCombatStart 在本调用内
        先执行）。"""
        super().combat_start()
        n = self.get_num_affected_items()
        if n > 0:
            self.add_speed(n * self.get_p(0) / 100.0)


@register
class WolpertingerItem(ItemBase):
    """Wolpertinger（Exclusive/Wolpertinger.gd，Pet Godly cd=5）：
    canAffect=Pet；onPrepare 加速 numAffected×p3/100 + 连己方 7 buff 信号
    （onBuffChanged）并缓存 staminaRegenPerBuff=p1×baseStaminaRegen/100；
    onBuffChanged：giveStaminaRegeneration(amount×缓存)；cd 周期
    giveLeastBuffs(p2=3)+activate。csv：p1=0.7、p2=3、p3=15、gain=Buff。"""

    NAME = "Wolpertinger"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.stamina_regen_per_buff = 0.0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items() * self.get_p(2) / 100.0)
        self.connect_to_character_buffs("on_buff_changed")
        self.stamina_regen_per_buff = (
            self.get_p(0) * self.character().base_stamina_regen / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_least_buffs(int(self.get_p(1)))
        self.activate()

    def on_buff_changed(self, amount, _event) -> None:
        self.character().give_stamina_regeneration(
            amount * self.stamina_regen_per_buff)


@register
class FriendlyFireItem(ItemBase):
    """Friendly Fire（Exclusive/FriendlyFire.gd，Pet Unique cd=2.9）：
    canAffect=Fire；onPrepare 加速 numAffected(Fire)×p3/100 + maxHeatReached=0
    + 连己方 character_heat_changed；热阈值阶梯（onHeatChanged，自高到低
    只升不降 maxHeatReached）：≥p8(60) → dealEffectDamage(minDam=100)+activate；
    ≥p6(40) → giveRegeneration(p7=15)+activate；≥p4(20) → giveLucky(p5=5)
    +activate；cd 周期（mana≥p1(1) → useMana+giveHeat(p2=2)）+activate。
    csv：minDam=maxDam=100、p1=1:manat、p2=2:heat、p3=10:speed、p4=20:heatt1、
    p5=5:luck、p6=40:heatt2、p7=15:regen、p8=60:heatt3。"""

    NAME = "Friendly Fire"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.max_heat_reached = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_type("Fire")
                       * self.get_p(2) / 100.0)
        self.max_heat_reached = 0
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")

    def on_heat_changed(self, _amount, event) -> None:
        new_max = max(self.max_heat_reached, self.character().get_heat())
        if new_max >= self.get_p(7) and self.max_heat_reached < self.get_p(7):
            self.max_heat_reached = int(new_max)
            self.deal_effect_damage(self.spec.min_dam, event)
            self.activate()
        elif (new_max >= self.get_p(5)
              and self.max_heat_reached < self.get_p(5)):
            self.max_heat_reached = int(new_max)
            self.give_regeneration(self.get_p(6), event)
            self.activate()
        elif (new_max >= self.get_p(3)
              and self.max_heat_reached < self.get_p(3)):
            self.max_heat_reached = int(new_max)
            self.give_lucky(self.get_p(4), event)
            self.activate()

    def do_cooldown_effect(self) -> None:
        if self.character().get_mana() >= self.get_p(0):
            self.use_mana(int(self.get_p(0)))
            self.give_heat(self.get_p(1))
        self.activate()


@register
class CarrotGoobertItem(GoobertFamilyItem):
    """Carrot Goobert（Exclusive/CarrotGoobert.gd，Goobert；p1=6 activations）：
    doCooldownEffect（激活计数触发，非 cd）：setState(true) + cleanseRandomDebuffs
    (p2=4) + giveStacksTemporary(Empower, p3=2, dur=p4 8s)；onPrepare
    setState(false)。粒子定时器（duration 后 setState(false)）为表现面裁剪
    （state 无战斗语义）。"""

    NAME = "Carrot Goobert"

    def on_prepare(self) -> None:
        super().on_prepare()
        self.set_state(False)

    def do_cooldown_effect(self) -> None:
        self.set_state(True)
        self.cleanse_random_debuffs(int(self.get_p(1)))
        self.give_stacks_temporary(self.character(), EventType.Empower,
                                   self.get_p(2), self.get_p_m("dur"))


@register
class CthulhuItem(ItemBase):
    """Cthulhu（Exclusive/Cthulhu.gd，Pet Unique cd=2.7）：canAffect=Food|Dark；
    onPrepare 缓存受影响 Food 列表 + 加速 foodSpeed(p1 15/100)×numAffected；
    cd 周期 stealLife(dam p2=10, lifesteal p3 100/100) + activate + 从缓存
    Food 随机抽 1 件再触发其 doCooldownEffect。放置期受影响 Food 物获
    addDynamicType(Dark)（onAffectedItemAdded；移除时撤登记）。"""

    NAME = "Cthulhu"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_food: list = []

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Food") or item.has_item_type("Dark"))

    def on_affected_item_added(self, item: ItemBase, color: int = 0) -> None:
        """onAffectedItemAdded（Cthulhu.gd:21-23）：受影响 Food → 动态 Dark。"""
        if item.has_item_type("Food"):
            item.add_dynamic_type("Dark", self)

    def on_affected_item_removed(self, item: ItemBase,
                                 color: int = 0) -> None:
        """onAffectedItemRemoved（Cthulhu.gd:25-26）：撤该来源的 Dark 登记。"""
        item.remove_dynamic_type("Dark", self)

    def on_prepare(self) -> None:
        self.affected_food = [it for it in self.get_affected_items()
                              if it.has_item_type("Food")]
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        self.steal_life(self.get_p_m("dam"),
                        self.get_p_m("lifesteal") / 100.0)
        self.activate()
        if self.affected_food:
            self.ctx.rng.pick_random_element(
                self.affected_food).do_cooldown_effect()


@register
class BloodGoobertItem(GoobertFamilyItem):
    """Blood Goobert（BloodGoobert.gd，Goobert Legendary）：onCombatStart
    giveVampirism(p3=5)+activate；doCooldownEffect（激活计数）stealLife
    (dam p2=10 + 己方 Vampirism 层数, lifesteal p4 100/100)。"""

    NAME = "Blood Goobert"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_vampirism(int(self.get_p_m("vampirism")))
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.steal_life(self.get_p_m("dam")
                        + self.character().get_vampirism(),
                        self.get_p_m("lifesteal") / 100.0)


@register
class LittleMimicItem(ItemBase):
    """Little Mimic（Exclusive/LittleMimic.gd，Pet Unique cd=6，专有物）：
    canAffect=全收（true）；onPrepare 加速 getCounterValue()×p2 1/100
    （=受影响物 getPrice 之和；placed 缓存分支与 nocache 同源=恒同一集合）；
    cd 周期 giveMostBuffs(p1=3)+activate。商店交易率面 onCalcTradeChance
    （+shopChance 40%）由 trade.TRADE_CHANCE_ITEMS 表覆盖。"""

    NAME = "Little Mimic"

    def can_affect(self, _item: ItemBase) -> bool:
        return True

    def get_counter_value(self) -> int:
        return int(sum(it.get_price() for it in self.get_affected_items()))

    def on_prepare(self) -> None:
        self.add_speed(self.get_counter_value() * self.get_p(1) / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_most_buffs(int(self.get_p(0)))
        self.activate()


@register
class RatItem(ForestFriendItem):
    """Rat（Exclusive/Rat.gd extends ForestFriend，Pet Common cd=3.3）：
    _ready 缓存 poison=p2(1)/blind=p3(1)；cd 周期 dealEffectDamage(minDam=5)
    → rollChance(chance=75) → inflictPoison(poison)、rollChance2(chance2=10)
    → inflictBlind(blind)（均挂 res.event）+ activate(res)；ForestFriend
    combatStart 速度面 numAffected×p1(15)/100。csv：minDam=maxDam=5。"""

    NAME = "Rat"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.poison = int(self.get_p_m("poison"))
        self.blind = int(self.get_p_m("blind"))

    def do_cooldown_effect(self) -> None:
        res = self.deal_effect_damage(self.spec.min_dam)
        if self.roll_chance():
            self.inflict_poison(self.poison, res.event)
        if self.roll_chance2():
            self.inflict_blind(self.blind, res.event)
        self.activate(res)


@register
class RatChefItem(RatItem):
    """Rat Chef（Exclusive/RatChef.gd extends Rat，Pet Rare cd=7）：
    initRat 覆写为空（poison/blind 不装载）；onCombatStart 统计受影响 Food
    数 → giveRegeneration(数)（先于 ForestFriend 速度面——vanilla
    combatStart 内 me.onCombatStart 先跑）；cd 周期 giveStamina(p2=2)+
    giveEmpower(p3=1)+activate。getCraftingOffset（合成几何）为商店面裁剪。
    csv：p1=15:petspeed、p2=2:stamina、p3=1:empower。"""

    NAME = "Rat Chef"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        # has_method("onCombatStart")（Item.gd:500-502；RatChef.gd）。
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        # RatChef.gd onCombatStart：先于 ForestFriend combatStart 速度面
        # （vanilla combatStart 内 `.combatStart()` 先跑 me.onCombatStart）。
        n_food = sum(1 for it in self.get_affected_items()
                     if it.has_item_type("Food"))
        self.give_regeneration(n_food)

    def do_cooldown_effect(self) -> None:
        self.give_stamina(self.get_p_m("stamina"))
        self.give_empower(self.get_p_m("empower"))
        self.activate()


@register
class HedgehogItem(ForestFriendItem):
    """Hedgehog（Exclusive/Hedgehog.gd extends ForestFriend，Pet Epic cd=5）：
    onPrepare hasActivated=false + 连己方 character_damaged；onDamaged
    （未触发且 relativeHealth < p3 70/100−0.0001）→ giveSpikes(p4=3)+
    giveBlock(自身 block=25)+miniActivate；cd 周期 dealEffectDamage(minDam=10
    + 己方 Spikes×p2 0.5)+activate(res)；触发序 Priority.High+3。
    ForestFriend 速度面 numAffected×p1(15)/100。"""

    NAME = "Hedgehog"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False

    def on_prepare(self) -> None:
        self.has_activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p_m("healtht") / 100.0 - 0.0001):
            self.has_activated = True
            self.on_hp_low(event)
            self.mini_activate()

    def on_hp_low(self, event) -> None:
        self.give_spikes(int(self.get_p_m("spikes")), event)
        self.give_block(self.get_block(), True, event)

    def do_cooldown_effect(self) -> None:
        dam = (self.spec.min_dam
               + self.character().get_spikes()
               * self.get_p_m("dam_spikes"))
        res = self.deal_effect_damage(dam)
        self.activate(res)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 3


@register
class ChiliGoobertItem(GoobertFamilyItem):
    """Chili Goobert（Exclusive/ChiliGoobert.gd，Goobert Epic）：
    doCooldownEffect（激活计数）heal()（命名 heal p2=16）+giveHeat(p3=2)。"""

    NAME = "Chili Goobert"

    def do_cooldown_effect(self) -> None:
        self.heal()
        self.give_heat(self.get_p(2))


@register
class BadgerSpiritItem(ItemBase):
    """Badger Spirit（Exclusive/BadgerSpirit.gd extends SpiritCompanion，
    Pet Legendary cd=5）：canAffect=Nature；onPrepare activated=false + 连
    己方 character_damaged；onDamaged（未触发且 relativeHealth < p1 50/100）
    → heal(ceil(maxHealth×p2 20/100))（不改 activated 以外状态）；cd 周期
    mana≥p3(1) → useMana → giveMaxHealth(p4 20 + numAffected×p5 2)（getP_m
    —受 modifyParam 影响）+activate（mana 不足也 activate）。
    csv：p1=50:healtht、p2=20:heal、p3=1:manat、p4=20:maxhealth、
    p5=2:maxhealth_bonus。"""

    NAME = "Badger Spirit"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _health_change, event) -> None:
        if (not self.activated
                and self.character().get_relative_health()
                < self.get_p_m("healtht") / 100.0):
            self.activated = True
            self.heal(self.character().get_max_health()
                      * self.get_p_m("heal") / 100.0, event)

    def do_cooldown_effect(self) -> None:
        if self.character().get_mana() >= int(self.get_p_m("manat")):
            event = self.use_mana(int(self.get_p_m("manat")))
            self.give_max_health(
                self.get_p_m("maxhealth")
                + self.get_num_affected_items()
                * self.get_p_m("maxhealth_bonus"), event)
        self.activate()


@register
class OwlSpiritItem(ItemBase):
    """Owl Spirit（Exclusive/OwlSpirit.gd extends SpiritCompanion，Pet
    Legendary cd=3.2）：canAffect=gainsBuffs；onPrepare 受影响物
    changeAmplificationChancePercent_allBuffs(chance=17)；cd 周期 mana≥p1(1)
    → useMana → 疲劳已开始（combatTimer.hasFatigueStarted）给 p3 8 mana、
    否则给 p2 2 mana +activate。csv：chance=17:duplicate。"""

    NAME = "Owl Spirit"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_buffs()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())

    def _fatigue_started(self) -> bool:
        timer = self.ctx.combat_timer
        return timer is not None and timer.has_fatigue_started()

    def do_cooldown_effect(self) -> None:
        if self.character().get_mana() >= int(self.get_p_m("manat")):
            event = self.use_mana(int(self.get_p_m("manat")))
            if self._fatigue_started():
                self.give_mana(self.get_p_m("fatiguemana"), event)
            else:
                self.give_mana(self.get_p_m("mana"), event)
        self.activate()


@register
class CatSpiritItem(ItemBase):
    """Cat Spirit（Exclusive/CatSpirit.gd extends SpiritCompanion，Pet
    Legendary cd=2.1）：canAffect=canDamage；onPrepare 受影响物
    addCritChancePercent(chance=25)；cd 周期 mana≥p1(1) → useMana →
    giveLucky(p2=1)+giveEmpower(p3=1) +activate（mana 不足也 activate）。"""

    NAME = "Cat Spirit"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_crit_chance_percent(self.get_chance())

    def do_cooldown_effect(self) -> None:
        if self.character().get_mana() >= int(self.get_p_m("manat")):
            event = self.use_mana(int(self.get_p_m("manat")))
            self.give_lucky(int(self.get_p_m("luck")), event)
            self.give_empower(int(self.get_p_m("empower")), event)
        self.activate()


@register
class ParadiseBirbItem(ItemBase):
    """Paradise Birb（Exclusive/ParadiseBirb.gd，Pet Godly cd=2.7）：
    canAffect=hasCooldown|gainsBuffs|canHealOrLifesteal；onPrepare
    numActivations=0；cd 周期（numActivations<p2 10 前）受影响物
    addSpeed(p1 7/100)+changeAmplificationChancePercent_allBuffs(chance=7)
    +changeHealAmp(p3 7/100)；计数达 10 → onAfterEffectFinished（停 cd+consume），
    否则 activate。csv：p1=7:speed、p2=10:max、p3=7:healamp、chance=7:buff。"""

    NAME = "Paradise Birb"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.num_activations = 0

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_cooldown() or item.gains_buffs()
                or item.can_heal_or_lifesteal())

    def on_prepare(self) -> None:
        self.num_activations = 0

    def do_cooldown_effect(self) -> None:
        if self.num_activations < int(self.get_p_m("max")):
            for item in self.get_affected_items():
                item.add_speed(self.get_p_m("speed") / 100.0)
                item.change_amplification_chance_percent_all_buffs(
                    self.get_chance())
                item.change_heal_amp(self.get_p_m("healamp") / 100.0)
            self.num_activations += 1
            if self.num_activations == int(self.get_p_m("max")):
                self.on_after_effect_finished()
            else:
                self.activate()


@register
class CrowItem(ItemBase):
    """Crow（Exclusive/Crow.gd，Pet Godly cd=3）：canAffect=hasCooldown|
    inflictsDebuffs；onPrepare numActivations=0；cd 周期（<p2 10 前）受影响物
    addSpeed(p1 6/100)+changeAmplificationChancePercent_allDebuffs(chance=6)；
    随后 stealStack(Lucky, min(p3 1, 对手 Lucky 层))（>0 才偷）；
    +activate。csv：p1=6:speed、p2=10:max、p3=1:luck、chance=6。"""

    NAME = "Crow"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.num_activations = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown() or item.inflicts_debuffs()

    def on_prepare(self) -> None:
        self.num_activations = 0

    def do_cooldown_effect(self) -> None:
        if self.num_activations < int(self.get_p_m("max")):
            for item in self.get_affected_items():
                item.add_speed(self.get_p_m("speed") / 100.0)
                item.change_amplification_chance_percent_all_debuffs(
                    self.get_chance())
            self.num_activations += 1
        luck_to_remove = min(int(self.get_p_m("luck")),
                             self.opponent().get_lucky())
        if luck_to_remove > 0:
            self.steal_stack(EventType.Lucky, luck_to_remove)
        self.activate()


@register
class SnowmasterItem(ItemBase):
    """Snowmaster（Exclusive/Snowmaster.gd，Pet Legendary cd=1.3）：
    canAffect=Ice；onPrepare 加速 numAffected×p4 10/100；cd 周期：对手 Cold
    ≥p2(10) → giveEmpower(p3=1)，否则 inflictCold(p1=1)；再
    cleanseRandomDebuffs(1)（固定 1 层）+activate。"""

    NAME = "Snowmaster"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Ice")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items()
                       * self.get_p_m("speed") / 100.0)

    def do_cooldown_effect(self) -> None:
        if self.opponent().get_cold() >= int(self.get_p_m("coldt")):
            self.give_empower(int(self.get_p_m("empower")))
        else:
            self.inflict_cold(int(self.get_p_m("cold")))
        self.cleanse_random_debuffs(1)
        self.activate()


@register
class WisdomPuppyItem(ItemBase):
    """Wisdom Puppy（Exclusive/WisdomPuppy.gd，Pet Legendary cd=4）：
    canAffect=Pet；onPrepare 加速 numAffected×p2 15/100；cd 周期
    giveBlock()（自身 block=10）+cleanseCold(p1=1)+activate。"""

    NAME = "Wisdom Puppy"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items() * self.get_p(1) / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.cleanse_cold(int(self.get_p(0)))
        self.activate()


@register
class ArmoredWisdomPuppyItem(WisdomPuppyItem):
    """Armored Wisdom Puppy（ArmoredWisdomPuppy.gd extends WisdomPuppy，
    Pet Godly cd=4）：onPrepare 父类速度面 + bonusBlock=0；cd 周期
    giveBlock(自身 block 14 + bonusBlock)+cleanseCold(p1=1)+activate+
    bonusBlock+=p3(1)（每击递增）。csv：block=14、p1=1、p2=15、p3=1。"""

    NAME = "Armored Wisdom Puppy"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.bonus_block = 0

    def on_prepare(self) -> None:
        super().on_prepare()
        self.bonus_block = 0

    def do_cooldown_effect(self) -> None:
        self.give_block(self.get_block() + self.bonus_block)
        self.cleanse_cold(int(self.get_p(0)))
        self.activate()
        self.bonus_block += self.get_p(2)


@register
class PowerPuppyItem(ItemBase):
    """Power Puppy（Exclusive/PowerPuppy.gd，Pet Legendary cd=3.2）：
    canAffect=Pet；onPrepare 加速 numAffected×p4 10/100 + options=[0,1,2]；
    cd 周期随机抽 1 项（0→Lucky p1 1 / 1→Regeneration p2 1 / 2→Empower
    p3 1）+activate，随后重置 options 并剔除本次项（3 项轮空）。"""

    NAME = "Power Puppy"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.options: list = []

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items() * self.get_p(3) / 100.0)
        self.options = [0, 1, 2]

    def do_cooldown_effect(self) -> None:
        rng_pick = self.ctx.rng.pick_random_element(self.options)
        if rng_pick == 0:
            self.give_lucky(self.get_p(0))
        elif rng_pick == 1:
            self.give_regeneration(self.get_p(1))
        else:
            self.give_empower(self.get_p(2))
        self.activate()
        self.options = [0, 1, 2]
        self.options.remove(rng_pick)


@register
class ArmoredPowerPuppyItem(PowerPuppyItem):
    """Armored Power Puppy（ArmoredPowerPuppy.gd extends PowerPuppy，Pet
    Godly cd=2.8）：canAffect=Food|Pet；onPrepare（覆写父类、不调 super）
    统计受影响 Food/Pet 数 → addSpeed((numPets×p4 10 + numFood×p5 20)/100)
    + options=[0,1,2]；cd 周期继承父类 3 项随机 buff。"""

    NAME = "Armored Power Puppy"

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Food") or item.has_item_type("Pet"))

    def on_prepare(self) -> None:
        num_food = 0
        num_pets = 0
        for item in self.get_affected_items():
            if item.has_item_type("Food"):
                num_food += 1
            elif item.has_item_type("Pet"):
                num_pets += 1
        self.add_speed((num_pets * self.get_p(3)
                        + num_food * self.get_p(4)) / 100.0)
        self.options = [0, 1, 2]


@register
class MercuryElementalItem(ItemBase):
    """Mercury Elemental（Exclusive/MercuryElemental.gd，Pet Unique cd=4.5）：
    canAffect=近战武器（descriptor.isMeleeWeapon=Type.Melee ∧ isWeapon）；
    onPrepare 连对手 character_attacked 与己方 character_used_stamina +
    staminaRegen=p1(1)×getNumDistinctAffectedItems（isAffectingDistinct=
    同名物只计一次）+staminaUsed=0；onOpponentAttacked（triggerOnAttacked）
    → giveBlock(自身 block 50/100×damage)；cd 周期 giveStamina(staminaRegen)
    +activate；onStaminaUsed：累计 staminaUsed → 每满 p2(1) 层
    inflictPoison(p3 2×层)+selfInflictPoison(p4 2×层)+余数保留+miniActivate。
    """

    NAME = "Mercury Elemental"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.stamina_regen = 0.0
        self.stamina_used = 0.0

    def is_affecting_distinct(self, color: int = 0) -> bool:
        """isAffectingDistinct（MercuryElemental.gd:16-17）：仅主名单去重。"""
        return color == 0

    def can_affect(self, item: ItemBase) -> bool:
        """canAffect（MercuryElemental.gd）= descriptor.isMeleeWeapon()
        （Melee∈types ∧ isWeapon，ItemDescriptor.gd:311-312）。"""
        return item.is_melee_weapon()

    def on_prepare(self) -> None:
        self.connect_for_combat(self.opponent(), "character_attacked",
                                "on_opponent_attacked")
        self.connect_for_combat(self.character(), "character_used_stamina",
                                "on_stamina_used")
        self.stamina_regen = (self.get_p(0)
                              * self.get_num_distinct_affected_items())
        self.stamina_used = 0.0

    def on_opponent_attacked(self, damage_res) -> None:
        if damage_res.trigger_on_attacked():
            self.give_block(self.get_block() / 100.0 * damage_res.damage)

    def do_cooldown_effect(self) -> None:
        self.give_stamina(self.stamina_regen)
        self.activate()

    def on_stamina_used(self, amount) -> None:
        self.stamina_used += amount
        ticks = math.floor(self.stamina_used / self.get_p_m("staminat"))
        if ticks > 0:
            self.inflict_poison(ticks * self.get_p_m("poison"))
            self.self_inflict_poison(ticks * self.get_p_m("poison2"))
            self.stamina_used -= ticks * self.get_p_m("staminat")
            self.mini_activate()


@register
class BroccoliGoobertItem(GoobertFamilyItem):
    """Broccoli Goobert（Exclusive/BroccoliGoobert.gd，Goobert Epic）：
    doCooldownEffect（激活计数）己方 Lucky≥p3(5) → giveRegeneration(p4=3)，
    否则 giveLucky(p2=3)。"""

    NAME = "Broccoli Goobert"

    def do_cooldown_effect(self) -> None:
        if self.character().get_lucky() >= int(self.get_p_m("luckt")):
            self.give_regeneration(int(self.get_p_m("regen")))
        else:
            self.give_lucky(int(self.get_p_m("luck")))


@register
class ToastGoobertItem(GoobertFamilyItem):
    """Toast Goobert（Exclusive/ToastGoobert.gd，Goobert Legendary）：
    doCooldownEffect（激活计数）己方当前耐力 < p2(2.5) → giveStamina(p3 1.7)
    否则 giveRegeneration(p4=3)。"""

    NAME = "Toast Goobert"

    def do_cooldown_effect(self) -> None:
        if (self.character().get_current_stamina()
                < self.get_p_m("staminat")):
            self.give_stamina(self.get_p_m("stamina"))
        else:
            self.give_regeneration(int(self.get_p_m("regen")))


@register
class CheeseGoobertItem(GoobertFamilyItem):
    """Cheese Goobert（Exclusive/CheeseGoobert.gd，Goobert Godly）：
    doCooldownEffect（激活计数）giveMaxHealth()（命名 maxhealth=22）+
    giveRandomBuffs(p3=2)。"""

    NAME = "Cheese Goobert"

    def do_cooldown_effect(self) -> None:
        self.give_max_health()
        self.give_random_buffs(int(self.get_p(2)))


@register
class CupcakeGoobertItem(GoobertFamilyItem):
    """Cupcake Goobert（Exclusive/CupcakeGoobert.gd，Goobert Legendary）：
    doCooldownEffect（激活计数）heal()（命名 heal=35）+giveMostBuffs(p3=2)。"""

    NAME = "Cupcake Goobert"

    def do_cooldown_effect(self) -> None:
        self.heal()
        self.give_most_buffs(int(self.get_p(2)))


@register
class HyperHedgehogItem(HedgehogItem):
    """Hyper Hedgehog（HyperHedgehog.gd extends Hedgehog，Pet Godly cd=5）：
    onHPLow 父类（giveSpikes(p4=4)+giveBlock(block=35)）+giveEmpower(p6=3)；
    cd 周期 dealEffectDamage(minDam=10 + Spikes×p2 0.5 + Empower×p5 1)
    +activate(res)。"""

    NAME = "Hyper Hedgehog"

    def on_hp_low(self, event) -> None:
        super().on_hp_low(event)
        self.give_empower(int(self.get_p_m("empower")), event)

    def do_cooldown_effect(self) -> None:
        dam = (self.spec.min_dam
               + self.character().get_spikes() * self.get_p_m("dam_spikes")
               + self.character().get_empower()
               * self.get_p_m("dam_empower"))
        res = self.deal_effect_damage(dam)
        self.activate(res)


@register
class KingGoobertItem(GoobertFamilyItem):
    """King Goobert（Exclusive/KingGoobert.gd，Goobert Godly）：
    prepare（覆写，末调父类 prepare）：socket 宝石各 changeGemPower(p7 50/100)
    + invuCharges=p6(3) + setState(Inactive)；doCooldownEffect（激活计数）
    character().changeBuffProtectStacks(p3=3)+heal()（命名 heal=35）；
    invuCharges>0 ∧ isVulnerable() ∧ mana≥p4(4) → invuCharges−=1 +
    makeInvulnerable(p5 1.5)+buffTimer（状态计时，表现面）+useMana(4,event)。
    状态机（Inactive/Active/Used）仅影响光效表现——sim 以 state 位记录。"""

    NAME = "King Goobert"

    STATE_INACTIVE = 0
    STATE_ACTIVE = 1
    STATE_USED = 2

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.invu_charges = 0
        self.crown_state = self.STATE_INACTIVE

    def prepare(self) -> None:
        power = self.get_p_m("gempower") / 100.0
        for gem in self.get_gems_no_null():
            gem.change_gem_power(power)
        self.invu_charges = int(self.get_p_m("charges"))
        self.set_state(self.STATE_INACTIVE)
        super().prepare()

    def do_cooldown_effect(self) -> None:
        self.character().change_buff_protect_stacks(
            int(self.get_p_m("buffs")))
        self.heal()
        if (self.invu_charges > 0 and self.character().is_vulnerable()
                and self.check_mana(self.get_p_m("mana"))):
            self.invu_charges -= 1
            self.set_state(self.STATE_ACTIVE)
            invu_dur = self.get_p_m("dur_invu")
            event = self.character().make_invulnerable(invu_dur, self)
            self.use_mana(self.get_p_m("mana"), event)

    def on_state_changed(self, new_state) -> None:
        self.crown_state = new_state


@register
class FrogPrinceItem(ToadItem):
    """Frog Prince（Exclusive/FrogPrince.gd extends Toad，Pet Godly cd=2.6）：
    继承 Toad 阈值面（canAffect=gainsBuffs|usesBuffs + 连己方 buff 信号）；
    onGainThresholdReached：cleanseBlind(p2=1)+heal(ticks×p3 20)+mini；
    onUseThresholdReached（仅 Inactive 态）：setState(Active)+giveLucky(p5 5)
    +giveMana(p6 5)+makeInvulnerable(p7 2.5)+mini；onPrepare 父类 +
    setState(Inactive)；buffEnded→Used；cd 周期继承 Toad（luck2 1+mana2 1
    +activate）。csv：p1=10:gained、p4=30:used、p8=1:luck2、p9=1:mana2。"""

    NAME = "Frog Prince"

    STATE_INACTIVE = 0
    STATE_ACTIVE = 1
    STATE_USED = 2

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.frog_state = self.STATE_INACTIVE

    def on_prepare(self) -> None:
        super().on_prepare()
        self.set_state(self.STATE_INACTIVE)

    def on_gain_threshold(self, ticks: float, event) -> None:
        self.cleanse_blind(int(self.get_p_m("blind")), event)
        self.heal(ticks * self.get_p_m("heal"), event)
        self.mini_activate()

    def on_use_threshold(self, ticks: float, event) -> None:
        if self.frog_state != self.STATE_INACTIVE:
            return
        self.set_state(self.STATE_ACTIVE)
        self.give_lucky(int(self.get_p_m("luck")), event)
        self.give_mana(int(self.get_p_m("mana")), event)
        self.character().make_invulnerable(
            self.get_p_m("dur_1"), self, event)
        self.mini_activate()

    def on_state_changed(self, new_state) -> None:
        self.frog_state = new_state


class DragonEggItem(ItemBase):
    """DragonEgg（DragonEgg.gd 战斗面基类）：无 cd；onCombatStart 触发
    doCooldownEffect。商店孵化面（roundsToHatch 递减/邻 Dragon Nest 加速/
    换 whelp）由 families.DragonEggShopHook 覆盖（Ruby/Emerald/Sapphire/
    Amethyst 共用注册）。"""

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.do_cooldown_effect()


@register
class EmeraldEggItem(DragonEggItem):
    """Emerald Egg（EmeraldEgg.gd extends DragonEgg，Pet Legendary）：
    doCooldownEffect giveLucky(p1=3)+activate。"""

    NAME = "Emerald Egg"

    def do_cooldown_effect(self) -> None:
        self.give_lucky(self.get_p(0))
        self.activate()


@register
class SapphireEggItem(DragonEggItem):
    """Sapphire Egg（SapphireEgg.gd extends DragonEgg，Pet Legendary）：
    doCooldownEffect giveMana(p1=6)+activate。"""

    NAME = "Sapphire Egg"

    def do_cooldown_effect(self) -> None:
        self.give_mana(self.get_p(0))
        self.activate()


@register
class AmethystEggItem(DragonEggItem):
    """Amethyst Egg（AmethystEgg.gd extends DragonEgg，Pet Legendary）：
    doCooldownEffect inflictRandomDebuffs(p1=4)+activate。"""

    NAME = "Amethyst Egg"

    def do_cooldown_effect(self) -> None:
        self.inflict_random_debuffs(int(self.get_p(0)))
        self.activate()


@register
class SlothItem(ItemBase):
    """Sloth（Exclusive/Sloth.gd，Pet Unique cd=25）：canAffect=hasCooldown；
    onPrepare setState(false) + 受影响物 reduceSpeed(p1 30/100)；
    onCombatStart m=round((p2 10 + numAffected×p3 15)/100×maxHealth) →
    giveMaxHealth(m)+activate；trigger 覆写（awakenNow=true 后父类触发）——
    cd 到期路径恒为觉醒：setState(true)+giveAllBuffs(p4 10)+stun(p6 1.5)+
    onAfterEffectFinished（停 cd）；非觉醒分支（giveAllBuffs(p5 1)+
    stun(p7 0.5)+activate）仅外部触发可达（本模拟无该源）。"""

    NAME = "Sloth"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.awaken_now = False
        self.awakened = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.set_state(False)
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p(0) / 100.0)

    def on_combat_start(self) -> None:
        m = (self.get_p_m("maxhealth_base")
             + self.get_num_affected_items()
             * self.get_p_m("maxhealth_item"))
        m = gd_round(m / 100.0 * self.character().get_max_health())
        self.give_max_health(m)
        self.activate()

    def trigger(self) -> None:
        self.awaken_now = True
        super().trigger()

    def do_cooldown_effect(self) -> None:
        if self.awaken_now:
            self.set_state(True)
            self.give_all_buffs(int(self.get_p_m("buffs")))
            self.stun(self.get_p_m("dur_stun"))
            self.awaken_now = False
            self.on_after_effect_finished()
        else:
            self.give_all_buffs(int(self.get_p_m("buffs_amulet")))
            self.stun(self.get_p_m("dur_stun_amulet"))
            self.activate()

    def on_state_changed(self, awakened) -> None:
        self.awakened = bool(awakened)


@register
class GhostItem(ItemBase):
    """Ghost（Exclusive/Ghost.gd，Pet Unique cd=3）：onPrepare
    character().giveUnhealing(p1 30/100)；cd 周期 useRandomBuffs(1)（无可
    消耗 → null）；成功 → heal(命名 heal=12, events[0])+activate。"""

    NAME = "Ghost"

    def on_prepare(self) -> None:
        self.character().give_unhealing(self.get_p_m("unhealing") / 100.0)

    def do_cooldown_effect(self) -> None:
        use_events = self.use_random_buffs(1)
        if use_events is not None:
            self.heal(self.get_p_m("heal"), use_events[0])
        self.activate()


@register
class EvilHatItem(ItemBase):
    """Evil Hat（Exclusive/EvilHat.gd，Pet Unique cd=3）：canAffect=canDamage
    （次级=Dark）；onPrepare giveUnhealing(p4 15/100 + numSecondary×p5 4/100)
    + 连己方 debuff 信号（onDebuffsChanged）与对手 buff 信号
    （onOpponentBuffsChanged）；onDebuffsChanged（amount>0 ∧ 来源为己方物品）：
    逐层 rollChance(chance=75) 命中 → giveRegeneration(累计 p3 1)；onOpponent
    BuffsChanged（amount<0 ∧ 来源为己方物品）：受影响物 addCritChancePercent
    (chance2 4×−amount)；cd 周期 giveRandomBuffs(p1 5)+giveRandomBuffs(p2 5,
    target=对手)+activate。"""

    NAME = "Evil Hat"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def _is_own_item_origin(self, event) -> bool:
        origin = getattr(event, "origin", None)
        if origin is None:
            return False
        origin_character = getattr(origin, "character", None)
        return (origin_character is not None
                and origin_character() is self.character())

    def on_prepare(self) -> None:
        unhealing = self.get_p_m("unhealing") / 100.0
        unhealing += (self.get_num_affected_items_secondary()
                      * self.get_p_m("unhealing2") / 100.0)
        self.character().give_unhealing(unhealing)
        self.connect_to_character_debuffs("on_debuffs_changed")
        self.connect_to_opponent_buffs("on_opponent_buffs_changed")

    def on_debuffs_changed(self, amount, event) -> None:
        if amount <= 0 or not self._is_own_item_origin(event):
            return
        regen_to_give = 0
        for _ in range(int(amount)):
            if self.roll_chance():
                regen_to_give += int(self.get_p_m("regen"))
        if regen_to_give > 0:
            self.give_regeneration(regen_to_give, event)

    def on_opponent_buffs_changed(self, amount, event) -> None:
        if amount >= 0 or not self._is_own_item_origin(event):
            return
        for item in self.get_affected_items():
            item.add_crit_chance_percent(self.get_chance2() * -amount)

    def do_cooldown_effect(self) -> None:
        self.give_random_buffs(int(self.get_p(0)))
        self.give_random_buffs(int(self.get_p(1)), None, None, self.opponent())
        self.activate()


@register
class CubertItem(ItemBase):
    """Cubert（Exclusive/Cubert.gd，Pet Unique，专有物）：canAffect=
    canActivate（次级同）；onPrepare 主/次级受影响物各连 activated →
    onItemActivated1/2；onItemActivated1：rollChance(chance=65) →
    giveRegeneration(p1 1,event)+mini；onItemActivated2：己方 Regeneration
    ≥p2(1) ∧ rollChance2(65) → useRegeneration(p2) → giveEmpower(p3 1,
    event2)+mini；cd 周期（本物无 cd，仅兜底直译）giveRegeneration(1)+
    [regeneration≥1 → useRegeneration→giveEmpower(1)]+activate。"""

    NAME = "Cubert"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated1")
        for item in self.get_affected_items_secondary():
            self.connect_for_combat(item, "activated", "on_item_activated2")

    def on_item_activated1(self, event) -> None:
        if self.roll_chance():
            self.give_regeneration(int(self.get_p(0)), event)
            self.mini_activate()

    def on_item_activated2(self, event) -> None:
        if (self.character().get_regeneration() >= int(self.get_p(1))
                and self.roll_chance2()):
            event2 = self.use_regeneration(int(self.get_p(1)), event)
            self.give_empower(int(self.get_p(2)), event2)
            self.mini_activate()

    def do_cooldown_effect(self) -> None:
        self.give_regeneration(int(self.get_p(0)))
        if self.character().get_regeneration() >= int(self.get_p(1)):
            event2 = self.use_regeneration(int(self.get_p(1)))
            self.give_empower(int(self.get_p(2)), event2)
        self.activate()


class RainbowGoobertFamilyItem(GoobertFamilyItem):
    """RG 族公共面（Goobert 子类共用尾）：受影响物中 canBeEmpowered 者
    addBonusDamage(dambonus)。"""

    def _boost_affected(self, amount: float) -> None:
        for item in self.get_affected_items():
            if item.can_be_empowered():
                item.add_bonus_damage(amount)


@register
class RainbowGoobertItem(RainbowGoobertFamilyItem):
    """Rainbow Goobert（Items/RainbowGoobert.gd，Pet Godly；
    p1=9 activations）：giveBlock()(block=20)+heal()(40)+giveVampirism(p3 2)
    +inflictBlind(p4 3)+inflictPoison(p4 3)+受影响可强化物 addBonusDamage
    (p5 4)。"""

    NAME = "Rainbow Goobert"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_vampirism(self.get_p(2))
        self.inflict_blind(self.get_p(3))
        self.inflict_poison(self.get_p(3))
        self._boost_affected(self.get_p(4))


@register
class RainbowGoobertPyromancerItem(RainbowGoobertFamilyItem):
    """RG Pyromancer（Exclusive/RainbowGoobertPyromancer.gd，Pet Godly）：
    giveBlock+heal+giveVampirism(p3 2)+giveHeat(p4 4)+inflictBlind(p6 3)
    +addBonusDamage(p5 4)。"""

    NAME = "Rainbow Goobert Pyromancer"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_vampirism(self.get_p(2))
        self.give_heat(self.get_p(3))
        self.inflict_blind(int(self.get_p_m("blind")))
        self._boost_affected(self.get_p(4))


@register
class RainbowGoobertBerserkerItem(RainbowGoobertFamilyItem):
    """RG Berserker（Exclusive/RainbowGoobertBerserker.gd，Pet Godly）：
    giveBlock+giveMaxHealth()(p2 40)+giveVampirism(p3 2)+giveRandomBuffs
    (p4 2)+inflictBlind(p6 3)+addBonusDamage(p5 4)。"""

    NAME = "Rainbow Goobert Berserker"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.give_max_health()
        self.give_vampirism(self.get_p(2))
        self.give_random_buffs(int(self.get_p(3)))
        self.inflict_blind(int(self.get_p_m("blind")))
        self._boost_affected(self.get_p(4))


@register
class RainbowGoobertAdventurerItem(RainbowGoobertFamilyItem):
    """RG Adventurer（Exclusive/RainbowGoobertAdventurer.gd，Pet Godly）：
    giveBlock+heal+giveVampirism(p3 2)+giveRegeneration(p4 2)+inflictBlind
    (p5 3)+addBonusDamage(p6 4)。"""

    NAME = "Rainbow Goobert Adventurer"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_vampirism(self.get_p(2))
        self.give_regeneration(self.get_p(3))
        self.inflict_blind(int(self.get_p(4)))
        self._boost_affected(self.get_p(5))


@register
class RainbowGoobertRangerItem(RainbowGoobertFamilyItem):
    """RG Ranger（Items/RainbowGoobertRanger.gd，Pet Godly）：giveBlock+heal
    +giveVampirism(p3 2)+giveEmpower(p4 2)+inflictBlind(p5 3)+
    addBonusDamage(p6 4)。"""

    NAME = "Rainbow Goobert Ranger"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_vampirism(self.get_p(2))
        self.give_empower(self.get_p(3))
        self.inflict_blind(int(self.get_p(4)))
        self._boost_affected(self.get_p(5))


@register
class RainbowGoobertEngineerItem(RainbowGoobertFamilyItem):
    """RG Engineer（Exclusive/RainbowGoobertEngineer.gd，Pet Godly）：
    giveBlock+heal+giveStamina(p6 2)+giveVampirism(p3 2)+giveRegeneration
    (p4 1)+inflictBlind(p5 3)+addBonusDamage(p7 4)。"""

    NAME = "Rainbow Goobert Engineer"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_stamina(self.get_p_m("stamina"))
        self.give_vampirism(int(self.get_p_m("vampirism")))
        self.give_regeneration(int(self.get_p_m("regen")))
        self.inflict_blind(int(self.get_p_m("blind")))
        self._boost_affected(self.get_p_m("dambonus"))


@register
class RainbowGoobertMageItem(RainbowGoobertFamilyItem):
    """RG Mage（Exclusive/RainbowGoobertMage.gd，Pet Godly；N 档——inventory
    无出现路径，仍直译）：giveBlock+heal+giveVampirism(p3 2)+
    giveMostBuffs(p4 2)+inflictBlind(p5 3)+addBonusDamage(p6 4)。"""

    NAME = "Rainbow Goobert Mage"

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.heal()
        self.give_vampirism(self.get_p(2))
        self.give_most_buffs(int(self.get_p(3)))
        self.inflict_blind(int(self.get_p(4)))
        self._boost_affected(self.get_p(5))


# ============================================================================
# S5.206 B5c 子类批（19 件；vanilla Items/Exclusive/*.gd + Items/*.gd 直译）
# A 档 5：Bowl of Treats / Shaman Mask / Laboratory / Mega Clover /
#   Piercing Arrow
# B 档 14：Water Elemental / Dragon Nest / Poison Ivy / Burning Banner /
#   Yggdrasil Leaf / Ukulele / Bionic Armor / Shiny Mantle / Deer Totem /
#   Scale / Fedora / Rainbow Potion / Frozen Flame / Anvil
# N 档 1：Hypercube（豁免——落物替换链需连带 4 个 gate 物件
#   Gold/Bismuth/Chrome/Plastic Cube，CSV shop=no gateItem=Hypercube 属
#   category Item（非本批范围）；自身无战斗面/全 0 出现）
# 说明：Mega Clover 商店生成面已由 MegaCloverShopHook（本文件前段）覆盖，
#   本批只补战斗面；Shaman Mask / Dragon Nest / Frozen Flame / Rainbow
#   Potion 的 gate 商店面由既有 SHOP_HOOKS / GateRule 覆盖。
# ============================================================================


def _count_item_types(items) -> dict[str, int]:
    """countTypes（Item.gd:6496-6505）等价：逐物 getTypes() 计数，返回
    Type 词 → 数量（sim 以词表为键；vanilla 以 Type 枚举为键）。"""
    out: dict[str, int] = {}
    for item in items:
        for type_name in item.get_types():
            out[type_name] = out.get(type_name, 0) + 1
    return out


@register
class BowlofTreatsItem(FoodFamilyItem):
    """Bowl of Treats（Exclusive/BowlofTreats.gd，Food Unique cd=4）：
    canAffect_global=Pet（仅 onPrepare 自遍历用，非受影响格过滤）；
    onPrepare 对己方全物中 Pet 逐个 giveDoubleActivationChance(getChance()
    =20)；cd 周期 giveRandomBuffs(p1=2) + speedBonusGiven<maxSpeedBonus
    (p3=100) 时对 getAffectedItems()（Food 网）逐个 addSpeed(min(p2=25,
    余量)/100) 且 speedBonusGiven+=p2；activate。
    getGatedDescriptor（Rat/Squirrel/Hedgehog pick）由既有 gate 表覆盖。"""

    NAME = "Bowl of Treats"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.speed_bonus_given = 0.0

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_prepare(self) -> None:
        self.speed_bonus_given = 0.0
        for item in self.character().items:
            if self.can_affect_global(item):
                item.give_double_activation_chance(self.get_chance())

    def do_cooldown_effect(self) -> None:
        self.give_random_buffs(int(self.get_p(0)))
        max_bonus = self.get_p(2)
        if self.speed_bonus_given < max_bonus:
            for item in self.get_affected_items():
                cur_bonus = min(self.get_p(1),
                                max_bonus - self.speed_bonus_given)
                item.add_speed(cur_bonus / 100.0)
            self.speed_bonus_given += self.get_p(1)
        self.activate()


@register
class ShamanMaskItem(ItemBase):
    """Shaman Mask（Exclusive/ShamanMask.gd，Accessory Unique cd=3.8）：
    onCombatStart giveLucky(inventory.countSocketedGems())；cd 周期
    lucky≥p2(2) → useLucky(2) → giveRandomBuffs(p3=5,event)；activate。
    商店面 getGatedDescriptor（Badger/Elephant/Hawk Rune pick；Tiger Rune
    因 pooled 分支未入池）由既有规则覆盖。"""

    NAME = "Shaman Mask"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_lucky(self.character().count_socketed_gems())

    def do_cooldown_effect(self) -> None:
        luck_needed = int(self.get_p(1))
        if self.character().get_lucky() >= luck_needed:
            event = self.use_lucky(luck_needed)
            self.give_random_buffs(int(self.get_p(2)), event)
        self.activate()


@register
class LaboratoryItem(ItemBase):
    """Laboratory（Exclusive/Laboratory.gd，Accessory Unique 五相位
    cd 2,4,6,8,12）：onPreCombatStart setState(0)（baseCooldownOverride=
    getBaseCooldownIndex(0)=2）+ typesDict=countTypes(受影响物)；trigger()
    覆写=setState(phase+1) 后 super().trigger()（相位差 2/2/2/4，idx
    0-based，extra_cds=(4,6,8,12)）；doCooldownEffect 分相位：1 lucky≥1 →
    useLucky+giveHeat(4+Fire 数)；2 heat≥4 → useHeat+giveSpikes(8+Nature
    数)；3 spikes≥6 → useSpikes+giveRegeneration(10+Holy 数)；4 regen≥8 →
    useRegeneration+giveVampirism(12+Vampiric 数)；5 vampirism≥10 →
    useVampirism+giveEmpower(14+Engineer 职业物数)；phase5 →
    onAfterEffectFinished 否则 activate。
    canAffect=Fire|Nature|Holy|Vampiric|isClassItem(Engineer)。
    表现面（流体渐变 tween/onShopEntered setState(-1)）裁剪。"""

    NAME = "Laboratory"

    # 源码 params 常量（Laboratory.gd:20-36）
    LUCK_T = 1
    HEAT_T = 4
    HEAT = 4
    HEAT_BONUS = 1
    SPIKES_T = 6
    SPIKES = 8
    SPIKES_BONUS = 1
    REGEN_T = 8
    REGEN = 10
    REGEN_BONUS = 1
    VAMPIRISM = 12
    VAMP_BONUS = 1
    VAMP_T = 10
    EMPOWER = 14
    EMPOWER_BONUS = 1

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.phase = -1
        self.types_dict: dict[str, int] = {}

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Fire")
                or item.has_item_type("Nature")
                or item.has_item_type("Holy")
                or item.has_item_type("Vampiric")
                or item.is_class_item_of("Engineer"))

    def on_pre_combat_start(self) -> None:
        self.set_state(0)
        self.types_dict = _count_item_types(self.get_affected_items())

    def trigger(self) -> None:
        self.set_state(self.phase + 1)
        super().trigger()

    def on_state_changed(self, phase) -> None:
        self.phase = int(phase)
        if self.phase <= 0:
            self.base_cooldown_override = self.get_base_cooldown_index(0)
        elif self.phase < 5:
            self.base_cooldown_override = (
                self.get_base_cooldown_index(self.phase)
                - self.get_base_cooldown_index(self.phase - 1))

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        if self.phase == 1:
            if ch.get_lucky() >= self.LUCK_T:
                event = self.use_lucky(self.LUCK_T)
                self.give_heat(self.HEAT + self.types_dict.get("Fire", 0)
                               * self.HEAT_BONUS, event)
        elif self.phase == 2:
            if ch.get_heat() >= self.HEAT_T:
                event = self.use_heat(self.HEAT_T)
                self.give_spikes(self.SPIKES
                                 + self.types_dict.get("Nature", 0)
                                 * self.SPIKES_BONUS, event)
        elif self.phase == 3:
            if ch.get_spikes() >= self.SPIKES_T:
                event = self.use_spikes(self.SPIKES_T)
                self.give_regeneration(self.REGEN
                                       + self.types_dict.get("Holy", 0)
                                       * self.REGEN_BONUS, event)
        elif self.phase == 4:
            if ch.get_regeneration() >= self.REGEN_T:
                event = self.use_regeneration(self.REGEN_T)
                self.give_vampirism(self.VAMPIRISM
                                    + self.types_dict.get("Vampiric", 0)
                                    * self.VAMP_BONUS, event)
        elif self.phase == 5:
            if ch.get_vampirism() >= self.VAMP_T:
                event = self.use_vampirism(self.VAMP_T)
                num_engineer = sum(
                    1 for item in self.get_affected_items()
                    if item.is_class_item_of("Engineer"))
                self.give_empower(self.EMPOWER
                                  + num_engineer * self.EMPOWER_BONUS, event)
        if self.phase == 5:
            self.on_after_effect_finished()
        else:
            self.activate()


@register
class MegaCloverItem(ItemBase):
    """Mega Clover（Exclusive/MegaClover.gd，Accessory Unique）：onPrepare
    连己方 character_lucky_changed + activated=false；一次性阈值——未激活
    且 lucky≥p1(luckneeded=15) → activated=true +
    giveRandomBuffs(p2(buffs)=22,event,stackTypes=7buff−Lucky)+activate。
    商店面（2 Lucky Clover 生成至邻格）由既有 MegaCloverShopHook 覆盖；
    onSaleRoll(+p3 5%)由既有 SHOP_HOOKS sale 规则覆盖。"""

    NAME = "Mega Clover"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.stack_types = tuple(
            t for t in range(EventType.Lucky, EventType.Heat + 1)
            if t != EventType.Lucky)

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_lucky_changed",
                                "on_lucky_changed")
        self.activated = False

    def on_lucky_changed(self, _amount, event) -> None:
        if (not self.activated
                and self.character().get_lucky() >= int(self.get_p(0))):
            self.activated = True
            self.give_random_buffs(int(self.get_p(1)), event,
                                   self.stack_types)
            self.activate()


@register
class PiercingArrowItem(ItemBase):
    """Piercing Arrow（Items/PiercingArrow.gd，Accessory Unique）：
    canAffect=canBeEmpowered / secondary=canActivate；onPrepare 对 primary
    逐个 addCritSeverity(p1/100=0.5)+connect(pre_deal_damage_late→
    onItemAttacks)，对 secondary 逐个 connect(activated→onItemActivated)；
    onItemAttacks：wasCriticalHit → damageSource.origin.removeBlock(p2=15)；
    onItemActivated：rollChance()（chance=40）→ giveLucky(1)+miniActivate。"""

    NAME = "Piercing Arrow"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_crit_severity(self.get_p(0) / 100.0)
            self.connect_for_combat(item, "pre_deal_damage_late",
                                    "on_item_attacks")
        for item in self.get_affected_items_secondary():
            self.connect_for_combat(item, "activated", "on_item_activated")

    def on_item_attacks(self, damage_res) -> None:
        if damage_res.was_critical_hit():
            damage_res.damage_source.origin.remove_block(
                int(self.get_p(1)))

    def on_item_activated(self, _event) -> None:
        if self.roll_chance():
            self.give_lucky(1)
            self.mini_activate()

@register
class WaterElementalItem(Weapon):
    """Water Elemental（Exclusive/WaterElemental.gd，Ranged Weapon Unique
    cd=2.8）：canAffect=Nature / secondary=Ice；onPrepare 连己方
    character_mana_changed + addSpeed(p3/100 × Ice 数) + activeEffects=0 +
    setState(0)；onManaChanged：amount<0 且 event.type==Mana 且 used →
    manaUsed+=|amount|，阈值 p6(10)→1、p7(20)→2（同时 addBonusDamage(p5=
    15)）、p8(30)→3（逐 if 级联，与源码同）；onDealtDamage 命中 →
    giveMana(p1=2 + rollChance(10%×Nature 数)→p2=2 追加) + activeEffects≥1
    → heal(p_m heal=10) + ==3 → inflictCold(p9=3)。
    表现面（onShopEntered/onStateChanged 粒子/音效）裁剪。"""

    NAME = "Water Elemental"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        self.mana_used = 0
        self.active_effects = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Ice")

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_mana_changed",
                                "on_mana_changed")
        self.mana_used = 0
        self.add_speed(self.get_p(2) / 100.0
                       * self.get_num_affected_items_secondary())
        self.active_effects = 0
        self.set_state(self.active_effects)

    def on_mana_changed(self, amount, event) -> None:
        if (amount < 0 and event.type == EventType.Mana
                and event.get_param("used", False)):
            self.mana_used += int(abs(amount))
            before = self.active_effects
            if self.active_effects == 0 and self.mana_used >= int(self.get_p(5)):
                self.active_effects = 1
            if self.active_effects == 1 and self.mana_used >= int(self.get_p(6)):
                self.active_effects = 2
                self.add_bonus_damage(self.get_p(4))
            if self.active_effects == 2 and self.mana_used >= int(self.get_p(7)):
                self.active_effects = 3
            if before != self.active_effects:
                self.set_state(self.active_effects)

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit():
            mana = int(self.get_p(0))
            chance = self.get_chance() * self.get_num_affected_items()
            if self.roll_chance(chance):
                mana += int(self.get_p(1))
            self.give_mana(mana, damage_res.event)
            if self.active_effects >= 1:
                self.heal(self.get_p_m("heal"), damage_res.event)
            if self.active_effects == 3:
                self.inflict_cold(int(self.get_p(8)), damage_res.event)


@register
class DragonNestItem(ItemBase):
    """Dragon Nest（Exclusive/DragonNest.gd，Accessory Unique）：canAffect=
    DragonEgg 或 hasTag(Dragon)；onPrepare 对 Dragon tag 物 connect
    (attacked→onDragonAttacked：heal(p_m heal=8)+miniActivate)；
    onCombatStart giveLucky(p2=4)+giveRegeneration(p3=4)+giveMana(p4=8)+
    giveHeat(p5=4)+activate。gate 商店面（Emerald/Amethyst/Sapphire Egg
    pick）由既有规则覆盖。"""

    NAME = "Dragon Nest"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return (isinstance(item, DragonEggItem)
                or item.get_name() in _EGG_WHELPS
                or item.has_tag("Dragon"))

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            if item.has_tag("Dragon"):
                self.connect_for_combat(item, "attacked",
                                        "on_dragon_attacked")

    def on_dragon_attacked(self, damage_res) -> None:
        self.heal(self.get_p_m("heal"), damage_res.event)
        self.mini_activate()

    def on_combat_start(self) -> None:
        self.give_lucky(int(self.get_p(1)))
        self.give_regeneration(int(self.get_p(2)))
        self.give_mana(int(self.get_p(3)))
        self.give_heat(int(self.get_p(4)))
        self.activate()


@register
class PoisonIvyItem(ItemBase):
    """Poison Ivy（Items/PoisonIvy.gd，Accessory Unique）：canAffect=Nature；
    onPrepare setState(false) + 连己方 character_spikes_changed/对方
    character_poison_changed + character().changeDebuffResistChances
    (getChance()×Nature 数=5×n)；onSpikesChanged：amount>0 →
    inflictPoison(amount×p4(poisonperspike)=2)+miniActivate；
    onOpponentPoisonChanged：未激活且对方毒≥p1(poisont)=18 →
    opponent().changeDamageResistance(−p2(damfactor)=25)+setState(true)。
    onShopEntered/onStateChanged 表现面裁剪（sim 记状态字段）。"""

    NAME = "Poison Ivy"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_increase_active = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.set_state(False)
        self.connect_for_combat(self.character(),
                                "character_spikes_changed",
                                "on_spikes_changed")
        self.connect_for_combat(self.opponent(), "character_poison_changed",
                                "on_opponent_poison_changed")
        self.character().change_debuff_resist_chances(
            self.get_chance() * self.get_num_affected_items())

    def on_state_changed(self, active) -> None:
        self.damage_increase_active = bool(active)

    def on_spikes_changed(self, amount, event) -> None:
        if amount > 0:
            self.inflict_poison(amount * int(self.get_p(3)), event)
            self.mini_activate()

    def on_opponent_poison_changed(self, _amount, event) -> None:
        if (not self.damage_increase_active
                and self.opponent().get_poison() >= int(self.get_p(0))):
            self.opponent().change_damage_resistance(-self.get_p(1))
            self.set_state(True, False, event)


@register
class BurningBannerItem(ItemBase):
    """Burning Banner（Exclusive/BurningBanner.gd，Accessory Unique
    cd=4.2）：canAffect=Holy 且 canActivate；onPrepare 对受影响物 connect
    (activated→onItemActivated) + opponent().changeDebuffProtectionChance
    (getChance2()=25) + character().changeBuffProtectionChance(25)；
    onItemActivated：rollChance()(chance=80) → giveStacksTemporary(
    opponent(),Blind,1,dur_blind=5)；cd 周期 removeRandomBuffs(p2=2)+
    giveRegeneration(p3=2)+activate。"""

    NAME = "Burning Banner"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy") and item.can_activate()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated")
        self.opponent().change_debuff_protection_chance(self.get_chance2())
        self.character().change_buff_protection_chance(self.get_chance2())

    def on_item_activated(self, _event) -> None:
        if self.roll_chance():
            self.give_stacks_temporary(self.opponent(), EventType.Blind, 1,
                                       self.get_p_m("dur_blind"))

    def do_cooldown_effect(self) -> None:
        _remove_random_buffs(self, int(self.get_p(1)))
        self.give_regeneration(int(self.get_p(2)))
        self.activate()


@register
class YggdrasilLeafItem(ItemBase):
    """Yggdrasil Leaf（Items/YggdrasilLeaf.gd，Accessory Unique）：canAffect=
    Nature；onPrepare manaUsed=0 + 连己方 character_mana_changed；
    onCombatStart giveMana(p1=2×n)+giveRegeneration(p2=1×n)+activate；
    onManaChanged：amount<0 且 used → manaUsed+=|amount|，
    activations=manaUsed//p3(manat=5)（GDScript int 除法），manaUsed%=p3，
    activations≥1 → heal(p_m heal×activations)+cleanseRandomDebuffs(p5×
    activations)+activate。"""

    NAME = "Yggdrasil Leaf"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.mana_used = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.mana_used = 0
        self.connect_for_combat(self.character(), "character_mana_changed",
                                "on_mana_changed")

    def on_combat_start(self) -> None:
        num_affected = self.get_num_affected_items()
        self.give_mana(int(self.get_p(0)) * num_affected)
        self.give_regeneration(int(self.get_p(1)) * num_affected)
        self.activate()

    def on_mana_changed(self, amount, event) -> None:
        if amount < 0 and event.get_param("used", False):
            self.mana_used += -amount
            mana_needed = int(self.get_p(2))
            if mana_needed <= 0:
                return
            activations = self.mana_used // mana_needed
            self.mana_used %= mana_needed
            if activations >= 1:
                self.heal(self.get_p_m("heal") * activations, event)
                self.cleanse_random_debuffs(int(self.get_p(4)) * activations,
                                            event)
                self.activate()

@register
class UkuleleItem(ItemBase):
    """Ukulele（Exclusive/Ukulele.gd，Accessory Unique cd=6）：canAffect=true
    / secondary=Musical；onPrepare activateIndex=0 + 收集己方「非 Musical
    且有 cd」物；非空 → shuffle（ctx.rng.shuffle）+ secondary 逐个
    connect(activated→onItemActivated)；addSpeed(p5(speed)/100 × primary
    数)；character().addHealingEfficiency(p1(healamp)/100=0.2)；己方全物
    changeAmplificiationChancePercent_allBuffs(getChance()=15)；options=
    [0,1,2]。onItemActivated：循环取 nonMusicalItems[activateIndex]——cd
    活跃 → advanceCooldownPercent(p6(advance)=20)+索引步进+break；否则
    erase 后索引取模重试。cd 周期从 options 随机：0 heal()(p2 heal=30)/
    1 giveRandomBuffs(p3(buffs)=5)/2 inflictCold(p4(cold)=4)，随后
    options=[0,1,2] 去掉刚用者。表现面（粒子/音效）裁剪。"""

    NAME = "Ukulele"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.non_musical_items: list = []
        self.activate_index = 0
        self.options: list[int] = []

    def can_affect(self, item: ItemBase) -> bool:
        return True

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Musical")

    def on_prepare(self) -> None:
        self.activate_index = 0
        self.non_musical_items.clear()
        for item in self.character().items:
            if (not item.has_item_type("Musical")
                    and item.has_cooldown()):
                self.non_musical_items.append(item)
        if self.non_musical_items:
            self.ctx.rng.shuffle(self.non_musical_items)
            for item in self.get_affected_items_secondary():
                self.connect_for_combat(item, "activated",
                                        "on_item_activated")
        self.add_speed(self.get_p(4) / 100.0
                       * self.get_num_affected_items())
        self.character().add_healing_efficiency(self.get_p(0) / 100.0)
        for item in self.character().items:
            item.change_amplification_chance_percent_all_buffs(
                self.get_chance())
        self.options = [0, 1, 2]

    def on_item_activated(self, _event) -> None:
        while True:
            if not self.non_musical_items:
                return
            item = self.non_musical_items[self.activate_index]
            if item.is_cooldown_active():
                item.advance_cooldown_percent(self.get_p(5))
                self.activate_index = ((self.activate_index + 1)
                                       % len(self.non_musical_items))
                break
            self.non_musical_items.remove(item)
            if self.non_musical_items:
                self.activate_index %= len(self.non_musical_items)

    def do_cooldown_effect(self) -> None:
        rng = self.ctx.rng.pick_random_element(self.options)
        if rng == 0:
            self.heal()
        elif rng == 1:
            self.give_random_buffs(int(self.get_p(2)))
        else:
            self.inflict_cold(int(self.get_p(3)))
        self.activate()
        self.options = [0, 1, 2]
        self.options.remove(rng)


@register
class BionicArmorItem(ItemBase):
    """Bionic Armor（Exclusive/BionicArmor.gd，Armor Unique cd=3）：onPrepare
    blockHealthAcc=0 + character().giveStaminaRegeneration(−p1(staminaregen)
    /100 × baseStaminaRegen) + 连 character_healed/character_block_changed；
    onCombatStart giveBlock()（spec block=100）+activate；onHealOrBlockChanged：
    amount>0 累计，每 p2(healtht)=10 阈值 → giveMaxStaminaTemporary
    (p3(maxstamina)=0.2×numProccs)+miniActivate；cd 周期：当前耐力<p4
    (staminat1)=5 → giveBlock(p5(block)=30) 否则 useStamina(p6(staminat2)=1)
    +giveEmpower(p7(empower)=3)；activate。"""

    NAME = "Bionic Armor"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.block_health_acc = 0

    def on_prepare(self) -> None:
        self.block_health_acc = 0
        ch = self.character()
        ch.give_stamina_regeneration(-self.get_p(0) / 100.0
                                     * ch.base_stamina_regen)
        self.connect_for_combat(ch, "character_healed",
                                "on_heal_or_block_changed")
        self.connect_for_combat(ch, "character_block_changed",
                                "on_heal_or_block_changed")

    def on_combat_start(self) -> None:
        self.give_block()
        self.activate()

    def on_heal_or_block_changed(self, amount, _event) -> None:
        if amount > 0:
            # blockHealthAcc:int（BionicArmor.gd:11）→ 逐次累加即截断
            self.block_health_acc = int(self.block_health_acc + amount)
            threshold = self.get_p(1)
            if threshold <= 0:
                return
            num_proccs = int(self.block_health_acc / threshold)
            if num_proccs > 0:
                # blockHealthAcc-=numProccs*healthThreshold（int 变量再截断）
                self.block_health_acc = int(
                    self.block_health_acc - num_proccs * threshold)
                self.character().gain_max_stamina_temporary(
                    self.get_p(2) * num_proccs, self)
                self.mini_activate()

    def do_cooldown_effect(self) -> None:
        if self.character().get_current_stamina() < self.get_p(3):
            self.give_block(self.get_p(4))
        else:
            self.use_stamina(self.get_p(5))
            self.give_empower(self.get_p(6))
        self.activate()


@register
class ShinyMantleItem(ItemBase):
    """Shiny Mantle（Exclusive/ShinyMantle.gd，Armor Unique cd=5.5）：
    canAffect=not isBag；getCounterValue=己方 getItemsAndGems 中 gem 售价和；
    onPrepare 连 character_invulnerable_start + manaNeeded=manaNeeded_base
    (p5 manat)=3 + invuProcced=0 + gemDurFactor=floor(getCounterValue()/p3
    (gold)=10) + setState(false)。cd：isVulnerable 且 mana≥manaNeeded →
    setState(true)+invuProcced++ → dur=getP_m(dur_base=1)+getP_m(dur_bonus
    =0.2)×gemDurFactor；buffTimer(start dur→到期 buffEnded setState(false)；
    重复 start 先 cancel 旧事件) + makeInvulnerable(dur)+useMana(manaNeeded)
    +manaNeeded+=p6(mana)=3；invuProcced==p7(max)=3 → onAfterEffectFinished
    并 return（不再 activate）；onInvuStarted（己方无敌开始）→
    inflictBlind(p4(blind)=3)。表现面（粒子/脉冲/onShopEntered）裁剪。"""

    NAME = "Shiny Mantle"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self.invu_procced = 0
        self.gem_dur_factor = 0.0
        self.mana_needed = 0.0
        self._buff_timer_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return not item.is_bag()

    def get_counter_value(self) -> int:
        """getCounterValue（ShinyMantle.gd:44-52）：己方库存+宝石中 gem
        售价和（sim 无 dragged 面）。"""
        gold = 0
        for item in self.character().get_items_and_gems():
            if item.is_gem():
                gold += item.get_price()
        return int(gold)

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_invulnerable_start",
                                "on_invu_started")
        self.mana_needed = self.get_p(4)
        self.invu_procced = 0
        gold_per_factor = self.get_p(2)
        self.gem_dur_factor = (math.floor(
            self.get_counter_value() / gold_per_factor)
            if gold_per_factor else 0.0)
        self.set_state(False)

    def on_invu_started(self, event) -> None:
        guard(self, "blind_on_invu", self.inflict_blind, int(self.get_p(3)), event)

    def do_cooldown_effect(self) -> None:
        ch = self.character()
        if ch.is_vulnerable() and ch.get_mana() >= self.mana_needed:
            self.set_state(True)
            self.invu_procced += 1
            dur = (self.get_p_m("dur_base")
                   + self.get_p_m("dur_bonus") * self.gem_dur_factor)
            if self._buff_timer_handle is not None:
                self.ctx.loop.cancel(self._buff_timer_handle)
            self._buff_timer_handle = self.ctx.register(dur, self._buff_ended)
            event = guard(self, "invu", ch.make_invulnerable, dur, self)
            self.use_mana(self.mana_needed, event)
            self.mana_needed += self.get_p(5)
            if self.invu_procced == int(self.get_p(6)):
                self.on_after_effect_finished()
                return
        self.activate()

    def _buff_ended(self) -> None:
        self._buff_timer_handle = None
        self.set_state(False)

    def on_combat_end(self) -> None:
        if self._buff_timer_handle is not None:
            self.ctx.loop.cancel(self._buff_timer_handle)
            self._buff_timer_handle = None


@register
class DeerTotemItem(ItemBase):
    """Deer Totem（Exclusive/DeerTotem.gd，Accessory Unique cd=1）：canAffect=
    Nature；onPrepare setState(false) + character().changeDamageResistance
    (p1(damreduction)=15) + addBattleRageDuration(getP_m(dur_rage)=0.8×
    Nature 数) + 连 battle_rage_started/ended；preCombatStart=super+
    deactivateCooldown（起手 cd 停）；rage 开始 → setState(true)+
    activateCooldown，结束 → setState(false)+deactivateCooldown；cd 到期
    heal()（p3 heal=8）+giveMana(p4(mana)=4)+activate；
    getTriggerPriority=Priority.Highest。表现面（贴图切换）裁剪。"""

    NAME = "Deer Totem"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.set_state(False)
        self.character().change_damage_resistance(self.get_p(0))
        self.character().add_battle_rage_duration(
            self.get_p_m("dur_rage") * self.get_num_affected_items())
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")

    def pre_combat_start(self) -> None:
        super().pre_combat_start()
        self.deactivate_cooldown()

    def on_battle_rage_started(self, _event) -> None:
        self.set_state(True)
        self.activate_cooldown()

    def on_battle_rage_ended(self, _event) -> None:
        self.set_state(False)
        self.deactivate_cooldown()

    def do_cooldown_effect(self) -> None:
        self.heal()
        self.give_mana(int(self.get_p(3)))
        self.activate()

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGHEST


@register
class ScaleItem(ItemBase):
    """Scale（Exclusive/Scale.gd，Accessory Unique cd=2.8）：canAffect 与
    secondary 均 true；getCounterValue(color)=该色受影响物售价和；onPrepare
    c1/c2 → addSpeed(p3(speed)/100=0.02×min) 且 |c1−c2|≤p4(gold)=5 →
    primary 与 secondary 全部 addSpeed(p5(speed2)/100=0.3)；cd 周期：
    mana<regen → giveMana(p1(mana)=4)、regen<mana → giveRegeneration
    (p2(regen)=3)、相等 → Util.flip() 分派；activate。
    onCalcTradeChance 由既有 trade.TRADE_CHANCE_ITEMS 覆盖；贴图/计数器
    表现面裁剪。"""

    NAME = "Scale"

    def can_affect(self, item: ItemBase) -> bool:
        return True

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return True

    def get_counter_value(self, color: int = 0) -> int:
        """getCounterValue（Scale.gd:36-44）：该色受影响物售价和。"""
        items = (self.get_affected_items() if color == 0
                 else self.get_affected_items_secondary())
        return int(sum(item.get_price() for item in items))

    def on_prepare(self) -> None:
        c1 = self.get_counter_value(0)
        c2 = self.get_counter_value(2)
        guard(self, "self_speed_min", self.add_speed, self.get_p(2) / 100.0 * min(c1, c2))
        if abs(c1 - c2) <= int(self.get_p(3)):
            for item in targets(self, "balance_primary", self.get_affected_items()):
                item.add_speed(self.get_p(4) / 100.0)
            for item in targets(self, "balance_secondary", self.get_affected_items_secondary()):
                item.add_speed(self.get_p(4) / 100.0)

    def do_cooldown_effect(self) -> None:
        cur_regen = self.character().get_regeneration()
        cur_mana = self.character().get_mana()
        if cur_mana < cur_regen:
            guard(self, "cd_branch", self.give_mana, int(self.get_p(0)))
        elif cur_regen < cur_mana:
            guard(self, "cd_branch", self.give_regeneration, int(self.get_p(1)))
        elif self.ctx.rng.flip():
            guard(self, "cd_branch", self.give_mana, int(self.get_p(0)))
        else:
            guard(self, "cd_branch", self.give_regeneration, int(self.get_p(1)))
        self.activate()

@register
class FedoraItem(ItemBase):
    """Fedora（Exclusive/Fedora.gd，Helmet Unique cd=3.2）：canAffect=
    isTreasure 或 Nature / secondary=canModifyChance；onPrepare 对
    secondary 逐个 addBonusChance(p7(chance)=20)；onCombatStart 统计 primary
    中 Nature/Treasure 数 → giveLucky(nature×p3(luck)+treasure×p4(luck2))
    +activate；cd 周期 lucky≥p5(luckt)=1 → useLucky(1)+stealRandomBuff(
    p6(buffs)=2,event,7buff−Lucky)+activate；getTriggerPriority=High+5。"""

    NAME = "Fedora"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_treasure() or item.has_item_type("Nature")

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.can_modify_chance()

    def on_prepare(self) -> None:
        for item in self.get_affected_items_secondary():
            item.add_bonus_chance(self.get_p(6))

    def on_combat_start(self) -> None:
        num_nature = 0
        num_treasure = 0
        for item in self.get_affected_items():
            if item.is_treasure():
                num_treasure += 1
            if item.has_item_type("Nature"):
                num_nature += 1
        self.give_lucky(num_nature * int(self.get_p(2))
                        + num_treasure * int(self.get_p(3)))
        self.activate()

    def do_cooldown_effect(self) -> None:
        luck_needed = int(self.get_p(4))
        if self.character().get_lucky() >= luck_needed:
            event = self.use_lucky(luck_needed)
            buffs = [t for t in range(EventType.Lucky, EventType.Heat + 1)
                     if t != EventType.Lucky]
            self.steal_random_buff(int(self.get_p(5)), event, buffs)
        self.activate()

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 5


@register
class RainbowPotionItem(PotionFamilyItem):
    """Rainbow Potion（Exclusive/RainbowPotion.gd，Potion Unique）：
    canAffect_global=Potion 且非自身；isAffectingDistinct=Secondary/
    Tertiary（受影响名单按 descriptor 去重）；secondary=Book、tertiary=
    hasTag(Staff)；onTriggerPotion：己方全 Potion（除自身）shuffle → 按
    descriptor 去重取 numPotions(p5(potions)=2) 个 → 逐个 triggerPotion
    （不 consume）；onPrepare 连己方 7 buff 信号 + usedBuffs=0；
    onCombatStart：books=getNumDistinctAffectedItems(Secondary) →
    giveMana(books×p1(mana))+giveMaxStaminaTemporary(books×p2(stamina))；
    staffs=同 Tertiary → giveRandomBuffs(p3(buffs)×staffs)；activate；
    onBuffsChanged：非空且 amount<0 且 used → usedBuffs+=|amount|，
    >p4(buffst)=20 → consumePotion。
    表现面（粒子/star 位/getGatedDescriptor staff pick 已有规则）裁剪。"""

    NAME = "Rainbow Potion"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.used_buffs = 0

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.has_item_type("Potion") and item is not self

    def is_affecting_distinct(self, color: int = 0) -> bool:
        return color in (2, 4)

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Book")

    def can_affect_tertiary(self, item: ItemBase) -> bool:
        return item.has_tag("Staff")

    def on_trigger_potion(self, trigger_event=None) -> None:
        all_potions = [] if off(self, "trigger_potions") else [item for item in self.character().items
                       if self.can_affect_global(item)]
        self.ctx.rng.shuffle(all_potions)
        to_trigger: list = []
        for potion in all_potions:
            if any(potion.get_name() == other.get_name()
                   for other in to_trigger):
                continue
            to_trigger.append(potion)
            if len(to_trigger) == int(self.get_p(4)):
                break
        for potion in to_trigger:
            trigger = getattr(potion, "trigger_potion", None)
            if trigger is not None:
                guard(self, "trigger_potions", trigger, trigger_event)

    def on_prepare(self) -> None:
        self.connect_to_character_buffs("on_buffs_changed")
        self.used_buffs = 0

    def on_combat_start(self) -> None:
        books = self.get_num_distinct_affected_items(2)
        if books > 0 and not off(self, "books_mana"):
            guard(self, "books_mana", self.give_mana, books * int(self.get_p(0)), n=books)
            self.character().gain_max_stamina_temporary(
                books * int(self.get_p(1)), self)
        staffs = self.get_num_distinct_affected_items(4)
        if staffs > 0 and not off(self, "staffs_buffs"):
            guard(self, "staffs_buffs", self.give_random_buffs, int(self.get_p(2)) * staffs, n=staffs)
        self.activate()

    def on_buffs_changed(self, amount, event) -> None:
        if self.is_empty():
            return
        if amount < 0 and event.get_param("used", False):
            self.used_buffs += int(abs(amount))
            if self.used_buffs > int(self.get_p(3)):
                self.consume_potion(event)


@register
class FrozenFlameItem(ItemBase):
    """Frozen Flame（Exclusive/FrozenFlame.gd，Accessory Unique）：canAffect=
    Ice / secondary=canDamage；onPrepare heatCounter=0 + 连己方
    character_heat_changed + affected2Item=getFirstAffectedItem(Secondary)
    （非空则连对方 character_cold_changed）；onCombatStart：Ice 数>0 →
    giveBlock(数×spec block=25)+activate；onHeatChanged：amount>0 →
    heatCounter+=amount，relHeat=heatCounter/p1(heat)=6，cold=int(relHeat)×
    p2(cold)=2，heatCounter%=p1，cold>0 → inflictCold；onOpponentColdChanged：
    affected2Item.changeCritChancePercent(amount×getChance()=1.5)+
    addCritSeverity(amount×p3(critdam)/100=0.02)。gate 商店面由既有规则覆盖；
    cooldownSmooth 表现面裁剪。"""

    NAME = "Frozen Flame"

    def __init__(self, ctx, spec, owner) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.affected2_item = None
        self.heat_counter = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Ice")

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        self.heat_counter = 0
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")
        self.affected2_item = self.get_first_affected_item(2)
        if self.affected2_item is not None:
            self.connect_for_combat(self.opponent(),
                                    "character_cold_changed",
                                    "on_opponent_cold_changed")

    def on_combat_start(self) -> None:
        num_affected = self.get_num_affected_items()
        if num_affected > 0:
            self.give_block(num_affected * self.get_block())
        self.activate()

    def on_heat_changed(self, amount, event) -> None:
        if amount > 0:
            self.heat_counter += amount
            heat_needed = int(self.get_p(0))
            if heat_needed <= 0:
                return
            rel_heat = float(self.heat_counter) / heat_needed
            cold = int(rel_heat) * int(self.get_p(1))
            self.heat_counter %= heat_needed
            if cold > 0:
                self.inflict_cold(cold, event)

    def on_opponent_cold_changed(self, amount, _event) -> None:
        if self.affected2_item is None:
            return
        self.affected2_item.change_crit_chance_percent(
            amount * self.get_chance())
        self.affected2_item.add_crit_severity(
            amount * self.get_p(2) / 100.0)


@register
class AnvilItem(ItemBase):
    """Anvil（Exclusive/Anvil.gd，Accessory Unique）：addToInventory 连
    Game.item_crafted → onCraft（sim：run_engine._fuse_all_ready 逐链产物
    落板后通知 → 生成 Flame 至 Anvil 邻格）；canAffect=isCrafted /
    secondary=isWeapon；onPreCombatStart：numCrafted>0 → bonusDamage=p1
    (bonusdam)×n、staminaReduction=−p2(stamina)×n，对 secondary 中
    canBeEmpowered 者 addBonusDamage(bonusDamage)、一律
    changeStaminaFactor(staminaReduction)，随后 activate。"""

    NAME = "Anvil"

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_crafted()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.is_weapon()

    def on_pre_combat_start(self) -> None:
        num_crafted = len(self.get_affected_items())
        if num_crafted > 0:
            bonus_damage = self.get_p(0) * num_crafted
            stamina_reduction = -self.get_p(1) * num_crafted
            for weapon in self.get_affected_items_secondary():
                if weapon.can_be_empowered():
                    weapon.add_bonus_damage(bonus_damage)
                weapon.change_stamina_factor(stamina_reduction)
        self.activate()


# ============================================================================
# S5.212 B 档 Item 批 1（零豁免补齐，用户 2026-09-12 裁决；vanilla 逐件直译）
# 第 1 组 top15（cache 实例降序）：Evil Cap / Cupcake / Puzzlebag J /
#   Burning Blade / Book of Light / Book of Nature / Moon Shield /
#   Light Flower / Vampiric Gloves / Katana / Moon Armor / Prismatic Wand /
#   Corrupted Armor / Flame Whip / Sun Armor
# 生成路径核对：Evil Cap=合成产物（Leather Helm+Corrupted Crystal，
#   CSV recipes 列；非子类五选一——Mage 子类物=Evil Hat 345 Mage>Battle
#   Mage）；Cupcake/Book of Light/Nature=Mage 商店池（shop 列，S5.185
#   curShopClasses 机制已落）；Puzzlebag J=Puzzlebox getReplaceDescriptor
#   （PUZZLE_BAGS[4]，shop.py:1224 已接线）。
# ============================================================================


@register
class EvilCapItem(ItemBase):
    """Evil Cap（Items/EvilCap.gd，Helmet Legendary，chance=15：
    dark 系合成产物——Leather Helm+Corrupted Crystal，CSV recipes 列）。

    onPrepare：对手 reduceHealingEfficiency(p3=30/100)+nullifyApplied 复位；
    onPreCombatStart：己方 changeDamageResistance(p1=25)；onCombatStart：
    首触发写对手 changeBuffNullifyChances(chance=15) + BuffTimer.start(dur
    =5)+buffsActive+=1+setState+activate；Timer 到期=buffEnded：
    changeDamageResistance(−p1)+buffsActive−1+setState；onCombatEnd 停表
    （sim=取消 DES 句柄）。onShopEntered 的 buffsActive 复位为跨轮状态面
    （sim 每场重建战斗实例 → 天然等价）。"""

    NAME = "Evil Cap"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.dam_reduction = float(self.get_p(0))
        self.nullify_applied = False
        self.buffs_active = 0
        self._buff_handle: int | None = None

    def on_prepare(self) -> None:
        self.opponent().reduce_healing_efficiency(self.get_p(2) / 100.0)
        self.nullify_applied = False

    def on_pre_combat_start(self) -> None:
        self.character().change_damage_resistance(self.dam_reduction)

    def on_combat_start(self) -> None:
        if not self.nullify_applied:
            self.nullify_applied = True
            self.opponent().change_buff_nullify_chances(self.get_chance())
        self.buffs_active += 1
        self.set_state(self.buffs_active)
        self.activate()
        self._buff_handle = self.ctx.register(self.get_p_m("dur"),
                                              self._buff_ended)

    def _buff_ended(self) -> None:
        self._buff_handle = None
        self.character().change_damage_resistance(-self.dam_reduction)
        self.buffs_active -= 1
        self.set_state(self.buffs_active)

    def on_combat_end(self) -> None:
        if self._buff_handle is not None:
            self.ctx.loop.cancel(self._buff_handle)
            self._buff_handle = None


@register
class CupcakeItem(FoodFamilyItem):
    """Cupcake（Exclusive/Cupcake.gd，Food Legendary cd=6，Mage 商店）：
    周期 heal（p1=10:heal）+ giveMostBuffs(p2=2:buffs)。"""

    NAME = "Cupcake"

    def apply_periodic_effect(self) -> None:
        self.heal()
        self.give_most_buffs(int(self.get_p_m("buffs")))


@register
class PuzzlebagJItem(BagFamilyItem):
    """Puzzlebag J（Exclusive/PuzzlebagJ.gd，Bag Godly，gateItem=Puzzlebox）：
    canApplyEffect=hasInventoryDuration（descriptor 带名参数 dur，
    Item.gd:5675-5676）；onPrepare 背包类物品内生效物 modifyParam("dur",
    bonusdur=p1=30/100)（参数乘区，Item.gd:3917-3919）；
    getTriggerPriority=Priority.High+100（bag 效果先于普通物品）。"""

    NAME = "Puzzlebag J"

    def can_apply_effect(self, item: ItemBase) -> bool:
        return item.has_param("dur")

    def on_prepare(self) -> None:
        bonus = self.get_p_m("bonusdur") / 100.0
        for item in self._deliver_affected_items():
            item.modify_param("dur", bonus)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 100


@register
class BurningBladeItem(BurningSwordItem):
    """Burning Blade（Exclusive/BurningBlade.gd extends BurningSword，
    Melee Weapon Legendary cd=1.6）：覆写 onPreDealDamage_early=命中即
    giveHeat(heatOnHit=p1=1)（**无 rollChance**——父类概率面被覆盖，
    基类 onHeatChanged 热累积→受影响物+自身 addBonusDamage(p3=1:bonusdam
    ×层) 保留）。"""

    NAME = "Burning Blade"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_heat(int(self.get_p_m("heat")))


@register
class BookofLightItem(ItemBase):
    """Book of Light（Exclusive/BookofLight.gd，Book Godly cd=3，Mage）：
    canAffect=Spell；onPrepare 受影响（Spell）每件 +spellSpeed(p4=10/100)，
    Holy 翻倍；周期：mana≥p1=1 → useMana(1)→giveRegeneration(p2=1,event)
    +heal(p3=12:heal,event)；activate。"""

    NAME = "Book of Light"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Spell")

    def on_prepare(self) -> None:
        spell_speed = self.get_p(3) / 100.0
        speed = 0.0
        for item in self.get_affected_items():
            speed += spell_speed * 2 if item.has_item_type("Holy") \
                else spell_speed
        self.add_speed(speed)

    def do_cooldown_effect(self) -> None:
        mana_needed = int(self.get_p_m("mana"))
        if self.character().get_mana() >= mana_needed:
            event = self.use_mana(mana_needed)
            self.give_regeneration(int(self.get_p_m("regen")), event)
            self.heal(self.get_p_m("heal"), event)
        self.activate()


@register
class BookofNatureItem(ItemBase):
    """Book of Nature（Exclusive/BookofNature.gd，Book Epic cd=2.3，Mage）：
    canAffect=Spell；onPrepare 受影响（Spell）每件 +spellSpeed(p4=10/100)，
    Nature 翻倍；周期：regen≥p1=1 → useRegeneration(1)→giveLucky(p2=1,event)
    +giveSpikes(p3=2,event)；activate。"""

    NAME = "Book of Nature"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Spell")

    def on_prepare(self) -> None:
        spell_speed = self.get_p(3) / 100.0
        speed = 0.0
        for item in self.get_affected_items():
            speed += spell_speed * 2 if item.has_item_type("Nature") \
                else spell_speed
        self.add_speed(speed)

    def do_cooldown_effect(self) -> None:
        regen_needed = int(self.get_p_m("regen"))
        if self.character().get_regeneration() >= regen_needed:
            event = self.use_regeneration(regen_needed)
            self.give_lucky(int(self.get_p_m("luck")), event)
            self.give_spikes(int(self.get_p_m("spikes")), event)
        self.activate()


@register
class MoonShieldItem(ShieldFamilyItem):
    """Moon Shield（Items/MoonShield.gd extends Shield，Godly）：
    canBlockDamageRes=triggerOnAttacked（近/远皆可挡）；canAffect=canBlock；
    onPrepare 受影响物 giveBuffPower(Block,p3=30/100)+连 gave_block→
    onItemGaveBlock；afterBlock 抽攻方耐力(p2=0.7)+activate；
    onItemGaveBlock 累计 blockAcc（整除 p4=12 → 每 12 点给 1 Mana）。"""

    NAME = "Moon Shield"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.block_acc = 0
        self.block_for_mana = int(self.get_p(3))

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def can_block_damage_res(self, damage_res) -> bool:
        return damage_res.trigger_on_attacked()

    def on_prepare(self) -> None:
        super().on_prepare()
        self.block_acc = 0
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block, self.get_p(2) / 100.0)
            self.connect_for_combat(item, "gave_block", "on_item_gave_block")

    def after_block(self) -> None:
        self.drain_stamina(self.get_p(1), self.blocked_damage_res.event)
        self.activate()

    def on_item_gave_block(self, amount, event) -> None:
        self.block_acc += int(amount)
        if self.block_for_mana <= 0:
            return
        mana = self.block_acc // self.block_for_mana
        self.block_acc %= self.block_for_mana
        if mana > 0:
            self.give_mana(mana, event)
            self.mini_activate()


@register
class LightFlowerItem(FoodFamilyItem):
    """Light Flower（Exclusive/LightFlower.gd extends Food，Spell Legendary
    cd=2）：canAffect_secondary=Holy；onPrepare changeBuffProtectionChance
    (chance=20 + chance2=5×次级受影响数)；周期：mana≥p1=1 → useMana(1)→
    cleanseRandomDebuffs(p2=3,event)→净除后 debuff 全清才 giveRegeneration
    (p4=1)+giveLucky(p3=1)；activate。"""

    NAME = "Light Flower"

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        self.character().change_buff_protection_chance(
            self.get_chance()
            + self.get_chance2() * self.get_num_affected_items_secondary())

    def do_cooldown_effect(self) -> None:
        mana_needed = int(self.get_p_m("manat"))
        if self.character().get_mana() >= mana_needed:
            event = self.use_mana(mana_needed)
            self.cleanse_random_debuffs(int(self.get_p_m("debuffs")), event)
            if self.character().get_debuff_stacks() == 0:
                self.give_regeneration(int(self.get_p_m("regen")))
                self.give_lucky(int(self.get_p_m("luck")))
        self.activate()


@register
class VampiricGlovesItem(ItemBase):
    """Vampiric Gloves（Items/VampiricGloves.gd，Gloves Godly cd=4）：
    canAffect=hasCooldown；onPrepare setState(false)；周期：setState(true)
    +giveVampirism(p1=6)+受影响物 addSpeed(p2=35/100)+onAfterEffectFinished
    （消费态）。"""

    NAME = "Vampiric Gloves"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.set_state(False)

    def do_cooldown_effect(self) -> None:
        self.set_state(True)
        self.give_vampirism(int(self.get_p_m("vampirism")))
        bonus_speed = self.get_p(1) / 100.0
        for item in self.get_affected_items():
            item.add_speed(bonus_speed)
        self.on_after_effect_finished()


@register
class KatanaItem(RibSawBladeItem):
    """Katana（Exclusive/Katana.gd extends RibSawBlade，Melee Weapon Godly
    cd=1.5）：onPreDealDamage_early 先跑父类（削对手武器伤害+自身 bonusdam）
    再判：命中 ∧ 对手 buff 总层≥p3=20:buffst → removeMostBuffs(p4=2:buffs)
    （从对手卸最多型 2 层）。"""

    NAME = "Katana"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        super().on_pre_deal_damage_early(damage_res)
        if damage_res.has_hit():
            if self.opponent().get_buff_stacks() >= int(self.get_p_m("buffst")):
                self.remove_most_buffs(int(self.get_p_m("buffs")))


@register
class MoonArmorItem(ItemBase):
    """Moon Armor（Exclusive/MoonArmor.gd，Armor Godly cd=2.6）：
    canAffect=Magic；onCombatStart giveBlock(自身 block=50 + p1=20×受影响数)
    +activate；周期 giveMana(p2=3:mana)+giveReflectStacks(p3=2:reflect)
    +activate。"""

    NAME = "Moon Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Magic")

    def on_combat_start(self) -> None:
        self.give_block(self.get_block()
                        + self.get_p(0) * self.get_num_affected_items())
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.give_mana(int(self.get_p_m("mana")))
        self.give_reflect_stacks(int(self.get_p_m("reflect")))
        self.activate()


@register
class PrismaticWandItem(ItemBase):
    """Prismatic Wand（Exclusive/PrismaticWand.gd，Accessory Godly cd=4.5）：
    buffs=[Mana,Lucky,Regeneration]；周期 giveAllBuffs()（7 buff 各 1）后
    若 mana≥p1=20 ∨ luck≥p2=20 ∨ regen≥p3=20 → removeMostBuffs(p5=5, use
    =true, 候选=buffs 三型)→giveEmpower(p4=5,event)；activate。"""

    NAME = "Prismatic Wand"

    def do_cooldown_effect(self) -> None:
        self.give_all_buffs()
        buffs = [EventType.Mana, EventType.Lucky, EventType.Regeneration]
        mana = self.character().get_mana()
        luck = self.character().get_lucky()
        regen = self.character().get_regeneration()
        if (mana >= int(self.get_p_m("manat"))
                or luck >= int(self.get_p_m("luckt"))
                or regen >= int(self.get_p_m("regent"))):
            event = self.remove_most_buffs(int(self.get_p_m("use")), None,
                                           True, buffs)
            self.give_empower(int(self.get_p_m("empower")), event)
        self.activate()


@register
class CorruptedArmorItem(ItemBase):
    """Corrupted Armor（Items/CorruptedArmor.gd，Armor Godly cd=2.4）：
    canAffect=Dark ∨ Holy；主受影响物若 Holy ∧ 非 Dark → 动态加 Dark
    （onAffectedItemAdded，来源=本物）；reactToItemTypeChange：主名单内物
    失 Holy 且仅存本物动态 Dark → 撤出名单；onCombatStart giveBlock()+
    对手 changeDebuffProtectionChance(chance=8×受影响数)+activate；周期
    pickRandomStacks(Game.getDebuffs(), p1=2, 己方)→逐层 loseStacks →
    实清量 giveStacks(对手,同型)；activate。"""

    NAME = "Corrupted Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self._react_excluded: set[int] = set()

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Dark") or item.has_item_type("Holy"))

    def get_affected_items(self):
        return [i for i in super().get_affected_items()
                if id(i) not in self._react_excluded]

    def on_affected_item_added(self, item: ItemBase, color: int = 0) -> None:
        if color == 0 and item.has_item_type("Holy") \
                and not item.has_item_type("Dark"):
            item.add_dynamic_type("Dark", self)

    def on_affected_item_removed(self, item: ItemBase, color: int = 0) -> None:
        item.remove_dynamic_type("Dark", self)

    def react_to_item_type_change(self, item: ItemBase) -> bool:
        if id(item) in {id(i) for i in super().get_affected_items()}:
            if (not item.has_item_type("Holy")
                    and item.has_dynamic_type("Dark", self)):
                self._react_excluded.add(id(item))
                self.on_affected_item_removed(item, 0)
                return False
        return True

    def on_combat_start(self) -> None:
        self.give_block()
        self.opponent().change_debuff_protection_chance(
            self.get_chance() * self.get_num_affected_items())
        self.activate()

    def do_cooldown_effect(self) -> None:
        debuffs = tuple(range(EventType.Poison, EventType.Cold + 1))
        cleansed = self.pick_random_stacks(debuffs, int(self.get_p(0)),
                                           self.character())
        for debuff in list(cleansed):
            event = self.character().lose_stacks(debuff, cleansed[debuff],
                                                 self)
            if event is not None:
                actually_cleansed = -event.get_amount()
                self.give_stacks(self.opponent(), debuff, actually_cleansed,
                                 event)
        self.activate()


@register
class FlameWhipItem(EarlyHitWeaponItem):
    """Flame Whip（Exclusive/FlameWhip.gd extends Weapon，Melee Legendary
    cd=1.7）：onPreDealDamage_early：命中 ∧ 己方 Spikes≥p1=1 → useSpikes(1)
    → 本击 damageRes.damage += p3=8:bonusdam + giveHeat(p2=4:heat)。"""

    NAME = "Flame Whip"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        spikes_needed = int(self.get_p_m("spikes"))
        if not damage_res.has_hit():
            return
        if self.character().get_spikes() >= spikes_needed:
            self.use_spikes(spikes_needed)
            damage_res.damage += int(self.get_p(2))
            self.give_heat(int(self.get_p_m("heat")))


@register
class SunArmorItem(ItemBase):
    """Sun Armor（Exclusive/SunArmor.gd，Armor Godly cd=3）：
    canAffect=Fire ∨ Holy；主受影响物若 Fire → 动态加 Holy（onAffectedItem
    Added/Removed 对称）；onCombatStart giveBlock(block=70)+giveHeat(p1=1×
    受影响数)+activate；周期：heat≥p2=1 → useHeat(1)→heal(p3=12:heal)+
    cleanseRandomDebuffs(p4=2)+发 used_heat 信号（Solaris 消费面）+activate。"""

    NAME = "Sun Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self._react_excluded: set[int] = set()

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Fire") or item.has_item_type("Holy"))

    def get_affected_items(self):
        return [i for i in super().get_affected_items()
                if id(i) not in self._react_excluded]

    def on_affected_item_added(self, item: ItemBase, color: int = 0) -> None:
        if color == 0 and item.has_item_type("Fire"):
            item.add_dynamic_type("Holy", self)

    def on_affected_item_removed(self, item: ItemBase, color: int = 0) -> None:
        item.remove_dynamic_type("Holy", self)

    def react_to_item_type_change(self, item: ItemBase) -> bool:
        if id(item) in {id(i) for i in super().get_affected_items()}:
            if (not item.has_item_type("Fire")
                    and item.has_dynamic_type("Holy", self)):
                self._react_excluded.add(id(item))
                self.on_affected_item_removed(item, 0)
                return False
        return True

    def do_cooldown_effect(self) -> None:
        heat_needed = int(self.get_p(1))
        if self.character().get_heat() >= heat_needed:
            event = self.use_heat(heat_needed)
            self.heal(self.get_p_m("heal"), event)
            self.cleanse_random_debuffs(int(self.get_p(3)), event)
            self.ctx.event_bus.emit_signal(self, "used_heat", [event])
        self.activate()

    def on_combat_start(self) -> None:
        self.give_block()
        self.give_heat(self.get_num_affected_items() * int(self.get_p(0)))
        self.activate()


# ----------------------------------------------------------------------------
# 第 2 组 next15（cache 降序后续）：Squirrel Archer / Amethyst Whelp /
#   Wand of Dissonance / 4 Cube / Gold Armor / Obsidian Dragon /
#   Mrs Struggles / Angel Crystal / Vampiric Collar /
#   Armored Courage Puppy / Miss Fortune / Vampiric Potion + Hypercube
# ----------------------------------------------------------------------------


@register
class SquirrelArcherItem(ForestFriendItem):
    """Squirrel Archer（Exclusive/SquirrelArcher.gd extends Squirrel→
    ForestFriend，Ranged Weapon Epic cd=3.2 dam2-3 acc85）：_ready 自建
    damageSource（非 Weapon 类，同 Pumpkin）；onPreDealDamage_early 命中
    → stealRandomBuff(1)；cd 周期 useStamina → dealDamage → activate(res)；
    canAffect=Pet/Food + combatStart 加速（父类 ForestFriendItem）。"""

    NAME = "Squirrel Archer"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def _make_damage_source(self) -> None:
        """SquirrelArcher._ready（:3-4）：DamageSource.setItem(self)。"""
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            _steal_random_buff(self, 1)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            res = self.deal_damage()
            self.activate(res)


@register
class AmethystWhelpItem(Weapon):
    """Amethyst Whelp（Exclusive/AmethystWhelp.gd extends Weapon，Ranged
    Weapon Godly cd=2.0）：onCombatStart inflictRandomDebuffs(p1=4)+
    activate(null,false)；onPreDealDamage_early 命中 →
    removeRandomBuffs(1)（从对手卸 1 层随机 buff）。"""

    NAME = "Amethyst Whelp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.has_pre_deal_damage_early_effect = True

    def on_combat_start(self) -> None:
        self.inflict_random_debuffs(int(self.get_p(0)))
        self.activate(None, False)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            _remove_random_buffs(self, 1)


@register
class WandofDissonanceItem(ItemBase):
    """Wand of Dissonance（Exclusive/WandofDissonance.gd，Accessory Godly
    cd=3.6）：_ready 自建 damageSource；canAffect=Dark；onPrepare 逐受影响物
    effectDmg=(p5 dam=5/100)×2 if Spell else ×1 →
    character().changeEffectDamageFactor(Σ)；cd 周期：当前血量 >
    healtht(7) → loseHealth(7,self) + dealEffectDamage(descriptor.minDam)
    → getMostStacks(己方,[Mana,Lucky,Regeneration]) → pickRandomElement →
    giveStacks(己方, 该型, mana4/luck3/regen3, event)；activate。"""

    NAME = "Wand of Dissonance"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.available_buffs = {
            EventType.Mana: int(self.get_p_m("mana")),
            EventType.Lucky: int(self.get_p_m("luck")),
            EventType.Regeneration: int(self.get_p_m("regen")),
        }

    def _make_damage_source(self) -> None:
        """WandofDissonance._ready（:14-15）：DamageSource.setItem(self)。"""
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        effect_dmg = self.get_p_m("dam") / 100.0
        bonus = 0.0
        for item in self.get_affected_items():
            bonus += effect_dmg * 2.0 if item.has_item_type("Spell") \
                else effect_dmg
        self.character().change_effect_damage_factor(bonus)

    def do_cooldown_effect(self) -> None:
        if self.character().get_current_health() > int(self.get_p_m("healtht")):
            event = self.character().lose_health(
                int(self.get_p_m("healtht")), self)
            self.deal_effect_damage(self.spec.min_dam, event)
            max_buffs = self.get_most_stacks(self.character(),
                                             list(self.available_buffs))
            buff = self.ctx.rng.pick_random_element(max_buffs)
            self.give_stacks(self.character(), buff,
                             self.available_buffs[buff], event)
        self.activate()


class CubeFamilyItem(ItemBase):
    """Cube（Exclusive/Cube.gd:1-18 基类直译）：canAffect=hasCooldown；
    cdAdvance=getP("cdadvance")；penaltyFactor=1−getP("penalty")/100
    （0.2）；advanceAffectedItem：受影响物未登记 Game.cubeAdvanced →
    登记+advanceCooldownSeconds(cdAdvance)，已登记 →
    advanceCooldownSeconds(cdAdvance×penaltyFactor)；affectedItem=
    getFirstAffectedItem()。ctx.cube_advanced 键=id(受影响物)（每场 ctx
    新建 → 跨轮清空同 Game.gd:2972）。"""

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.cd_advance = self.get_p_m("cdadvance")
        self.penalty_factor = 1.0 - self.get_p_m("penalty") / 100.0
        self.affected_item: ItemBase | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def is_advanced(self, target: ItemBase) -> bool:
        return id(target) in self.ctx.cube_advanced

    def mark_advanced(self, target: ItemBase) -> None:
        self.ctx.cube_advanced[id(target)] = self

    def advance_affected_item(self, num_proccs: int = 1) -> None:
        """Cube.advanceAffectedItem（:13-18）+ Bismuth 正系数分支。"""
        target = self.affected_item
        if target is None:
            return
        if self.is_advanced(target):
            target.advance_cooldown_seconds(
                self.cd_advance * num_proccs * self.penalty_factor)
        else:
            self.mark_advanced(target)
            target.advance_cooldown_seconds(self.cd_advance * num_proccs)


@register
class BismuthCubeItem(CubeFamilyItem):
    """Bismuth Cube（Exclusive/BismuthCube.gd，Accessory Unique，
    gateItem=Hypercube）：canAffect=hasCooldown；onPrepare setState(0)+
    buffCounter=0+affectedItem=getFirstAffectedItem()+连己方 7 buff；
    onBuffsChanged(amount>0)：buffCounter+=amount，while buffCounter>
    buffsNeeded(7) → numProccs++；numProccs=min(剩余次数(p3 max=10),
    numProccs)；>0 → 受影响物先进度（**本物登记在前**：cubeAdvanced.get
    (aff,self)==self → 登记+cdAdvance(0.3)×proccs；已由他物登记 → ×
    penaltyFactor）+giveRandomBuffs(proccs)+setState(numActivations+
    proccs)+miniActivate。CSV p1=7:buffs p2=0.3:cdadvance p3=10:max
    p5=80:penalty。"""

    NAME = "Bismuth Cube"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.buffs_needed = self.get_p_m("buffs")
        self.max_uses = int(self.get_p_m("max"))
        self.num_activations = 0
        self.buff_counter = 0.0

    def on_state_changed(self, num_activations) -> None:
        """BismuthCube.onStateChanged（:44-45）：numActivations 账本；
        展示面（nonOxidated.modulate）剪。"""
        self.num_activations = int(num_activations)

    def on_prepare(self) -> None:
        self.set_state(0)
        self.buff_counter = 0.0
        self.affected_item = self.get_first_affected_item()
        self.connect_to_character_buffs("on_buffs_changed")

    def on_buffs_changed(self, amount, event) -> None:
        remaining_uses = self.max_uses - self.num_activations
        if remaining_uses == 0:
            return
        if amount <= 0:
            return
        num_proccs = 0
        self.buff_counter += amount
        while self.buff_counter > self.buffs_needed:
            num_proccs += 1
            self.buff_counter -= self.buffs_needed
        num_proccs = min(remaining_uses, num_proccs)
        if num_proccs <= 0:
            return
        target = self.affected_item
        if target is not None:
            # BismuthCube.gd:36-41（get 默认 self → 首次视为未登记）
            if self.ctx.cube_advanced.get(id(target), self) is self:
                self.mark_advanced(target)
                target.advance_cooldown_seconds(self.cd_advance * num_proccs)
            else:
                target.advance_cooldown_seconds(
                    self.cd_advance * num_proccs * self.penalty_factor)
        self.give_random_buffs(num_proccs, event)
        self.set_state(self.num_activations + num_proccs)
        self.mini_activate()


@register
class PlasticCubeItem(CubeFamilyItem):
    """Plastic Cube（Exclusive/PlasticCube.gd，Accessory Unique cd=8，
    gateItem=Hypercube）：cd 周期 deactivateCooldown → 受影响物首次登记
    advanceCooldownPercent(cdAdvance=75)（他物已登记 → ×penaltyFactor）
    →giveSpikes(p2=10)→onAfterEffectFinished（停表+消费）。"""

    NAME = "Plastic Cube"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_item = self.get_first_affected_item()

    def do_cooldown_effect(self) -> None:
        self.deactivate_cooldown()
        target = self.get_first_affected_item()
        if target is not None:
            if self.is_advanced(target):
                target.advance_cooldown_percent(
                    self.cd_advance * self.penalty_factor)
            else:
                self.mark_advanced(target)
                target.advance_cooldown_percent(self.cd_advance)
        self.give_spikes(int(self.get_p_m("spikes")))
        self.on_after_effect_finished()


@register
class ChromeCubeItem(CubeFamilyItem):
    """Chrome Cube（Exclusive/ChromeCube.gd，Accessory Unique，
    gateItem=Hypercube）：onPrepare hasActivated=false+affectedItem 缓存+
    连对手 character_damaged；onDamaged：未消耗 ∧ 对手相对血量 <
    healtht/100−0.0001(0.5) → 标记+advanceAffectedItem（Cube.gd 秒语义
    cdAdvance=2）+对手 reduceHealingEfficiency(p3 healreduction=35/100)+
    consume。"""

    NAME = "Chrome Cube"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False
        self.health_threshold = self.get_p_m("healtht") / 100.0 - 0.0001

    def on_prepare(self) -> None:
        self.has_activated = False
        self.affected_item = self.get_first_affected_item()
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, _event) -> None:
        if self.has_activated:
            return
        if self.opponent().get_relative_health() < self.health_threshold:
            self.has_activated = True
            self.advance_affected_item()
            self.opponent().reduce_healing_efficiency(
                self.get_p_m("healreduction") / 100.0)
            self.consume()


@register
class GoldCubeItem(CubeFamilyItem):
    """Gold Cube（Exclusive/GoldCube.gd，Accessory Unique，gateItem=
    Hypercube）：同上但监听**己方** character_damaged；命中
    heal(p3 heal=30 + p4 heal_regen=4×己方 Regeneration)+consume。"""

    NAME = "Gold Cube"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False
        self.health_threshold = self.get_p_m("healtht") / 100.0 - 0.0001

    def on_prepare(self) -> None:
        self.has_activated = False
        self.affected_item = self.get_first_affected_item()
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_damaged(self, _damage, _event) -> None:
        if self.has_activated:
            return
        if self.character().get_relative_health() < self.health_threshold:
            self.has_activated = True
            self.advance_affected_item()
            self.heal(self.get_p_m("heal")
                      + self.get_p_m("heal_regen")
                      * self.character().get_regeneration())
            self.consume()


@register
class GoldArmorItem(ItemBase):
    """Gold Armor（Exclusive/GoldArmor.gd，Armor Godly cd=4.2）：
    canAffect=Holy；onPrepare 全 inventory Weapon reduceSpeed(p5 speed=50/100
    =0.5)；onCombatStart giveRegeneration(p2 regen=3×受影响数)+
    giveBlock(block=120)+activate；cd：cleanseRandomDebuffs(p3=5)，若
    净化后 debuff 全清 → giveBlock(p4 block=25)；activate。商店面
    （onShopEntered giveGold(p1=3)）已由 GoldArmorShopHook 接线。"""

    NAME = "Gold Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        speed_malus = self.get_p_m("speed") / 100.0
        for item in self.character().items:
            if item.is_weapon():   # hasType(Type.Weapon)（CSV 三段主类型词）
                item.reduce_speed(speed_malus)

    def on_combat_start(self) -> None:
        self.give_regeneration(self.get_num_affected_items()
                               * int(self.get_p_m("regen")))
        self.give_block()
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.cleanse_random_debuffs(int(self.get_p_m("cleanse")))
        if self.character().get_debuff_stacks() == 0:
            self.give_block(self.get_p_m("block"))
        self.activate()


@register
class ObsidianDragonItem(Weapon):
    """Obsidian Dragon（Exclusive/ObsidianDragon.gd extends Weapon，Ranged
    Weapon Godly cd=2.1 dam11-16 acc90）：canAffect=canBeEmpowered；
    onPrepare affectedWeapon=getFirstAffectedItem()+heatCounter=0+连己方
    character_heat_changed；onHeatChanged(amount>0)：heatCounter+=amount；
    proccs=heatCounter/heatNeeded(p1=5)；>0 → 余数回写+addBonusDamage
    (p2 dambonus=2×proccs)+affectedWeapon.addCritTokens(proccs)。"""

    NAME = "Obsidian Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.heat_counter = 0
        self.affected_weapon: ItemBase | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        self.affected_weapon = self.get_first_affected_item()
        self.heat_counter = 0
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")

    def on_heat_changed(self, amount, _event) -> None:
        if amount <= 0:
            return
        heat_needed = int(self.get_p(0))
        self.heat_counter += int(amount)
        proccs = self.heat_counter // heat_needed
        if proccs > 0:
            self.heat_counter %= heat_needed
            self.add_bonus_damage(int(self.get_p(1)) * proccs)
            if self.affected_weapon is not None:
                self.affected_weapon.add_crit_tokens(proccs)


@register
class MrsStrugglesItem(ItemBase):
    """Mrs Struggles（Exclusive/MrsStruggles.gd，Accessory Legendary，
    gateItem=Mr Struggles）：canAffect=Dark；onPrepare addSpeed(受影响数×
    p1 bonusspeed=10/100)；cd：对对手 7 buff 逐型 loseStacks(1)；activate。
    gate 链=Mr Struggles getGatedDescriptor plushies（shop.py GateRule
    pick=Mrs Struggles/Miss Fortune，S5.186 已接线）。"""

    NAME = "Mrs Struggles"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items() * self.get_p(0) / 100.0)

    def do_cooldown_effect(self) -> None:
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.opponent().lose_stacks(buff, 1, self)
        self.activate()


@register
class AngelCrystalItem(ItemBase):
    """Angel Crystal（Exclusive/AngelCrystal.gd，Accessory Unique cd=3.4）：
    canAffect=Holy；onPrepare 连己方 character_regeneration_changed；
    onCombatStart giveRegeneration(p1 regen=3 + p2 regen_holy=2×受影响数)+
    activate；cd giveEmpower(p3=3 + p4 empower_holy=1×受影响数)+
    onAfterEffectFinished；onRegenChanged(amount>0)：giveMaxHealth(p5
    maxhealth=4×amount)+miniActivate。"""

    NAME = "Angel Crystal"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "on_regen_changed")

    def on_combat_start(self) -> None:
        self.give_regeneration(int(self.get_p_m("regen"))
                               + int(self.get_p_m("regen_holy"))
                               * self.get_num_affected_items())
        self.activate()

    def do_cooldown_effect(self) -> None:
        self.give_empower(int(self.get_p_m("empower"))
                          + int(self.get_p_m("empower_holy"))
                          * self.get_num_affected_items())
        self.on_after_effect_finished()

    def on_regen_changed(self, amount, event) -> None:
        if amount > 0:
            self.give_max_health(self.get_p_m("maxhealth") * amount, event)
            self.mini_activate()


@register
class VampiricCollarItem(RangerCollarItem):
    """Vampiric Collar（Exclusive/VampiricCollar.gd extends RangerCollar，
    Accessory Legendary）：canAffect=canDamage；onPrepare 受影响非空 → 连
    己方 character_vampirism_changed + 对手 character_attacked；
    onVampirismChanged：逐受影响物 changeCritChancePercent(amount×
    chance crit=4)；onOpponentAttacked：伤害>0 ∧ damageSource
    .canApplyLifesteal() ∧ origin ∈ 受影响物 → factor=p1/100=0.03×
    己方 Lucky，封顶 maxLifesteal(p2 max=50/100=0.5) → heal(max(1,
    damage×factor))。Acorn Ace 耐力减免链在基类 prepare。"""

    NAME = "Vampiric Collar"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.max_lifesteal = self.get_p_m("max") / 100.0

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_prepare(self) -> None:
        if self.get_affected_items():
            self.connect_for_combat(self.character(),
                                    "character_vampirism_changed",
                                    "on_vampirism_changed")
            self.connect_for_combat(self.opponent(), "character_attacked",
                                    "on_opponent_attacked")

    def on_vampirism_changed(self, amount, _event) -> None:
        change = amount * self.get_chance()
        for item in self.get_affected_items():
            item.change_crit_chance_percent(change)

    def on_opponent_attacked(self, damage_res) -> None:
        if damage_res.damage <= 0:
            return
        source = damage_res.damage_source
        if source is None or not source.can_apply_lifesteal():
            return
        affected = self.get_affected_items()
        if not any(source.origin is item for item in affected):
            return
        factor = (self.get_p_m("lifesteal") / 100.0
                  * self.character().get_lucky())
        if factor > 0:
            factor = min(factor, self.max_lifesteal)
            self.heal(max(1, damage_res.damage * factor), damage_res.event)


@register
class CouragePuppyItem(ItemBase):
    """Courage Puppy（Exclusive/CouragePuppy.gd 全 23 行 extends Item，
    Melee Weapon Pet/Nature/Effect Legendary cd=3.5，gateItem=Wolf Emblem）：
    _ready 自建 damageSource；canAffect=Pet；onPreCombatStart
    addBonusDamage(p1 2×受影响宠物数)；cd 周期 dealDamage()+
    activate(res)。"""

    NAME = "Courage Puppy"

    def _make_damage_source(self) -> None:
        """CouragePuppy._ready（CouragePuppy.gd:17-18）：
        damageSource=DamageSource.new().setItem(self)（非 Weapon 类自建）。"""
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Pet")

    def on_pre_combat_start(self) -> None:
        self.add_bonus_damage(int(self.get_p(0))
                              * self.get_num_affected_items())

    def do_cooldown_effect(self) -> None:
        res = self.deal_damage()
        self.activate(res)


@register
class ArmoredCouragePuppyItem(CouragePuppyItem):
    """Armored Courage Puppy（Exclusive/ArmoredCouragePuppy.gd extends
    CouragePuppy，Melee Weapon Godly cd=3.0）：父类面=canAffect=Pet +
    onPreCombatStart addBonusDamage(p1=2×受影响数) + cd dealDamage→
    activate(res)；本件覆写 _ready：damageSource.unsetFlag(CanTriggerItems)
    + unsetFlag(CanTriggerSpikes)（装甲狗不吃物品触发/尖刺）。"""

    NAME = "Armored Courage Puppy"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.damage_source.unset_flag(DamageSource.Flags["CanTriggerItems"])
        self.damage_source.unset_flag(DamageSource.Flags["CanTriggerSpikes"])


@register
class MissFortuneItem(ItemBase):
    """Miss Fortune（Exclusive/MissFortune.gd，Accessory Epic cd=2.1，
    gateItem=Mr Struggles）：cd：己方 Lucky≥p1 luck=1 → useLucky(1) →
    giveMostBuffs(p2 buffs=3, event)；activate。"""

    NAME = "Miss Fortune"

    def do_cooldown_effect(self) -> None:
        luck_needed = int(self.get_p_m("luck"))
        if self.character().get_lucky() >= luck_needed:
            event = self.use_lucky(luck_needed)
            self.give_most_buffs(int(self.get_p_m("buffs")), event)
        self.activate()


@register
class VampiricPotionItem(PotionFamilyItem):
    """Vampiric Potion（Exclusive/VampiricPotion.gd extends Potion，
    Potion Legendary）：onPrepare 连双方 character_damaged；
    onPlayerDamaged：瓶未空 ∧ 己方相对血量<p1 healtht(80/100) ∧ 对手同样
    低于阈值 → consumePotion()；onTriggerPotion：stealLife(p3 dam=15,
    p4 lifesteal=100/100) + giveVampirism(p2 vampirism=3, event)。"""

    NAME = "Vampiric Potion"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.health_threshold = self.get_p(0) / 100.0

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_player_damaged")
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "on_player_damaged")

    def on_player_damaged(self, _health_change, _event) -> None:
        if self.is_empty():
            return
        if self.character().get_relative_health() < self.health_threshold:
            if (self.opponent().get_relative_health()
                    < self.health_threshold):
                self.consume_potion()

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.steal_life(int(self.get_p_m("dam")),
                        self.get_p_m("lifesteal") / 100.0, trigger_event)
        self.give_vampirism(int(self.get_p_m("vampirism")), trigger_event)


@register
class HypercubeItem(ItemBase):
    """Hypercube（Exclusive/Hypercube.gd，Accessory Unique，
    shop=Engineer>Materials Scientist）：_ready 连 dropped 信号；
    onDropped：wasAddedToInventory(dropRes) ∨ AddedToStorageBox →
    replaceWithCubes：4 Cube（ItemBook.hyperCubes 顺序=Chrome/Gold/
    Plastic/Bismuth）棋盘路径占原 occupiedCells 原位（addItemByTopLeft），
    storage 路径全入 STORAGEBOX；faceDirection 复制（v0 无朝向状态=等价）。
    棋子替换在 run_engine._identify_after_drop（落物链，S5.205 同构）。"""

    NAME = "Hypercube"


# ============================================================================
# S5.213 B6：技能档（13 种 vanilla 直译；源码 Items/Exclusive/*.gd）
# 商店面（onItemRoll 权重 / onSaleRoll / onBought 计数）由 SHOP_HOOKS /
# ON_BOUGHT_COUNTERS 承载（S5.176-S5.186 基建），本节补战斗/整局面。
# ============================================================================

# ItemBook.gd:1052 bagtacularDescriptor（4 背包类物品读取 Bagtacular 描述符参数面）
BAGTACULAR = "Bagtacular"
BAGTACULAR_BAGS: frozenset[str] = frozenset(
    ("Fanny Pack", "Stamina Sack", "Potion Belt", "Protective Purse"))
LAMPS: frozenset[str] = frozenset(("Oil Lamp", "Djinn Lamp"))
SUN_SHIELD = "Sun Shield"
SUN_ARMOR = "Sun Armor"


def _is_bagtacular_in_inventory(item: ItemBase) -> bool:
    """isTypeInInventory(ItemBook.bagtacularDescriptor)（Item.gd:5790-5794
    + ItemBook.gd:326-335）：己方库存含 Bagtacular。sim 库存=棋盘装配集
    character().items（storage 面不在战斗装配）。"""
    return any(i.get_name() == BAGTACULAR for i in item.character().items)


def _bagtacular_param(name: str) -> float:
    """Bagtacular 描述符参数（ItemBook.bagtacularDescriptor.getP(name)）：
    4 背包类物品附加增益面读 descriptors，与实例无关。"""
    return item_spec(BAGTACULAR).desc_named.get(name, 0.0)


@register
class BuyTheHolyLightItem(ItemBase):
    """Buy the Holy Light（Exclusive/BuytheHolyLight.gd，Skill 无 cd）：
    canAffect=（Holy ∧ hasCooldown）∨ lamp（Oil/Djinn Lamp）；onPrepare
    受影响物逐件 addSpeed(holySpeed p1 40/100)；灯动态 Holy 登记
    （onItemInstantiated/onAddToInventory_deferred：库存全部灯 addDynamicType
    (Holy,self)，onRemoveFromInventory 对称撤出）。商店面 onItemRoll
    Holy/灯 ×1.3 与 onSaleRoll +p2 20 sales 由 SHOP_HOOKS 覆盖。"""

    NAME = "Buy the Holy Light"

    @staticmethod
    def _is_lamp(item: ItemBase) -> bool:
        return item.get_name() in LAMPS

    def can_affect(self, item: ItemBase) -> bool:
        return ((item.has_item_type("Holy") and item.has_cooldown())
                or self._is_lamp(item))

    def can_affect_global(self, item: ItemBase) -> bool:
        return self._is_lamp(item)

    def prepare(self) -> None:
        # onAddToInventory_deferred（:39-50）：库存全部灯登记动态 Holy
        for item in self.character().items:
            if self._is_lamp(item):
                item.add_dynamic_type("Holy", self)
        super().prepare()

    def on_affected_item_added(self, item: ItemBase, color: int = 0) -> None:
        # onItemInstantiated（:17-21）：放置期命中灯亦登记（装配回调早于
        # 各物 prepare，保证其它物品 canAffect(Holy) 查询可见）
        if color == 0 and self._is_lamp(item):
            item.add_dynamic_type("Holy", self)

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.add_speed(self.get_p_m("speed") / 100.0)


@register
class TimeMeltingItem(ItemBase):
    """Time Melting（Exclusive/TimeMelting.gd，Skill 无 cd）：canAffect=
    hasInventoryDuration（Item.gd:5675-5676=descriptor.hasParam("dur")）；
    onPrepare 受影响物逐件 modifyParam("dur", bonusdur p2 55/100)；
    onCombatStart giveHeat(heat p1 5)+activate；getTriggerPriority=
    Priority.High+100（Item.gd:69-76 High=1000）。"""

    NAME = "Time Melting"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_inventory_duration()

    def on_prepare(self) -> None:
        bonus = self.get_p_m("bonusdur") / 100.0
        for item in self.get_affected_items():
            item.modify_param("dur", bonus)

    def on_combat_start(self) -> None:
        self.give_heat(int(self.get_p_m("heat")))
        self.activate()

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 100


@register
class FullBodyProtectionItem(ItemBase):
    """Full Body Protection（Exclusive/FullBodyProtection.gd，Skill cd=4）：
    active=库存 Armor/Helmet/Shoes 各恰好 1（checkItems，:23-40）；
    canAffect=canBlock；onPrepare 受影响物 giveBuffPower(Block, p2 35/100)；
    active 时连己方 pre_take_damage → preTakeDamage：攻击/效果伤害源
    applyDamageReduction(damreduction p1 8)；周期 doCooldownEffect
    giveBlock()（descriptor block=10）+activate。"""

    NAME = "Full Body Protection"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.active = False

    def prepare(self) -> None:
        # checkItems（onItemAdded/onItemRemoved 在战斗装配下等价：库存静态）
        num_armor = num_helmets = num_shoes = 0
        for item in self.character().items:
            if item.has_item_type("Armor"):
                num_armor += 1
            elif item.has_item_type("Helmet"):
                num_helmets += 1
            elif item.has_item_type("Shoes"):
                num_shoes += 1
        self.active = num_armor == 1 and num_helmets == 1 and num_shoes == 1
        super().prepare()

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block,
                                 self.get_p_m("block") / 100.0)
        if self.active:
            self.connect_for_combat(self.character(), "pre_take_damage",
                                    "pre_take_damage")

    def pre_take_damage(self, damage_res) -> None:
        if damage_res.damage_source.is_attack_or_effect():
            damage_res.apply_damage_reduction(
                self.get_p_m("damreduction"), self)

    def do_cooldown_effect(self) -> None:
        self.give_block()
        self.activate()


@register
class HogusBogusItem(ItemBase):
    """Hogus Bogus（Exclusive/HogusBogus.gd，Skill cd=3,6,9 三段）：
    trigger 覆写先 setState(phase+1)（onStateChanged 重设 baseCooldownOverride=
    段差 cd）；phase1 耐力→buff（step=1/buffs p2 3；numProccs=floor(cur/step)；
    staminaToUse=min(cur,numProccs*step,maxStaminaUsed p1 6)；useStamina →
    giveRandomBuffs(round(staminaToUse*buffs))）；phase2 item.stun(dur_stun p3 1)
    +character().stun(dur_self_stun p4 0.8)；phase3 heal(对手当前血×heal p5
    40/100)+onAfterEffectFinished（一次性）。canUseStamina 恒 true（:16-17）。"""

    NAME = "Hogus Bogus"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.phase = 0

    def on_prepare(self) -> None:
        self.phase = 0

    def trigger(self) -> None:
        self.set_state(self.phase + 1)
        super().trigger()

    def on_state_changed(self, new_phase) -> None:
        self.phase = new_phase
        if self.phase == 0:
            self.base_cooldown_override = self.get_base_cooldown_index(0)
        elif self.phase < 3:
            self.base_cooldown_override = (
                self.get_base_cooldown_index(self.phase)
                - self.get_base_cooldown_index(self.phase - 1))

    def can_use_stamina(self) -> bool:
        return True

    def do_cooldown_effect(self) -> None:
        buffs_per_stamina = self.get_p_m("buffs")
        if self.phase == 1:
            cur_stamina = self.character().get_current_stamina()
            step = 1.0 / buffs_per_stamina
            if cur_stamina >= step:
                num_proccs = math.floor(cur_stamina / step)
                stamina_to_use = min(
                    cur_stamina,
                    min(num_proccs * step, self.get_p_m("stamina")))
                self.use_stamina(stamina_to_use)
                self.give_random_buffs(int(gd_round(
                    stamina_to_use * buffs_per_stamina)))
            self.activate()
        elif self.phase == 2:
            self.stun(self.get_p_m("dur_stun"))
            self.character().stun(self.get_p_m("dur_self_stun"), self)
            self.activate()
        else:
            cur_health = self.opponent().get_current_health()
            self.heal(cur_health * self.get_p_m("heal") / 100.0)
            self.on_after_effect_finished()


@register
class BagtacularItem(ItemBase):
    """Bagtacular（Exclusive/Bagtacular.gd，Skill 无 cd）：自身无战斗效果
    ——canAffect_global=受影响 4 背包类物品（affectedBagDescriptors：Fanny Pack /
    Stamina Sack / Potion Belt / Protective Purse，:3-8）；效果由 4 背包类物品侧
    读取 Bagtacular 描述符参数实现（FannyPack.gd:8-9 / StaminaSack.gd:14-16 /
    PotionBelt.gd:28-30 / ProtectivePurse.gd:5-7）。"""

    NAME = BAGTACULAR

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.get_name() in BAGTACULAR_BAGS


@register
class HardwoodItem(ItemBase):
    """Hardwood（Exclusive/Hardwood.gd，Skill 无 cd）：canAffect=Common
    rarity；onPrepare 受影响物计数 + 近战武器 addBonusDamageFactor
    (commonDam p1 165/100)；onCombatStart numCommons>0 → giveBlock(block 22
    ×numCommons)+activate。onItemsCounted/onItemRoll 权重 ×1.5 商店面由
    SHOP_HOOKS（no_common_melee）覆盖。"""

    NAME = "Hardwood"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.num_commons = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_rarity() == "Common"

    @staticmethod
    def _is_melee_weapon(item: ItemBase) -> bool:
        """isMeleeWeapon（ItemDescriptor.gd:311-312）：Melee ∧ isWeapon。"""
        return (item.can_be_empowered() and item.has_type("Melee")
                and item.is_weapon())

    def on_prepare(self) -> None:
        self.num_commons = 0
        for item in self.get_affected_items():
            self.num_commons += 1
            if self._is_melee_weapon(item):
                item.add_bonus_damage_factor(self.get_p_m("dam") / 100.0)

    def on_combat_start(self) -> None:
        if self.num_commons > 0:
            self.give_block(self.get_block() * self.num_commons)
        self.activate()


@register
class SolarisItem(ItemBase):
    """Solaris（Exclusive/Solaris.gd，Skill 无 cd）：canAffect=Sun Shield ∨
    Sun Armor；onPrepare `inventory.changeBuffAmplification_allItems(Heat,
    getChance2()=20)`（Inventory.gd:1064-1068）→ 受影响 Sun Shield 连
    "blocked"→onShieldBlocked（rollChance → giveHeat(p1 1)+activate）、
    Sun Armor 连 "used_heat"→onArmorUsedHeat（giveBlock(block 16,true,event)
    +miniActivate）——**used_heat 消费端闭合**（SunArmor.gd:33 生产端）。
    onBought boosted/onItemRoll 权重由 ON_BOUGHT_COUNTERS/SHOP_HOOKS 覆盖。"""

    NAME = "Solaris"

    def can_affect(self, item: ItemBase) -> bool:
        return item.get_name() in (SUN_SHIELD, SUN_ARMOR)

    def on_prepare(self) -> None:
        self.change_buff_amplification_all_items(EventType.Heat,
                                                 self.get_chance2())
        for item in self.get_affected_items():
            if item.get_name() == SUN_SHIELD:
                self.connect_for_combat(item, "blocked", "on_shield_blocked")
            else:
                self.connect_for_combat(item, "used_heat",
                                        "on_armor_used_heat")

    def on_armor_used_heat(self, event) -> None:
        self.give_block(self.get_block(), True, event)
        self.mini_activate()

    def on_shield_blocked(self, _blocked_damage_res) -> None:
        if self.roll_chance():
            self.give_heat(int(self.get_p_m("heat")))
            self.activate()


@register
class DarkRitualItem(ItemBase):
    """Dark Ritual（Exclusive/DarkRitual.gd，Skill cd=17）：canAffect=Dark；
    onPrepare 受影响 Dark 数×addSpeed(darkSpeed p3 35/100)；周期
    inflictRandomDebuffs(debuffs p1 20)+giveVampirism(vampirism p2 12)+
    onAfterEffectFinished（一次性）。onBought boosted/onItemRoll Corrupted
    Crystal 权重由 ON_BOUGHT_COUNTERS/SHOP_HOOKS 覆盖。"""

    NAME = "Dark Ritual"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        num_dark = self.get_num_affected_items()
        if num_dark > 0:
            self.add_speed(self.get_p_m("speed") / 100.0 * num_dark)

    def do_cooldown_effect(self) -> None:
        self.inflict_random_debuffs(int(self.get_p_m("debuffs")))
        self.give_vampirism(int(self.get_p_m("vampirism")))
        self.on_after_effect_finished()


@register
class PerpetuumMobileItem(ItemBase):
    """Perpetuum Mobile（Exclusive/PerpetuumMobile.gd，Skill cd=8）：
    canAffect=isClassItem(Engineer)；onPrepare connectToCharacterBuffs
    (onBuffChanged)+usedStacks 清零+连 character_used_stamina+
    addSpeed(speed p4 30/100×受影响数)；onCombatStart
    giveMaxStaminaTemporary(stamina p1 2,null,false)+activate；
    onBuffChanged 累计 used 量；周期按 refund_buffs p2 30% 逐型退层
    （gd_round）+giveStamina(staminaUsed×refund_stamina p3 30%)+activate。"""

    NAME = "Perpetuum Mobile"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.used_stacks: dict[int, float] = {}
        self.stamina_used = 0.0
        self.buff_refund = 0.0
        self.stamina_refund = 0.0

    def can_affect(self, item: ItemBase) -> bool:
        return item.is_class_item_of("Engineer")

    def on_prepare(self) -> None:
        self.buff_refund = self.get_p_m("refund_buffs") / 100.0
        self.stamina_refund = self.get_p_m("refund_stamina") / 100.0
        self.connect_to_character_buffs("on_buff_changed")
        self.used_stacks = {}
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.used_stacks[buff] = 0.0
        self.connect_for_combat(self.character(), "character_used_stamina",
                                "on_stamina_used")
        self.stamina_used = 0.0
        self.add_speed(self.get_p_m("speed") / 100.0
                       * self.get_num_affected_items())

    def on_combat_start(self) -> None:
        self.character().gain_max_stamina_temporary(
            self.get_p_m("stamina"), self, None, False)
        self.activate()

    def on_buff_changed(self, amount, event) -> None:
        if amount < 0 and event.get_param("used", False):
            used = -amount
            buff_type = event.type
            self.used_stacks[buff_type] += used

    def on_stamina_used(self, amount) -> None:
        self.stamina_used += amount

    def do_cooldown_effect(self) -> None:
        for buff_type in list(self.used_stacks):
            to_refund = int(gd_round(
                self.used_stacks[buff_type] * self.buff_refund))
            if to_refund > 0:
                self.used_stacks[buff_type] -= to_refund
                self.give_stacks(self.character(), buff_type, to_refund)
        self.give_stamina(self.stamina_used * self.stamina_refund)
        self.stamina_used = 0.0
        self.activate()


@register
class UltimaItem(ItemBase):
    """Ultima（Exclusive/Ultima.gd，Skill cd=10）：canAffect=Nature/Ice/
    Holy/Dark/Spell；onPrepare countTypes（Item.gd:6496-6505）→ Spell 数×
    addSpeed(speed p5 75/100)；周期按类型计数分别 giveLucky(Nature×luck p1 2)
    +giveSpikes(×spikes p2 2)/giveBlock(Ice×block 15)+inflictCold(×cold p3 2)/
    giveRegeneration(Holy×regen p4 3)/stealRandomBuff(Dark 数)→
    onAfterEffectFinished（一次性）。"""

    NAME = "Ultima"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.types_dict: dict[str, int] = {}

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Nature") or item.has_item_type("Ice")
                or item.has_item_type("Holy") or item.has_item_type("Dark")
                or item.has_item_type("Spell"))

    def on_prepare(self) -> None:
        self.types_dict = _count_types(self.get_affected_items())
        if self.types_dict.get("Spell", 0) > 0:
            self.add_speed(self.get_p_m("speed") / 100.0
                           * self.types_dict["Spell"])

    def do_cooldown_effect(self) -> None:
        counts = self.types_dict
        if counts.get("Nature", 0) > 0:
            self.give_lucky(counts["Nature"] * self.get_p_m("luck"))
            self.give_spikes(counts["Nature"] * self.get_p_m("spikes"))
        if counts.get("Ice", 0) > 0:
            self.give_block(counts["Ice"] * self.get_block())
            self.inflict_cold(counts["Ice"] * self.get_p_m("cold"))
        if counts.get("Holy", 0) > 0:
            self.give_regeneration(counts["Holy"] * self.get_p_m("regen"))
        if counts.get("Dark", 0) > 0:
            self.steal_random_buff(counts["Dark"])
        self.on_after_effect_finished()


@register
class DualWieldingItem(ItemBase):
    """Dual Wielding（Exclusive/DualWielding.gd，Skill 无 cd）：
    canAffect_global=isWeapon ∧ getBaseStaminaCost>0；active=库存恰 2 把
    （checkItems，:26-37）；onPrepare active → 库存武器（isWeapon ∧ 基础
    耐力>0）逐件 addSpeed(weaponSpeed p1 20/100)+changeStaminaFactor
    (−weaponStamina p2 30)。"""

    NAME = "Dual Wielding"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.active = False

    def can_affect_global(self, item: ItemBase) -> bool:
        return item.is_weapon() and item.get_base_stamina_cost() > 0

    def prepare(self) -> None:
        # checkItems（onItemAdded/onItemRemoved 在战斗装配下等价：库存静态）
        num_weapons = sum(1 for item in self.character().items
                          if self.can_affect_global(item))
        self.active = num_weapons == 2
        super().prepare()

    def on_prepare(self) -> None:
        if not self.active:
            return
        for item in self.character().items:
            if item.is_weapon() and item.get_base_stamina_cost() > 0:
                item.add_speed(self.get_p_m("speed") / 100.0)
                item.change_stamina_factor(-self.get_p_m("stamina"))


@register
class HeartOfTheCardsItem(ItemBase):
    """Heart of the Cards（Exclusive/HeartoftheCards.gd，Skill 无 cd）：
    onPrepare 连库存全部 Card 的 "activated"；onCardRevealed：
    giveRegeneration(regen p2 3,event) + 卡链位 chainPosition+1≥pos p3 3 时
    giveMana(mana p1 6,event) → activate。"""

    NAME = "Heart of the Cards"

    def on_prepare(self) -> None:
        for item in self.character().items:
            if item.has_item_type("Card"):
                self.connect_for_combat(item, "activated",
                                        "on_card_revealed")

    def on_card_revealed(self, event) -> None:
        card = event.origin
        self.give_regeneration(int(self.get_p_m("regen")), event)
        chain_position = int(self.get_p_m("pos"))
        if getattr(card, "chain_position", -1) + 1 >= chain_position:
            self.give_mana(int(self.get_p_m("mana")), event)
        self.activate()


@register
class DragonSetItem(ItemBase):
    """Dragon Set（Exclusive/DragonSet.gd，Skill cd=0.7）：onPrepare 连己方
    battle_rage_started/ended；三类龙装（Dragonscale Armor/Dragonskin Boots/
    Dragon Claws）全在库存 → 连对手 character_attacked→onOpponentDamaged：
    命中 ∧ canApplyLifesteal → heal(ceil(min(lifesteal p2 2/100×heat,
    max p3 30/100)×damage),event)。preCombatStart deactivateCooldown（仅
    battle rage 期间 activateCooldown 驱动周期 giveHeat(heat p1 1)+activate）。
    onItemRoll 三件权重 ×1.3 由 SHOP_HOOKS 覆盖。"""

    NAME = "Dragon Set"

    def _count_owned(self, name: str) -> int:
        return sum(1 for item in self.character().items
                   if item.get_name() == name)

    def on_prepare(self) -> None:
        ch = self.character()
        self.connect_for_combat(ch, "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(ch, "battle_rage_ended",
                                "on_battle_rage_ended")
        if (self._count_owned("Dragonscale Armor") > 0
                and self._count_owned("Dragonskin Boots") > 0
                and self._count_owned("Dragon Claws") > 0):
            self.connect_for_combat(self.opponent(), "character_attacked",
                                    "on_opponent_damaged")

    def pre_combat_start(self) -> None:
        super().pre_combat_start()
        self.deactivate_cooldown()

    def on_battle_rage_started(self, _event) -> None:
        self.activate_cooldown()

    def on_battle_rage_ended(self, _event) -> None:
        self.deactivate_cooldown()

    def do_cooldown_effect(self) -> None:
        self.give_heat(int(self.get_p_m("heat")))
        self.activate()

    def on_opponent_damaged(self, damage_res) -> None:
        if (damage_res.has_hit()
                and damage_res.damage_source.can_apply_lifesteal()):
            cur_lifesteal = min(
                self.get_p_m("lifesteal") / 100.0
                * self.character().get_heat(),
                self.get_p_m("max") / 100.0)
            self.heal(math.ceil(cur_lifesteal * damage_res.damage),
                      damage_res.event)


# ============================================================================
# S5.214b：RandomLoadoutBag 本体与价值池（vanilla Items/Exclusive/
# RandomLoadoutBag.gd 逐行直译；动态替换链在 run_engine 首店钩子执行）
# ============================================================================
@register
class RandomLoadoutBagItem(BagFamilyItem):
    """Random Loadout Bag（RandomLoadoutBag.gd extends Bag；CSV id=281
    Unique/Bag/shop=special/price 10/demo=no）。

    本体=纯容器 inert（战斗面同 Bag.gd 默认 canApplyEffect=false）；本局的
    动态替换链（首店 shopOpened：移除自身 → 主包/随机包/价值循环）由
    `run_engine.RunEngine._random_loadout_bag_chain` 承载——登记后
    REGISTRY 覆盖该物种（loadout=2 起始板静态面可装配 + 计数/审计同步）。"""

    NAME = "Random Loadout Bag"


# RandomLoadoutBag.gd:33-39 excludeNames
RL_BAG_EXCLUDE_NAMES: frozenset[str] = frozenset((
    "Acorn Collar", "Unstable Recombobulator", "Draconic Orb",
    "Stone Skin Potion", "Divine Potion"))
# RandomLoadoutBag.gd:25-31 bagRarityWeights（Godly 项存在但枚举迭代 0..3
# 不覆盖——`for rarity in Rarity.Godly` 只产出 Common..Legendary）
BAG_RARITY_WEIGHTS: dict[int, float] = {
    0: 2.0,    # Common
    1: 0.5,    # Rare
    2: 0.2,    # Epic
    3: 0.1,    # Legendary
}


def _gen_is_weapon(desc: GenDescriptor) -> bool:
    """ItemDescriptor.isWeapon 等价（types 含 Weapon；Melee/Ranged 主类型
    装载时展开为 Weapon+Melee/Ranged，见 ItemBook.gd:753-762）。"""
    if desc.types and desc.types[0] in ("Melee Weapon", "Ranged Weapon",
                                        "Weapon"):
        return True
    return "Weapon" in desc.types[1:]


def random_loadout_bag_table(class_name: str, *,
                             load_exclusive: bool = True
                             ) -> list[tuple[str, float]]:
    """RandomLoadoutBag.gd:91-96 bagBagWeights 构建（键序=vanilla 插入序）。

    `for rarity in Rarity.Godly`（枚举迭代=0..3）逐职业
    `ItemBook.bagsForRarity[rarity][curClass]` = addToShop 收集的已发布背包类物品
    （ItemBook.gd:1221-1226；shop=="" 入全部职业 / shop==职业名入本职业；
    shop=no/unique/special/> 不入）→ 每键权重=bagRarityWeights[rarity]。
    返回 [(identifier, weight), ...]。"""
    from layout.item_data_csv import row_by_name
    out: list[tuple[str, float]] = []
    for rarity in range(_RARITY_GODLY):        # Common..Legendary
        weight = BAG_RARITY_WEIGHTS.get(rarity)
        if weight is None:
            continue
        for desc in _gen_list():
            if not desc.is_bag or desc.rarity != rarity:
                continue
            row = row_by_name(desc.name)
            shop = ((row.get("shop") or "") if row is not None else "").strip()
            if shop not in ("", class_name):
                continue
            if not _is_released(desc, load_exclusive):
                continue
            out.append((desc.name, weight))
    return out


def random_loadout_value_pool(class_name: str, *,
                              load_exclusive: bool = True
                              ) -> list[GenDescriptor]:
    """RandomLoadoutBag.shopOpened 价值池（RandomLoadoutBag.gd:110-131）。

    include 面（强制入口，绕过下方条件）：ItemBook.gemsForRarity[Common]
    （gateItem=="Box of Riches" 的 Common 宝石，ItemBook.gd:1108-1110）+
    ItemBook.amulets（9 个已鉴定 amulet，ItemBook.gd:1008-1010）。
    普通条件：isAvailableFor(curClass)=classes&classBit ∧ rarity≤Godly ∧
    ¬isCraftedItem ∧ ¬isGatedItem ∧ ¬isBag ∧ ¬isTransient ∧
    ∉excludeNames ∧ ¬(isWeapon ∧ rarity≥Epic)。
    迭代序=ItemBook.items.values()=CSV 装载序；末置 ItemPool.addItem 的
    isReleased 过滤（ItemPool.gd:9-12）。"""
    class_bit = _CLASS_BIT.get(class_name, 0)
    include = {d.name for d in _gen_list()
               if d.is_gem and d.rarity == 0 and d.gate_item == "Box of Riches"}
    include.update(AMULET_NAMES)
    out: list[GenDescriptor] = []
    for desc in _gen_list():
        if desc.name not in include:
            if not (desc.classes & class_bit):
                continue
            if desc.rarity > _RARITY_GODLY:
                continue
            if desc.crafted or desc.gate_item or desc.is_bag or desc.transient:
                continue
            if desc.name in RL_BAG_EXCLUDE_NAMES:
                continue
            if _gen_is_weapon(desc) and desc.rarity >= 2:   # Epic=2
                continue
        if not _is_released(desc, load_exclusive):
            continue
        out.append(desc)
    return out


# ============================================================================
# S5.215 B 档 Item 批 2 第 1 组（零豁免补齐第 3 批；vanilla 逐件直译，
# 源码 825/work/decrypted_src_vanilla_1.1.9b/Items/，行号=实测）
# ============================================================================
@register
class MagicTorchItem(EarlyHitWeaponItem):
    """Magic Torch（MagicTorch.gd 全 20 行，Melee Weapon Magic/Fire
    Legendary cd=1.4）：canAffect=canBeEmpowered；onPreDealDamage_early
    命中 → tryUseMana(manaNeeded=p1=1) 成功 → 自身 addBonusDamage
    (damBonus=p2=1) + 受影响武器逐件 addBonusDamage(1)（早钩子=参与本击
    伤害链，战斗内永久累加）。csv：dam 3-6、acc=200、stamina=0.7、
    p1=1、p2=1、p3=1（未消费）。"""

    NAME = "Magic Torch"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        event = self.try_use_mana(int(self.get_p(0)), damage_res.event)
        if event is None:
            return
        dam_bonus = self.get_p(1)
        self.add_bonus_damage(dam_bonus)
        for item in self.get_affected_items():
            item.add_bonus_damage(dam_bonus)


@register
class BookofDarknessItem(ItemBase):
    """Book of Darkness（Exclusive/BookofDarkness.gd 全 25 行，Book
    Dark/Magic Legendary cd=2.6，Mage）：canAffect=Spell；onPrepare 受影响
    Spell 每件 +speed(p4=10/100)，Dark 翻倍；周期：当前 HP>p1(8) →
    loseHealth(8,self) 事件 → giveMana(p2=3,event)+inflictBlind(p3=1,
    event)；activate（HP 不足时只 activate）。"""

    NAME = "Book of Darkness"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Spell")

    def on_prepare(self) -> None:
        spell_speed = self.spec.desc_named.get("speed", 0.0) / 100.0
        speed = 0.0
        for item in self.get_affected_items():
            speed += spell_speed * 2 if item.has_item_type("Dark") \
                else spell_speed
        self.add_speed(speed)

    def do_cooldown_effect(self) -> None:
        health_needed = int(self.spec.desc_named.get("health", 0.0))
        if self.character().get_current_health() > health_needed:
            event = self.character().lose_health(health_needed, self)
            self.give_mana(int(self.spec.desc_named.get("mana", 0.0)), event)
            self.inflict_blind(int(self.spec.desc_named.get("blind", 0.0)),
                               event)
        self.activate()


@register
class HeroShieldItem(WoodenBucklerItem):
    """Hero Shield（Exclusive/HeroShield.gd 全 14 行 extends WoodenBuckler，
    Shield Rare；block=15→damblock）：canAffect=canBeEmpowered；
    onCombatStart 受影响武器逐件 addBonusDamage(flatDam=p3 2)+
    addBonusDamageFactor(damFactor=p4 15/100) → activate；挡格面继承
    WoodenBuckler（afterBlock 抽攻方耐力 p2=0.4 + activate）。"""

    NAME = "Hero Shield"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_combat_start(self) -> None:
        flat_dam = self.spec.desc_named.get("dam", 0.0)
        dam_factor = self.spec.desc_named.get("damfactor", 0.0) / 100.0
        for item in self.get_affected_items():
            item.add_bonus_damage(flat_dam)
            item.add_bonus_damage_factor(dam_factor)
        self.activate()


@register
class DoomCapItem(FoodFamilyItem):
    """Doom Cap（Exclusive/DoomCap.gd 全 9 行 extends Food，Food Dark
    Godly cd=3.1）：周期 inflictPoison(poison=p1 3)+
    opponent().reduceHealingEfficiency(healreduction=p2 10/100=0.1) →
    activate；Food 族面继承（canAffect=星格命中异型 Food + prepare 每个
    星格命中 Food +0.1 速）。"""

    NAME = "Doom Cap"

    def do_cooldown_effect(self) -> None:
        self.inflict_poison(self.spec.desc_named.get("poison", 0.0))
        self.opponent().reduce_healing_efficiency(
            self.spec.desc_named.get("healreduction", 0.0) / 100.0)
        self.activate()


@register
class SapphireWhelpItem(Weapon):
    """Sapphire Whelp（Exclusive/SapphireWhelp.gd 全 18 行 extends Weapon，
    Ranged Weapon Pet/Magic/Effect Godly cd=2.1，gateItem=Sapphire Egg）：
    _ready stackTypes=Game.getBuffs() erase Mana；onCombatStart
    giveMana(p1=6)+activate(null,false)；onPreDealDamage_early 命中 →
    tryUseMana(manat=p2=1) 成功 → giveBlock(getBlock()=block 10,true,event)
    + giveRandomBuffs(1,event,stackTypes)（不含 Mana 的 6 型随机 buff）。"""

    NAME = "Sapphire Whelp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.has_pre_deal_damage_early_effect = True
        self.stack_types = [t for t in range(EventType.Lucky,
                                              EventType.Heat + 1)
                            if t != EventType.Mana]

    def on_combat_start(self) -> None:
        self.give_mana(self.get_p(0))
        self.activate(None, False)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        event = self.try_use_mana(int(self.get_p(1)), damage_res.event)
        if event is None:
            return
        self.give_block(self.get_block(), True, event)
        self.give_random_buffs(1, event, self.stack_types)


@register
class StrongStoneSkinPotionItem(StoneSkinPotionItem):
    """Strong Stone Skin Potion（StrongStoneSkinPotion.gd 全 8 行 extends
    StoneSkinPotion，Potion Legendary）：onTriggerPotion 父类面
    （healthToBlock(healtht=p2 15, block=35)）+ giveStacksTemporary
    (character(),Spikes, spikes=p3 2, dur=p4 4, triggerEvent)。"""

    NAME = "Strong Stone Skin Potion"

    def on_trigger_potion(self, trigger_event=None) -> None:
        super().on_trigger_potion(trigger_event)
        self.give_stacks_temporary(
            self.character(), EventType.Spikes,
            int(self.spec.desc_named.get("spikes", 0.0)),
            self.get_p_m("dur"), trigger_event)


@register
class CupcakeStaffItem(Weapon):
    """Cupcake Staff（Exclusive/CupcakeStaff.gd 全 36 行 extends Weapon，
    Ranged Weapon Magic Legendary cd=1.8，tags=Staff）：onPrepare
    connectToCharacterBuffs("onBuffsChanged")；onPreDealDamage_early
    （无命中门控）mana≥manat(p1=3) → useMana(3)（返回 event）→
    giveMostBuffs(buffs=p2=4,event)；onBuffsChanged(amount)：本器
    changeVaryingDamage(amount×dam=p3 0.2)（buff 变动脉冲加攻）。"""

    NAME = "Cupcake Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        # has_method("onPreDealDamage_early")（Item.gd:500-502；
        # CupcakeStaff.gd:10）→ Enchanted Weapons canAffect 面。
        self.has_pre_deal_damage_early_effect = True

    def on_prepare(self) -> None:
        self.connect_to_character_buffs("on_buffs_changed")

    def on_pre_deal_damage_early(self, damage_res) -> None:
        mana_needed = int(self.spec.desc_named.get("manat", 0.0))
        if self.character().get_mana() >= mana_needed:
            event = self.use_mana(mana_needed)
            self.give_most_buffs(
                int(self.spec.desc_named.get("buffs", 0.0)), event)

    def on_buffs_changed(self, amount, _event) -> None:
        self.change_varying_damage(
            amount * self.spec.desc_named.get("dam", 0.0))


@register
class KingCrownItem(CrownItem):
    """King Crown（Exclusive/KingCrown.gd 全 16 行 extends Crown，Helmet
    Holy/Magic Godly cd=2.4）：prepare（覆写，末调父类）socket 宝石各
    changeGemPower(gempower=p1 50/100)；doCooldownEffect 覆写=character().
    changeBuffProtectStacks(1)+heal()（命名 heal=p2 8）+activate（父类
    cleanseBlind 面不执行）；继承 Crown 状态机（mana≥p3 10 + dur_invu
    p4 2.5 无敌一次/场）；getTriggerPriority=Priority.Normal+1。"""

    NAME = "King Crown"

    def prepare(self) -> None:
        gem_power = self.spec.desc_named.get("gempower", 0.0) / 100.0
        for gem in self.get_gems_no_null():
            gem.change_gem_power(gem_power)
        super().prepare()

    def do_cooldown_effect(self) -> None:
        self.character().change_buff_protect_stacks(1)
        self.heal()
        self.activate()

    def get_trigger_priority(self) -> int:
        return PRIORITY_NORMAL + 1


@register
class HeartofDarknessItem(ItemBase):
    """Heart of Darkness（HeartofDarkness.gd 全 43 行，Accessory Dark
    Godly cd=4）：canAffect=Dark；onPrepare setState(false)+连己方
    character_regeneration_changed+addSpeed(受影响数×darkspeed=p6 20/100)；
    周期 stealRandomBuff(buffsteal=p5 2, Game.getBuffs(), priority=
    Regeneration)+activate；onRegenChanged(amount>0 且未激活 且 regen≥
    regent=p1 7)：setState(true,true)+useRegeneration(7,event)+
    giveMaxHealth(maxhealth=p4 100,event)+giveEmpower(empower=p3 4,event)
    +opponent().reduceHealingEfficiency(healreduction=p2 40/100)（一次/场）；
    getTriggerPriority=Priority.High。商店期 onShopEntered 状态复位=
    onPrepare setState(false) 同效，sim 战斗实例按场重建故剪（记账）。"""

    NAME = "Heart of Darkness"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        self.set_state(False, True)
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "on_regen_changed")
        self.add_speed(self.get_num_affected_items()
                       * self.spec.desc_named.get("darkspeed", 0.0) / 100.0)

    def do_cooldown_effect(self) -> None:
        self.steal_random_buff(
            int(self.spec.desc_named.get("buffsteal", 0.0)), None,
            tuple(range(EventType.Lucky, EventType.Heat + 1)),
            EventType.Regeneration)
        self.activate()

    def on_regen_changed(self, amount, event) -> None:
        regen_needed = int(self.spec.desc_named.get("regent", 0.0))
        if (amount > 0 and not self.activated
                and self.character().get_regeneration() >= regen_needed):
            self.set_state(True, True)
            self.use_regeneration(regen_needed, event)
            self.give_max_health(self.get_p_m("maxhealth"), event)
            self.give_empower(int(self.spec.desc_named.get("empower", 0.0)),
                              event)
            self.opponent().reduce_healing_efficiency(
                self.spec.desc_named.get("healreduction", 0.0) / 100.0)

    def on_state_changed(self, filled) -> None:
        self.activated = bool(filled)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH


@register
class MoltenSpear2Item(EarlyHitWeaponItem):
    """Molten Spear2（Exclusive/MoltenSpear2.gd 全 43 行 extends Weapon，
    Melee Weapon Fire Legendary cd=1.5）：affectsEmpty=true（空受影响格
    计入 block 卸除）；canAffect=Fire；onPrepare totalBlockRemoval=
    blockremoval(p5 5)×(受影响 Fire 数+受影响空格数)；onPreDealDamage_early
    未命中且 selfHeat≥heatt(p1 2) → addBonusDamage(missdam=p2 3)+
    damageRes.hit=true+useHeat(2)（miss 转命中）；命中 → inflictBlind
    (blind=p3 1)+selfInflictBlind(blind_self=p4 1)；onPreDealDamage_late
    removeBlock(totalBlockRemoval)；getTypeMultiplicity(Fire)=fire(p6 7)
    （供他物 Fire 计数放大）。"""

    NAME = "Molten Spear2"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.total_block_removal = 0

    def affects_empty(self, color: int = 0) -> bool:
        return True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Fire")

    def on_prepare(self) -> None:
        block_removal = self.spec.desc_named.get("blockremoval", 0.0)
        self.total_block_removal = int(
            block_removal * (self.get_num_affected_type("Fire")
                             + self.get_num_empty_affected_cells()))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            heat_needed = int(self.spec.desc_named.get("heatt", 0.0))
            if self.character().get_heat() >= heat_needed:
                self.add_bonus_damage(
                    int(self.spec.desc_named.get("missdam", 0.0)))
                damage_res.hit = True
                self.use_heat(heat_needed)
        if damage_res.has_hit():
            self.inflict_blind(int(self.spec.desc_named.get("blind", 0.0)))
            self.self_inflict_blind(
                int(self.spec.desc_named.get("blind_self", 0.0)))

    def on_pre_deal_damage_late(self, damage_res) -> None:
        self.remove_block(self.total_block_removal)

    def get_type_multiplicity(self, type_name: str) -> int:
        if type_name == "Fire":
            return int(self.spec.desc_named.get("fire", 0.0))
        return super().get_type_multiplicity(type_name)


@register
class SunShieldItem(ShieldFamilyItem):
    """Sun Shield（Exclusive/SunShield.gd 全 41 行 extends Shield，Shield
    Holy/Fire Godly）：_ready damageSource=DamageSource.new().setItem(self)
    +unsetFlag(CanCrit)；canAffect=canBlock；onPrepare blockAcc=0+
    bonusDamagePerTick=0+逐受影响盾连 gave_block；canBlockDamageRes=
    triggerOnAttacked（近/远皆可挡）；afterBlock drainStamina(getP2()=
    p2 0.7,event)+activate；onItemGaveBlock(amount)：blockAcc+=amount，
    ticks=blockAcc//blockt(p3 12) → 余数回写+dealEffectDamage(ticks×(dam
    p4 4+bonusDamagePerTick))+miniActivate；addBonusDamageOnTick(dam) 公开
    入口（源码全库无调用方，保留供外部）。"""

    NAME = "Sun Shield"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.block_acc = 0
        self.bonus_damage_per_tick = 0

    def _make_damage_source(self) -> None:
        ds = DamageSource()
        ds.set_item(self)
        ds.unset_flag(DamageSource.Flags["CanCrit"])
        self.damage_source = ds

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_block()

    def can_block_damage_res(self, damage_res) -> bool:
        return damage_res.trigger_on_attacked()

    def on_prepare(self) -> None:
        super().on_prepare()
        self.block_acc = 0
        self.bonus_damage_per_tick = 0
        for item in self.get_affected_items():
            self.connect_for_combat(item, "gave_block", "on_item_gave_block")

    def after_block(self) -> None:
        self.drain_stamina(self.get_p(1), self.blocked_damage_res.event)
        self.activate()

    def on_item_gave_block(self, amount, event) -> None:
        self.block_acc += int(amount)
        block_per_tick = int(self.get_p(2))
        if block_per_tick <= 0:
            return
        ticks = self.block_acc // block_per_tick
        if ticks > 0:
            self.block_acc %= block_per_tick
            dam = ticks * (int(self.get_p(3)) + self.bonus_damage_per_tick)
            self.deal_effect_damage(dam, event)
            self.mini_activate()

    def add_bonus_damage_on_tick(self, dam) -> None:
        self.bonus_damage_per_tick += dam


# ============================================================================
# S5.215 B 档 Item 批 2 第 2 组（零豁免补齐第 3 批；vanilla 逐件直译）
# ============================================================================
@register
class MagicCollarItem(RangerCollarItem):
    """Magic Collar（Exclusive/MagicCollar.gd 全 17 行 extends RangerCollar，
    Accessory Magic/Nature Legendary，chance=7:mana）：canAffect=
    canBeEmpowered；onPrepare 逐受影响武器连 attacked；onWeaponAttacked
    （triggerOnHit）totalChance=getChance()×lucky → rollChance(totalChance)
    成功 → giveMana(mana=p1 3,event)+miniActivate。Acorn Ace 耐力减免链
    在基类 prepare。"""

    NAME = "Magic Collar"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "attacked", "on_weapon_attacked")

    def on_weapon_attacked(self, damage_res) -> None:
        if damage_res.trigger_on_hit():
            total_chance = self.get_chance() * self.character().get_lucky()
            if self.roll_chance(total_chance):
                self.give_mana(int(self.spec.desc_named.get("mana", 0.0)),
                               damage_res.event)
                self.mini_activate()


@register
class NullBladeItem(EarlyHitWeaponItem):
    """Null Blade（Exclusive/NullBlade.gd 全 42 行 extends Weapon，Melee
    Weapon Dark/Holy/Spell/Magic Godly cd=1.7）：onPreDealDamage_early
    命中：①lucky≥luckt(p1 1) → useLucky(1)+damageRes.damage+=dam(p2 2)
    +addBonusDamage(2)；②regen≥regent(p3 1) → useRegeneration(1)+
    removeRandomBuffs(buffs=p4 3)+对手 buff 层=0 时 addSpeed(speed=p5
    5/100)。distortion 显隐=表现面剪。"""

    NAME = "Null Blade"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        luck_needed = int(self.spec.desc_named.get("luckt", 0.0))
        if self.character().get_lucky() >= luck_needed:
            self.use_lucky(luck_needed)
            dam = int(self.spec.desc_named.get("dam", 0.0))
            damage_res.damage += dam
            self.add_bonus_damage(dam)
        regen_needed = int(self.spec.desc_named.get("regent", 0.0))
        if self.character().get_regeneration() >= regen_needed:
            self.use_regeneration(regen_needed)
            _remove_random_buffs(
                self, int(self.spec.desc_named.get("buffs", 0.0)))
            if self.opponent().get_buff_stacks() == 0:
                self.add_speed(
                    self.spec.desc_named.get("speed", 0.0) / 100.0)


@register
class PoisonShortbowItem(EarlyHitWeaponItem):
    """Poison Shortbow（Exclusive/PoisonShortbow.gd 全 15 行 extends
    Weapon，Ranged Weapon Nature Legendary cd=1.7，chance=70）：命中且
    rollChance(70) → 从 Game.getDebuffs()（Poison/Blind/Cold）随机挑 1 型：
    Poison → inflictPoison(poison=p1 2 +1)；否则 inflictPoison(2)+
    giveStacks(opponent(),挑中型,1)。"""

    NAME = "Poison Shortbow"

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not (damage_res.has_hit() and self.roll_chance()):
            return
        debuffs = list(range(EventType.Poison, EventType.Cold + 1))
        random_debuff = self.ctx.rng.pick_random_element(debuffs)
        poison = int(self.get_p(0))
        if random_debuff == EventType.Poison:
            self.inflict_poison(poison + 1)
        else:
            self.inflict_poison(poison)
            self.give_stacks(self.opponent(), random_debuff, 1)


@register
class EmeraldWhelpItem(Weapon):
    """Emerald Whelp（Exclusive/EmeraldWhelp.gd 全 9 行 extends Weapon，
    Ranged Weapon Pet/Effect Godly cd=2.1，gateItem=Emerald Egg）：
    onCombatStart giveLucky(p1=3)+activate(null,false)；
    onPreDealDamage_early 命中 → inflictPoison(p2=3)。"""

    NAME = "Emerald Whelp"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.has_pre_deal_damage_early_effect = True

    def on_combat_start(self) -> None:
        self.give_lucky(self.get_p(0))
        self.activate(None, False)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.inflict_poison(self.get_p(1))


@register
class MagiteccArmorItem(ItemBase):
    """Magitecc Armor（Exclusive/MagiteccArmor.gd 全 23 行，Armor
    Magic/Holy Godly cd=2.2，crafted 产物）：canAffect=Holy ∨ Magic；
    onPrepare addSpeed(受影响数×speed(p5 10/100))；onCombatStart
    giveBlock()（block=65）+activate；周期 mana≥manat(p3 4) → useMana(4)
    → cleanseRandomDebuffs(cleanse=p2 2,event)+giveBlock(block2=p4 30,
    true,event)+activate。"""

    NAME = "Magitecc Armor"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Holy") or item.has_item_type("Magic"))

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items()
                       * self.spec.desc_named.get("speed", 0.0) / 100.0)

    def on_combat_start(self) -> None:
        self.give_block()
        self.activate()

    def do_cooldown_effect(self) -> None:
        mana_needed = int(self.spec.desc_named.get("manat", 0.0))
        if self.character().get_mana() >= mana_needed:
            event = self.use_mana(mana_needed)
            self.cleanse_random_debuffs(
                int(self.spec.desc_named.get("cleanse", 0.0)), event)
            self.give_block(int(self.spec.desc_named.get("block", 0.0)),
                            True, event)
        self.activate()


@register
class ForestDragonItem(Weapon):
    """Forest Dragon（Exclusive/ForestDragon.gd 全 21 行 extends Weapon，
    Ranged Weapon Nature/Pet/Effect Godly cd=2.1，chance 无）：
    canAffect=Nature；onPrepare 连己方 character_regeneration_changed+
    addSpeed(speed p4 10/100×受影响数)；onRegenChanged(amount) →
    changeVaryingDamage(amount×dam p3 0.7)；onPreDealDamage_early 命中 →
    giveRegeneration(regen p1 1)+giveLucky(luck p2 1)。"""

    NAME = "Forest Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Nature")

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "on_regen_changed")
        self.add_speed(self.spec.desc_named.get("speed", 0.0) / 100.0
                       * self.get_num_affected_items())

    def on_regen_changed(self, amount, _event) -> None:
        self.change_varying_damage(
            amount * self.spec.desc_named.get("dam", 0.0))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_regeneration(
                int(self.spec.desc_named.get("regen", 0.0)))
            self.give_lucky(int(self.spec.desc_named.get("luck", 0.0)))


@register
class DoubleAxeItem(EarlyHitWeaponItem):
    """Double Axe（Exclusive/DoubleAxe.gd 全 19 行 extends Weapon，Melee
    Weapon Epic cd=1.8）：onPrepare enteredRage=false+连己方
    battle_rage_started；onBattleRageStarted → doCooldownEffect()（立即
    追加一击：Weapon.doCooldownEffect=耐力门控 attack）+enteredRage=true；
    onPreDealDamage_early 命中 → addBonusDamage(enteredRage? p2 3 : p1 2)。"""

    NAME = "Double Axe"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.entered_rage = False

    def on_prepare(self) -> None:
        self.entered_rage = False
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")

    def on_battle_rage_started(self, _event) -> None:
        self.do_cooldown_effect()
        self.entered_rage = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.add_bonus_damage(
                self.get_p(1) if self.entered_rage else self.get_p(0))


@register
class ArtifactStoneDeathItem(StoneItem):
    """Artifact Stone Death（Exclusive/ArtifactStoneDeath.gd 全 25 行
    extends Stone，Ranged Weapon Dark Unique cd=1.5，chance=8:crit）：
    canAffect=canDamage；onPrepare lastFatigueDam=0+连对手与
    Game.combatTimer 的 fatigue_damage_changed；onFatigueDamageChanged：
    fatigueDam=Game.fatigueDamageSource.minDamage+对手
    getBonusFatigueDamage() → diff（首事件=当前值）+受影响武器逐件
    changeCritChancePercent(getChance()×diff)；preHit 覆写 Stone 的卸格挡
    → inflictFatigueDamage()（对手疲劳增伤 +1 并立即结算一次疲劳伤害）；
    弹药面继承 Stone（1/场，Bag of Stones 可 9000）。"""

    NAME = "Artifact Stone Death"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.last_fatigue_dam = 0

    def on_prepare(self) -> None:
        self.last_fatigue_dam = 0
        self.connect_for_combat(self.opponent(), "fatigue_damage_changed",
                                "on_fatigue_damage_changed")
        self.connect_for_combat(self.ctx.combat_timer,
                                "fatigue_damage_changed",
                                "on_fatigue_damage_changed")

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_damage()

    def on_fatigue_damage_changed(self) -> None:
        fatigue_dam = (self.ctx.fatigue_damage_source.min_damage
                       + self.opponent().get_bonus_fatigue_damage())
        fatigue_diff = fatigue_dam - self.last_fatigue_dam
        self.last_fatigue_dam = fatigue_dam
        for item in self.get_affected_items():
            item.change_crit_chance_percent(
                self.get_chance() * fatigue_diff)

    def pre_hit(self) -> None:
        self.inflict_fatigue_damage()


@register
class MagicMirrorItem(ItemBase):
    """Magic Mirror（Exclusive/MagicMirror.gd 全 16 行，Spell Holy/Ice/
    Magic Godly cd=6，gateItem=Frozen Flame，class_override=Mage）：
    canAffect=Holy；onPrepare changeAllDebuffsReflectChance(getChance()
    (20)+受影响数×getChance2()(2))（Poison/Blind/Cold 三 debuff 反射率）；
    doCooldownEffect multiplyBuffsLimit(buffs p1 20/100=0.2, max p2 20)
    +onAfterEffectFinished()（停 cd+consume——一次性物品）。"""

    NAME = "Magic Mirror"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Holy")

    def on_prepare(self) -> None:
        total_chance = (self.get_chance()
                        + self.get_num_affected_items() * self.get_chance2())
        self.character().change_all_debuffs_reflect_chance(total_chance)

    def do_cooldown_effect(self) -> None:
        _multiply_buffs_limit(
            self, self.spec.desc_named.get("buffs", 0.0) / 100.0,
            int(self.spec.desc_named.get("max", 0.0)))
        self.on_after_effect_finished()


@register
class PrismaticSwordItem(EarlyHitWeaponItem):
    """Prismatic Sword（Exclusive/PrismaticSword.gd 全 46 行 extends
    Weapon，Melee Weapon Magic/Vampiric/Holy/Dark Godly cd=1.4）：
    canAffect=Vampiric∨Magic∨Holy∨Dark；onPrepare affectedTypes=
    countTypes(受影响物)，Magic>0 → addSpeed(Magic 数×speed p1 8/100)；
    onPreDealDamage_early 命中 → addBonusDamage(dam p3 0.3×Holy 数)+
    rollChance(getBaseChance2()(10)×Dark 数) → inflictRandomDebuffs
    (debuffs p4 4)；onPreDealDamage_late → heal(ceil(伤害×lifesteal p2 15
    /100×Vampiric 数))。"""

    NAME = "Prismatic Sword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.affected_types: dict[str, int] = {}

    def can_affect(self, item: ItemBase) -> bool:
        return (item.has_item_type("Vampiric") or item.has_item_type("Magic")
                or item.has_item_type("Holy") or item.has_item_type("Dark"))

    def on_prepare(self) -> None:
        self.affected_types = _count_types(self.get_affected_items())
        magic = self.affected_types.get("Magic", 0)
        if magic > 0:
            self.add_speed(magic
                           * self.spec.desc_named.get("speed", 0.0) / 100.0)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        holy = self.affected_types.get("Holy", 0)
        self.add_bonus_damage(
            self.spec.desc_named.get("dam", 0.0) * holy)
        dark = self.affected_types.get("Dark", 0)
        if self.roll_chance(self.get_base_chance2() * dark):
            self.inflict_random_debuffs(
                int(self.spec.desc_named.get("debuffs", 0.0)))

    def on_pre_deal_damage_late(self, damage_res) -> None:
        vampiric = self.affected_types.get("Vampiric", 0)
        self.heal(math.ceil(damage_res.damage
                            * self.get_p_m("lifesteal") / 100.0 * vampiric))


# ============================================================================
# S5.216 B 档 Item 批 3 第 1 组（零豁免补齐第 4 批；vanilla 逐件直译）
# 清单（cache 降序 top21 前 7）：Steel Dragon / Holy Collar / Thors Hammer /
#   Strong Demonic Flask / Spring Loader / Cap of Brilliance / Broccotree。
# 源码：Items/Exclusive/{SteelDragon,HolyCollar,ThorsHammer,StrongDemonicFlask,
#   SpringLoader,CapofBrilliance,Broccotree}.gd；父类语义（RangerCollar/
#   LeatherHelm/Food/Potion）见既有族模板；spec=ItemData_e.csv（f6 键控）。
# ============================================================================


@register
class SteelDragonItem(Weapon):
    """Steel Dragon（Exclusive/SteelDragon.gd:1-17，Ranged Weapon
    Dragon Pet Fire/Effect Godly，gate=Speak with Animals 宠物池）：
    canAffect=canBeEmpowered∨canBlock；onPrepare 对受影响物
    giveBuffPower(Block, blockfactor p3 40/100)；onPreCombatStart
    giveReflectStacks(reflect p1 8)；onCombatStart 受影响物
    addBonusDamage(dam p2 6)+activate(null,false)（Start of battle）。"""

    NAME = "Steel Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_be_empowered() or item.can_block()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block, self.get_p(2) / 100.0)

    def on_pre_combat_start(self) -> None:
        self.give_reflect_stacks(int(self.get_p(0)))

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.add_bonus_damage(self.get_p(1))
        self.activate(None, False)


@register
class HolyCollarItem(RangerCollarItem):
    """Holy Collar（Exclusive/HolyCollar.gd:1-22，extends RangerCollar，
    Accessory Holy/Nature Legendary，chance 22）：canAffect=canActivate；
    onPrepare 受影响物连己方 "activated"→onItemActivated（非空时另连
    lucky/regeneration 信号→onLuckyOrRegenChanged）；onLuckyOrRegenChanged
    逐受影响物 changeCritChancePercent(amount×chance2 1)；onItemActivated
    命中 rollChance(22) → giveLucky(luck p1 1)+giveRegeneration(regen p2 1)
    +miniActivate。Acorn Ace 耐力减免链在基类 prepare。"""

    NAME = "Holy Collar"

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        affected = self.get_affected_items()
        for item in affected:
            self.connect_for_combat(item, "activated", "on_item_activated")
        if affected:
            lucky_sig = self.character().buffs[EventType.Lucky].signal_name
            self.connect_for_combat(self.character(), lucky_sig,
                                    "_on_lucky_or_regen_changed")
            self.connect_for_combat(self.character(),
                                    "character_regeneration_changed",
                                    "_on_lucky_or_regen_changed")

    def _on_lucky_or_regen_changed(self, amount, _event) -> None:
        for item in self.get_affected_items():
            item.change_crit_chance_percent(amount * self.get_chance2())

    def on_item_activated(self, event=None) -> None:
        if self.roll_chance():
            self.give_lucky(self.get_p(0), event)
            self.give_regeneration(self.get_p(1), event)
            self.mini_activate()


@register
class ThorsHammerItem(Weapon):
    """Thors Hammer（Exclusive/ThorsHammer.gd:1-28，Melee Weapon Magic
    Epic cd=2，chance 50:stun）：_ready 自建 effectDmgSource（Type.Effect，
    固定 effectDmg p3 12）；onDealtDamage 命中 → rollChance(50) →
    stun(dur_stun p1 0.5)；mana≥manat p2 2 → useMana(2) →
    dealEffectDamage(12, event, effectDmgSource)+对手 giveStacksTemporary
    (Blind, blind p4 5, dur_blind p5 2)。"""

    NAME = "Thors Hammer"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        effect_dmg = int(self.get_p(2))
        self.effect_damage_source = DamageSource()
        self.effect_damage_source.init(self, DamageSource.Type["Effect"],
                                       effect_dmg, effect_dmg, 100.0)

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), damage_res.event)
        if self.character().get_mana() >= int(self.get_p(1)):
            event = self.use_mana(int(self.get_p(1)), damage_res.event)
            self.deal_effect_damage(int(self.get_p(2)), event,
                                    self.effect_damage_source)
            self.give_stacks_temporary(self.opponent(), EventType.Blind,
                                       self.get_p(3),
                                       self.get_p_m("dur_blind"), event)


@register
class StrongDemonicFlaskItem(PotionFamilyItem):
    """Strong Demonic Flask（Items/StrongDemonicFlask.gd:1-49，Potion
    Dark Godly）：onPrepare 连双方 character_damaged；己方相对血 <
    ownhpt p5 25/100-0.0001 / 对手相对血 < opphpt p1 50/100-0.0001 →
    drinkStrongDemonicFlask：drink（isFull=false）→ triggerPotion（对手
    reduceHealingEfficiency(healreduction p3 30/100)+ceil(对手 debuff 层
    ×dam p2 0.6) stealLife(lifesteal p6 100/100)+计时 dur p4 3 → 到期
    addHealingEfficiency 复位）→ 邻瓶 affected[0].triggerPotion(event)
    +miniActivate → activate。"""

    NAME = "Strong Demonic Flask"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._heal_reduce_handle: int | None = None

    def can_damage(self) -> bool:
        """canDamage 覆写（StrongDemonicFlask.gd:10-11）恒 true。"""
        return True

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_damaged",
                                "_on_player_damaged")
        self.connect_for_combat(self.opponent(), "character_damaged",
                                "_on_opponent_damaged")

    def _on_player_damaged(self, _health_change, event) -> None:
        if self.is_empty():
            return
        if (self.character().get_relative_health()
                < self.get_p(4) / 100.0 - 0.0001):
            self._drink(event)

    def _on_opponent_damaged(self, _health_change, event) -> None:
        if self.is_empty():
            return
        if (self.opponent().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            self._drink(event)

    def _drink(self, event) -> None:
        self.is_full = False
        self.trigger_potion(event)
        affected = self.get_affected_items()
        if affected:
            nxt = affected[0]
            trigger = getattr(nxt, "trigger_potion", None)
            if trigger is not None:
                trigger(event)
            nxt.mini_activate()
        self.activate()
        self.ctx.event_bus.emit_signal(self, "potion_emptied", [self])

    def on_trigger_potion(self, trigger_event=None) -> None:
        self.opponent().reduce_healing_efficiency(self.get_p(2) / 100.0)
        dam = math.ceil(self.opponent().get_debuff_stacks() * self.get_p(1))
        self.steal_life(dam, self.get_p_m("lifesteal") / 100.0,
                        trigger_event)
        self._heal_reduce_handle = self.ctx.register(
            self.get_p_m("dur"), self._healing_reduction_timeout)

    def _healing_reduction_timeout(self) -> None:
        self._heal_reduce_handle = None
        self.opponent().add_healing_efficiency(self.get_p(2) / 100.0)

    def on_combat_end(self) -> None:
        if self._heal_reduce_handle is not None:
            self.ctx.loop.cancel(self._heal_reduce_handle)
            self._heal_reduce_handle = None


@register
class SpringLoaderItem(ItemBase):
    """Spring Loader（Exclusive/SpringLoader.gd:1-27，Accessory Legendary
    cd=7.2）：canAffect=hasCooldown；onCombatStart 受影响物
    reduceSpeed(speed p1 10/100)；doCooldownEffect 一次性：
    deactivateCooldown → 受影响物 addSpeed(speed1+speed2 p2 35/100)
    + advanceCooldownSeconds(cdadvance p3 2) → onAfterEffectFinished()
    （停 cd+consume）。"""

    NAME = "Spring Loader"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p(0) / 100.0)

    def do_cooldown_effect(self) -> None:
        self.deactivate_cooldown()
        for item in self.get_affected_items():
            item.add_speed((self.get_p(0) + self.get_p(2)) / 100.0)
            item.advance_cooldown_seconds(self.get_p(1))
        self.on_after_effect_finished()


@register
class CapofBrillianceItem(LeatherHelmItem):
    """Cap of Brilliance（Exclusive/CapofBrilliance.gd:1-14，extends
    LeatherHelm，Helmet Magic Legendary，chance 20/chance2 15:mana）：
    canAffect=gainsStack(Mana)；onPrepare=父类（crit/stun 抵抗=chance）+
    受影响物 changeAmplificationChancePercent(Mana, chance2 15)；
    onCombatStart giveMana(mana p3 2) → 父类（activate）。"""

    NAME = "Cap of Brilliance"

    def can_affect(self, item: ItemBase) -> bool:
        return item.gains_stack("Mana")

    def on_prepare(self) -> None:
        super().on_prepare()
        for item in self.get_affected_items():
            item.change_amplification_chance_percent(EventType.Mana,
                                                     self.get_chance2())

    def on_combat_start(self) -> None:
        self.give_mana(self.get_p(2))
        super().on_combat_start()


@register
class BroccotreeItem(FoodFamilyItem):
    """Broccotree（Exclusive/Broccotree.gd:1-25，Food Nature Godly cd=6）：
    onPrepare staminaPerRegen=stamina p4 1×character.baseStaminaRegen/100
    + 连己方 regen 信号（amount>0 → giveStaminaRegeneration(amount×
    staminaPerRegen)）；cd 周期 giveLucky(luck p1 3) → lucky≥luckt p2 5 →
    giveRegeneration(regen p3 3)。"""

    NAME = "Broccotree"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.stamina_per_regen = 0.0

    def on_prepare(self) -> None:
        self.stamina_per_regen = (
            self.get_p(3) * self.character().base_stamina_regen / 100.0)
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "_on_regen_changed")

    def _on_regen_changed(self, amount, _event) -> None:
        if amount > 0:
            self.character().give_stamina_regeneration(
                amount * self.stamina_per_regen)

    def apply_periodic_effect(self) -> None:
        self.give_lucky(self.get_p(0))
        if self.character().get_lucky() >= int(self.get_p(1)):
            self.give_regeneration(self.get_p(2))


# ============================================================================
# S5.216 B 档 Item 批 3 第 2 组（零豁免补齐第 4 批；vanilla 逐件直译）
# 清单（8-14）：Pop / Staff of Unhealing / Death Lotus / Snowcake /
#   Arcane Boots / Darkest Lotus / Thorn Bow。
# 链：Pop=unique 供给；Darkest Lotus=Deck of Cards Godly 池 + crafted 基
#   （recipes：Darkest Lotus+2 Blueberries→Death Lotus）；Death Lotus=crafted
#   产物（PRODUCT_NAMES）；Thorn Bow=Bow 族（受影响武器 attacked 钩子）。
# ============================================================================


@register
class PopItem(Weapon):
    """Pop（Exclusive/Pop.gd:1-23，Ranged Weapon Pet Magic/Effect Unique
    cd=1.5，shop=unique）：onPrepare previousSpeedBonus=0 + 连己方
    character_mana_changed；onManaChanged：speed=min(maxSpeedBonus p2 60
    /100, speedPerMana p1 4/100×mana)，与上次差值非零则 addSpeed(差值)。"""

    NAME = "Pop"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.previous_speed_bonus = 0.0

    def on_prepare(self) -> None:
        self.previous_speed_bonus = 0.0
        self.connect_for_combat(self.character(), "character_mana_changed",
                                "_on_mana_changed")

    def _on_mana_changed(self, _amount, _event) -> None:
        speed = min(self.get_p(1) / 100.0,
                    self.get_p(0) / 100.0 * self.character().get_mana())
        if speed - self.previous_speed_bonus != 0:
            self.add_speed(speed - self.previous_speed_bonus)
            self.previous_speed_bonus = speed


@register
class StaffofUnhealingItem(ItemBase):
    """Staff of Unhealing（Items/StaffofUnhealing.gd:1-45，Weapon Magic/
    Dark Godly cd=2，staminaCost 1.3）：onPrepare setState(false)；cd：
    useStamina 门控 → mana≥manat p2 4 时：未激活则 setState(true)+
    giveUnhealing(1.0)；重启计时 dur_unhealing p4 2+useMana(4)+
    heal(heal p1 30,event)；无 mana 仅 heal(30)；计时到期 buffEnded：
    reduceUnhealing(1.0)+setState(false)；onShopEntered 复位表现面
    （sim 每场重建实例等价）。"""

    NAME = "Staff of Unhealing"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.unhealing_active = False
        self._unhealing_handle: int | None = None

    def on_prepare(self) -> None:
        self.set_state(False)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            heal_amount = self.get_p_m("heal")
            if self.character().get_mana() >= int(self.get_p(1)):
                if not self.unhealing_active:
                    self.set_state(True, True)
                    self.character().give_unhealing(1.0)
                if self._unhealing_handle is not None:
                    self.ctx.loop.cancel(self._unhealing_handle)
                self._unhealing_handle = self.ctx.register(
                    self.get_p_m("dur_unhealing"), self.buff_ended)
                event = self.use_mana(int(self.get_p(1)))
                self.heal(heal_amount, event)
            else:
                self.heal(heal_amount)
            self.activate()

    def buff_ended(self) -> None:
        self._unhealing_handle = None
        self.character().reduce_unhealing(1.0)
        self.set_state(False)

    def on_state_changed(self, active) -> None:
        self.unhealing_active = bool(active)

    def on_combat_end(self) -> None:
        if self._unhealing_handle is not None:
            self.ctx.loop.cancel(self._unhealing_handle)
            self._unhealing_handle = None


@register
class DeathLotusItem(ItemBase):
    """Death Lotus（Items/DeathLotus.gd:1-22，Spell Dark/Nature/Magic
    Godly cd=3；crafted：Darkest Lotus+2 Blueberries）：canAffect=Dark；
    onPrepare addSpeed(受影响数×speed p4 10/100)；cd：giveMana(mana p1 4)
    +卸对手 removeRandomBuffs(buffs p2 3)+lucky≥luckt p3 1 → useLucky(1)
    → giveStamina(stamina p5 1.5)。"""

    NAME = "Death Lotus"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Dark")

    def on_prepare(self) -> None:
        self.add_speed(self.get_num_affected_items()
                       * self.get_p(3) / 100.0)

    def do_cooldown_effect(self) -> None:
        self.give_mana(self.get_p(0))
        _remove_random_buffs(self, int(self.get_p(1)))
        if self.character().get_lucky() >= int(self.get_p(2)):
            event = self.use_lucky(int(self.get_p(2)))
            self.give_stamina(self.get_p(4), event)
        self.activate()


@register
class SnowcakeItem(FoodFamilyItem):
    """Snowcake（Exclusive/Snowcake.gd:1-17，Food Ice Unique cd=2.1）：
    _ready 自建 damageSource（setItem）；cd：inflictCold(cold p1 1) →
    对手 cold≥coldt p2 10 → character.changeEffectDamageFactor(damfactor
    p3 10/100)+dealEffectDamage(descriptor.minDam 10)。"""

    NAME = "Snowcake"

    def _make_damage_source(self) -> None:
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def apply_periodic_effect(self) -> None:
        self.inflict_cold(self.get_p(0))
        if self.opponent().get_cold() >= int(self.get_p(1)):
            self.character().change_effect_damage_factor(
                self.get_p(2) / 100.0)
            self.deal_effect_damage(self.spec.min_dam)


@register
class ArcaneBootsItem(ItemBase):
    """Arcane Boots（Exclusive/ArcaneBoots.gd:1-45，Shoes Magic Legendary
    block=30）：canAffect=hasCooldown；onPrepare hasActivated=false+连
    己方 character_damaged；onDamaged 一次性：相对血 < healtht p1 70/100
    -0.0001 ∧ mana≥manat p4 2 → useMana(2)+giveLucky(luck p2 3)+
    giveEmpower(empower p3 2)+giveBlock(block 30,true)+受影响物
    addSpeed(speed p5 30/100)+计时 dur_speed p6 3 → 到期受影响物
    reduceSpeed(0.30)；consume()；getTriggerPriority=High+2。"""

    NAME = "Arcane Boots"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_activated = False
        self._speed_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.has_activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "_on_damaged")

    def _on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(0) / 100.0 - 0.0001):
            if self.character().get_mana() >= int(self.get_p(3)):
                self.has_activated = True
                event2 = self.use_mana(int(self.get_p(3)))
                self.give_lucky(self.get_p(1), event2)
                self.give_empower(self.get_p(2), event2)
                self.give_block(self.get_block(), True, event2)
                for item in self.get_affected_items():
                    item.add_speed(self.get_p(4) / 100.0)
                self._speed_handle = self.ctx.register(
                    self.get_p_m("dur_speed"), self._speed_timeout)
                self.consume()

    def _speed_timeout(self) -> None:
        self._speed_handle = None
        for item in self.get_affected_items():
            item.reduce_speed(self.get_p(4) / 100.0)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 2

    def on_combat_end(self) -> None:
        if self._speed_handle is not None:
            self.ctx.loop.cancel(self._speed_handle)
            self._speed_handle = None


@register
class DarkestLotusItem(CardFamilyItem):
    """Darkest Lotus（Items/DarkestLotus.gd:1-13，Card Magic/Dark Godly
    cd=1.5，gate=Deck of Cards Godly 池）：doRevealEffect：giveMana(mana
    p1 4×chainPosition)+removeRandomBuffs(buffremoval p2 3×chainPosition)
    +activate。链位未入链（chainPosition=-1）时为负值（同源码）。"""

    NAME = "Darkest Lotus"

    def do_reveal_effect(self) -> None:
        self.give_mana(self.get_p(0) * self.chain_position)
        _remove_random_buffs(self,
                             int(self.get_p(1)) * self.chain_position)
        self.activate()


@register
class ThornBowItem(BowFamilyItem):
    """Thorn Bow（Items/ThornBow.gd:1-46，Bow Nature Legendary cd=3）：
    hasAttackEffect=true；onPrepare bonusCounter=0；onCombatStart
    giveSpikes(spikes p1 4)+activate(null,false)；doCooldownEffect：
    useStamina 门控 → dealDamage+activate(res) → bonusCounter>0 时
    reduceBonusDamage(tempBonusDam p2 9×bonusCounter,false)并清零；
    onWeaponAttacked（受影响武器命中）：attackEffectCount=1+rollDouble
    AttackEffect 次，每次 character.spikes>0 → useSpikes(1)+bonusCounter
    +1+addBonusDamage(9)。"""

    NAME = "Thorn Bow"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True
        self.bonus_counter = 0

    def has_attack_effect(self) -> bool:
        """hasAttackEffect（ThornBow.gd:6-7）覆写恒 true；Enchanted Weapons
        canAffect 经基类 ItemBase.has_attack_effect 消费。"""
        return True

    def on_prepare(self) -> None:
        self.bonus_counter = 0
        self.set_state(self.bonus_counter)

    def on_combat_start(self) -> None:
        self.give_spikes(self.get_p(0))
        self.activate(None, False)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            res = self.deal_damage()
            self.activate(res)
            if self.bonus_counter > 0:
                self.reduce_bonus_damage(
                    self.get_p(1) * self.bonus_counter, False)
                self.bonus_counter = 0
                self.set_state(self.bonus_counter, False, res.event)

    def on_weapon_attacked(self, damage_res) -> None:
        if damage_res.has_hit():
            count = 1 + self.roll_double_attack_effect()
            for _ in range(count):
                if self.character().get_spikes() > 0:
                    self.bonus_counter += 1
                    self.use_spikes(1, damage_res.event)
                    self.add_bonus_damage(self.get_p(1))
            self.set_state(self.bonus_counter, False, damage_res.event)


# ============================================================================
# S5.216 B 档 Item 批 3 第 3 组（零豁免补齐第 4 批；vanilla 逐件直译）
# 清单（15-21）：Stone Golem / Strong Divine Potion / Spell Scroll Frostbolt /
#   Molten Greatsword / Rope / Bazooka / Employee Uniform。
# ============================================================================


@register
class StoneGolemItem(Weapon):
    """Stone Golem（Exclusive/StoneGolem.gd:1-62，Ranged Weapon Pet/Effect
    Godly cd=5.5）：canAffect=Bag of Stones（descriptor 相等）；onPrepare
    连己方 character_regeneration_changed+setState(false)；onPreCombatStart
    addBonusDamage(bonusdam p5 10×受影响数)；onRegenChanged（未激活∧
    amount>0∧regen≥regen p3 7）：setState(true)+useRegeneration(7)+
    giveBlock(block 150,true)+baseCooldownOverride=buffedcd p4 2.6；
    attack 覆写（hasStunned 标记）；onPreDealDamage_early 命中 →
    giveEmpower(empower p1 1)；onDealtDamage 命中 → rollChance(30) →
    hasStunned=true+stun(dur_stun p2 0.5)；priority=High+1。"""

    NAME = "Stone Golem"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.has_stunned = False
        self.has_pre_deal_damage_early_effect = True
        self.has_dealt_damage_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.name == "Bag of Stones"

    def on_prepare(self) -> None:
        self.activated = False
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "_on_regen_changed")
        self.set_state(False)

    def on_pre_combat_start(self) -> None:
        self.add_bonus_damage(self.get_p(4) * self.get_num_affected_items())

    def _on_regen_changed(self, amount, event) -> None:
        if (not self.activated and amount > 0
                and self.character().get_regeneration()
                >= int(self.get_p(2))):
            self.set_state(True, True)
            event2 = self.use_regeneration(int(self.get_p(2)), event)
            self.give_block(self.get_block(), True, event2)
            self.set_base_cooldown(self.get_p(3))

    def attack(self, trigger_event=None):
        self.has_stunned = False
        res = self.deal_damage(trigger_event)
        self.activate(res)
        return res

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.give_empower(self.get_p(0))

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit() and self.roll_chance():
            self.has_stunned = True
            self.stun(self.get_p_m("dur_stun"), damage_res.event)

    def on_state_changed(self, active) -> None:
        self.activated = bool(active)

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 1


@register
class StrongDivinePotionItem(DivinePotionItem):
    """Strong Divine Potion（Exclusive/StrongDivinePotion.gd:1-5，extends
    DivinePotion，Potion Holy Godly）：onTriggerPotion=父类
    cleanseRandomDebuffs(cleanses p2 10)+giveRandomBuffs(buffs p3 8)。"""

    NAME = "Strong Divine Potion"

    def on_trigger_potion(self, trigger_event=None) -> None:
        super().on_trigger_potion(trigger_event)
        self.give_random_buffs(int(self.get_p(2)), trigger_event)


@register
class SpellScrollFrostboltItem(ItemBase):
    """Spell Scroll Frostbolt（Exclusive/SpellScrollFrostbolt.gd:1-26，
    Spell Ice/Magic Rare cd=3，gate=Frozen Flame）：_ready 自建
    damageSource；canAffect=hasType(Ice)∧非同名；onPrepare uses=0+
    maxUses=p1 3+受影响数；cd：uses<maxUses 时 uses+1+dealEffectDamage
    (minDam 5)+对手 giveStacksTemporary(Cold,cold p3 4,dur_cold p4 3)；
    uses==maxUses → onAfterEffectFinished（停 cd+consume）否则 activate。"""

    NAME = "Spell Scroll Frostbolt"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.uses = 0
        self.max_uses = 0

    def _make_damage_source(self) -> None:
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Ice") and item.name != self.name

    def on_prepare(self) -> None:
        self.uses = 0
        self.max_uses = int(self.get_p(0)) + self.get_num_affected_items()

    def do_cooldown_effect(self) -> None:
        if self.uses < self.max_uses:
            self.uses += 1
            damage_res = self.deal_effect_damage(self.spec.min_dam)
            self.give_stacks_temporary(self.opponent(), EventType.Cold,
                                       self.get_p(2),
                                       self.get_p_m("dur_cold"),
                                       damage_res.event)
            if self.uses == self.max_uses:
                self.on_after_effect_finished()
            else:
                self.activate()


@register
class MoltenGreatswordItem(GreatswordItem):
    """Molten Greatsword（Exclusive/MoltenGreatsword.gd:1-22，extends
    Greatsword，Melee Weapon Fire Godly cd=5）：onPreDealDamage_early 命中
    ∧heat≥heat p4 2 → useHeat(2)+giveEmpower(empower p5 4)；
    getTypeMultiplicity(Fire)=fire p6 10（其余继承）。"""

    NAME = "Molten Greatsword"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if (damage_res.has_hit()
                and self.character().get_heat() >= int(self.get_p(3))):
            event = self.use_heat(int(self.get_p(3)))
            self.give_empower(int(self.get_p(4)), event)

    def get_type_multiplicity(self, type_name: str) -> int:
        if type_name == "Fire":
            return int(self.get_p(5))
        return super().get_type_multiplicity(type_name)


@register
class RopeItem(ItemBase):
    """Rope（Exclusive/Rope.gd:1-38，Accessory Rare，canActivate=no）：
    canAffect=canActivate；canAffect_secondary=hasCooldown；onPrepare 取
    次级受影响首件=speedUpItem，非空则连主受影响物 "activated"→
    onTriggerItemActivated：账本 ctx.rope_speedups.get(speedUpItem,0)；
    speedLeft=maxSpeed p3 50/100−账本；>0 → speedUpItem.addSpeed(
    min(speedLeft,speedPerTrigger p1 10/100))；账本 += speedPerTrigger；
    每次触发注册一个计时事件（dur p2 6；MultiTimer.start=队列语义，
    MultiTimer.gd:8-11）→ 到期 onSpeedTimeout：账本 −= speedPerTrigger
    （<=0 则删键，Util.dictSub）；speedLeft=maxSpeed−账本，>0 →
    reduceSpeed(min(speedLeft,0.10))。账本=Game.ropeSpeedups
    （Game.gd:361；回合结算 clear=每场 ctx 新建等价）。"""

    NAME = "Rope"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.speed_up_item = None
        self._speed_handles: list[int] = []

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def can_affect_secondary(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        secondary = self.get_affected_items_secondary()
        if secondary:
            self.speed_up_item = secondary[0]
        if self.speed_up_item is not None:
            for trigger_item in self.get_affected_items():
                self.connect_for_combat(trigger_item, "activated",
                                        "on_trigger_item_activated")

    def on_trigger_item_activated(self, _event=None) -> None:
        ledger = self.ctx.rope_speedups
        cur_speed = ledger.get(self.speed_up_item, 0.0)
        speed_left = self.get_p(2) / 100.0 - cur_speed
        if speed_left > 0:
            self.speed_up_item.add_speed(
                min(speed_left, self.get_p(0) / 100.0))
        ledger[self.speed_up_item] = cur_speed + self.get_p(0) / 100.0
        self._speed_handles.append(
            self.ctx.register(self.get_p(1), self.on_speed_timeout))
        self.mini_activate()

    def on_speed_timeout(self) -> None:
        ledger = self.ctx.rope_speedups
        cur_speed = ledger.get(self.speed_up_item, 0.0) - self.get_p(0) / 100.0
        if cur_speed <= 0:
            ledger.pop(self.speed_up_item, None)
            cur_speed = 0.0
        else:
            ledger[self.speed_up_item] = cur_speed
        speed_left = self.get_p(2) / 100.0 - cur_speed
        if speed_left > 0:
            self.speed_up_item.reduce_speed(
                min(speed_left, self.get_p(0) / 100.0))

    def on_combat_end(self) -> None:
        for handle in self._speed_handles:
            self.ctx.loop.cancel(handle)
        self._speed_handles.clear()
        self.speed_up_item = None


@register
class BazookaItem(Weapon):
    """Bazooka（Exclusive/Bazooka.gd:1-42，Ranged Weapon Godly cd=3，
    chance 20:stunresist）：onPrepare activationsLeft=max p6 5+
    stunResistActive=false+连己方 character_lucky_changed；onDealtDamage
    命中∧剩余>0∧heat≥heatt p1 1：activationsLeft−1+useHeat(1)+
    giveLucky(luck p2 2)+giveBlock(block 25,true)+晕对手 dur_stun p4 0.6
    +自晕 dur_stunself p5 0.4；onLuckChanged：amount>0∧未激活∧lucky≥
    luckt p3 10 → changeStunResistance(chance 20)∧置位；amount<0∧已激活∧
    lucky<10 → −20∧复位。"""

    NAME = "Bazooka"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        self.activations_left = 0
        self.stun_resist_active = False

    def on_prepare(self) -> None:
        self.activations_left = int(self.get_p(5))
        self.stun_resist_active = False
        self.connect_for_combat(self.character(), "character_lucky_changed",
                                "_on_luck_changed")

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if (self.activations_left > 0
                and self.character().get_heat() >= int(self.get_p(0))):
            self.activations_left -= 1
            self.use_heat(int(self.get_p(0)), damage_res.event)
            self.give_lucky(self.get_p(1), damage_res.event)
            self.give_block(self.get_block(), True, damage_res.event)
            self.stun(self.get_p_m("dur_stun"), damage_res.event)
            self.character().stun(self.get_p_m("dur_stunself"), self,
                                  damage_res.event)

    def _on_luck_changed(self, amount, _event) -> None:
        lucky = self.character().get_lucky()
        if (amount > 0 and not self.stun_resist_active
                and lucky >= int(self.get_p(2))):
            self.character().change_stun_resistance(self.get_chance())
            self.stun_resist_active = True
        elif (amount < 0 and self.stun_resist_active
                and lucky < int(self.get_p(2))):
            self.character().change_stun_resistance(-self.get_chance())
            self.stun_resist_active = False


@register
class EmployeeUniformItem(LeatherArmorItem):
    """Employee Uniform（Exclusive/EmployeeUniform.gd:1-4，extends
    LeatherArmor，Armor Epic block=70）：战斗面继承父类（debuff 抵抗
    p1 6+block 70+activate）；交易面 onCalcTradeChance=
    Game.SELLBOX.tradeChance+=getShopChance()/100（shopChance 35:trade）
    ——sim 由 trade.TradeEngine.trade_chance 直读 CSV（TRADE_CHANCE_ITEMS
    已含本名）。"""

    NAME = "Employee Uniform"

# ============================================================================
# S5.217 B 档 Item 批 4/收尾 第 1 组（11 件；vanilla 816 逐件直译，源码
# Items/Exclusive/*.gd + Items/*.gd；B 档 Item 清零批）
# ============================================================================
@register
class IceDragonItem(Weapon):
    """Ice Dragon（Exclusive/IceDragon.gd:1-21，Ranged Weapon Pet Ice
    Godly cd=2.1 dam15-20 acc90 block=90）：onPrepare gaveBlock=false+连
    对手 character_cold_changed；onOpponentColdChanged 一次性（对手
    cold≥coldt p2 10）→ giveBlock(block 90,true,event)+对手
    changeEffectDamageFactor(-damfactor p3 20/100)；onPreDealDamage_early
    命中 → inflictCold(cold p1 1)。"""

    NAME = "Ice Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.gave_block = False

    def on_prepare(self) -> None:
        self.gave_block = False
        self.connect_for_combat(self.opponent(), "character_cold_changed",
                                "on_opponent_cold_changed")

    def on_opponent_cold_changed(self, _amount, event) -> None:
        if self.gave_block:
            return
        if self.opponent().get_cold() >= int(self.get_p_m("coldt")):
            self.gave_block = True
            self.give_block(self.get_block(), True, event)
            self.opponent().change_effect_damage_factor(
                -self.get_p_m("damfactor") / 100.0)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.inflict_cold(self.get_p_m("cold"))


@register
class VillainSwordItem(Weapon):
    """Villain Sword（Items/VillainSword.gd:1-8，Melee Weapon Dark Unique
    cd=1.3 dam4-6 acc90 sta0.3）：canAffect=canBeEmpowered ∧ isMeleeWeapon
    （ItemDescriptor.gd:311-312）；onPreCombatStart 逐受影响物
    reduceBonusDamage(p1 2) + 自身 addBonusDamage(p2 4)——addBonusDamage 在
    循环内（每受影响物各 +4，vanilla 原样 faithful 保留）。"""

    NAME = "Villain Sword"

    def can_affect(self, item: ItemBase) -> bool:
        return (item.can_be_empowered() and item.has_type("Melee")
                and item.is_weapon())

    def on_pre_combat_start(self) -> None:
        for item in self.get_affected_items():
            item.reduce_bonus_damage(int(self.get_p(0)))
            # vanilla addBonusDamage 位于 for 循环内（源码缩进实测）
            self.add_bonus_damage(int(self.get_p(1)))


@register
class SpikedStaffItem(Weapon):
    """Spiked Staff（Exclusive/SpikedStaff.gd:1-12，Melee Weapon Magic
    Legendary cd=1.8 dam10-12 acc90 sta1）：onPreDealDamage_early
    tryUseMana(mana p1 3) 非 None → giveEmpower(empower p2 2,event)+
    暴怒中 giveSpikes(spikes p3 5,event)。"""

    NAME = "Spiked Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_pre_deal_damage_early(self, damage_res) -> None:  # noqa: ARG002
        event = self.try_use_mana(int(self.get_p(0)))
        if event is None:
            return
        self.give_empower(self.get_p(1), event)
        if self.character().is_battle_raging():
            self.give_spikes(self.get_p(2), event)


@register
class PresentItem(ItemBase):
    """Present（Items/Present.gd:1-78，Accessory Unique）：战斗面
    onCombatStart giveRandomBuffs(buffs p1 5)+activate；商店面 onShopEntered
    （spendGold+按 p2 1.7 价值生成礼物）已由 PresentShopHook 承担
    （families.py S5.176 段）。"""

    NAME = "Present"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def on_combat_start(self) -> None:
        self.give_random_buffs(int(self.get_p(0)))
        self.activate()


@register
class CupcakeDragonItem(Weapon):
    """Cupcake Dragon（Exclusive/CupcakeDragon.gd:1-28，Ranged Weapon Pet
    Fire/Magic Godly cd=2.1 dam5-10 acc90）：canAffect=Food；onPrepare
    addSpeed(speedPerFood p3 15/100 × 受影响数)；onPreDealDamage_early 命中：
    buffsLeft=remove p1 2 → getMostStacks(己方,buffs) shuffle → 逐型
    opponent().loseStacks(buff,min(cur,left),self) 至 p1 用完；再
    getMostStacks(对手) → pickRandomElement → giveStacks(己方, picked,
    gain p2 2)（对手无 buff 时全 0 型仍随机给——vanilla 同态）。"""

    NAME = "Cupcake Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Food")

    def on_prepare(self) -> None:
        self.add_speed(self.get_p(2) / 100.0 * self.get_num_affected_items())

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        buffs_left = int(self.get_p(0))
        buffs = tuple(range(EventType.Lucky, EventType.Heat + 1))
        own_most = self.get_most_stacks(self.character(), buffs)
        self.ctx.rng.shuffle(own_most)
        for buff_type in own_most:
            cur = self.opponent().get_stacks(buff_type)
            removed = min(cur, buffs_left)
            self.opponent().lose_stacks(buff_type, removed, self)
            buffs_left -= removed
            if buffs_left == 0:
                break
        oppo_most = self.get_most_stacks(self.opponent(), buffs)
        self.give_stacks(self.character(),
                         self.ctx.rng.pick_random_element(oppo_most),
                         self.get_p(1))


@register
class RepeaterItem(ItemBase):
    """Repeater（Exclusive/Repeater.gd:1-9，Accessory Unique cd=12）：
    canAffect=hasStartofBattle；cd 到期逐受影响物 repeatCombatStart()
    （onPreCombatStart+onCombatStart+onPostCombatStart 重放）→
    onAfterEffectFinished()（一次性）。"""

    NAME = "Repeater"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_start_of_battle()

    def do_cooldown_effect(self) -> None:
        for item in self.get_affected_items():
            item.repeat_combat_start()
        self.on_after_effect_finished()


@register
class DragonKnightItem(RubyWhelpItem):
    """Dragon Knight（Exclusive/DragonKnight.gd:1-17，extends RubyWhelp，
    Ranged Weapon Fire Pet Godly cd=2.1 dam5-10 acc90）：父类
    onPreCombatStart giveReflectStacks(reflect p2 4)+onCombatStart
    giveHeat(heat p1 5)+activate；canAffect=canActivate；onPrepare 连受影响物
    "activated"→onItemActivated（advanceCooldownPercent(cdadvance p4 15)）；
    onDealtDamage 命中 → heal(heal p3 7,event)。"""

    NAME = "Dragon Knight"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.can_activate()

    def on_prepare(self) -> None:
        for item in self.get_affected_items():
            self.connect_for_combat(item, "activated", "on_item_activated")

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit():
            self.heal(self.get_p_m("heal"), damage_res.event)

    def on_item_activated(self, event=None) -> None:  # noqa: ARG002
        self.advance_cooldown_percent(self.get_p_m("advance"))


@register
class DancingDragonItem(Weapon):
    """Dancing Dragon（Items/DancingDragon.gd:1-20，Ranged Weapon Fire
    Unique cd=2.2 dam15-20 acc85 sta2 chance=2）：canAffect=Magic；onPrepare
    连己方 character_heat_changed/character_lucky_changed；onCombatStart
    受影响数 n>0 → giveHeat(heat p2 2×n)+giveLucky(luck p3 2×n)；
    onHeatChanged → changeVaryingDamage(damperheat p1 0.5×amount)；
    onLuckyChanged → 己方 changeDebuffResistChances(chance 2×amount)。"""

    NAME = "Dancing Dragon"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self._has_on_combat_start = True

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_item_type("Magic")

    def on_prepare(self) -> None:
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")
        self.connect_for_combat(self.character(), "character_lucky_changed",
                                "on_lucky_changed")

    def on_combat_start(self) -> None:
        num_affected = self.get_num_affected_items()
        if num_affected > 0:
            self.give_heat(self.get_p(1) * num_affected)
            self.give_lucky(self.get_p(2) * num_affected)

    def on_heat_changed(self, amount, _event) -> None:
        self.change_varying_damage(self.get_p(0) * amount)

    def on_lucky_changed(self, amount, _event) -> None:
        self.character().change_debuff_resist_chances(
            self.get_chance() * amount)


@register
class RubyChonkItem(Weapon):
    """Ruby Chonk（Items/RubyChonk.gd:1-59，Ranged Weapon Pet Fire Godly
    cd=2.2 dam15-20 acc90 chance=30）：onPrepare setState(false)+连己方
    character_heat_changed；onHeatChanged 阈值切换（未达成∧heat≥heatt p1 12
    → setState(true,false,event)；已达成∧heat<12 → setState(false,...)）；
    doCooldownEffect 覆写（使用耐力足够）：hasStunned=false+dealDamage()+
    activate(res,false)——vanilla hasStunned 只选 Tackle 动画，sim 动画面剪
    两分支同参；onDealtDamage 命中 → giveHeat(1,event)+阈值达成∧rollChance
    （chance 30）→ stun(dur_stun p2 0.4,event)+hasStunned=true（动画面）。"""

    NAME = "Ruby Chonk"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        self.heat_threshold_reached = False
        self.has_stunned = False

    def on_prepare(self) -> None:
        self.set_state(False)
        self.connect_for_combat(self.character(), "character_heat_changed",
                                "on_heat_changed")

    def on_heat_changed(self, _amount, event) -> None:
        threshold = int(self.get_p(0))
        if not self.heat_threshold_reached:
            if self.character().get_heat() >= threshold:
                self.set_state(True, False, event)
        elif self.character().get_heat() < threshold:
            self.set_state(False, False, event)

    def on_state_changed(self, reached) -> None:
        self.heat_threshold_reached = bool(reached)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            self.has_stunned = False
            res = self.deal_damage()
            # vanilla hasStunned → activate(res,false,false,Tackle)（动画面剪）
            self.activate(res, False)

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        self.give_heat(1, damage_res.event)
        if self.heat_threshold_reached and self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), damage_res.event)
            self.has_stunned = True  # 动画面（Tackle 表现）


@register
class TheFoolItem(CardFamilyItem):
    """The Fool（Items/TheFool.gd:1-17，Card cd=1.5）：副效果=链位 0
    （cardSecondaryEffectActive）；doRevealEffect：给 deck 每张卡
    addSpeed(revealspeed p1 50/100)（vanilla 无 deck 守卫——链内恒在，
    sim 加 None 守卫防手搭）+链位 0 → giveEmpower(empower p2 1)+activate。"""

    NAME = "The Fool"

    def card_secondary_effect_active(self) -> bool:
        return self.chain_position == 0

    def do_reveal_effect(self) -> None:
        bonus_speed = self.get_p(0) / 100.0
        if self.deck is not None:  # vanilla 无守卫（链内恒在；sim 防手搭）
            for card in self.deck.cards:
                card.add_speed(bonus_speed)
        if self.card_secondary_effect_active():
            self.give_empower(self.get_p(1))
        self.activate()


@register
class BustedBladeItem(GreatswordItem):
    """Busted Blade（Exclusive/BustedBlade.gd:1-26，extends Greatsword，
    Melee Weapon Godly cd=5 dam40-50 acc95 sta5）：onPrepare 不调父类——
    setState(false)+连 battle_rage_started/ended/character_empower_changed；
    onEmpowerChanged → changeVaryingDamage(amount×empowerdam p1 5)；
    onBattleRageStarted 未 buffed → setState(true)+setBaseCooldown(cd p3 2.5)
    （vanilla baseCooldownOverride=getP3(); updateBaseCooldown()）；
    onBattleRageEnded buffed → setState(false)（vanilla
    baseCooldownOverride=getBaseCooldown() 自赋值 no-op——override 保持 p3，
    faithful 保留）；onStateChanged 存 buffed（父类无此覆写）。stamina
    p2 2.5 由父类 getStaminaCost 读取。"""

    NAME = "Busted Blade"

    def on_prepare(self) -> None:
        self.set_state(False)
        self.connect_for_combat(self.character(), "battle_rage_started",
                                "on_battle_rage_started")
        self.connect_for_combat(self.character(), "battle_rage_ended",
                                "on_battle_rage_ended")
        self.connect_for_combat(self.character(), "character_empower_changed",
                                "on_empower_changed")

    def on_empower_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p(0))

    def on_battle_rage_started(self, _event) -> None:
        if not self.buffed:
            self.set_state(True)
            self.set_base_cooldown(self.get_p(2))

    def on_battle_rage_ended(self, _event) -> None:
        if self.buffed:
            self.set_state(False)
            # vanilla baseCooldownOverride=getBaseCooldown() 自赋值 no-op
            # （override 保持 p3=2.5）——直译保留

    def on_state_changed(self, new_state) -> None:
        self.buffed = bool(new_state)

# ============================================================================
# S5.217 B 档 Item 批 4/收尾 第 2 组（10 件；vanilla 816 逐件直译，源码
# Items/Exclusive/*.gd + Items/*.gd；B 档 Item 清零批）
# ============================================================================
@register
class CritwoodStaffItem(Weapon):
    """Critwood Staff（Items/CritwoodStaff.gd:1-45，Ranged Weapon Magic/
    Nature Legendary cd=1.8 dam6-8 acc90 sta1）：onPrepare setState(false)
    （onStateChanged 存 buffActive）；onPreDealDamage_early（无命中门控）
    mana≥manacost p1 3：未 buffActive → setState(true,true)+己方全物
    addCritChancePercent(100)；useMana(3)；damageRes.damage+=tempDamBonus
    p2 7；Util.changeTimer(critTimer,dur p3 1.6)=剩余时长追加（sim
    _crit_deadline：base=max(deadline,now)→deadline=base+dur）；到期
    buffEnded：己方全物 reduceCritChancePercent(100)+setState(false)；
    onCombatEnd 停表。"""

    NAME = "Critwood Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.buff_active = False
        self._crit_deadline = None
        self._crit_handle: int | None = None

    def on_prepare(self) -> None:
        self.set_state(False)
        self._crit_deadline = None

    def on_state_changed(self, active) -> None:
        self.buff_active = bool(active)

    def _own_items(self) -> list:
        """inventory.getItems()（ini 全物含自身）= character().items。"""
        return list(self.character().items)

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if self.character().get_mana() < int(self.get_p(0)):
            return
        if not self.buff_active:
            self.set_state(True, True)
            for item in self._own_items():
                item.add_crit_chance_percent(100)
        self.use_mana(int(self.get_p(0)))
        # getP 返回 float ⇒ 写 `damage:int` 字段时向零截断（S5.650）
        damage_res.damage = gd_int(damage_res.damage + self.get_p(1))
        dur = self.get_p_m("dur")
        now = self.ctx.loop.now
        base = now if self._crit_deadline is None else max(
            self._crit_deadline, now)
        self._crit_deadline = base + dur
        if self._crit_handle is not None:
            self.ctx.loop.cancel(self._crit_handle)
        self._crit_handle = self.ctx.register(
            self._crit_deadline - now, self.buff_ended)

    def buff_ended(self) -> None:
        self._crit_handle = None
        self._crit_deadline = None
        for item in self._own_items():
            item.reduce_crit_chance_percent(100)
        self.set_state(False)

    def on_combat_end(self) -> None:
        # vanilla critTimer.stop()（不回退 crit——buffEnded 不触发）
        if self._crit_handle is not None:
            self.ctx.loop.cancel(self._crit_handle)
            self._crit_handle = None


@register
class BigBloodthorneItem(GreatswordItem):
    """Big Bloodthorne（Exclusive/BigBloodthorne.gd:1-27，extends
    Greatsword，Melee Weapon Vampiric/Nature Godly cd=5 dam40-50 acc90
    sta5）：onPrepare super()（父类 empower 阈值 buff）+连
    character_vampirism_changed/character_spikes_changed →
    changeVaryingDamage(amount×dam p7 2)；onPreDealDamage_early 命中∧
    regen≥regent p4 3 → useRegeneration(3)+giveVampirism(vampirism p5 6)+
    giveSpikes(spikes p6 6)（不传 event，vanilla 同）。"""

    NAME = "Big Bloodthorne"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True

    def on_prepare(self) -> None:
        super().on_prepare()
        self.connect_for_combat(self.character(),
                                "character_vampirism_changed",
                                "on_vampirism_changed")
        self.connect_for_combat(self.character(), "character_spikes_changed",
                                "on_spikes_changed")

    def on_vampirism_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p_m("dam"))

    def on_spikes_changed(self, amount, _event) -> None:
        self.change_varying_damage(amount * self.get_p_m("dam"))

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if self.character().get_regeneration() >= int(self.get_p_m("regent")):
            self.use_regeneration(int(self.get_p_m("regent")))
            self.give_vampirism(self.get_p_m("vampirism"))
            self.give_spikes(self.get_p_m("spikes"))


@register
class JynxStaffItem(Weapon):
    """Jynx Staff（Exclusive/JynxStaff.gd:1-37，Ranged Weapon Pet Magic/
    Musical Godly cd=1.8 dam12-14 acc90 sta1）：canAffect=hasCooldown；
    onPrepare numActivations=0；onPreDealDamage_early（无命中门控）
    tryUseMana(manat p1 3) 非 None → addBonusDamage(dam p2 2)；
    numActivations<max p4 10 → 受影响物 addSpeed(speed p3 10/100)+计数+1；
    对手 lucky>0 → removeLucky(luck p5 2)。"""

    NAME = "Jynx Staff"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.num_activations = 0

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def on_prepare(self) -> None:
        self.num_activations = 0

    def on_pre_deal_damage_early(self, damage_res) -> None:  # noqa: ARG002
        event = self.try_use_mana(int(self.get_p(0)))
        if event is None:
            return
        self.add_bonus_damage(self.get_p(1))
        if self.num_activations < int(self.get_p(3)):
            for item in self.get_affected_items():
                item.add_speed(self.get_p(2) / 100.0)
            self.num_activations += 1
        if self.opponent().get_lucky() > 0:
            self.remove_lucky(self.get_p_m("luck"))


@register
class LongSpearItem(Weapon):
    """Long Spear（Exclusive/LongSpear.gd:1-32，Melee Weapon Epic cd=1.5
    dam6-16 acc85 sta1.5）：affectsEmpty=true、canAffect=false；onPrepare
    blockRemoval=block p1 12×getNumEmptyAffectedCells()；
    onPreDealDamage_early 命中 → 卸对手格挡 blockRemoval +
    opponent().changeDamageResistance(-dam p2 5)。"""

    NAME = "Long Spear"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.block_removal = 0.0

    def affects_empty(self, color: int = 0) -> bool:  # noqa: ARG002
        return True

    def can_affect(self, item: ItemBase) -> bool:  # noqa: ARG002
        return False

    def on_prepare(self) -> None:
        self.block_removal = (self.get_p_m("block")
                              * self.get_num_empty_affected_cells())

    def on_pre_deal_damage_early(self, damage_res) -> None:
        if damage_res.has_hit():
            self.remove_block(self.block_removal)
            self.opponent().change_damage_resistance(-self.get_p_m("dam"))


@register
class StaffofFireItem(Weapon):
    """Staff of Fire（Exclusive/StaffofFire.gd:1-28，Ranged Weapon Fire/
    Magic Legendary cd=1.8 dam12-14 acc90 sta1）：onPrepare
    numActivations=0；onPreDealDamage_early（无命中门控）heat≥heatcost p2 2 →
    tryUseMana(manacost p1 2) 非 None → useHeat(2,event)+
    addBonusDamage(dam p3 6)+计数+1（粒子缩放=表现面剪）。"""

    NAME = "Staff of Fire"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_pre_deal_damage_early_effect = True
        self.num_activations = 0

    def on_prepare(self) -> None:
        self.num_activations = 0

    def on_pre_deal_damage_early(self, damage_res) -> None:  # noqa: ARG002
        if self.character().get_heat() < int(self.get_p(1)):
            return
        event = self.try_use_mana(int(self.get_p(0)))
        if event is None:
            return
        self.use_heat(int(self.get_p(1)), event)
        self.add_bonus_damage(self.get_p(2))
        self.num_activations += 1


@register
class StrongVampiricPotionItem(VampiricPotionItem):
    """Strong Vampiric Potion（Exclusive/StrongVampiricPotion.gd:1-31，
    extends VampiricPotion，Potion Vampiric Godly）：onPrepare super()（父类
    双方血量阈值自动喝）+curLifesteal=0+队列清空+连对手
    character_attacked；onTriggerPotion **不调父类**：amount=lifesteal
    p3 35/100 → cur+=amount+队列 push+LifestealTimer.start(dur p4 6)
    （MultiTimer 队列语义=每触发各一次到期）+giveVampirism(vampirism
    p2 5)；onOpponentDamaged 命中∧damageSource.canApplyLifesteal() →
    heal(ceil(damage×cur),event)；到期 cur-=队列 pop_front；onCombatEnd
    停表（清队）。"""

    NAME = "Strong Vampiric Potion"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.cur_lifesteal = 0.0
        self.lifesteal_given: list[float] = []
        self._ls_handles: list[int] = []

    def on_prepare(self) -> None:
        super().on_prepare()
        self.cur_lifesteal = 0.0
        self.lifesteal_given.clear()
        self.connect_for_combat(self.opponent(), "character_attacked",
                                "on_opponent_damaged")

    def on_trigger_potion(self, trigger_event=None) -> None:
        amount = self.get_p_m("lifesteal") / 100.0
        self.cur_lifesteal += amount
        self.lifesteal_given.append(amount)
        self._ls_handles.append(
            self.ctx.register(self.get_p_m("dur"),
                              self.on_lifesteal_timeout))
        self.give_vampirism(int(self.get_p(1)), trigger_event)

    def on_opponent_damaged(self, damage_res) -> None:
        if self.cur_lifesteal <= 0:
            return
        if (damage_res.has_hit()
                and damage_res.damage_source.can_apply_lifesteal()):
            self.heal(math.ceil(damage_res.damage * self.cur_lifesteal),
                      damage_res.event)

    def on_lifesteal_timeout(self) -> None:
        self.cur_lifesteal -= self.lifesteal_given.pop(0)

    def on_combat_end(self) -> None:
        for handle in self._ls_handles:
            self.ctx.loop.cancel(handle)
        self._ls_handles.clear()


@register
class HeartShieldItem(ShieldFamilyItem):
    """Heart Shield（Exclusive/HeartShield.gd:1-60，extends Shield，Shield
    Holy Godly chance=30/chance2=30、block param p_damblock 18）：canAffect=
    canBlock∨canHealOrLifesteal∨gainsStack(Regeneration)；onPrepare（先补
    父类 Shield.prepare 的连接面）：逐受影响物 giveBuffPower(Block,
    blockFactor p3 30/100)+changeHealAmp(healam p4 30/100)+
    changeAmplificationChancePercent(Regeneration,chance2 30)；
    setState(false)（onStateChanged 存 activated）+连
    character_regeneration_changed+regenGiven=0；afterBlock：抽对手耐力
    stamina p2 0.7+regenGiven<max_regen p6 20 → giveRegeneration(regen p5 1)
    累计+activate；onRegenChanged amount>0∧未 activated∧regen≥regent p7 7 →
    setState(true,true)+useRegeneration(7)+giveMaxHealth(maxhealth p8 150)；
    preTakeDamage 覆写：activated 时 isAttackOrEffect∧rollChance → 挡格，
    否则父类路径。"""

    NAME = "Heart Shield"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.activated = False
        self.regen_given = 0

    def can_affect(self, item: ItemBase) -> bool:
        return (item.can_block() or item.can_heal_or_lifesteal()
                or item.gains_stack("Regeneration"))

    def on_prepare(self) -> None:
        # Shield.prepare 的连接面（sim 在父类 on_prepare 内）
        super().on_prepare()
        for item in self.get_affected_items():
            item.give_buff_power(EventType.Block, self.get_p(2) / 100.0)
            item.change_heal_amp(self.get_p(3) / 100.0)
            item.change_amplification_chance_percent(
                EventType.Regeneration, self.get_chance2())
        self.set_state(False)
        self.connect_for_combat(self.character(),
                                "character_regeneration_changed",
                                "on_regen_changed")
        self.regen_given = 0

    def after_block(self) -> None:
        self.drain_stamina(self.get_p(1), self.blocked_damage_res.event)
        if self.regen_given < int(self.get_p(5)):
            self.give_regeneration(self.get_p(4),
                                   self.blocked_damage_res.event)
            self.regen_given += int(self.get_p(4))
        self.activate()

    def on_regen_changed(self, amount, event) -> None:
        if amount <= 0 or self.activated:
            return
        needed = int(self.get_p(6))
        if self.character().get_regeneration() >= needed:
            self.set_state(True, True)
            event2 = self.use_regeneration(needed, event)
            self.give_max_health(self.get_p_m("maxhealth"), event2)

    def on_state_changed(self, filled) -> None:
        self.activated = bool(filled)

    def _pre_take_damage(self, damage_res) -> None:
        if self.activated:
            if (damage_res.damage_source.is_attack_or_effect()
                    and self.roll_chance()):
                self.blocked_damage_res = damage_res
                self.before_block()
        else:
            super()._pre_take_damage(damage_res)


@register
class AutomanatonItem(Weapon):
    """Automanaton（Exclusive/Automanaton.gd:1-92，Melee Weapon Magic/Holy
    Pet Godly cd=2 dam10-13 acc75 chance=45/chance2=30 block=200）：
    canAffect=hasCooldown∨gainsStack(Mana)；onPrepare hasActivated=false+连
    己方 character_damaged；onDealtDamage 命中∧mana≥manat p1 4 →
    useMana(4,event)+giveStacksTemporary(对手,Blind,blind p3 5,dur_blind
    p4 2,event)+rollChance(45)→stun(dur_stun p2 0.5,event)+
    cleanseRandomDebuffs(cleanse p5 4,event)；onDamaged 一次性：相对血<
    healtht p6 70/100−0.0001 → 受影响物 addSpeed(speed p9 30/100)+
    changeAmplificationChancePercent(Mana,chance2)+DmgReductionTimer.start
    (dur_dmgreduction p8 6) → 到期 changeDamageResistance(−dmgreduction
    p7 25)（触发时先 +25）+giveBlock(block 200,true,event)；
    getTriggerPriority=High+2；onCombatEnd 停表。"""

    NAME = "Automanaton"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True
        self.has_activated = False
        self._dr_handle: int | None = None

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown() or item.gains_stack("Mana")

    def on_prepare(self) -> None:
        self.has_activated = False
        self.connect_for_combat(self.character(), "character_damaged",
                                "on_damaged")

    def on_dealt_damage(self, damage_res) -> None:
        if not damage_res.has_hit():
            return
        if self.character().get_mana() < int(self.get_p(0)):
            return
        event = self.use_mana(int(self.get_p(0)), damage_res.event)
        self.give_stacks_temporary(self.opponent(), EventType.Blind,
                                   self.get_p(2),
                                   self.get_p_m("dur_blind"), event)
        if self.roll_chance():
            self.stun(self.get_p_m("dur_stun"), event)
        self.cleanse_random_debuffs(int(self.get_p(4)), event)

    def on_damaged(self, _damage, event) -> None:
        if self.has_activated:
            return
        if (self.character().get_relative_health()
                < self.get_p(5) / 100.0 - 0.0001):
            self.has_activated = True
            for item in self.get_affected_items():
                item.add_speed(self.get_p(8) / 100.0)
                item.change_amplification_chance_percent(EventType.Mana,
                                                         self.get_chance2())
            self._dr_handle = self.ctx.register(
                self.get_p_m("dur_dmgreduction"), self._dr_timeout)
            self.character().change_damage_resistance(self.get_p(6))
            self.give_block(self.get_block(), True, event)

    def _dr_timeout(self) -> None:
        self._dr_handle = None
        self.character().change_damage_resistance(-self.get_p(6))

    def get_trigger_priority(self) -> int:
        return PRIORITY_HIGH + 2

    def on_combat_end(self) -> None:
        if self._dr_handle is not None:
            self.ctx.loop.cancel(self._dr_handle)
            self._dr_handle = None


@register
class BombItem(ItemBase):
    """Bomb（Exclusive/Bomb.gd:1-27，Accessory Unique cd=12 dam(minDam)=30）：
    _ready 自建 damageSource（setItem）；cd：useStamina 足够（sta0）→ 己方
    7 buff 层数逐型 useStacks 清空（累计 removedBuffs）→
    opponent().changeDamageResistance(−dam p1 4×removedBuffs) →
    dealEffectDamage(descriptor.minDam 30) → onAfterEffectFinished
    （consume）。EventBus Delayed 日志模式=表现面剪。"""

    NAME = "Bomb"

    def _make_damage_source(self) -> None:
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def do_cooldown_effect(self) -> None:
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            removed_buffs = 0
            for buff in range(EventType.Lucky, EventType.Heat + 1):
                num_stacks = self.character().get_stacks(buff)
                removed_buffs += num_stacks
                self.character().use_stacks(buff, num_stacks, self)
            self.opponent().change_damage_resistance(
                -self.get_p(0) * removed_buffs)
            self.deal_effect_damage(self.spec.min_dam)
            self.on_after_effect_finished()


@register
class ScissorswordsItem(LightsaberItem):
    """Scissorswords（Exclusive/Scissorswords.gd:1-28，extends Lightsaber，
    Melee Weapon Holy Godly cd=1.4 dam16-22 acc100 sta1）：inflict 覆写=
    父类给对手 Blind + 追加给己方 Blind(blind p3 10,dur_blind p4 5)；
    onDealtDamage：命中∧lucky≥luckt p5 3 → useLucky(3,event)+
    addBonusDamage(dam p6 3)+giveRegeneration(regen p8 1,event)；
    命中∧lucky<3 → 无动作；**未命中 → giveLucky(luck p7 5,event)**（else
    属外层 hasHit 判定，源码缩进+mod 820 实测）。"""

    NAME = "Scissorswords"

    def __init__(self, ctx: GameContext, spec, owner: Character) -> None:
        super().__init__(ctx, spec, owner)
        self.has_dealt_damage_effect = True

    def inflict(self, duration, trigger_event=None) -> None:
        super().inflict(duration, trigger_event)
        self.give_stacks_temporary(self.character(), EventType.Blind,
                                   self.get_p_m("blind"), duration,
                                   trigger_event)

    def on_dealt_damage(self, damage_res) -> None:
        if damage_res.has_hit():
            if self.character().get_lucky() >= int(self.get_p_m("luckt")):
                event = self.use_lucky(int(self.get_p_m("luckt")),
                                       damage_res.event)
                self.add_bonus_damage(self.get_p_m("dam"))
                self.give_regeneration(self.get_p_m("regen"), event)
        else:
            self.give_lucky(self.get_p_m("luck"), damage_res.event)


@register
class TimePendantItem(ItemBase):
    """Time Pendant（Exclusive/TimePendant.gd:1-12，Accessory Unique cd=2）：
    canAffect=hasCooldown；自身 cd 到期 → getFirstAffectedItem()（受影响星格
    内首个满足 canAffect 的物品）→ 若 isCooldownActive() →
    advanceCooldownSeconds(cdadvance p1 1) → activate()。
    秒口径（Item.gd:4483-4493 未改）：目标 triggerTime 推进 1×目标 getSpeed()
    秒；Percent 口径（Item.gd:4470-4481，1.1.9b 回落）推进量与 getSpeed 无关
    —— 两口径分别独立作用于 triggerTime。
    星格在实体下方（stars=[[1,0]]，1.1.9 tscn 静态几何）。"""

    NAME = "Time Pendant"

    def can_affect(self, item: ItemBase) -> bool:
        return item.has_cooldown()

    def do_cooldown_effect(self) -> None:
        item = self.get_first_affected_item()
        if item is not None and item.is_cooldown_active():
            item.advance_cooldown_seconds(self.get_p_m("cdadvance"))
        self.activate()
