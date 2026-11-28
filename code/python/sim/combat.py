"""sim.combat —— SimEngine：战斗局装配与主循环（S5.144 M1 终局/编排面）。

对照源码（Core/Game.gd 战斗段）：
  - switchToCombat 战斗面（2554-2670）：双方 INVENTORY.getItems().duplicate()
    → shuffle() → sort_custom(ItemSort.sort_TriggerPriority desc)（2651-2667）
    → prepareItems(玩家+对手) → COMBAT_DELAY 后 activateItems
  - prepareItems（2897-2903）：PLAYER.prepare() → OPPONENT.prepare() →
    逐 item.prepare()
  - activateItems（2904-2921）：emit combat_start → combatTimer.start() →
    PLAYER.combatStart() → OPPONENT.combatStart() → 三 pass
    （preCombatStart → combatStart → postCombatStart 各全量一轮）
  - endCombat（2922-2951）：fightEnded 防重入；胜负=OPPONENT.curHealth<=0
    （训练语境 winNextRound/winNextRun/loseNext* 恒 False）
  - combatEndDeferred（3312-3404 战斗子集）：EventBus.disconnectAll →
    双方 combatEnd → combatTimer.combatEnd → HP 终态修正（胜方 max(1,hp)/
    负方置 0）→ item.combatEnd → CombatLog.onCombatEnd（Win/Loss 事件）

模拟器差异（spec 记录）：
  - shuffle 熵（Godot 全局 rng）以 sim 单流 rng 等价（S5.177-D）：
    duplicate() → shuffle（Fisher-Yates）→ stable sort desc by trigger
    priority——同优先级 tie 序 = shuffle 序（均匀；真机实测 P∈[0.41,0.58]，
    权威/复活与整局持久面.md §三）。shuffle 序同时决定三 pass 调用序与
    EventBus handler 注册/分发序（Game.gd:2898-2922）。
  - COMBAT_DELAY 2.5s 纯等待裁剪（时轴=activateItems 时刻为 0）
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .character import Character
from .combat_log import CombatLogSim
from .combat_timer import CombatTimer
from .context import GameContext
from .eventbus import EventBus

if TYPE_CHECKING:
    from .item import ItemBase, ItemSpec
    from .rng import RngApi

MAX_EVENTS_DEFAULT = 500_000  # 防御上限（疲劳保证可终结，此仅防 bug 死循环）


@dataclass
class SimSetup:
    """单方参数（v0：Reaper 级数值来自 CharacterClasses/*.tres=health 25/
    stamina 5/gold 13；staminaRegen 基类=1。class 数据表在 M6 整局面接入）。

    items 元素可为二元组 (cls, spec)（v0/对账面）或三元组
    (cls, spec, socket_gems)（B4/S5.160：整局面 fight 注入 socket 宝石——
    socket_gems=[(gem_cls, gem_spec), ...]，实例化时挂载到宿主
    ItemBase.socket_gems，三 pass 由宿主递归驱动，不入 all_items）。
    """

    items: list[tuple] = field(default_factory=list)
    health: float = 25.0
    stamina: float = 5.0
    stamina_regen: float = 1.0
    cur_health: float | None = None  # None=满血开战（M5 对账默认）；
    # 整局面传回合间保留 HP（M6：combatEndDeferred 终态修正后值）
    below_master: bool | None = None  # None=沿用 ctx 默认
    placements: list | None = None
    """布局几何（board_parse.assemble 产物，与 items 一一对应；None=不绑定
    背包类物品内容物——老调用方/无几何输入向后兼容，背包类物品族 inside_items 保持空）。"""
    round: int = 1
    """当前轮（Game.curRound；S5.203 Level Up roundsPassed 输入。M5/recon
    无轮信息→默认 1；整局面 / event 分层行传实际轮）。"""
    exp_mask: object | None = None
    """受控消融编辑面掩码（S5.441；ablation.SideMask）：None=常规路径
    零影响（默认）。非空时 `_instantiate` 给各实例写 `_exp_index`/`_exp_mask`，
    `ItemBase` 受影响物查找按实例级边掩码过滤（本体消融由装置层类交换
    实现——ablation.muted_class，不经引擎）。"""
    src_perm: list[int] | None = None
    """装配序 → 输入 rows 下标的显式映射（S5.464 规范序接线；None=未重排）。

    装配面按图内规范序重排后，外部以 rows 下标引用的面（如 edge_lab 的
    `src_idx`、消融掩码的对外口径）须经本表换算，禁止直接下标（防静默漂移）。"""


@dataclass
class CombatResult:
    """战斗结算输出（schema 事件流见 result.records）。"""

    winner: int  # 0=PLAYER 1=OPPONENT
    round_result: int  # 0=Win(玩家胜) 1=Loss
    player_hp: float
    opponent_hp: float
    duration: float  # 战斗秒（activate 起）
    n_events: int
    records: list[dict[str, Any]] = field(default_factory=list)
    events: list = field(default_factory=list)
    ctx: GameContext | None = None


def build_character(ctx: GameContext, player_id: int, health: float,
                    stamina: float, stamina_regen: float) -> Character:
    ch = Character(ctx, player_id, max_health=health,
                   base_max_stamina=stamina,
                   base_stamina_regen=stamina_regen)
    return ch


def build_item_order(items: list[ItemBase],
                     rng: RngApi | None = None) -> list[ItemBase]:
    """Game.gd:2652-2668 的 shuffle+sort 面（S5.177-D 接入 shuffle 熵）。

    `duplicate()` → `shuffle()` → `sort_custom(ItemSort,"sort_TriggerPriority")`：
      - shuffle = Godot Array.shuffle 等价（Fisher-Yates 从尾到头，
        randi_range(0,i)）；真机走引擎全局流，sim 以单流 rng 等价
        （分布保真，R4 定论）；rng=None 时保留 v0 无 shuffle 行为（向后兼容）。
      - sort = 稳定降序：同优先级 tie 序 = shuffle 序（均匀）。
    该序同时决定三 pass 调用序与 EventBus handler 注册/分发序。
    """
    order = list(items)
    if rng is not None:
        for i in range(len(order) - 1, 0, -1):
            j = rng.randi_range(0, i)
            order[i], order[j] = order[j], order[i]
    order.sort(key=lambda it: it.get_trigger_priority(), reverse=True)
    return order


class SimEngine:
    """单场战斗模拟器（装配+主循环+终局收尾）。"""

    def __init__(self, seed: int = 0, below_master: bool = True,
                 max_events: int = MAX_EVENTS_DEFAULT,
                 item_metrics: bool = False) -> None:
        self.seed = seed
        self.below_master = below_master
        self.max_events = max_events
        # S5.704：item metric 时间线（快照面的 opt-in 项；默认**关**＝零记录）
        self.item_metrics = bool(item_metrics)

    def run(self, player: SimSetup, opponent: SimSetup) -> CombatResult:
        ctx = GameContext(seed=self.seed, below_master=self.below_master)
        ctx.round = max(int(player.round), int(opponent.round))
        ctx.combat_log = CombatLogSim(ctx, item_metrics=self.item_metrics)
        ctx.event_bus = EventBus(ctx)

        p_ch = build_character(ctx, 0, player.health, player.stamina,
                               player.stamina_regen)
        o_ch = build_character(ctx, 1, opponent.health, opponent.stamina,
                               opponent.stamina_regen)
        # 整局面回合间 HP 保留面（M6：玩家残血开战；对手恒满血）
        if player.cur_health is not None:
            p_ch.set_current_health(player.cur_health)
        if opponent.cur_health is not None:
            o_ch.set_current_health(opponent.cur_health)
        ctx.set_sides(p_ch, o_ch)

        player_items = self._instantiate(ctx, p_ch, player.items,
                                         getattr(player, "exp_mask", None))
        opponent_items = self._instantiate(ctx, o_ch, opponent.items,
                                           getattr(opponent, "exp_mask", None))
        # 战斗序（玩家在前 + 对手在后，Game.gd:2652-2668；shuffle 用单流 rng）
        order_p = build_item_order(player_items, ctx.rng)
        order_o = build_item_order(opponent_items, ctx.rng)
        all_items = order_p + order_o
        ctx.register_items(all_items)

        # 背包类物品内容物几何绑定（S5.152 P1-1：两层模型 L1——物品层物品每格落于
        # 某 bag 容器格；bags 只作用于本侧 items，互不串侧）
        if player.placements:
            self._bind_bag_contents(player.placements, player_items)
            self._bind_chess_geometry(player.placements, player_items)
        if opponent.placements:
            self._bind_bag_contents(opponent.placements, opponent_items)
            self._bind_chess_geometry(opponent.placements, opponent_items)

        # 放置期受影响回调（Item.gd:1420-1445 onItemAdded→onAffectedItemAdded）：
        # 动态类型登记（Corrupted Armor/Sun Armor）需在 prepare 前生效
        self._bind_affected_hooks(all_items)

        # prepareItems（Game.gd:2898-2904）
        # CombatTimer 实例先建（不 start）：Game.combatTimer 常驻节点语义——
        # item.onPrepare 可连接其 fatigue_start（Pumpkin 直译面）
        combat_timer = CombatTimer(ctx)
        # CombatLog.onPrepare（CombatLog.gd:174-192）：vanilla 由
        # `Game.connect("shop_closed", self, "onPrepare")` 触发（Game.gd:2652
        # 的 emit 先于 prepareItems）⇒ 快照点在 prepare 之前、eventNum=-1
        ctx.combat_log.on_prepare()
        p_ch.prepare()
        o_ch.prepare()
        for item in all_items:
            item.prepare()

        # activateItems（Game.gd:2905-2922；COMBAT_DELAY 裁剪）
        combat_timer.start()
        p_ch.combat_start()
        o_ch.combat_start()
        for item in all_items:
            item.pre_combat_start()
        for item in all_items:
            item.combat_start()
        for item in all_items:
            item.post_combat_start()

        # 主循环（DES）
        n_events = 0
        while not ctx.fight_ended:
            progressed = ctx.loop.run_next()
            if not progressed:
                break
            n_events += 1
            if n_events > self.max_events:
                break  # 防御：正常场疲劳保证可终结

        # endCombat 收尾（Game.combatEndDeferred 战斗子集）
        ctx.event_bus.disconnect_all()
        p_ch.combat_end()
        o_ch.combat_end()
        combat_timer.combat_end()
        round_result = ctx.round_result if ctx.round_result is not None else 1
        if round_result == 0:  # Win
            o_ch.set_current_health(0)
            p_ch.set_current_health(max(1.0, p_ch.get_current_health()))
        else:
            p_ch.set_current_health(0)
            o_ch.set_current_health(max(1.0, o_ch.get_current_health()))
        for item in all_items:
            item.combat_end()
        ctx.combat_log.on_combat_end(round_result)

        result = CombatResult(
            winner=0 if round_result == 0 else 1,
            round_result=round_result,
            player_hp=p_ch.get_current_health(),
            opponent_hp=o_ch.get_current_health(),
            duration=ctx.loop.now,
            n_events=len(ctx.combat_log.events),
            events=list(ctx.combat_log.events),
            ctx=ctx,
        )
        result.records = ctx.combat_log.to_records()
        return result

    @staticmethod
    def _bind_affected_hooks(all_items: list[ItemBase]) -> None:
        """放置期受影响边回调（Item.gd:1420-1445）：逐 owner 对主/次级/三级
        受影响名单调用 on_affected_item_added（Corrupted Armor/Sun Armor
        写动态类型；其余物品默认空实现，无副作用）。

        调用点=prepare 之前（vanilla 放置即触发，先于 prepareItems）。"""
        for owner in all_items:
            for color, getter in ((0, owner.get_affected_items),
                                  (2, owner.get_affected_items_secondary),
                                  (4, owner.get_affected_items_tertiary)):
                for target in getter():
                    owner.on_affected_item_added(target, color)

    @staticmethod
    def _bind_bag_contents(placements, items: list[ItemBase]) -> None:
        """placements（与 items 同序平行）→ 背包类物品实例 inside_items 注入。

        背包类物品内容物 = 与该背包类物品 occ 逐格相交的其它非背包类物品 placement，**按背包类物品 occ 格序
        扫描、首见去重**（vanilla `Bag.getItemsInside` → `Inventory.
        getItemsInCells(occupiedCells)`：Bag.gd:158-161 / Inventory.gd:729-740
        ——逐格取 `filledCells[cell]` 首见去重，要求 `item.placed`）。
        背包类物品 occ 序 = `master_shape`/`_rotate_shape` 的（y,x）行主序枚举
        （S5.459 真机 40/40：容器格序扫描）；同格多件（重叠布局）取**后写胜**
        （= `filledCells` 覆盖语义，与 charge/card by_cell 面同口径）。

        骑跨物按格两侧皆包含——两背包类物品同一内容物时双侧 getItemsInside 同含，
        与真机一致；bag 本身不互为内容物（棋盘两层规则）。
        """
        if len(placements) != len(items):
            return
        # cell → 物品下标（后写胜；背包类物品不入物品层）
        cell_item: dict = {}
        for j, other in enumerate(placements):
            if other.is_bag:
                continue
            for cell in other.occ:
                cell_item[cell] = j
        for i, item in enumerate(items):
            if not item.is_bag():
                continue
            inside = []
            seen: set[int] = set()
            for cell in placements[i].occ:      # 背包类物品 occ 格扫描序
                j = cell_item.get(cell)
                if j is None or j == i or j in seen:
                    continue
                seen.add(j)
                inside.append(items[j])
            item.inside_items = inside

    @staticmethod
    def _bind_chess_geometry(placements, items: list[ItemBase]) -> None:
        """B5a：Chess 棋子/棋盘几何绑定（families.bind_chess_geometry）。

        需在 item.prepare() 之前（棋子 onPrepare 连接棋盘 piece_captured、
        棋盘 onPrepare 收集棋子均依赖绑定；ChessBoard.gd:33-76）。"""
        from .families import bind_chess_geometry
        bind_chess_geometry(placements, items)

    @staticmethod
    def _instantiate(ctx: GameContext, character: Character,
                     setups: Sequence[tuple],
                     exp_mask: object | None = None) -> list[ItemBase]:
        """装配表 → 实例。三元组 (cls, spec, socket_gems) 的宿主在自身实例化
        后装载 socket 宝石（宿主与宝石同侧 character；宝石不入返回列表——
        host.socket_gems 持有，三 pass 递归驱动，Gem.gd 宿主子级语义）。

        exp_mask（S5.441 消融掩码）非空时给逐实例写 `_exp_index`（本侧
        placements 序）与 `_exp_mask`——仅查找层消费；None 不写（默认路径
        零影响）。

        尾自检（S5.682）：受影响名单按**实例槽位**匹配（`ItemBase.
        _inst_index` = 本侧构造序），装配表序必须与槽位序逐位一致（socket
        宝石构造后即 pop，不占槽位）——不一致 = 装配/实例化序漂移，硬错。"""
        items = []
        for i, entry in enumerate(setups):
            cls, spec = entry[0], entry[1]
            inst = cls(ctx, spec, character)
            if exp_mask is not None:
                inst._exp_mask = exp_mask
                inst._exp_index = i
            if len(entry) > 2 and entry[2]:
                for gem_cls, gem_spec in entry[2]:
                    gem_cls(ctx, gem_spec, character, host=inst)
            items.append(inst)
        for i, inst in enumerate(items):
            if inst._inst_index != i:
                raise RuntimeError(
                    "装配表序与实例槽位不一致（第 %d 件 %r 槽位 %r）：受影响"
                    "名单按槽位匹配，序漂移会静默错口径"
                    % (i, inst.get_name(), inst._inst_index))
        return items
