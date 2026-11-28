"""sim.mutable_state —— 一局的可写状态面与解析推进内核（S5.1251，解析推进第四步 4b）。

本模块承载 `MutableState`：**公开面（可写）的载体**，也是 `PlayerState`（不可变视图）的
来源。它由四层职责里的第一层与「推进函数」组成——盘面几何与条目操作在
`sim/board_state.PlayerBoard`、物品操作语义在 `sim/item_actions.ItemActions`、战斗装配在
`sim/combat_prepare.CombatPrepare`，三处单源在本类上组合；本模块只补「一局」这一层：
轮记账、进店钩子、熔炼结算、商店与交易状态机、开战结算与下一轮开店。

宿主契约：本类结构化满足 `sim/run_host.RunHost`（七成员：`board`／`shop`／`crafting`／
`rng`／`counters`／`log`／`cfg`）与 `sim/combat_prepare.CombatHost`（十五成员）。生产推进的
宿主曾经是 `sim/run_engine.RunEngine`（整局引擎，S5.1251 起改为本类的子类并只留对手源、
快照与终局面），解析推进 `sim/advance.py` 直接用本类。

**本模块不 import `run_engine`／`backend`**（含函数体内嵌套导入；用例以 `ast` 逐节点
断言）。随机面口径同 `sim/run_host.py`：流的全部可变状态＝`(seed, consumed)`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from .board_state import EditMode, PlayerBoard
from .classes_data import CLASS_ORDER, base_stats, get_classes_for_random, starting_items
from .combat_prepare import CombatPrepare
from .crafting import CraftingManager
from .item_actions import ItemActions
from .obs import project_shop_obs
from .player_state import PlayerState
from .rng import RngApi
from .run_config import RunConfig
from .run_face import build_state, lock_face
from .run_loadout import RunLoadoutMixin
from .run_round import RunRoundMixin
from .run_state_io import load_core_into, load_state
from .run_turn import RunTurnMixin
from .shop import ShopEngine, ShopPool
from .trade import TradeEngine

if TYPE_CHECKING:  # 仅类型面（对手源由引擎侧注入）
    from .combat_prepare import OpponentProvider


class MutableState(
    RunLoadoutMixin,
    RunRoundMixin,
    RunTurnMixin,
    PlayerBoard,
    ItemActions,
    CombatPrepare,
):
    """一局的可写状态面（`PlayerState` 是它的不可变视图）。

    成员按职责分组，链上单源：`sim/board_state.PlayerBoard`（盘面几何与条目操作）、
    `sim/item_actions.ItemActions`（物品操作语义）、`sim/combat_prepare.CombatPrepare`
    （战斗装配）、`sim/run_round.RunRoundMixin`（轮记账与进店链路）、
    `sim/run_loadout.RunLoadoutMixin`（首店 RandomLoadoutBag 链）、
    `sim/run_turn.RunTurnMixin`（开战执行与结算）。宿主契约 `sim/run_host.RunHost`
    与 `sim/combat_prepare.CombatHost` 由本类结构化满足。
    """

    @property
    def board(self) -> "MutableState":
        """盘面视图（本类自身即盘面；`state.board.*` 调用面）。"""
        return self

    @property
    def counters(self) -> "MutableState":
        """动作期计数面视图（本类自身；`RunCounters` 由本类结构化满足）。"""
        return self

    @property
    def auto_place(self) -> bool:
        """自动找位开关（`RunConfig.auto_place` 的只读面；`ItemCounters` 成员）。"""
        return bool(self.cfg.auto_place)

    def __init__(self, config: RunConfig | None = None) -> None:
        cfg = config or RunConfig()
        self.cfg = cfg
        # 随机流按「种子 + 消费序」构造（S5.1159）：流的全部可变状态是这两个
        # 整数，二者随状态面（`raw obs.meta.rng_state`）往返，引擎内无独立随机状态。
        self.rng = RngApi(seed=cfg.seed, consumed=cfg.consumed)
        super().__init__(rng=self.rng)
        self.round = 1
        self.gold = 0
        self.max_health = 0
        self.cur_health = 0
        self.stamina = 0
        self.wins = 0
        self.losses = 0
        self.tries = 0
        self.survival_mode = False  # S5.177-A：10 胜续打状态（Game.survivalMode）
        self.round_results: list[int] = []
        # S5.1283：本回合商店期已用的策略决策步数（预算关＝恒 0；开战步执行后归零）
        self.round_steps_used = 0
        self.crafting: CraftingManager | None = None
        self.shop: ShopEngine | None = None
        # S5.182 G2：商店钩子计数（boosted/active）run 级持有——ShopEngine
        # 共享同一 dict（buy 时 onBought 写入 + families 钩子写 active）
        self.hook_counters: dict[str, int] = {}
        self.trade: TradeEngine | None = None
        self.pool: ShopPool | None = None
        # S5.214b：本局有效职业（vanilla Game.curClass 等价）——
        # random_character 时 start_run 内随机选定；非随机=cfg.class_name。
        self.class_name = cfg.class_name
        self.random_class_index: int | None = None  # 本局随机选中序号（非随机=None）
        self._title_hooks_done = False  # TitleToShop 首店钩子已触发
        self.fight_log: list[dict[str, Any]] = []  # battle_outcome dicts
        self.round_logs: list[dict[str, Any]] = []
        self._cur_round_events: list[dict[str, Any]] = []
        self._cur_round_summary: dict[str, Any] | None = None
        self.opponent: OpponentProvider | None = None
        self.run_started = False
        self.finished = False
        self.last_fight_outcome: dict[str, Any] | None = None
        self.last_fight_result: Any | None = None  # 批 2 obs：CombatResult 保留面
        self.last_fight_round: int = 0  # S5.163：刚打完的轮（战斗 obs 对手面）
        # S5.171：刚打完的对手 RoundData（战斗 obs 对手面必须=实战场；
        # 旧实现 opponent_obs 重抽 → 只按 round 池、且与实战不同构）
        self.last_opp_rd: Any | None = None
        # （combat_stats 事件聚合 / dense 备料引用；battle_metrics 无 events 明细）
        self.last_fight_stats: dict[str, Any] | None = None  # 聚合缓存
        # （每场结算一次——obs 周期投影复用，免逐 obs 重扫事件流）
        # S5.238：edit items 模式（Game.inventoryEditMode，Game.gd:631）
        self.edit_mode: EditMode = EditMode.Default
        # S5.256（v4）：Default 收背包类物品连带内容登记（背包类物品 uid → 内容 uid 列表；重新上场时
        # 自动带回）。语义源 = Item.gd:2555-2576 pickup（Default 且 grabbed → 内容
        # 随背包类物品；BagLayer/ItemLayer 不连带→内容悬浮/不可拾取）。
        self.bag_carry: dict[str, list[str]] = {}

    def set_edit_mode(self, mode: int) -> dict[str, Any] | None:
        """setInventoryEditMode（Game.gd:3274-3315）。

        同模式短路（:3274-3276——不触发掉箱）；切回 Default
        （:3284-3285）→ PLAYER.INVENTORY.pushFloatingItemsToStorage()。
        返回：事件 dict / 同模式 None / 状态门控 fail dict。"""
        try:
            m = EditMode(int(mode))
        except ValueError:
            return self.log("edit_mode_fail", reason="mode")
        if not self.run_started or self.finished:
            return self.log("edit_mode_fail", reason="state")
        if self.edit_mode == m:
            return None
        self.edit_mode = m
        pushed: list[str] = []
        if m == EditMode.Default:
            pushed = self._push_floating_to_storage()
        return self.log("edit_mode", mode=int(m), pushed=pushed)

    def set_item_locked(self, uid: str, locked: bool) -> dict[str, Any]:
        """锁定 toggle（S5.270 锁保真；vanilla Item.setLocked:6002-6036）。

        策略动作 lock 的引擎面：置 BoardItem.locked 并经 CraftingManager
        断链/重检（Item.lockCombining→CraftingManager.itemRemoved /
        unlockCombining→itemAdded；placed=canCombine 门控）。storage 条目
        只置位（无合成影响）。返回事件（供 backend ack）。
        """
        assert self.crafting is not None
        for it in self.board.items:
            if it.uid != uid:
                continue
            if it.locked == locked:
                return self.log("lock_noop", item=it.identifier, locked=locked)
            self.crafting.set_locked(uid, locked)
            return self.log(
                "lock",
                item=it.identifier,
                locked=locked,
                placed=it.placed,
                avail_for_crafting=it.is_available_for_crafting(),
                can_start_recipe=it.can_start_new_recipe(),
            )
        return self.log("lock_fail", reason="no_item", uid=uid)

    def floating_push_log(self) -> list[list[str]]:
        """S5.252a E6：本局迄今掉箱记录（pushFloatingItemsToStorage 逐次 uid 列表）。

        来源=事件流：已结算轮 ``round_logs[].events`` + 当前轮 ``_cur_round_events``
        的 ``floating_to_storage`` 事件（模式归 Default / Default 落子尾巴掉箱均
        经 ``_push_floating_to_storage`` 发此事件）。供训练侧布局指标（掉箱数）
        可复现计数；新局重建 RunEngine → round_logs 重置，天然按局切分。
        """
        out: list[list[str]] = []
        for summary in self.round_logs:
            for ev in summary.get("events") or ():
                if ev.get("type") == "floating_to_storage":
                    out.append(list(ev.get("items") or ()))
        for ev in self._cur_round_events:
            if ev.get("type") == "floating_to_storage":
                out.append(list(ev.get("items") or ()))
        return out

    def start(self) -> dict[str, Any]:
        """startFreshRun+initStartInventory+第 1 轮开 shop（对手源由调用方持有）。

        RandomCharacter（Game.gd:2382-2389）：possibleClasses=
        getClassesForRandom() → Util.pickRandomElement（本行消费 1 次
        randi_range）→ instanceCharacter → initStartInventory(
        Loadout.RandomLoadout)（起始物品固定走第三组）。
        """
        if self.cfg.random_character:
            candidates = get_classes_for_random(self.cfg.last_random_class)
            self.random_class_index = int(self.rng.pick_random_element(list(candidates)))
            self.class_name = CLASS_ORDER[self.random_class_index]
            loadout = 2  # Loadout.RandomLoadout
        else:
            self.random_class_index = None
            self.class_name = self.cfg.class_name
            loadout = self.cfg.loadout
        hp, st, gold = base_stats(self.class_name)
        self.gold = gold
        self.max_health = hp
        self.cur_health = hp
        self.stamina = st
        self.round = 1
        self.wins = 0
        self.losses = 0
        self.tries = self.cfg.max_tries
        self.survival_mode = False
        self.round_results = []
        self.round_steps_used = 0
        PlayerBoard.__init__(self, rng=self.rng)
        # 起始物品（Game.gd:2293 initStartInventory）
        for name, face, x, y in starting_items(self.class_name, loadout):
            self.board.add_item(name, x, y, face * 90)
        self.crafting = CraftingManager(self.board.items)
        # 破坏性移除链清理单点（S5.331）：board.remove_item → crafting.item_removed
        # （vanilla Inventory.removeItem:648 → Item.removeFromInventory:1373-1378）
        self.board.on_item_removed = self.crafting.item_removed
        self._craft_check_all()
        self._title_hooks_done = False
        # shop 引擎（池构建一次；RandomCharacter 换职业时重建）
        if self.pool is None or self.pool.class_name != self.class_name:
            self.pool = ShopPool(self.class_name, load_exclusive=self.cfg.load_exclusive)
        self.hook_counters = {}
        self.shop = ShopEngine(
            self.pool,
            self.rng,
            round_num=self.round,
            board=self.board,
            counters=self.hook_counters,
            host=self,
        )
        # 交易面（S5.177-F）：Sellbox 连接 shop_refreshed（Sellbox.gd:60）——
        # 每次 emit（普通开店/技能轮展示/选一后刷新/reroll）掷一次。
        self.trade = TradeEngine(self, self.pool)
        self.shop.on_refreshed = self._on_shop_refreshed
        self.shop.sold_before = {}
        self.run_started = True
        self.finished = False
        self._cur_round_events = []
        self._cur_round_summary = None
        ev = self._open_round()
        self._cur_round_events.append(ev)
        return ev

    def reroll(self) -> dict[str, Any]:
        """reroll（Shop.reroll 777-830）：扣 reroll 价 → 旧槽清（记
        rerolled 记忆）→ rollItems。"""
        assert self.shop is not None
        cost = self.shop.reroll_cost()
        if self.gold < cost:
            return self.log("reroll_fail", reason="gold", cost=cost)
        # S5.176：chooseOneShop 期 reroll=放弃选择（Shop.gd:714-747 开头）
        self.shop.on_reroll()
        self.gold -= cost
        self.shop.rerolls_this_round += 1
        self.shop.rerolls_this_run += 1
        for offer in self.shop.offers:
            if offer.item is not None and not offer.bought and not offer.reserved:
                self.shop.memory.note_rerolled(offer.item.identifier, self.shop.rolls_this_run)
        self.shop._sale_slots = []
        self.shop.reset_all()
        self.shop.roll_items([])
        return self.log("reroll", cost=cost, offers=self._offer_view())

    def accept_trade(self, uid: str | None = None) -> dict[str, Any]:
        """接受交易（Sellbox.sellItem:211-231 数据面）：want 移出背包、
        give 入 storage、金币不变（不 gainGold/onItemSold）。

        uid=None → 首个匹配 want 的实例（真机 isA(descriptor) 匹配任意实例）。
        want 条目的槽内宝石先经 `_push_gems_to_storage` 回落储物箱（台账 PD-013：
        条目离板即摘槽）；want 自身是镶嵌态宝石实例时先 `_detach_socket` 摘槽
        （名表腾位与逐槽重编号，同 `unsocket` 单点）再移出。"""
        if self.trade is None:
            return self.log("trade_fail", reason="inactive")
        want_item = self._trade_want_item(uid)
        if want_item is not None:
            if want_item.is_socketed:
                self._detach_socket(want_item)
            self._push_gems_to_storage(want_item)
        info = self.trade.accept(uid)
        if info is None:
            return self.log("trade_fail", reason="no_want")
        removed = info["removed"]
        return self.log(
            "trade", want=info["want"], give=info["give"], give_uid=info["uid"], removed=removed
        )

    def _trade_want_item(self, uid: str | None) -> BoardItem | None:
        """交易 want 将被移除的条目实例（判据同 `trade.remove_want`：want 名匹配 + uid 过滤）。"""
        if self.trade is None:
            return None
        for it in self.board.items:
            if uid is not None and it.uid != uid:
                continue
            if self.trade.matches(it.identifier):
                return it
        return None

    def freeze(self, slot: int) -> dict[str, Any]:
        """冻结／解冻（reserve toggle）槽——跨轮保留（ShopOffer.onReserveButtonPressed）。

        门控 = `canPlayerReserve`（`Interface/ShopOffer.gd:449-452`）：
        `canChangeReserveState`（有实物且未购）且 `not chooseOneShop`——
        技能轮／子类轮（选一商店）冻结与解冻一律拒绝，与玩家按钮一致。
        """
        assert self.shop is not None
        if not (0 <= slot < 5):
            return self.log("freeze_fail", reason="slot")
        offer = self.shop.offers[slot]
        if offer.item is None or offer.bought:
            return self.log("freeze_fail", reason="invalid")
        if self.shop.choose_one_shop:
            return self.log("freeze_fail", reason="choose_one", slot=slot)
        offer.reserved = not offer.reserved
        return self.log(
            "freeze" if offer.reserved else "unfreeze", slot=slot, item=offer.item.identifier
        )

    def _craft_check_all(self) -> None:
        """开局装配后全量 bond 检查（起始物品构成部分配方——真机放物品
        时逐件触发 updateRecipes；起始物放置早于 manager 挂载 → 此处
        模拟逐件 add（放置序=loadout 序）。"""
        assert self.crafting is not None
        for it in list(self.board.placed_items()):
            self.crafting.item_added(it.uid)

    def log(self, type_: str, **kw: Any) -> dict[str, Any]:
        ev = {"type": type_, **kw}
        self._cur_round_events.append(ev)
        return ev

    def _offer_view(self) -> list[dict[str, Any]]:
        assert self.shop is not None
        out = []
        for offer in self.shop.offers:
            entry = {
                "slot": offer.slot_index,
                "item": offer.item.identifier if offer.item else None,
                "price": int(offer.price),
                "sale": offer.on_sale,
                "bought": offer.bought,
                "reserved": offer.reserved,
            }
            if offer.item is not None:
                # 稀有度数值面（S5.156 whole_recon L2 稀有度分布引用——事件负载
                # 扩展不进 m6.run_outcome.v1 冻结键序，rounds[].events 内容自由）
                entry["rarity"] = int(offer.item.rarity)
            out.append(entry)
        return out

    @classmethod
    def from_raw(
        cls,
        raw: Mapping[str, Any],
        *,
        cfg: RunConfig | None = None,
        opponent: Any = None,
    ) -> "MutableState":
        """raw obs（状态面全量，含 `meta._internal`）→ 可写状态面。

        `cfg` 缺省取 raw 自带的 `run_state.cfg` 与随机流位置；对手源不进公开面，
        由调用方注入（机会节点面，见 `825/端到端训练计划.md §三`）。
        """
        state = build_state(raw)
        return load_state(state, cfg=cfg, opponent=opponent)

    def to_raw(
        self,
        seq: int = 0,
        *,
        ts: int = 0,
        opponent_src: str = "mirror",
        rating: float = 0.0,
    ) -> dict[str, Any]:
        """可写状态面 → raw obs（`sim/obs.py::project_shop_obs` 同一投影面）。

        锁面（条目顶层 `locked`）取条目真值 `BoardItem.locked`（`sim/run_face.lock_face`），
        与引擎侧协议面投影同源；投影函数的 `locks` 形参因此不从别处另存字典。
        """
        return project_shop_obs(
            self,
            int(seq),
            ts=int(ts),
            opponent_src=opponent_src,
            locks=lock_face(self),
            rating=rating,
        )

    def to_state(
        self,
        seq: int = 0,
        *,
        ts: int = 0,
        rating: float = 0.0,
    ) -> PlayerState:
        """可写状态面 → `PlayerState`（不可变公开面视图）。

        `seq`／`ts` 是观测面信封序号（由调用方持有，不属转移状态）；`rating` 是本局
        起点段位分（`meta.rating`，单局内不变）。
        """
        return PlayerState.from_raw(self.to_raw(seq, ts=ts, rating=rating))
