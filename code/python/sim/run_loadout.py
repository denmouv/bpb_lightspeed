"""sim.run_loadout —— 首店 RandomLoadoutBag 链（S5.1251，解析推进第四步 4b）。

`RunLoadoutMixin` 承载 `TitleToShop` 转场结束时的 RandomLoadoutBag 生成链
（`RandomLoadoutBag.gd:73-145` 直译）：价值公式 → 主包与副包落位 → 价值池洗牌与
top-heavy 抽到价值归零。方法体以 `self`（`MutableState`）为宿主，不改推进路径。

**本模块不 import `run_engine`／`backend`**。
"""

from __future__ import annotations

from typing import Any

from .board_parse import BOARD_COLS
from .prices import price_of
from .run_config import COMPENSATION, MAIN_BAGS, RL_BAG, start_inventory_price


class RunLoadoutMixin:
    """首店 RandomLoadoutBag 链（宿主＝`MutableState`）。"""

    def _title_to_shop_hooks(self) -> None:
        """TitleToShop 转场结束钩子（Game.gd:3561-3571）——本局首次进店。

        时序：emit pre_shop_opened_from_title（RandomLoadoutBag.shopOpened）
        → randomCharacter 且非读档 → addStarOfCourage() →（startRound 仅
        runState.incombat 时；fresh run 首店无）→ emit shop_opened。
        sim 无读档面：continueState 恒 NotContinued。
        """
        if self.round != 1 or self._title_hooks_done:
            return
        self._title_hooks_done = True
        chain = self._random_loadout_bag_chain()
        star = None
        if self.cfg.random_character:
            star = self._add_item_where_possible("Star of Courage")
        if chain is not None or star is not None:
            self.log("title_to_shop", random_loadout=chain, star_of_courage=star)

    def _random_loadout_bag_chain(self) -> dict[str, Any] | None:
        """RandomLoadoutBag.shopOpened（RandomLoadoutBag.gd:73-145）直译。

        守卫：ownerType!=PlayerInventory → return（sim=棋盘 placed 条目）。
        消费序：randi_range(0,1) → bagBag 加权 roll → flip(0.7)
        → [bagBag roll]（bagCells>8 时）→ 价值池 shuffle（引擎全局流，sim
        单流）→ 循环内 flip(0.9)+randi_range。
        """
        bag_item = next((it for it in self.board.placed_items() if it.identifier == RL_BAG), None)
        if bag_item is None:
            return None
        # inventory.removeItem(self)（:78）+ 收尾 discard()（:143）——
        # 断链由 board.remove_item 钩子单点（S5.331）
        self.board.remove_item(bag_item.uid)

        value = 2.0
        loadout = self.rng.randi_range(0, 1)
        value += start_inventory_price(self.class_name, loadout)
        value += COMPENSATION[self.class_name][loadout]

        bag_cells: list[tuple[int, int]] = []
        bag2: str | None = None
        main_bag = MAIN_BAGS[self.class_name][loadout]
        self._add_bag_where_possible(main_bag, 1, 2, bag_cells)
        value -= price_of(main_bag)

        from .families import random_loadout_bag_table

        bag_table = random_loadout_bag_table(
            self.class_name, load_exclusive=self.cfg.load_exclusive
        )
        weights = [w for _name, w in bag_table]
        bag1 = bag_table[self.rng.flip_weighted(weights)][0]
        value -= price_of(bag1)
        self._add_bag_where_possible(bag1, 3, 2, bag_cells)

        if self.rng.flip(0.7) or len(bag_cells) < 10:
            if len(bag_cells) <= 8:
                bag2 = "Leather Bag"
            else:
                bag2 = bag_table[self.rng.flip_weighted(weights)][0]
            value -= price_of(bag2)
            self._add_bag_where_possible(bag2, 3, 2, bag_cells)

        pool_obj = self._random_loadout_pool()
        guard = 0
        while value > 0 and pool_obj is not None:
            guard += 1
            if guard > 200:  # 防御：vanilla 无守卫，池内价≥1 必终止
                break
            pool_obj.set_price(value)
            desc = pool_obj.get_random_item_top_heavy(0.9, 0.3)
            if desc is None:
                break
            value -= desc.price
            self._add_item_where_possible(desc.name)
        return {
            "loadout": loadout,
            "main_bag": main_bag,
            "bag1": bag1,
            "bag2": bag2,
            "value_left": value,
            "bag_cells": len(bag_cells),
        }

    def _random_loadout_pool(self):
        """价值池构建 + shuffle + sortItems（RandomLoadoutBag.gd:110-133）。

        `pool.pool.shuffle()`（引擎全局流，sim 单流；池序不可解析，登记
        `random_loadout.pool_order`）；`sortItems` 价格升序（同价序 sim 取
        CSV 行序，同 `ItemPool.sort_items` 口径）。"""
        from .families import random_loadout_value_pool
        from .generate import SITE_RANDOM_LOADOUT_POOL_ORDER, ItemPool
        from .run_host import roll_shuffle

        descs = random_loadout_value_pool(self.class_name, load_exclusive=self.cfg.load_exclusive)
        if not descs:
            return None
        roll_shuffle(self.rng, descs, site=SITE_RANDOM_LOADOUT_POOL_ORDER)
        pool_obj = ItemPool(descs, self.rng)
        pool_obj.sort_items()
        return pool_obj

    def _add_bag_where_possible(
        self, name: str, start_x: int, y: int, bag_cells: list[tuple[int, int]]
    ) -> bool:
        """addBagWherePossible（RandomLoadoutBag.gd:49-61）：x∈[start_x,8]
        逐列 orientItem(UP) + canAddBag → addItemByTopLeft；成功即落板、
        popIn 并累计 occupiedCells；无位=Util.eassert（sim 记录不落板）。"""
        for x in range(start_x, BOARD_COLS):
            ok, _why = self.board.can_place(name, x, y, 0)
            if not ok:
                continue
            item = self.board.add_item(name, x, y, 0)
            bag_cells.extend(item.occ)
            if self.crafting is not None:
                self.crafting.item_added(item.uid)
            return True
        return False

    def _add_item_where_possible(self, name: str) -> bool:
        """addItemWherePossible（RandomLoadoutBag.gd:63-72）：
        findPlaceForItem 成功→popIn 落板；失败→pushToStorage。"""
        pos = self.board.find_place(name)
        if pos is not None:
            item = self.board.add_item(name, pos[0], pos[1], pos[2])
            if self.crafting is not None:
                self.crafting.item_added(item.uid)
            return True
        self.board.add_item(name, 0, 0, 0, to_storage=True)
        return False
