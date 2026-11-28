"""sim.shop_sampler —— 商店生成抽样器（S5.1206，分层第三层）。

分层口径见 `825/设计-观测面-v8.md §九`：`ShopSampler` 是第三层——以公开面装载量
（持有物、账本、钩子计数、`(seed, consumed)` 流位置）为输入，直接给出 5 槽刷新
分布与逐槽打折判定。**它不 import `run_engine`／`backend`／`shop`**：池与规则来自
`sim/shop_data.py`，随机流来自 `sim/rng.py`，机会节点登记来自 `sim/chance.py`。

`sim/shop.py::ShopEngine` 继承本类，只补状态机面（进店分支、购买、技能/子类轮、
冻结暂存）；生成逻辑因此只有一份实现，引擎与解析面在同一 `(seed, consumed)`
流位置上逐位相同。

rng 消费序（模拟器纪律：同源码机制序；每槽 = rarity roll → 候选加权 roll →
setItem 时 sale roll；首店 saleSlots 强制不消费 rng、不清 saleAcc）：

S5.176 实现面（68 行为面 P0-3/P1-7/P1-8/P1-9）：
  1. **技能轮/子类轮**：在 `sim/shop.py` 状态机面。
  2. **unique 槽容量**（ItemBook.gd:1462-1487）：见 `get_unique_slots`。
  3. **客户卡 highRoll**（Shop.gd:433-453）：见 `get_high_roll_buckets`。
  4. **持有物商店修饰**（Shop.gd:454-602）：gate_item_roll／权重因子／roll_sale。
  5. **物品进店跨轮效果**（S5.176b）：由状态机面逐件派发。

数据面键：identifier=CSV name（运行时键，同 families REGISTRY）。
"""

from __future__ import annotations

import itertools
from dataclasses import replace

from layout.item_data_csv import identifier_of

from . import chance as chance_probe
from .classes_data import CLASS_ORDER
from .prices import sell_price
from .rng import RngApi
from .run_host import roll_flip, roll_index, roll_shuffle, roll_weighted, scan_owned
from .shop_data import (
    _BADGE_OF_CLASS,
    _HAMMER_BADGES,
    _match_weight_rule,
    BAG_PITY_TIMER,
    CUSTOMER_CARD,
    FEDORA,
    FORGING_HAMMER,
    GateRule,
    MEGA_CLOVER,
    NORMAL_SLOTS,
    NOT_ENCOUNTERED,
    PLATIN_CARD,
    PUZZLE_BADGE,
    PUZZLEBOX,
    REROLL_THRESHOLD1,
    REROLL_THRESHOLD2,
    SHOP_HOOKS,
    SPIRIT_BELLS,
    SPIRIT_COMPANIONS,
    STAR_OF_COURAGE,
    STONE_BADGE,
    TOOLBOX,
    UNIQUELY_UNIQUE,
    UNIQUE_CHANCES,
    counter_key,
    counter_value,
    cur_shop_classes,
    rarity_odds_for_round,
    sale_bonus_of,
    sale_chance_of,
    ShopItem,
    ShopMemory,
    ShopOffer,
    ShopPool,
    ShopRollError,
)


class FacePiece:
    """公开面一件（持有物查询面的 duck-type：`identifier`／`placed`／`gems`／`is_socketed`）。"""

    __slots__ = ("gems", "identifier", "is_socketed", "placed")

    def __init__(
        self, identifier: str, *, placed: bool, gems=(), is_socketed: bool = False
    ) -> None:
        self.identifier = str(identifier)
        self.placed = bool(placed)
        self.gems = tuple(str(g) for g in gems)
        self.is_socketed = bool(is_socketed)


class FaceBoard:
    """持有物查询面（`PlayerBoard` 的 duck-type：只要 `.items` 列表）。

    条目序＝引擎 `board.items` 的插入序（按 `instance_id` 升序还原）；
    `add_item` 缺省 → 购买生成链（`OnBoughtGenerate`）在解析面不可用（缺口见报告）。
    """

    __slots__ = ("items",)

    def __init__(self, items=()) -> None:
        self.items: list[FacePiece] = list(items)

    @classmethod
    def of_state(cls, state, *, storage_scan=None) -> "FaceBoard":
        """`PlayerState` → 持有物查询面（镶嵌态条目以 `is_socketed=True` 入表）。"""
        rows: list[tuple[int, FacePiece]] = []
        for piece in state.board:
            rows.append(
                (
                    int(piece.instance_id),
                    FacePiece(
                        identifier_of(int(piece.gid)),
                        placed=True,
                        gems=piece.gems,
                        is_socketed=bool(piece.socketed),
                    ),
                )
            )
        for entry in state.storage:
            rows.append(
                (
                    int(entry.instance_id),
                    FacePiece(
                        identifier_of(int(entry.gid)),
                        placed=False,
                        gems=entry.gems,
                        is_socketed=bool(entry.socketed),
                    ),
                )
            )
        rows.sort(key=lambda row: row[0])
        return cls([piece for _iid, piece in rows])


class ShopSampler:
    """商店生成抽样器（5 槽刷新 ＋ 逐槽打折 ＋ 账本累计）。"""

    def __init__(
        self,
        pool: ShopPool,
        rng: RngApi,
        *,
        round_num: int = 1,
        board=None,
        counters: dict[str, int] | None = None,
        on_refreshed=None,
        host=None,
    ) -> None:
        self.pool = pool
        self.rng = rng
        # 生成面宿主（`sim/run_host.py::RunHost`）：商店侧生成（买后八链、G9 生成）
        # 经它读 run 级状态；`from_state` 装载的抽样器无宿主，走生成面时硬报错。
        self.host = host
        # shop_refreshed 信号面（S5.177-F）：emit 点三处（Shop.gd:303/351/
        # 595）——Sellbox 交易掷骰挂钩；None=无订阅者。
        self.on_refreshed = on_refreshed
        self.memory = ShopMemory()
        self.offers: list[ShopOffer] = [ShopOffer(i) for i in range(NORMAL_SLOTS)]
        self.rerolls_this_round = 0
        self.rerolls_this_run = 0
        self.rolls_this_run = 0
        self.sale_acc = 0.0
        self.unique_acc = 0.0
        self.items_bought_this_round = 0
        self.round_num = round_num
        self.rolled_items: list[ShopItem] = []
        self.unique_slots: list[int] = []
        self.sold_before: dict[str, bool] = {}  # SELLBOX 卖出记忆面（v1 只读）
        self._sale_slots: list[int] = []
        # ---- S5.176 新增面 ----
        self.board = board  # 玩家持有物查询（duck-typed：.items 列表，
        #                             每项 .identifier / .placed）；None=空
        self._stashed: list[tuple[ShopItem | None, bool, str]] = []
        # counters：run 级注入（RunEngine.hook_counters）——同一 dict
        # 对象共享，buy 时 onBought 计数写入对 run 可见（S5.182 G2）
        self.hook_counters: dict[str, int] = counters if counters is not None else {}
        # 浮点累加器（King 保底 chanceAcc 等；生成面读写，`sim/generate.py`）
        self.chance_accumulators: dict[str, float] = {}
        self._owned_cache: dict[str, int] = {}
        self._inventory_cache: dict[str, int] = {}
        self._storage_cache: dict[str, int] = {}
        self._common_melee = 0
        self.last_gate_candidates: list[ShopItem] = []
        # 选一店态（技能/子类轮）：槽已由状态机面就位 → refresh 不重掷
        self.choose_one_shop = False
        # curShopClasses（ItemBook.updateClass 1674-1717）：构造期=职业位；
        # 每次 roll/技能池前由 _compute_cur_shop_classes 按徽章重算。
        self.cur_shop_classes = pool.class_bit

    # -------------------------------------------------- 公开面装载
    @classmethod
    def from_state(
        cls, state, *, seed: int, consumed: int, load_exclusive: bool = True, sale_slots=()
    ) -> "ShopSampler":
        """`PlayerState`（公开面）＋ `(seed, consumed)` → 抽样器。

        装载量＝持有物（`FaceBoard`）＋商店账本（记忆游标、`rolls_this_run`、
        `sale_acc`／`unique_acc` 补偿、`bag_pity`、`sold_before`）＋钩子计数
        （`meta.hook_counters`）＋`rerolls_*`＋冻结槽位。`sale_slots` 是首店强制
        打折槽残留（未进公开面，见报告缺口清单）。
        """
        ledger = state.meta.shop_ledger
        pool = ShopPool(
            CLASS_ORDER[int(state.meta.selected_class)], load_exclusive=bool(load_exclusive)
        )
        sampler = cls(
            pool,
            RngApi(seed=int(seed), consumed=int(consumed)),
            round_num=int(state.meta.round),
            board=FaceBoard.of_state(state),
            counters={str(k): int(v) for k, v in state.meta.hook_counters},
        )
        sampler.memory.encountered = dict(ledger.memory_encountered)
        sampler.rolls_this_run = int(ledger.rolls_this_run)
        sampler.sale_acc = float(ledger.sale_acc)
        sampler.unique_acc = float(ledger.unique_acc)
        sampler.sold_before = {str(k): bool(v) for k, v in ledger.sold_before}
        # bag pity 计数器（`Game.gd:200` 的 run 级字段；raw obs 以 bag_pity 导出）
        sampler._bag_pity_counter = int(ledger.bag_pity)
        sampler.rerolls_this_round = int(state.meta.rerolls_this_round)
        sampler.rerolls_this_run = int(state.meta.rerolls_this_run)
        sampler.choose_one_shop = bool(state.meta.choose_one_shop)
        for slot in state.shop:
            offer = sampler.offers[int(slot.slot)]
            offer.reserved = bool(slot.reserved)
            offer.bought = bool(slot.bought)
            offer.on_sale = bool(slot.on_sale)
            if int(slot.gid) >= 0:
                item = pool.by_name(str(slot.name))
                if item is None:
                    raise ShopRollError("公开面商店槽标识不在池表内：%r" % (slot.name,))
                offer.item = item
        sampler._sale_slots = [int(i) for i in sale_slots]
        sampler._refresh_owned_cache()
        return sampler

    # -------------------------------------------------------- 刷新生成
    def reset_all(self) -> None:
        """resetAll（ShopOffer.reset 342-361）：reserved 槽保留（冻结跨轮）。"""
        for o in self.offers:
            if not o.reserved:
                o.clear()

    def refresh(self) -> None:
        """showNormalShop 面（318-324）：resetAll + unstash（reserved 槽
        跨轮恢复）+ rollItems(highRollBuckets, uniqueSlots)。

        chooseOneShop 期（技能/子类轮）：槽已由 show*Shop 就位 → 不刷新
        （Shop.gd openShop 分支同构）。"""
        if self.choose_one_shop:
            return
        self.reset_all()
        # 参数求值序同源码 rollItems(getHighRollBuckets(), getUniqueSlots())
        high = self.get_high_roll_buckets()
        uniq = self.get_unique_slots()
        self.roll_items(uniq, high)

    def reroll_cost(self) -> int:
        if self.rerolls_this_round < REROLL_THRESHOLD1:
            return 1
        if self.rerolls_this_round < REROLL_THRESHOLD2:
            return 2
        return 3

    # -- 每轮初始化（原 openShop 的生成态部分）-------------------------------
    def begin_round(self, round_num: int) -> None:
        """进入商店当轮的生成态初始化 + 首店（Shop.gd:147-195 的账本与打折面）。

        - 首店（round 1 且本轮未 reroll）：saleSlots=随机 2 槽强制打折
          （154-160：indices shuffle 前 2）；
        - 记忆/补偿计数跨轮保留（run 级）。
        """
        self.round_num = round_num
        self.rerolls_this_round = 0
        self.items_bought_this_round = 0
        self.rolled_items = []
        self.unique_slots = []
        self._sale_slots = []
        if self._is_first_shop():
            idxs = list(range(NORMAL_SLOTS))
            self._shuffle(idxs)
            # 首店强制 2 槽打折：洗牌后取前 2 槽 ⇒ 等概率的 2 元子集（判决点可解析）
            sale = tuple(sorted(idxs[:2]))
            combos = [tuple(c) for c in itertools.combinations(range(NORMAL_SLOTS), 2)]
            pos = combos.index(sale) if sale in combos else 0
            pos = chance_probe.site_labeled(
                "shop.first_sale_slots",
                [str(c) for c in combos],
                [1.0 / len(combos)] * len(combos),
                pos,
            )
            self._sale_slots = list(combos[pos])

    def _is_first_shop(self) -> bool:
        """isFirstShop（Shop.gd:469-471）：round1 且本轮 reroll==0。"""
        return self.round_num == 1 and self.rerolls_this_round == 0

    def _notify_refreshed(self) -> None:
        """shop_refreshed emit 面（Shop.gd:303/351/595）——rollTrades 挂钩。"""
        if self.on_refreshed is not None:
            self.on_refreshed()

    # ---------------------------------------------------- 持有物查询面
    def _iter_board_items(self):
        board = self.board
        if board is None:
            return []
        return [
            it
            for it in (getattr(board, "items", []) or [])
            if not getattr(it, "is_socketed", False)
        ]

    def _refresh_owned_cache(self) -> None:
        """持有物计数缓存（owned=棋盘+storage；inventory=在场棋盘；
        storage=背包态 placed=False——S5.204-B3-D StorageBox 面）。

        扫描实现单源在 `sim/run_host.py::scan_owned`（生成面与商店面共用）。"""
        scan = scan_owned(self._iter_board_items(), self.pool)
        self._owned_cache = scan.as_owned_cache()
        self._inventory_cache = dict(scan.inventory)
        self._storage_cache = dict(scan.storage)
        self._common_melee = int(scan.common_melee)

    def _compute_cur_shop_classes(self) -> int:
        """curShopClasses 重算（ItemBook.updateClass 1674-1717；B3/S5.185）。

        vanilla 在徽章增删时重建 curShopItems；sim 棋盘变动同步，故在
        消费点（roll_items/getRandomSkills）按持有组成纯函数重算一次。
        """
        self.cur_shop_classes = cur_shop_classes(self._iter_board_items(), self.pool.class_bit)
        return self.cur_shop_classes

    def _owned_count(self, identifier: str, *, inventory_only: bool = False) -> int:
        src = self._inventory_cache if inventory_only else self._owned_cache
        return src.get(identifier, 0)

    def _has_owned(self, identifier: str, *, inventory_only: bool = False) -> bool:
        return self._owned_count(identifier, inventory_only=inventory_only) > 0

    def _inventory_counts(self) -> dict[str, int]:
        return self._inventory_cache

    def _on_screen_uniques(self) -> set[str]:
        """getOnScreenUniques（ItemBook.gd:1430-1456）：棋盘+storage+
        商店槽的 randomUniquePool 物品 descriptor 去重集。"""
        out: set[str] = set()
        for it in self._iter_board_items():
            ident = getattr(it, "identifier", None)
            if not ident:
                continue
            item = self.pool.by_name(ident)
            if item is not None and item.random_unique_pool:
                out.add(ident)
        for o in self.offers:
            if o.item is not None and o.item.random_unique_pool:
                out.add(o.item.identifier)
        return out

    def max_uniques(self) -> int:
        """getMaxUniques（ItemBook.gd:1472-1487）：1 + Platin Customer
        Card 数（棋盘）+ Uniquely Unique(uniquest) + Fedora(uniquest)。"""
        self._refresh_owned_cache()
        uniques = 1 + self._owned_count(PLATIN_CARD, inventory_only=True)
        for ident, param in ((UNIQUELY_UNIQUE, "uniquest"), (FEDORA, "uniquest")):
            if self._has_owned(ident, inventory_only=True):
                descr = self.pool.by_name(ident)
                if descr is not None:
                    uniques += int(descr.p(param))
        return uniques

    def num_uniques(self) -> int:
        """getNumUniques（ItemBook.gd:1462-1469）：在屏 unique 去重数。"""
        self._refresh_owned_cache()
        return len(self._on_screen_uniques())

    def unique_chance(self) -> float:
        """getUniqueChance（Shop.gd:403-424）：基础表 + 持有物 uniques
        加成（Mega Clover/Platin Card/Star of Courage/Uniquely Unique/
        Fedora；CustomRules BonusTreasures 训练语境=0）。"""
        self._refresh_owned_cache()
        chance = UNIQUE_CHANCES[min(self.round_num - 1, len(UNIQUE_CHANCES) - 1)]
        if self._has_owned(MEGA_CLOVER, inventory_only=True):
            chance += self._p(MEGA_CLOVER, "uniques") / 100.0
        chance += (
            self._owned_count(PLATIN_CARD, inventory_only=True)
            * self._p(PLATIN_CARD, "uniques")
            / 100.0
        )
        chance += (
            self._owned_count(STAR_OF_COURAGE, inventory_only=True)
            * self._p(STAR_OF_COURAGE, "uniques")
            / 100.0
        )
        if self._has_owned(UNIQUELY_UNIQUE, inventory_only=True):
            chance += self._p(UNIQUELY_UNIQUE, "uniques") / 100.0
        if self._has_owned(FEDORA, inventory_only=True):
            chance += self._p(FEDORA, "uniques") / 100.0
        return chance

    def _p(self, identifier: str, param: str) -> float:
        descr = self.pool.by_name(identifier)
        return descr.p(param) if descr is not None else 0.0

    def get_high_roll_buckets(self) -> list[int]:
        """getHighRollBuckets（Shop.gd:433-453）：每张持有（棋盘）
        Customer Card 随机选一非 reserved 槽 +1。"""
        self._refresh_owned_cache()
        buckets = [0] * NORMAL_SLOTS
        free = [i for i, o in enumerate(self.offers) if not o.reserved]
        if not free:
            return buckets
        for _ in range(self._owned_count(CUSTOMER_CARD, inventory_only=True)):
            buckets[free[self._pick_random_idx(free)]] += 1
        return buckets

    def _get_free_slot(self, excluded: list[int]) -> int:
        """getFreeSlot（Shop.gd:458-465）：非 reserved 槽减 excluded 首项。"""
        for i, o in enumerate(self.offers):
            if not o.reserved and i not in excluded:
                return i
        return -1

    # -------------------------------------------------------- 刷新生成
    def roll_items(
        self,
        unique_slots: list[int] | None = None,
        high_roll_buckets: list[int] | None = None,
        triggering_item: ShopItem | None = None,
    ) -> None:
        """rollItems 直译（Shop.gd:478-602）。消费序同源码机制序。

        unique_slots=None → 由 getUniqueSlots 计算（普通店）；显式 [] 表示
        不产 unique 槽（reroll 路径）；high_roll_buckets=None → 由
        getHighRollBuckets 计算（客户卡）；triggering_item=选一的子类/技能
        物品（带 getGatedDescriptor → 追加 gated 槽）。"""
        unique_slots = unique_slots if unique_slots is not None else []
        high_roll_buckets = (
            high_roll_buckets if high_roll_buckets is not None else self.get_high_roll_buckets()
        )
        self._refresh_owned_cache()
        self._compute_cur_shop_classes()
        # gate_item_roll（Shop.gd:482-485）：持有物 rollShopChance →
        # gateItemCandidates → shuffle（真机引擎全局流，sim 单流近似）
        gate_candidates = self._collect_gate_items()
        self.last_gate_candidates = gate_candidates
        self.rolls_this_run += 1
        rolled: list[ShopItem] = []
        rarity_odds = rarity_odds_for_round(self.round_num)

        # gated 槽分配（Shop.gd:489-517）：triggering 优先，再逐候选
        gated_slots: dict[int, ShopItem] = {}
        excluded = list(unique_slots)
        if triggering_item is not None:
            hook = SHOP_HOOKS.get(triggering_item.identifier)
            if hook is not None and hook.gate is not None:
                slot = self._get_free_slot(excluded)
                if slot >= 0:
                    gated_slots[slot] = triggering_item
                    excluded.append(slot)
        for gate_item in gate_candidates:
            slot = self._get_free_slot(excluded)
            if slot < 0:
                break
            gated_slots[slot] = gate_item
            excluded.append(slot)

        # forging hammer（Shop.gd:519-529）：全职业 flip 消费——非
        # Berserker 概率 ×0.7（Reaper：0.2×0.7=0.14 首遇 / 0.07×0.7=
        # 0.049 常态）；canGetForgingHammer（B3/S5.185：非 Berserker
        # 需 Wolf/Rainbow/Bag of Giving 在棋盘，Berserker 需无 Stone
        # Badge）→ 未过门无槽但 flip 已消费（源码序 flip→canGet）。
        forging_slot = -1
        odds = 0.07
        if self.memory.encountered.get(
            "Forging Hammer", NOT_ENCOUNTERED
        ) == NOT_ENCOUNTERED and not self.sold_before.get("Forging Hammer", False):
            odds = 0.2
        if self.pool.class_name != "Berserker":
            odds *= 0.7
        if self._flip(odds, site="shop.forge") and self._can_get_forging_hammer():
            slot = self._get_free_slot(excluded)
            if slot >= 0:
                forging_slot = slot
                excluded.append(slot)

        for i, offer in enumerate(self.offers):
            if offer.reserved:
                continue
            if i in unique_slots:
                item = self._roll_unique()
            else:
                rarity = self._roll_rarity(rarity_odds)
                rarity = min(4, rarity + high_roll_buckets[i])
                if self._is_first_shop() and i == 4 and not self._has_weapon(rolled):
                    item = self._roll_weapon(rarity, rolled)
                elif self._is_first_shop():
                    item = self._roll_non_bag(rarity, rolled)
                elif i in gated_slots:
                    item = self._gated_descriptor(gated_slots[i], rarity, high_roll_buckets[i])
                elif i == forging_slot:
                    item = self.pool.by_name("Forging Hammer")
                elif self._bag_pity() >= BAG_PITY_TIMER:
                    item = self._roll_bag(rarity, rolled)
                    self._reset_bag_pity()
                else:
                    item = self._roll_item(rarity, rolled)
                    if item is not None and item.is_bag:
                        self._reset_bag_pity()
                    elif item is not None:
                        self._bump_bag_pity()
                if item is None:
                    continue
            rolled.append(item)
            self.memory.note_rolled(item.identifier, self.rolls_this_run)
            self._set_offer(i, item)
        self.rolled_items = rolled
        self._notify_refreshed()  # Shop.gd:595（rollItems 末尾）

    # ---- 槽位动作（sale 判定/卖出语义 = ShopOffer.calcPrice 面）----
    def _set_offer(self, i: int, item: ShopItem) -> None:
        offer = self.offers[i]
        offer.item = item
        offer.bought = False
        offer.sale_mode = 0  # SaleMode.Roll
        offer.restock_from = -1  # 换槽即复位补货触发件（S5.1363）
        # 报价实例持久位（S5.324 批 4，(b)）：真机 ShopOffer.setItem →
        # add_child → Item._ready → MagicRing.randEffects（Util.rng）；
        # 消费时刻 = 报价生成（rarity/候选 roll 后、calcPrice 前）。
        offer.pd = ""
        from .families import PD_RING_NAMES, roll_ring_pd  # 局部：防循环导入

        if item.identifier in PD_RING_NAMES:
            offer.pd = roll_ring_pd(self.rng, int(item.p("effects") or 0))
        offer.on_sale = self._calc_sale(i, item)

    def _calc_sale(self, i: int, item: ShopItem) -> bool:
        """ShopOffer.calcPrice（223-246）+ Shop.rollSale（765-789）。

        规则：salePrice<normalPrice 才 roll（源码 `and` 短路——价 1 物品
        不消费 saleSlots、不动 saleAcc）；首店强制 saleSlots 直接 sale
        并**早退**（767-770：不消费 rng、**不清 saleAcc**）；
        flip(saleChance) 中 → sale；未中 saleAcc += saleChance，
        >1.3 保底 sale；isSale 时 saleAcc 清零（785-786）。
        saleChance=(0.1+bonusSaleChance)×getSalesMultiplier（774-776）——
        saleAcc 累计的是**乘后**值。
        """
        sale_price = sell_price(item.price)
        if not (sale_price < item.price):
            return False
        if getattr(self, "_sale_slots", None) and i in self._sale_slots:
            self._sale_slots.remove(i)
            return True
        chance = self._sale_chance(item)
        if self._flip(chance, site="shop.sale"):
            self.sale_acc = 0.0
            return True
        self.sale_acc += chance
        if self.sale_acc > 1.3:
            self.sale_acc = 0.0
            return True
        return False

    def _sale_chance(self, item: ShopItem) -> float:
        """getSaleChance（Shop.gd:390-401）+ getSalesMultiplier（774-776）。

        判据单源 `sim/shop_data.sale_chance_of`（非引擎纯函数；解析视图
        `sim/analytic_view` 由公开面重算同一式，零差异）。
        """
        inventory, storage = self.owned_scan()
        return sale_chance_of(
            item, inventory, storage, self.round_num, self.hook_counters, self.pool
        )

    def owned_scan(self) -> tuple[list[str], list[str]]:
        """持有件扫描序（在场／背包态两份 identifier 序列）。

        序＝`board.items` 的插入序：在场（非镶嵌件）进第一份、背包态进第二份；
        与 `_refresh_owned_cache` 的遍历口径同源，但直接从持有面取（不依赖缓存
        刷新时机），供概率判据的纯函数面复用。
        """
        inventory: list[str] = []
        storage: list[str] = []
        for it in self._iter_board_items():
            ident = getattr(it, "identifier", None)
            if not ident:
                continue
            if getattr(it, "placed", False):
                inventory.append(str(ident))
            else:
                storage.append(str(ident))
        return inventory, storage

    # ---- S5.176 持有物钩子执行（pre_item_roll/item_rolled/roll_sale/gate）----
    def _hook_idents(self, has):
        """逐持有实例产出 (ident, count)：在场（placed）恒参与；背包态
        （placed=False）仅当钩子定义了 *_storage 变体（hook.storage，
        Item.gd:1619-1620 connectIfExists 语义）。"""
        for ident, count in self._inventory_cache.items():
            hook = SHOP_HOOKS.get(ident)
            if hook is not None and has(hook):
                yield ident, count
        for ident, count in self._storage_cache.items():
            hook = SHOP_HOOKS.get(ident)
            if hook is not None and hook.storage and has(hook):
                yield ident, count

    def _hook_weight_factor(self, item: ShopItem) -> float:
        """pre_item_roll：逐持有实例执行 onItemRoll 权重因子。"""
        factor = 1.0
        if not self._inventory_cache:
            return factor
        for ident, count in self._inventory_cache.items():
            hook = SHOP_HOOKS.get(ident)
            if hook is None or not hook.weight:
                continue
            src = self.pool.by_name(ident)
            for _ in range(count):
                for rule in hook.weight:
                    if not _match_weight_rule(
                        rule, item, self._owned_cache, self.hook_counters, ident
                    ):
                        continue
                    if rule.factor_param and src is not None:
                        factor *= src.p(rule.factor_param, 1.0)
                    else:
                        factor *= rule.factor
        return factor

    def _hook_sale_bonus(self, item: ShopItem) -> float:
        """roll_sale：逐持有实例执行 onSaleRoll → bonusSaleChance。

        判据单源 `sim/shop_data.sale_bonus_of`（非引擎纯函数）。
        """
        inventory, storage = self.owned_scan()
        return sale_bonus_of(
            item, inventory, storage, self.round_num, self.hook_counters, self.pool
        )

    def _collect_gate_items(self) -> list[ShopItem]:
        """gate_item_roll（Shop.gd:482-485 + Item.onGateItemRoll）：
        持有（棋盘）且有 GateRule 的物品逐实例 rollShopChance
        （chanceRng.rollPercent(shopChance)；sim 用主 rng.flip 近似）→
        候选 → shuffle。"""
        cands: list[ShopItem] = []
        for ident, count in self._hook_idents(lambda h: h.gate is not None):
            hook = SHOP_HOOKS[ident]
            src = self.pool.by_name(ident)
            if src is None:
                continue
            if (
                hook.gate.counter
                and counter_value(self.hook_counters, hook.gate.counter, ident) <= 0
            ):
                continue
            for _ in range(count):
                if self._flip(src.shop_chance / 100.0, site="shop.gate_item_roll"):
                    cands.append(src)
        self._shuffle(cands, site="shop.gate_order")
        return cands

    def _notify_item_rolled(self, item: ShopItem | None) -> None:
        """item_rolled（ItemBook.gd:550，randomItemOfRarity 末尾）：逐持有
        实例执行 onItemRolled → 该实例 boosted 计数递减（S5.182 G2）。

        sim 计数键=per-source（"名@来源"）；缺省回落扁平同名键（兼容
        手工注入面）。多实例=per-source 键累加、逐实例各减 1。"""
        if item is None or not self._inventory_cache:
            return
        for ident, count in self._inventory_cache.items():
            hook = SHOP_HOOKS.get(ident)
            if hook is None or not hook.weight:
                continue
            for rule in hook.weight:
                if not rule.counter:
                    continue
                plain = replace(rule, counter="")
                if not _match_weight_rule(plain, item, self._owned_cache, {}):
                    continue
                key = counter_key(rule.counter, ident)
                if key not in self.hook_counters:
                    key = rule.counter
                for _ in range(count):
                    cur = self.hook_counters.get(key, 0)
                    if cur > 0:
                        self.hook_counters[key] = cur - 1

    def _gated_descriptor(
        self, gate_item: ShopItem, rarity: int, high_roll: int
    ) -> ShopItem | None:
        """getGatedDescriptor 各物品直译（Shop.gd:556-565 分支）。"""
        hook = SHOP_HOOKS.get(gate_item.identifier)
        rule = hook.gate if hook is not None else None
        if rule is None:
            return None
        mode = rule.mode
        if mode == "pick":
            return self.pool.by_name(
                rule.pool[self._pick_random_idx(list(rule.pool), site="shop.gated.pick")]
            )
        if mode == "fixed":
            return self.pool.by_name(rule.fixed)
        if mode == "bowl":
            # BowlofTreats.gd:28-41：rarity>=Legendary → 随机 Common/Rare/Epic
            if rarity >= 3:
                rarity = [0, 1, 2][self._pick_random_idx([0, 1, 2], site="shop.gated.bowl")]
            for r, name in rule.rarity_map:
                if r == rarity:
                    return self.pool.by_name(name)
            return self.pool.by_name(rule.rarity_map[0][1])
        if mode == "deck":
            # DeckofCards.gd:82-101：Rare 50% Reverse；Epic 30% The Fool；
            # Godly 50% Joker（showExclusiveContent=load_exclusive）
            if (
                rarity == 1
                and self.pool.load_exclusive
                and self._flip(0.5, site="shop.gated.deck_rare")
            ):
                return self.pool.by_name("Reverse")
            if rarity == 2 and self._flip(0.3, site="shop.gated.deck_epic"):
                return self.pool.by_name("The Fool")
            if (
                rarity == 4
                and self.pool.load_exclusive
                and self._flip(0.5, site="shop.gated.deck_godly")
            ):
                return self.pool.by_name("Joker")
            for r, name in rule.rarity_map:
                if r == rarity:
                    return self.pool.by_name(name)
            return self.pool.by_name(rule.rarity_map[0][1])
        if mode == "box":
            return self._box_gem_descriptor(high_roll)
        if mode == "frozen":
            idx = self._weighted_index(list(rule.weights), site="shop.gated.frozen")
            return self.pool.by_name(rule.pool[idx])
        if mode == "chess":
            return self._chess_descriptor(rarity, rule)
        if mode == "pets":
            return self._pets_descriptor(rarity)
        if mode == "staff":
            if not self.pool.staffs:
                return None
            return self.pool.staffs[
                self._pick_random_idx(self.pool.staffs, site="shop.gated.staff")
            ]
        if mode == "crafted":
            return self._crafted_descriptor(rarity)
        return None

    def _box_gem_descriptor(self, num_high_rolls: int) -> ShopItem | None:
        """BoxofRiches.getGatedDescriptor（1-48）：25% 按轮表 rarity，
        否则 gemOdds 加权（16/8/2/1/0.5）且不超过表非零稀有度数；
        +numHighRolls → getGemOfRarity（gemsForRarity pickRandomElement）。"""
        odds = rarity_odds_for_round(self.round_num)
        if self._flip(0.25, site="shop.gated.box_table"):
            rarity = self._roll_rarity(odds)
        else:
            max_rarity = -1
            for p in odds:
                if p > 0:
                    max_rarity += 1
            rarity = min(
                max_rarity,
                self._weighted_index([16.0, 8.0, 2.0, 1.0, 0.5], site="shop.gated.box_gem_rarity"),
            )
        rarity = min(4, rarity + num_high_rolls)
        # S5.186：vanilla 池 = gemsForRarity（仅 gateItem==Box of Riches），
        # 非 gemsByRarity（后者含 Lump of Coal 等非 gate 宝石）
        pool = self.pool.gems_for_rarity[rarity] or self.pool.gems_for_rarity[0]
        if not pool:
            return None
        return pool[self._pick_random_idx(pool, site="shop.gated.box_gem")]

    def _chess_descriptor(self, rarity: int, rule: GateRule) -> ShopItem | None:
        """ChessBoard.getGatedDescriptor（186-208）：Godly 50% 升格；
        黑白棋子按持有数比较选色，相等时 flip。"""
        black = rule.pool[:6]
        white = rule.pool[6:]
        num_black = sum(self._owned_count(n) for n in black)
        num_white = sum(self._owned_count(n) for n in white)
        if rarity == 4 and self._flip(0.5, site="shop.gated.chess_upgrade"):
            rarity += 1
        idx = min(rarity, 5)
        if num_black > num_white:
            return self.pool.by_name(white[idx])
        if num_white > num_black:
            return self.pool.by_name(black[idx])
        return self.pool.by_name(
            (white if self._flip(0.5, site="shop.gated.chess_color") else black)[idx]
        )

    def _pets_descriptor(self, rarity: int) -> ShopItem | None:
        """SpeakwithAnimals.getGatedDescriptor（33-41）：petDescriptors
        [rarity] shuffle 后取首个（spirit companion 超限跳过）。"""
        pets = list(self.pool.pets_by_rarity[min(rarity, 5)])
        self._shuffle(pets, site="shop.gated.pets_pool")
        for pet in pets:
            if pet.identifier in SPIRIT_COMPANIONS and not self._can_have_more_spirits():
                continue
            return pet
        return pets[0] if pets else None

    def _can_have_more_spirits(self) -> bool:
        """canHaveMoreCompanions（ItemBook.gd:1604-1626）：未持
        Spirit Bells 时 spirit 伴随唯一。"""
        if self._has_owned(SPIRIT_BELLS):
            return True
        return not any(self._has_owned(n) for n in SPIRIT_COMPANIONS)

    def _crafted_descriptor(self, rarity: int) -> ShopItem | None:
        """FurciferPrime.getGatedDescriptor（38-58）：Common → 按轮表
        重归一的非 Common 分布；OnlyCrafted+AnyRarity 池按 rarity 匹配
        → ItemPool.getRandomItem（均匀 randi_range）。"""
        if rarity == 0:
            odds = list(rarity_odds_for_round(self.round_num))
            non_common = 1.0 - odds[0]
            if non_common <= 0:
                return None
            odds[0] = 0.0
            for r in range(1, 5):
                odds[r] /= non_common
            rarity = self._roll_rarity(tuple(odds))
        pool = self.pool.crafted_by_rarity[min(rarity, 5)]
        if not pool:
            return None
        return pool[self._pick_random_idx(pool, site="shop.gated.crafted")]

    # ---- 采样子面（ItemBook 直译）----
    def _roll_rarity(self, odds: tuple[float, ...]) -> int:
        """getRandomRarity：rarityWeightedBag.rollOnce（加权，5 槽和=1）。"""
        return self._weighted_index(odds, site="shop.rarity")

    def _roll_unique(self) -> ShopItem:
        """getRandomTreasureDescriptor（ItemBook.gd:599-618）。

        排除面（S5.186/S5185-1 补全）：price>9000、round 窗口、**本职业
        徽章**（`item==classBadges[Game.curClass]`，1018-1024）、**在屏
        unique**（getOnScreenUniques 默认 withShop=true → 棋盘+storage+
        商店槽，1435-1456）、**Puzzle Badge 且持 Puzzlebox**（isItemOwned
        =棋盘+storage+socket，361-371）。排除项权重置 0 参与加权（零权
        经 WeightedBag.rollOnce 不入选，Utility/WeightedBag.gd:10-32）；
        全池零权时 roll 落到 `weightSums.bsearch(0)`＝索引 0 ⇒ 池首项
        `uniqueItems[0]`。"""
        self._refresh_owned_cache()
        on_screen = self._on_screen_uniques()
        badge = _BADGE_OF_CLASS.get(self.pool.class_bit, "")
        has_puzzlebox = self._has_owned(PUZZLEBOX)
        pool = self.pool.unique_items
        weights = []
        for it in pool:
            if it.price > 9000:
                weights.append(0.0)
            elif self.round_num < it.earliest_round:
                weights.append(0.0)
            elif self.round_num > it.latest_round:
                weights.append(0.0)
            elif it.identifier == badge:
                weights.append(0.0)
            elif it.identifier in on_screen:
                weights.append(0.0)
            elif it.identifier == PUZZLE_BADGE and has_puzzlebox:
                weights.append(0.0)
            else:
                weights.append(it.weight)
        return pool[self._weighted_index(weights, site="shop.unique")]

    def _roll_weapon(self, rarity: int, rolled: list[ShopItem]) -> ShopItem:
        """randomWeaponOfRarity（581-598）：首店槽 4 武器保底。"""
        return self._weighted_rarity_roll(
            rarity, exclude_bags=True, weapon_only=True, rolled=rolled
        )

    def _roll_non_bag(self, rarity: int, rolled: list[ShopItem]) -> ShopItem:
        """randomNonBagOfRarity（567-580）：首店非武器槽排除背包类物品。"""
        return self._weighted_rarity_roll(rarity, exclude_bags=True, rolled=rolled)

    def _roll_bag(self, rarity: int, rolled: list[ShopItem]) -> ShopItem:
        """randomBagOfRarity（554-566）：bag pity 触发强制背包类物品（排除已 roll）。"""
        pool = [b for b in self.pool.bags[rarity] if b not in rolled]
        if not pool:
            pool = self.pool.bags[0] or self.pool.bags[1]
        bag = pool[self._pick_random_idx(pool, site="shop.bag")]
        if bag.identifier in {x.identifier for x in rolled}:
            for _ in range(3):
                if pool:
                    bag = pool[self._pick_random_idx(pool, site="shop.bag")]
                if bag.identifier not in {x.identifier for x in rolled}:
                    break
        return bag

    def _singular_exclusions(self, rolled: list[ShopItem]) -> set[str]:
        """randomItemOfRarity 502-520（Shop 态）唯一持有剔除描述符集。

        - 已持有（棋盘+storage）+ reserved 槽中 tags 含 Singular 的物品
          （canOnlyExistOnce：ItemDescriptor.gd:266-268）——CSV 仅 Chess
          Board(gid312)/Deck of Cards(gid75)；
        - spirit companion（Cat/Badger/Owl）：未持 Spirit Bells 时，持有
          一件或本次刷新已 roll 一件 → 全部剔除（伴随唯一）。
        被剔除物品不再进入候选（含各回退分支），杜绝第二件 Singular
        （S5.328 多棋盘崩溃根因）。"""
        self._refresh_owned_cache()  # 直接调用面（测试）同样取当前持有
        out: set[str] = set()
        has_bells = self._has_owned(SPIRIT_BELLS)
        for ident, count in self._owned_cache.items():
            if count <= 0:
                continue
            item = self.pool.by_name(ident)
            if item is None:
                continue
            if "Singular" in item.tags:
                out.add(ident)
            if ident in SPIRIT_COMPANIONS and not has_bells:
                out |= SPIRIT_COMPANIONS
        for offer in self.offers:
            item = offer.item
            if item is None or not offer.reserved:
                continue
            if "Singular" in item.tags:
                out.add(item.identifier)
            if item.identifier in SPIRIT_COMPANIONS and not has_bells:
                out |= SPIRIT_COMPANIONS
        # chooseOneShop 暂存面（isItemStashed 口径：ItemBook.gd:268-270；
        # 与 canBeGenerated 的在屏/暂存剔除对齐，ItemBook.gd:1605-1608）
        for entry in self._stashed:
            item = entry[0] if isinstance(entry, tuple) else entry
            if item is None:
                continue
            if "Singular" in item.tags:
                out.add(item.identifier)
            if item.identifier in SPIRIT_COMPANIONS and not has_bells:
                out |= SPIRIT_COMPANIONS
        for item in rolled:
            if item.identifier in SPIRIT_COMPANIONS and not has_bells:
                out |= SPIRIT_COMPANIONS
        return out

    def _roll_item(self, rarity: int, rolled: list[ShopItem]) -> ShopItem:
        """randomItemOfRarity（491-553）：唯一持有剔除 + 加权采样 +
        排除/记忆。末尾 emit item_rolled（550）→ 逐持有实例 onItemRolled
        递减。

        候选序：curShopItems − excluded（本次已 roll）− 唯一持有剔除；
        空 → vanilla :520-521 回退 excluded（本次已 roll 描述符）仍空 →
        硬错（ShopRollError）。"""
        pool = self.pool.candidates(rarity, self.cur_shop_classes)
        excluded = {x.identifier for x in rolled}
        exclusions = self._singular_exclusions(rolled)
        cands = [
            it for it in pool if it.identifier not in excluded and it.identifier not in exclusions
        ]
        if not cands:
            # ItemBook.gd:520-521：possibleItems.empty() → possibleItems=
            # excluded（本次已 roll）；唯一持有剔除仍不放开
            cands = [it for it in rolled if it.identifier not in exclusions]
        if not cands:
            raise ShopRollError(
                f"商店 roll 无候选（rarity={rarity}，rolled="
                f"{[it.identifier for it in rolled]}，excluded="
                f"{sorted(exclusions)}）——池空且回退集仍被唯一持有剔除"
            )
        weights = [self._item_weight(it, rolled) for it in cands]
        item = cands[self._weighted_index(weights, site="shop.item")]
        self._notify_item_rolled(item)  # ItemBook.gd:550
        return item

    def _weighted_rarity_roll(
        self, rarity: int, *, exclude_bags: bool, weapon_only: bool = False, rolled: list[ShopItem]
    ) -> ShopItem:
        """randomWeaponOfRarity（581-598）/randomNonBagOfRarity（567-580）。

        exclude_bags 语义=仅排除 `bagsForRarity[rarity][forClass]`（当前
        职业+Neutral 背包类物品；ItemBook.gd:567-580）——徽章扩展后其它职业背包类物品
        仍在 curShopItems 内，可被首店非背包类物品槽选中（源码同）。
        weapon_only 语义=逐 descriptor 排除非 isStartingWeapon 物
        （ItemBook.gd:591-593：isWeapon ∧ identifier!="Stone"）。
        """
        pool = self.pool.candidates(rarity, self.cur_shop_classes)
        bag_ids = {it.identifier for it in self.pool.bags[rarity]} if exclude_bags else set()
        exclusions = self._singular_exclusions(rolled)  # S5.328
        base = [
            it
            for it in pool
            if it.identifier not in bag_ids
            and not (weapon_only and not it.starting_weapon)
            and it.identifier not in exclusions
        ]
        cands = [it for it in base if it.identifier not in {x.identifier for x in rolled}]
        if not cands:
            cands = base
        if not cands:
            raise ShopRollError(
                f"商店 roll 无候选（首店路径 rarity={rarity}，exclude_bags="
                f"{exclude_bags}，weapon_only={weapon_only}，rolled="
                f"{[it.identifier for it in rolled]}，excluded="
                f"{sorted(exclusions)}）"
            )
        weights = [self._item_weight(it, rolled) for it in cands]
        return cands[self._weighted_index(weights, site="shop.item_first")]

    def _item_weight(self, item: ShopItem, rolled: list[ShopItem]) -> float:
        """randomItemOfRarity 权重组装（491-553）：
        weight × threshold_weight × recipe_completion × 记忆因子 ×
        持有物钩子因子（pre_item_roll → ItemBook.multiplyWeight）。
        - threshold（278-291）：owned 计数<阈值→1.0，每超一档 0.4/0.2/
          0.1/0.02（sim 以 _owned_cache 提供 owned 计数）。
        - 记忆（531-537，elif 链只命中一档）：未遇过 ×2.3；上次 >5 次刷新
          **且 threshold_weight>=1.0**（持有数未达阈值）×1.4；上次 <3 次
          刷新且非背包类物品 ×0.1。
        - 持有物钩子（S5.176）：逐持有实例执行 SHOP_HOOKS.weight 规则。"""
        w = item.weight
        num_owned = self._owned_cache.get(item.identifier, 0)
        threshold_weight = 1.0
        if num_owned >= item.threshold + 3:
            threshold_weight = 0.02
        elif num_owned >= item.threshold + 2:
            threshold_weight = 0.1
        elif num_owned >= item.threshold + 1:
            threshold_weight = 0.2
        elif num_owned >= item.threshold:
            threshold_weight = 0.4
        w *= threshold_weight
        last = self.memory.last_encounter(item.identifier, self.rolls_this_run)
        if last == NOT_ENCOUNTERED:
            w *= 2.3
        elif last > 5 and threshold_weight >= 1.0:
            w *= 1.4
        elif last < 3 and not item.is_bag:
            w *= 0.1
        w *= self._hook_weight_factor(item)
        return w

    def _can_get_forging_hammer(self) -> bool:
        """canGetForgingHammer（ItemBook.gd:1724-1745）。

        - Berserker：!isItemOwned(Stone Badge)（棋盘+storage+socket）；
        - 非 Berserker：inventoryDict（INVENTORY.getItemsAndGems()，无
          storage）含 Wolf Badge / Rainbow Badge / Bag of Giving；
        - 再排除 isItemOnScreen(Forging Hammer)/Toolbox（ownable =
          棋盘+storage+商店槽+冻结暂存，Item.gd:964-967）。
        """
        owned_all: set[str] = set()
        inventory: set[str] = set()
        for it in self._iter_board_items():
            ident = getattr(it, "identifier", None)
            if not ident:
                continue
            owned_all.add(ident)
            owned_all.update(getattr(it, "gems", []) or [])
            if getattr(it, "placed", False):
                inventory.add(ident)
        if self.pool.class_name == "Berserker":
            can_access = STONE_BADGE not in owned_all
        else:
            can_access = bool(inventory & _HAMMER_BADGES)
        if not can_access:
            return False
        on_screen = set(owned_all)
        on_screen.update(o.item.identifier for o in self.offers if o.item is not None)
        on_screen.update(item.identifier for item, _sale, _pd in self._stashed if item is not None)
        return not (FORGING_HAMMER in on_screen or TOOLBOX in on_screen)

    # ---- 辅助 -_-
    def _weighted_index(self, weights: list[float], *, site: str = "shop.weighted") -> int:
        """WeightedBag.rollOnce（Utility/WeightedBag.gd:10-32）：累计和
        bsearch(randf(0,total))——bisect_left 同语义。

        机会节点判决点：``site`` 名下的结果集＝正权项、概率＝权重占比
        （`sim/chance.py::site_weights`）。实现在 `sim/run_host.py::roll_weighted`。"""
        return roll_weighted(self.rng, weights, site=site)

    def _pick_random_idx(self, arr: list, *, site: str = "shop.pick") -> int:
        """`[0, len(arr))` 均匀取下标（实现在 `sim/run_host.py::roll_index`）。"""
        if not arr:
            return 0
        return roll_index(self.rng, len(arr), site=site)

    def _flip(self, p: float, *, site: str) -> bool:
        """``rng.flip`` 的机会节点判决面（实现在 `sim/run_host.py::roll_flip`）。"""
        return roll_flip(self.rng, p, site=site)

    def _shuffle(self, arr: list, *, site: str | None = None) -> None:
        """Godot Array.shuffle 等价（实现在 `sim/run_host.py::roll_shuffle`）。

        池序洗牌不可解析（n! 种顺序）：``site`` 给定时登记为不可解析判决点。"""
        roll_shuffle(self.rng, arr, site=site)

    @staticmethod
    def _has_weapon(rolled: list[ShopItem]) -> bool:
        """hasWeapon（Shop.gd:472-477）：isStartingWeapon 判据（排除 Stone）。"""
        return any(x.starting_weapon for x in rolled)

    # ---- bag pity（Game 字段，跨轮）----
    def _bag_pity(self) -> int:
        return getattr(self, "_bag_pity_counter", 0)

    def _reset_bag_pity(self) -> None:
        self._bag_pity_counter = [0, 1, 2][
            self._pick_random_idx([0, 1, 2], site="shop.bag_pity_reset")
        ]

    def _bump_bag_pity(self) -> None:
        self._bag_pity_counter = self._bag_pity() + 1

    # ---- unique 槽 ----
    def get_unique_slots(self) -> list[int]:
        """getUniqueSlots（Shop.gd:364-389）：容量门（getMaxUniques−
        getNumUniques）+ uniqueChance（持有物加成）+ uniqueAcc 保底
        （>1.2 → 至少 1 槽）；每槽唯一计入 uniqueAcc 归零。"""
        self._refresh_owned_cache()
        allowed = self.max_uniques() - self.num_uniques()
        if allowed <= 0:
            return []
        chance = self.unique_chance()
        self.unique_acc += chance
        base = int(chance)
        uniques = base + (1 if self._flip(chance - base, site="shop.unique_round") else 0)
        if uniques == 0 and self.unique_acc > 1.2:
            uniques = 1
        free = [i for i, o in enumerate(self.offers) if not o.reserved]
        uniques = min(uniques, len(free), allowed)
        slots = []
        for _ in range(uniques):
            slot = free[0]
            free = free[1:]
            self.unique_acc = 0.0
            slots.append(slot)
        self.unique_slots = slots
        return slots

    # 兼容旧接口名（既有测试/调用方）
    def _unique_slots_for_refresh(self) -> list[int]:
        return self.get_unique_slots()

    def _max_uniques(self) -> int:
        return self.max_uniques()

    def _num_uniques(self) -> int:
        return self.num_uniques()
