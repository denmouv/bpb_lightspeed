"""sim.classes_data —— 职业角色数据表（M6 整局面 D 面数据源）。

数据来源：pck 提取物 825/work/extracted_pure_1.1.9b/CharacterClasses/{Class}/{Class}.tres
（Godot Resource 文本格式；2026-09-08 提取，7 职业全量，生成脚本见
825/work/tasks/s5153-m6-shop/runtime/classes_extract.json——运行时数据根，
不入库；本模块为产物）。结构对照 CharacterClass.gd（export health/
stamina/gold/startingItems*）+ StartingItem.gd（itemName/faceDirection/
topLeftCell）。

坐标口径：tres 里 topLeftCell = 玩家主棋盘（L1 棋盘 9 列 × 7 行同坐标系，
x=列 y=行，y-down）上的放置格——起始物品直接铺主棋盘（Game.gd:2293
initStartInventory：PLAYER.INVENTORY.addItemByTopLeft(item,
itemRes.topLeftCell)）。faceDirection=0（UP）全表一致。

loadout 语义：0=Loadout1（Ranked 标准开局）、1=Loadout2、2=Loadout3
（Random Loadout Bag）。训练环境 Reaper L0 = loadout 0。
"""

# 每个 loadout：[(identifier, face_direction, x, y), ...]
_LOADOUTS: dict[str, tuple[tuple[tuple[str, int, int, int], ...], ...]] = {
    "Ranger": (
        (("Ranger Bag", 0, 3, 2), ("Leather Bag", 0, 5, 3),
         ("Leather Bag", 0, 1, 3), ("Lucky Clover", 0, 4, 4),
         ("Wooden Sword", 0, 3, 3)),
        (("Vineweave Basket", 0, 2, 2), ("Leather Bag", 0, 5, 3),
         ("Healing Herbs", 0, 2, 2), ("Stone", 0, 3, 2)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Reaper": (
        (("Storage Coffin", 0, 3, 2), ("Leather Bag", 0, 5, 4),
         ("Fly Agaric", 0, 4, 3)),
        (("Relic Case", 0, 2, 1), ("Leather Bag", 0, 3, 1),
         ("Leather Bag", 0, 3, 3), ("Wooden Sword", 0, 2, 3),
         ("Garlic", 0, 3, 3)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Berserker": (
        (("Berserker Bag", 0, 2, 3), ("Leather Bag", 0, 1, 1),
         ("Leather Bag", 0, 3, 1), ("Forging Hammer", 0, 3, 3)),
        (("Toolbox", 0, 1, 2), ("Leather Bag", 0, 4, 2),
         ("Banana", 1, 2, 2), ("Lump of Coal", 0, 1, 4)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Pyromancer": (
        (("Fire Pit", 0, 2, 2), ("Leather Bag", 0, 5, 3),
         ("Wooden Sword", 0, 4, 2), ("Flame", 0, 3, 2),
         ("Flame", 0, 3, 3)),
        (("Portable Altar", 0, 2, 2), ("Leather Bag", 0, 1, 4),
         ("Leather Bag", 0, 3, 4), ("Dagger", 0, 1, 4),
         ("Shiny Shell", 0, 2, 4)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Mage": (
        (("Scholar Bag", 0, 1, 2), ("Leather Bag", 0, 4, 2),
         ("Leather Bag", 0, 2, 4), ("Book of Basics", 0, 3, 2),
         ("Blueberries", 0, 2, 3)),
        (("Puzzlebox", 0, 2, 2), ("Leather Bag", 0, 4, 4),
         ("Wand", 0, 3, 3), ("Broom", 0, 4, 2)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Adventurer": (
        (("Bag of Giving", 0, 2, 3), ("Leather Bag", 0, 5, 3),
         ("Leather Bag", 0, 0, 3), ("Broccoli", 0, 4, 3),
         ("Garlic", 0, 5, 3)),
        (("Sewing Case", 0, 2, 2), ("Leather Bag", 0, 1, 3),
         ("Leather Bag", 0, 5, 3), ("Wooden Sword", 0, 2, 3),
         ("Stone", 0, 5, 3), ("Stone", 0, 6, 3)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
    "Engineer": (
        (("Engineer Box", 0, 3, 2), ("Leather Bag", 0, 5, 3),
         ("Leather Bag", 0, 1, 3), ("Battery", 0, 3, 3),
         ("Resistor", 0, 3, 2), ("Stone", 0, 4, 3)),
        (("Engineer Bag 2", 0, 2, 1), ("Leather Bag", 0, 3, 4),
         ("Battery", 0, 3, 2), ("Cog", 0, 4, 1), ("Slice of Bread", 0, 4, 3)),
        (("Random Loadout Bag", 0, 3, 3),),
    ),
}

# 类序号 = Game.Classes_Full（Ranger=0..Engineer=6）；Reaper=1 训练角色
CLASS_ORDER: tuple[str, ...] = ("Ranger", "Reaper", "Berserker", "Pyromancer",
                                "Mage", "Adventurer", "Engineer")

# health/stamina/gold 三元组（tres 提取 2026-09-08：7 职业一致 25/5/13）
_BASE: dict[str, tuple[int, int, int]] = {
    name: (25, 5, 13) for name in CLASS_ORDER
}


def class_index(class_name: str) -> int:
    return CLASS_ORDER.index(class_name)


def get_classes_for_random(last_random_class: int = -1) -> tuple[int, ...]:
    """getClassesForRandom（Game.gd:1963-1968）：RandomCharacter 候选池。

    导出全量版 isClassUnlocked 恒真（Game.gd:1916-1920：FULLVERSION 下
    showExclusiveContent=true）→ 候选=全部 7 职业序号，排除
    persistent["lastRandomClass"]（默认 -1=无排除，Game.gd:1815）。
    """
    return tuple(i for i in range(len(CLASS_ORDER))
                 if i != int(last_random_class))


def base_stats(class_name: str) -> tuple[int, int, int]:
    """(health, stamina, gold) —— CharacterClass.tres 直读值。"""
    return _BASE[class_name]


def starting_items(class_name: str, loadout: int = 0
                   ) -> tuple[tuple[str, int, int, int], ...]:
    """该职业某 loadout 的起始物品 [(identifier, face, x, y), ...]。

    真游戏（Game.gd:2293 initStartInventory）直接 addItemByTopLeft 铺主
    棋盘；模拟器同一语义（起始物数据自身合法；背包类物品内容关系由两层模型
    解析面处理）。
    """
    return _LOADOUTS[class_name][loadout]
