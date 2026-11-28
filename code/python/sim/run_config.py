"""sim.run_config —— 对局参数面与开局面常量（S5.1251）。

`RunConfig` 是一局的参数面（种子／消费序／轮次与 tries 上限／`load_exclusive` 等）：
它不进公开面，按形参给（登记见 `sim/advance.py::RUN_PARAMS`）。`RandomLoadoutBag`
两表与起始物品价是开局装配链的常量，与参数面同一层。
"""

from __future__ import annotations

from dataclasses import dataclass

from .classes_data import starting_items
from .prices import price_of
from .run_rules import MAX_ROUNDS, MAX_TRIES, MAX_WINS, R8_SETTLEMENT_ROUND


@dataclass
class RunConfig:
    """对局参数面（默认=训练配方 Reaper L0 Ranked）。"""

    class_name: str = "Reaper"
    loadout: int = 0
    seed: int = 0
    # 消费序（S5.1159）：随机流的起始位置＝已消费的 u64 抽样次数。种子与消费序
    # 一起构成流的全部状态（`raw obs.meta.rng_state`），重建时按此回到同一位置。
    consumed: int = 0
    max_rounds: int = MAX_ROUNDS
    max_tries: int = MAX_TRIES
    max_wins: int = MAX_WINS
    skills_enabled: bool = True
    load_exclusive: bool = True
    auto_place: bool = True  # buy 后自动找位放置（无 agent 跑局用）
    # ---- S5.177-A 终止面 ----
    mode: str = "Unranked"  # 对局模式（isArenaMode 门控：Unranked/Ranked）
    survival: bool = True  # 10 胜续打（训练语境=AIBridge 固定「继续」）
    # ---- S5.1283 回合决策步预算 ----
    # 本回合商店期允许的策略决策步数上限；0＝关（不计数、合法面不收紧）。
    # 达预算后合法面只剩空对象上的「开始战斗」，推进按开战执行。
    round_step_budget: int = 0
    r8_settlement_round: int | None = R8_SETTLEMENT_ROUND
    # r8 +1 结算轮（默认 7=vanilla/真人路径）；None=AIBridge 快速跳过口径
    # （real1 实证 r8 全程不触发；见 run_rules.r8_settlement_try）
    # ---- S5.214b 随机开局面 ----
    random_character: bool = False  # 主界面全随机（Game.randomCharacter）
    last_random_class: int = -1  # persistent["lastRandomClass"]（默认 -1）


# RandomLoadoutBag.gd:5-13 mainBags（按 loadout 0/1 索引）
MAIN_BAGS: dict[str, tuple[str, str]] = {
    "Ranger": ("Ranger Bag", "Vineweave Basket"),
    "Reaper": ("Storage Coffin", "Relic Case"),
    "Pyromancer": ("Fire Pit", "Portable Altar"),
    "Berserker": ("Berserker Bag", "Toolbox"),
    "Mage": ("Scholar Bag", "Puzzlebox"),
    "Adventurer": ("Bag of Giving", "Sewing Case"),
    "Engineer": ("Engineer Box", "Engineer Bag 2"),
}
# RandomLoadoutBag.gd:15-23 compensationValue（按 loadout 0/1 索引）
COMPENSATION: dict[str, tuple[int, int]] = {
    "Ranger": (0, 0),
    "Reaper": (1, 0),
    "Pyromancer": (2, 1),
    "Berserker": (1, 0),
    "Mage": (0, 0),
    "Adventurer": (0, 0),
    "Engineer": (0, 0),
}
RL_BAG = "Random Loadout Bag"


def start_inventory_price(class_name: str, loadout: int) -> float:
    """getStartInventoryPrice（Game.gd:948-951）：某职业某 loadout 起始
    物品 CSV price 总和（RandomLoadoutBag 荷载公式消费面）。"""
    total = 0.0
    for name, _face, _x, _y in starting_items(class_name, loadout):
        total += price_of(name)
    return total
