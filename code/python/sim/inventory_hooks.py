"""sim.inventory_hooks —— B5 背包增删钩子面（S5.184）。

vanilla 语义（源码：`825/work/decrypted_src_vanilla_1.1.9b/`）：
  - `Inventory.addItem` / `removeItem`（Core/Inventory.gd:609-616 / 648-653）
    → `Item.addToInventory` / `removeFromInventory`（Items/Item.gd:1317-1400）
    → `onAddToInventory` / `onRemoveFromInventory` 钩子；随后 emit
    `item_added` / `item_removed`（信号晚于钩子，故新加物品自身也能收到）；
  - 覆写者全量枚举 + real1 实例量化 + 分级去向见
    825/报告/S5.180-5.189/S5.184-B2B5背包增删与耐力重算.md §四（矩阵 B5 行）。

sim 等价策略：棋盘在装配期一次性给定、战斗期不可变（玩家/对手 SimSetup
均为静态装配表），增量钩子"每次增删重算"在战斗起点等价于"对最终库存
组成派生一次"。故 sim 不实现逐次钩子派发，而是在构建 SimSetup 时按
库存组成派生派生量（本模块函数）。

已实装面：
  - `max_stamina_of`：Character.recalculateMaxStamina 组成派生
    （Character.gd:965-979：baseMaxStamina + Σ Stamina Sack×1）。
未实装面（去向登记，明细见报告 §四）：徽章族/Bag of Giving `updateClass`
→ B3（S5.185）；Deck of Cards 链 → G7；Anvil/Acorn Ace/Buy the Holy
Light/Chess Board/Scale/Dual Wielding/Full Body Protection/Dragon Set
等 0 实例机制面 → G7；表现面（Bag z-order/Card 链标记/Potion connector/
Mushroom Farm 灯/Lucky Cat 爪/Box of Prosperity 粒子/Scale 天平）不触及。
"""

from __future__ import annotations

from typing import Any, Iterable

# Items/StaminaSack.gd；ItemBook.staminaSackDescriptor（ItemBook.gd:1003）
# = CSV identifier（layout.item_data_csv name 列）。
STAMINA_SACK = "Stamina Sack"


def max_stamina_of(identifiers: Iterable[str], base: float = 5.0) -> float:
    """Character.recalculateMaxStamina（Character.gd:972-979）：
    `maxStamina = baseMaxStamina + Σ(INVENTORY.getItems() 中 Stamina Sack)×1`。

    identifiers 口径 = `INVENTORY.getItems()`（Core/Inventory.gd:368-369）：
    顶层 items 数组——**含背包类物品内容物**（背包类物品内容物同属该 Inventory 的网格条目）、
    **不含 storage box**（独立 Inventory 实例）、**不含 socket 宝石**
    （host.getGemsNoNull，非 items 成员）。base = `getBaseMaxStamina()`
    （Character.gd:937-938；由 setClassResource 设值，Character.gd:211-214，
    7 职业均 5——sim/classes_data.py `_BASE`）。

    对手侧同式：对手战斗耐力经 `roundData["stamina"]` 传入，序列化源为
    `Game.PLAYER.getMaxBaseStamina()`（Core/RunDatabase.gd:575，即含 sack
    的 maxStamina），校验 `5+bonusStamina==roundData["stamina"]`
    （Utility/RunData.gd:452-453,523）。
    """
    return float(base) + sum(1 for i in identifiers if i == STAMINA_SACK)


def max_stamina_of_placements(placements: Iterable[Any],
                              base: float = 5.0) -> float:
    """装配表条目（board_parse.PlacedItem / crafting.BoardItem，含 .identifier）
    → `max_stamina_of`。"""
    return max_stamina_of((getattr(p, "identifier", None) for p in placements),
                          base)
