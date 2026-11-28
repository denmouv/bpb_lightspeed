"""sim.trade —— 交易面状态机（P1-10；Sellbox/ChestnutTrade 直译，S5.177-F）。

生成面（want 池、give 池、环展示三掷）单源在 `sim/generate.py` 第七节；本模块只留
交易状态机与接受语义，生成调用一律经宿主（`sim/run_host.py::RunHost`）。

对照源码（vanilla `825/work/decrypted_src_vanilla_1.1.10/`，行号实测）：

  - Interface/Sellbox.gd:3（signal calc_trade_chance）/60（Sellbox 连接
    shopSceneNode.shop_refreshed）/211-231（sellItem 交易分支）/
    250-268（getTradeChance：订阅者累加 + CustomRules）/270-285
    （onShopRefreshed + rollTrades）。
  - Core/Shop.gd:303（showSubclassShop 末尾 emit shop_refreshed）/
    351（showSkillShop 末尾 emit）/595（rollItems 末尾 emit）——**emit 点
    三处，reroll 亦经 rollItems → 每轮内可多次重掷**（reroll/技能轮选一
    后刷新各一次）。
  - Interface/ChestnutTrade.gd:20-23（tradeExcludeItems）/57-110
    （startTrade：want 池/shuffle/give 池/价格窗口/pick_random）/
    30-36（endTrade）。

**触发时机**：`shop_refreshed` 每次 emit 掷一次（普通开店 / 技能轮与子类轮展示 /
技能轮与子类轮选一后刷新 / reroll）。`onShopRefreshed` 在 `Game.itemsAreFusing`
时等 `crafting_finished` 再掷（Sellbox.gd:270-274）；sim 的熔炼在进店钩子后、
开店前完成（run_engine._open_round），等价。

**RNG 消费序**（源码机制序；sim 单流近似，双流见 825/权威/随机数与消费面.md）：
  1. `Util.flip(getTradeChance())`（Util.rng；`generate.SITE_TRADE_ACTIVATE`）；
  2. want 池 `shuffle()`（引擎全局流；`generate.SITE_TRADE_WANT_ORDER`，PD-003·5）；
  3. give 池构建：逐 descriptor `canBeGenerated` → weight<1 时
     `Util.flip(weight)`（Util.rng；仅 threshold 达档物品）；
  4. `giveCandidates.pick_random()`（引擎全局流；`generate.SITE_TRADE_GIVE_PICK`）；
  5. **环掷点（S5.709 批 B 平移，仅环物品消费）**——真机展示面
     `initItem`（ChestnutTrade.gd:134-147）逐件 `instantiate_pooled` 后
     `parent.add_child` → `MagicRing._ready`（MagicRing.gd:167-178）→
     `randEffects()`（:180-194，`clearIfOnlyDisplay` 默认 true，ownerType=
     BuildViewerIcon 属 `isOnlyForDisplay` ⇒ **掷后清空**，两掷仍消费）；
     序 = wantItem（若为环）→ giveItem（若为环）→ `giveItem.randEffects(false)`
     （ChestnutTrade.gd:121-122，**保留**为 give_data）。每掷 = 逐效果
     `randi_range(0,3)` + `randi_range(Lucky,Cold)`（2×numEffects 次）。

**接受语义**（Sellbox.sellItem 211-231）：want 物品移出背包（reparent 到
商店层）→ `ItemBook.generateAndStorageItem(giveDescriptor)` 入 storage
（ring 复制 tradeNode.giveItem 数据）→ `endTrade`；**不结算金币、不走
onItemSold**（非交易卖出 233-248 才 gainGold+onItemSold）。环的
`generateAndStorageItem`（ItemBook.gd）→ `Game.playerNode.add_child` →
`MagicRing._ready` → `randEffects()` **先掷一次**（ownerType=Shop ⇒ 保留），
随后 `giveItem.copyFrom(tradeNode.giveItem)`（Sellbox.gd:223-224）以展示面
`getData()` **覆盖**该掷点值（`setData` 不消费 rng）——故落库 pd = 展示面
`give_data`，当次掷点只贡献流位置。

**裁剪面**：交易动画/音效/提示文本、CustomRules.TradeChance（训练语境默认 0）。
curShopClasses 徽章扩展已于 B3/S5.185 接入（`generate.trade_available_for_classes`）。
ring 随机效果面（`randEffects(false)`/`copyFrom`）已于 S5.709 批 B 平移
（见上「RNG 消费序」5 与「接受语义」）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import generate
from .run_host import RunHost, roll_flip, roll_index
from .shop_data import (
    TRADE_BONUS_ITEMS,
    TRADE_CHANCE_ITEMS,
    ShopItem,
    ShopPool,
)


# ---- 常量面（源码出处见模块 docstring）----
__all__ = [
    "TradeState",
    "TradeEngine",
    "TradeError",
    "TRADE_CHANCE_ITEMS",
    "TRADE_BONUS_ITEMS",
]


class TradeError(RuntimeError):
    """交易面不变式违反（硬错；禁静默回落/猜值）。"""


# ======================================================================
# 状态面
# ======================================================================
@dataclass
class TradeState:
    """ChestnutTrade 状态面（active/wantItem/giveItem + Sellbox 缓存值）。

    live_chance = Sellbox.tradeChance 缓存（惰性：只有 rollTrades 时
    getTradeChance 才重算；endTrade 不清——AIBridge obs 直读该字段）。
    """

    active: bool = False
    want: str | None = None
    give: str | None = None
    want_price: int = 0
    give_price: int = 0
    live_chance: float = 0.0
    bonus_value: int = 0
    # ring 效果数据（pd 串；S5.709 批 B 接入）= 真机 tradeNode.giveItem
    # .getData()（ChestnutTrade.gd:161-167），接受时 copyFrom 覆盖落库值
    give_data: str | None = None

    def end(self) -> None:
        """endTrade（ChestnutTrade.gd:30-36）：清 want/give，active=False；
        不动 live_chance（真机 tradeChance 字段保持）。"""
        self.active = False
        self.want = None
        self.give = None
        self.want_price = 0
        self.give_price = 0
        self.give_data = None

    def as_dict(self) -> dict[str, Any]:
        """AIBridge obs trade 面（AIBridgeTrain.gd:1722-1753 键序）。"""
        return {
            "active": bool(self.active),
            "want_item": self.want,
            "want_price": int(self.want_price),
            "give_item": self.give,
            "give_price": int(self.give_price),
            "live_chance": float(self.live_chance),
        }


# ======================================================================
# 交易状态机
# ======================================================================
class TradeEngine:
    """交易掷骰/换物状态机（Sellbox + ChestnutTrade 数据面）。

    参数：
      - host：`RunHost`（board／shop／crafting／rng／counters／log／cfg）；
      - pool：`ShopPool`（descriptor 表 `_by_name` + class_bit）。
    生成面（want 池／give 池／环展示三掷）在 `sim/generate.py`，本类只编排顺序与
    落状态。
    """

    def __init__(self, host: RunHost, pool: ShopPool) -> None:
        self.host = host
        self.pool = pool
        self.state = TradeState()

    # ------------------------------------------------------------ 概率面
    @property
    def rng(self):
        return self.host.rng

    @property
    def board(self):
        return self.host.board

    @property
    def shop(self):
        return self.host.shop

    def trade_chance(self) -> tuple[float, int]:
        """getTradeChance（Sellbox.gd:250-268）。

        订阅者 = ownerType==PlayerInventory 的物品（Item.gd:1352-1359）
        = 棋盘/背包类物品内条目（storage 不订阅）；各覆写者累加
        getShopChance()/100；Seal the Deal 另累加 tradeBonusValue。
        CustomRules.TradeChance 训练语境默认 0（S5.173）。
        """
        chance = 0.0
        bonus = 0
        for it in self.board.items:
            if not getattr(it, "placed", False):
                continue
            name = it.identifier
            if name not in TRADE_CHANCE_ITEMS:
                continue
            item = self.pool.by_name(name)
            if item is None:
                continue
            chance += item.shop_chance / 100.0
            param = TRADE_BONUS_ITEMS.get(name)
            if param:
                bonus += int(item.p(param))
        return chance, bonus

    # ------------------------------------------------------------ 掷骰
    def roll(self, round_num: int) -> bool:
        """rollTrades（Sellbox.gd:276-285）+ startTrade（ChestnutTrade.gd:57-110）。

        返回是否 active。flip 未中 / want 池空 / 无 give 候选 → inactive
        （live_chance 已更新；bonus_value 已重算）。生成面逐段落 `sim/generate.py`。
        """
        chance, bonus = self.trade_chance()
        st = self.state
        st.live_chance = chance
        st.bonus_value = bonus
        if not roll_flip(
            self.rng, chance, site=generate.SITE_TRADE_ACTIVATE
        ):
            st.end()
            return False
        # startTrade：先清 want/give（tradeWasActive 只影响动画，状态同）
        st.end()
        wants = generate.trade_want_order(self.host)
        if not wants:
            return False
        pool = self.build_give_pool(round_num)
        for want in wants:
            want_item = self.pool.by_name(want)
            price = (want_item.price if want_item is not None else 0) + bonus
            cands = [
                d for d in pool if d.identifier != want and (d.price - price) in (1, 2)
            ]
            if cands:
                give = cands[roll_index(
                    self.rng, len(cands), site=generate.SITE_TRADE_GIVE_PICK
                )]
                st.active = True
                st.want = want
                st.give = give.identifier
                st.want_price = int(want_item.price) if want_item else 0
                st.give_price = int(give.price)
                st.give_data = generate.trade_display_pd(self.host, want, give)
                return True
        st.end()
        return False

    # ------------------------------------------------------------ want 池
    def owned_entries(self) -> list[str]:
        """getOwnedItems 展开面（单源 `sim/generate.py::trade_owned_entries`）。"""
        return generate.trade_owned_entries(self.host)

    def want_candidates(self) -> list[str]:
        """startTrade want 池（单源 `sim/generate.py::trade_want_candidates`）。"""
        return generate.trade_want_candidates(self.host)

    # ------------------------------------------------------------ give 池
    def build_give_pool(self, round_num: int) -> list[ShopItem]:
        """startTrade give 池（单源 `sim/generate.py::trade_give_pool`）。"""
        return generate.trade_give_pool(self.host, self.pool, round_num)

    def item_counter(self):
        """countItems（单源 `sim/generate.py::trade_item_counter`）。"""
        return generate.trade_item_counter(self.host)

    def is_owned(self, name: str) -> bool:
        """isItemOwned（单源 `sim/generate.py::trade_is_owned`）。"""
        return generate.trade_is_owned(self.host, name)

    def owned_names(self) -> set[str]:
        return generate.trade_owned_names(self.host)

    def on_screen_names(self) -> set[str]:
        return generate.trade_on_screen_names(self.host)

    def stashed_names(self) -> set[str]:
        return generate.trade_stashed_names(self.host)

    def can_have_more_companions(self, on_screen: set[str] | None = None) -> bool:
        return generate.trade_can_have_more_companions(self.host, on_screen)

    def classes_of(self, name: str) -> int:
        return generate.trade_classes_of(name)

    def available_for_classes(self, item: ShopItem) -> bool:
        return generate.trade_available_for_classes(self.host, self.pool, item)

    # ------------------------------------------------------------ 接受面
    def matches(self, identifier: str) -> bool:
        """isTradable（ChestnutTrade.gd:43-44）：active 且 descriptor 相等。"""
        return bool(self.state.active and self.state.want == identifier)

    def accept(self, uid: str | None = None) -> dict[str, Any] | None:
        """接受交易（Sellbox.sellItem:211-231 数据面）。

        - want 物品移出棋盘（真机 reparent 到商店层；uid 指定实例，
          None=首个匹配）；socket 宝石从宿主 gems 移除；
        - give 物品入 storage（generateAndStorageItem → pushToStorage）；
          环的落库 pd = 展示面 give_data（copyFrom 覆盖，见 `_store_give`）；
        - **不结算金币、不走 onItemSold**；
        - endTrade。
        返回 {want,give,uid,removed} 或 None（无匹配实例）。
        """
        st = self.state
        if not st.active or st.want is None or st.give is None:
            return None
        self._check_ring_give_invariant(st)
        removed = self.remove_want(st.want, uid)
        if removed is None:
            return None
        give_item = self._store_give(st.give, st.give_data)
        info = {"want": st.want, "give": st.give,
                "uid": give_item.uid, "removed": removed}
        st.end()
        return info

    @staticmethod
    def _check_ring_give_invariant(st: TradeState) -> None:
        """前置不变式（先于 want 移除，避免半执行）：环 give 必须有展示面 pd。"""
        from .families import PD_RING_NAMES
        if st.give in PD_RING_NAMES and st.give_data is None:
            raise TradeError(
                f"环 {st.give!r} 的展示面 pd 缺失（give_data=None）——接受路径"
                "不变式违反，禁静默重掷（S5.709 批 B）")

    def _store_give(self, identifier: str, data: str | None) -> Any:
        """`ItemBook.generateAndStorageItem` + 环 `copyFrom`（Sellbox.gd:220-224）。

        真机序（环）：`generateItem` → `Game.playerNode.add_child` →
        `MagicRing._ready`（MagicRing.gd:167-178）→ `randEffects()`
        （ownerType=Shop 不属 `isOnlyForDisplay` ⇒ 掷点值保留）；随后
        `if ItemBook.isRing(giveItem): giveItem.copyFrom(tradeNode.giveItem)`
        （:223-224）→ `setData`（:265-278）**覆盖**效果（不消费 rng）。
        故：**掷点照掷（流位置一致）+ 落库值取展示面 `data`**。
        data 缺失（环却无展示面数据）= 上游缺口 → 硬错（禁再掷一次假装正确）。
        非环 → pd 面不适用，直接入 storage。
        """
        from .families import PD_RING_NAMES, roll_ring_pd
        if identifier in PD_RING_NAMES:
            if data is None:
                raise TradeError(
                    f"环 {identifier!r} 的展示面 pd 缺失（give_data=None）——"
                    "接受路径不变式违反，禁静默重掷（S5.709 批 B）")
            roll_ring_pd(self.rng, generate.num_ring_effects(identifier))
            return self.board.add_item(identifier, 0, 0, 0,
                                       to_storage=True, pd=data)
        return self.board.add_item(identifier, 0, 0, 0, to_storage=True)

    def remove_want(self, want: str, uid: str | None = None
                    ) -> dict[str, Any] | None:
        """want 实例移除：物品条目（uid 匹配）或 socket 宝石（宿主 gems）。"""
        for it in list(self.board.items):
            if uid is not None and it.uid != uid:
                continue
            if it.identifier == want:
                self.board.remove_item(it.uid)
                return {"kind": "item", "uid": it.uid}
            gems = getattr(it, "gems", None)
            if gems and want in gems:
                gems.remove(want)
                return {"kind": "gem", "host": it.uid}
        return None

    def reset(self) -> None:
        """onShopClosed（ChestnutTrade.gd:27-28）：离开商店 endTrade。"""
        self.state.end()
