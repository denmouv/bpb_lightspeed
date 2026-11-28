"""sim.run_round —— 轮记账与进店链路（S5.1251，解析推进第四步 4b）。

`RunRoundMixin` 承载每轮开始的确定效果（金币与血量轮增、轮摘要骨架）与随机链
（进店钩子 → 熔炼链 → 首店钩子 → 商店掷取 → 交易重掷）。vanilla 时序
`Game.gd:3606-3701`／`:2555-2692`；方法体以 `self`（`MutableState`）为宿主。

**本模块不 import `run_engine`／`backend`**。
"""

from __future__ import annotations

from typing import Any

from .generate import ShopEnterContext
from .run_rules import get_gold_gain, get_health_gain

#: craftOnShopEntered 门控（Game.gd:3633-3667）：棋盘存在 Engineer Bag 2
#: 或 Engineer 职业徽章（Cog Badge）→ craft=False（DragonEgg 递减守卫跳过）
COG_BOX_OR_BADGE = frozenset(("Engineer Bag 2", "Cog Badge"))


class RunRoundMixin:
    """轮记账与进店链路（宿主＝`MutableState`）。"""

    def start_round_bookkeeping(self) -> None:
        """每轮开始的确定效果：金/HP 轮增（startRound 数据子集）＋轮摘要骨架。

        HP 口径（S5.176b 修正，坑 S5176bpre-1）：玩家 max HP at 轮 r =
        getMaxHealthInRound(class,r) = base + Σ_{i=2..r} getHealthGain(i)
        （Game.gd:929-935；与对手 roundData.health 同式，**无 +10 领先**）。
        轮增益只在 round≥2 应用：vanilla startRound 仅由
        onSceneAnimationFinished("CombatToShop")（每战后）或 "TitleToShop"
        且 runState.get("incombat",false)=true 触发（Game.gd:3563-3576），
        fresh run 首店无 startRound → 无轮金/轮 HP 增/物品 shopEntered。
        实测序列 25/35/45/55/70/85/100/115/130/150（r1..10；real1 首店 obs
        hp=25，300/305 episode），存档直证 continue.save r3 maxHealth=45。
        金增无影响（GOLD_GAIN[0]=0，首店金实测 12.0）。

        机会节点「进店发牌」的后状态截断点：轮记账属动作确定效果。"""
        g_gain = get_gold_gain(self.round, skills_enabled=self.cfg.skills_enabled)
        h_gain = 0
        if self.round >= 2:
            h_gain = get_health_gain(self.round)
            self.max_health += h_gain
            self.cur_health += h_gain
        self.gold += g_gain
        self.log("start_round", gold_gain=g_gain, health_gain=h_gain)
        self._cur_round_summary = {
            "round": self.round,
            "gold": self.gold,
            "max_health": self.max_health,
            "cur_health": self.cur_health,
        }

    def open_round_roll(self) -> dict[str, Any]:
        """每轮开始的随机链：进店钩子 ＋ 熔炼 ＋ 商店掷取 ＋ 开店事件。

        进店钩子时序（Game.gd:3606-3681）：轮金/HP 增 → 逐件
        item.shopEntered（sort_ShopPriority 降序）→ 熔炼结算 → 商店掷取
        （shop_opened/Shop.openShop 在后，RNG 消费序保持）。"""
        # 进店跨轮钩子（首店不触发；轮金后、熔炼/商店掷取前）
        entered = self._shop_entered_all()
        if entered:
            self.log("shop_entered", items=entered)
        # 熔炼链（Game.gd:3649-3666 craftOnShopEntered=not
        # hasCogBoxOrBadge）：持 Cog Badge/Engineer Bag 2 → 进店不自动
        # 熔炼（改由卖 Cog 触发 fuseAll，B1/S5.185）；首店无 startRound
        # （round<2）同样不熔炼。
        fuse_events: list[dict[str, Any]] = []
        if self.round >= 2 and not self._has_cog_box_or_badge():
            fuse_events = self._fuse_all_ready()
        # S5.214b：首次进店 TitleToShop 钩子（Game.gd:3561-3571）——
        # pre_shop_opened_from_title（RandomLoadoutBag.shopOpened）→
        # randomCharacter 的 Star of Courage 补偿 → shop_opened。
        self._title_to_shop_hooks()
        # shop 打开（Shop.gd openShop + showNormalShop 刷新）
        assert self.shop is not None
        self.shop.open_shop(self.round)
        self.shop.refresh()
        ev = self.log("shop_open", offers=self._offer_view())
        if fuse_events:
            ev["fuses"] = fuse_events
        return ev

    def _open_round(self) -> dict[str, Any]:
        """每轮开始：轮记账（确定效果）＋进店随机链（机会节点两段）。"""
        self.start_round_bookkeeping()
        return self.open_round_roll()

    def _on_shop_refreshed(self) -> None:
        """shop_refreshed 信号面（S5.177-F）：Sellbox.onShopRefreshed →
        rollTrades（Sellbox.gd:270-285）。每次 emit 掷一次（含 reroll）。"""
        if self.trade is None:
            return
        active = self.trade.roll(self.round)
        st = self.trade.state
        self.log(
            "trade_roll",
            active=active,
            want=st.want,
            give=st.give,
            live_chance=round(st.live_chance, 6),
        )

    def _has_cog_box_or_badge(self) -> bool:
        """hasCogBoxOrBadge（Game.gd:3625-3628）：getItemsInInventoryOfType
        （ownableItems 中 ownerType=PlayerInventory/Socket，无 storage，
        ItemBook.gd:272-280）含 Engineer Bag 2 或 Cog Badge。"""
        for it in self.board.placed_items():
            if it.identifier in COG_BOX_OR_BADGE:
                return True
            for gem in getattr(it, "gems", None) or ():
                if gem in COG_BOX_OR_BADGE:
                    return True
        return False

    def _shop_entered_all(self) -> list[dict[str, Any]]:
        """进店跨轮钩子（Game.gd:3661-3681：PLAYER.INVENTORY.getItems()
        按 sort_ShopPriority 降序逐件 item.shopEntered(craft)）。

        - **首店（round 1）不触发**（Game.gd:3569-3576 runState.incombat
          门控 + fresh run 无 startRound）；
        - 作用对象=placed 条目（主棋盘+背包类物品内容物；storage 不在
          INVENTORY.getItems() 内 → 不触发，坑 S5176bpre-5）；
        - craft = not hasCogBoxOrBadge（Game.gd:3633-3667）；
        - 同优先级次序：vanilla sort_custom 未定义 → sim 取棋盘插入序
          （确定性，对账按同刻集合口径）。
        """
        if self.round < 2:
            return []
        from .families import shop_entered_hook
        from .generate import ShopEnterContext

        placed = self.board.placed_items()
        ctx = ShopEnterContext(self, craft=not self._has_cog_box_or_badge())
        entries = []
        for order, it in enumerate(placed):
            cls = shop_entered_hook(it.identifier)
            if cls is None:
                continue
            entries.append((-cls.PRIORITY, order, it, cls))
        entries.sort(key=lambda e: (e[0], e[1]))
        events = []
        for _, _, it, cls in entries:
            cls(it).on_shop_entered(ctx)
            events.append({"item": it.identifier, "uid": it.uid})
        return events

    def switch_to_combat_all(self) -> None:
        """开战信号面（Game.gd switching_to_combat）：跨轮持久位复位
        （Furcifer Prime active=false——FurciferPrime.gd:12-16）。"""
        from .families import shop_entered_hook
        from .generate import ShopEnterContext

        hooks = [it for it in self.board.items if shop_entered_hook(it.identifier) is not None]
        if not hooks:
            return
        ctx = ShopEnterContext(self, craft=True)
        for it in hooks:
            cls = shop_entered_hook(it.identifier)
            fn = getattr(cls, "on_switch_to_combat", None)
            if fn is not None:
                cls(it).on_switch_to_combat(ctx)
