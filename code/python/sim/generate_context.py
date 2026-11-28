"""sim.generate_context —— 进店钩子上下文（S5.1250）。

对应 vanilla `startRound` 内 PLAYER 侧环境：`families` 的进店钩子只经本类读写宿主
（`sim/run_host.py::RunHost`），不持引擎对象。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .run_host import (
    RunHost,
    host_class_bit,
    host_class_name,
    host_gold,
    host_load_exclusive,
    host_round,
    host_set_gold,
    roll_shuffle,
    scan_owned,
)

from .generate_pool import (
    GenDescriptor,
    _has_in_inventory,
    _has_owned,
    _inventory_count,
    _gen_descriptor,
    _gen_list,
    can_be_generated,
    gem_of_rarity,
    gen_pool,
    random_bag_descriptor,
)


class ShopEnterContext:
    """进店钩子上下文（run 级；对应 vanilla startRound 内 PLAYER 侧环境）。

    宿主＝`RunHost` 七成员；`families` 的进店钩子只经本类读写环境，不持有引擎
    对象。`craft` 是「本轮是否走熔炼链」（持 Cog Badge／Engineer Bag 2 时为假）。
    """

    __slots__ = ("host", "craft", "round", "rng", "board")

    def __init__(self, host: RunHost, craft: bool = True) -> None:
        self.host = host
        self.craft = bool(craft)
        self.round = host_round(host)
        self.rng = host.rng
        self.board = host.board

    # ---- 金面（gainRoundGold 在钩子前已执行——花光金币类看到含轮金的 gold）
    @property
    def gold(self) -> int:
        return host_gold(self.host)

    @gold.setter
    def gold(self, value: int) -> None:
        host_set_gold(self.host, value)

    def give_gold(self, amount: float) -> None:
        host_set_gold(self.host, host_gold(self.host) + int(amount))

    def spend_gold(self, amount: float) -> None:
        host_set_gold(self.host, max(0, host_gold(self.host) - int(amount)))

    # ---- 环境面
    @property
    def class_name(self) -> str:
        return host_class_name(self.host)

    @property
    def class_bit(self) -> int:
        return host_class_bit(self.host)

    @property
    def load_exclusive(self) -> bool:
        return host_load_exclusive(self.host)

    @property
    def shop(self) -> ShopEngine | None:
        return self.host.shop

    @property
    def crafting(self) -> CraftingManager | None:
        return self.host.crafting

    def rng_shuffle(self, arr: list, *, site: str | None = None) -> None:
        """`Array.shuffle` 等价（池序洗牌；``site`` 给定时登记不可解析点）。"""
        roll_shuffle(self.rng, arr, site=site)

    # ---- 棋盘查询
    def placed_items(self) -> list:
        return list(self.board.placed_items())

    def storage_items(self) -> list:
        return list(self.board.storage_items())

    def owned_counts(self) -> dict[str, int]:
        return dict(scan_owned(self.board.items, None).owned)

    def owned_count(self, name: str) -> int:
        return scan_owned(self.board.items, None).count(name)

    def inventory_count(self, name: str) -> int:
        return _inventory_count(self.board, name)

    def has_in_inventory(self, name: str) -> bool:
        return _has_in_inventory(self.board, name)

    def has_owned(self, name: str) -> bool:
        return _has_owned(self.board, name)

    def is_on_screen(self, name: str) -> bool:
        return _is_on_screen(self.host, name)

    def rarity_of(self, name: str) -> int:
        desc = _gen_descriptor(name)
        return desc.rarity if desc is not None else -1

    def shop_chance_of(self, name: str) -> float:
        desc = _gen_descriptor(name)
        return desc.shop_chance if desc is not None else 0.0

    def is_catalyst_ingredient(self, item: Any) -> bool:
        """bondedBaseItem.isCatalystBond(self)（DragonEgg craft 守卫）。"""
        uid = item.bond.bound_to
        if uid is None:
            return False
        from .crafting import types_of

        for base in self.board.items:
            if base.uid == uid and base.cur_recipe is not None:
                return base.cur_recipe.catalyst_of(item.identifier, types_of(item.identifier))
        return False

    # ---- 生成/放置（Item.placeGeneratedItem 5691-5709）
    def cell_empty(self, cell: tuple[int, int]) -> bool:
        """Inventory.isCellEmpty（716-717）：容器格且未被物品占用。"""
        if cell not in self.board.bag_union_cells():
            return False
        for it in self.board.placed_items():
            if not it.is_bag and cell in it.occ:
                return False
        return True

    def adjacent_cells(self, host_item: Any) -> list[tuple[int, int]]:
        """Inventory.getAdjacentCells（698-709）：RIGHT/LEFT/UP/DOWN 序。"""
        cells = list(host_item.occ)
        out: list[tuple[int, int]] = []
        for cx, cy in cells:
            for dx, dy in ((1, 0), (-1, 0), (0, -1), (0, 1)):
                neighbor = (cx + dx, cy + dy)
                if neighbor not in cells and neighbor not in out:
                    out.append(neighbor)
        return out

    def items_inside(self, bag: Any) -> list:
        """Bag.getItemsInside（Inventory.getItemsInCells 729-739）。"""
        cells = set(bag.occ)
        out = []
        for it in self.board.placed_items():
            if it is bag or it.is_bag or not cells.intersection(it.occ):
                continue
            out.append(it)
        return out

    def add_to_storage(self, name: str) -> Any:
        """ItemBook.generateAndStorageItem：生成物入 STORAGEBOX。"""
        return self.board.add_item(name, 0, 0, 0, to_storage=True)

    def place_generated(self, name: str, cells: Any) -> Any:
        """placeGeneratedItem（Item.gd:5692-5710）：候选格序首个空格落板，
        无位 → storage。生成物均 1×1（gem/Cog/Flame/Clover/棋子），锚格
        检查 == 全足迹检查。"""
        for cell in cells:
            if self.cell_empty(cell):
                return self.board.add_item(name, cell[0], cell[1], 0)
        return self.add_to_storage(name)

    def place_adjacent(self, name: str, host_item: Any) -> Any:
        return self.place_generated(name, self.adjacent_cells(host_item))

    def remove_item(self, item: Any) -> None:
        """inventory.removeItem + crafting 断链（Piggybank 炸开/蛋孵化）。"""
        craft = self.crafting
        removed = self.board.remove_item(item.uid)
        if removed is not None and craft is not None:
            craft.item_removed(removed.uid)

    def hatch_egg(self, egg: Any) -> None:
        """DragonEgg.hatch_deferred（76-84）：同格换 whelp。"""
        from .families import _EGG_WHELPS

        whelp = _EGG_WHELPS.get(egg.identifier)
        if whelp is None:
            return
        x, y, rot = egg.x, egg.y, egg.rot
        self.remove_item(egg)
        new = self.board.add_item(whelp, x, y, rot)
        craft = self.crafting
        if craft is not None:
            craft.item_added(new.uid)

    def is_next_to_nest(self, egg: Any) -> bool:
        """DragonEgg.isNextToNest（26-32）：egg ∈ Dragon Nest 受影响格。"""
        from .families import _rotated_star_cells

        for nest in self.board.placed_items():
            if nest.identifier != "Dragon Nest":
                continue
            stars = {
                (nest.x + c, nest.y + r) for (r, c) in _rotated_star_cells("Dragon Nest", nest.rot)
            }
            if any(cell in stars for cell in egg.occ):
                return True
        return False

    # ---- 宝石面
    def gem_of_rarity(self, rarity: int = 0) -> str | None:
        return gem_of_rarity(self.host, rarity)

    # ---- canBeGenerated 面
    def can_be_generated(
        self, desc: GenDescriptor, filters: int, owned: dict[str, int] | None = None
    ) -> bool:
        return can_be_generated(self.host, desc, filters, owned)

    def gen_pool(self, filters: int) -> list[GenDescriptor]:
        return gen_pool(self.host, filters)

    def random_bag_descriptor(self) -> GenDescriptor | None:
        return random_bag_descriptor(self.host)

    def sync_furcifer_active(self) -> None:
        """Furcifer Prime active → `ShopEngine.hook_counters['active']`
        （gate/sale 规则消费面）。"""
        shop = self.shop
        if shop is None:
            return
        counters = getattr(shop, "hook_counters", None)
        if counters is None:
            return
        active = any(
            it.identifier == "Furcifer Prime" and bool(getattr(it, "state", {}).get("active"))
            for it in self.board.placed_items()
        )
        counters["active"] = 1 if active else 0
