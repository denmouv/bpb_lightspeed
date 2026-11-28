"""sim.generate_sites —— 生成面判决点名（S5.1250）。

机会节点的判决点名集中在本模块：生成面各模块与用例共用同一份字面量。
不可解析点（池序洗牌）的台账对照见 `825/解析差异台账.md` §不可解析判决点对照表。
"""

from __future__ import annotations


#: 砸开熔炼／进店炸开的池序洗牌（PD-003·1：Godot Array.shuffle 不可解析）。
SITE_EXPLODE_POOL_ORDER = "explode.pool_order"
#: 砸开熔炼／进店炸开的逐次抽样（后缀 `.quantile` 分位抽取、`.top_heavy` 门）。
SITE_EXPLODE_ITEM = "explode.item"
#: Recombobulator 熔后池序洗牌（PD-003·2）。
SITE_RECOMBOBULATOR_POOL_ORDER = "recombobulator.pool_order"
#: Recombobulator 熔后逐次抽取。
SITE_RECOMBOBULATOR_PICK = "recombobulator.pick"
#: 交易 want 池洗牌（PD-003·5：want 池顺序来自洗牌，不可解析）。
SITE_TRADE_WANT_ORDER = "trade.want_pool_order"
#: 交易激活二值判决（`Util.flip(getTradeChance())`）。
SITE_TRADE_ACTIVATE = "trade.activate"
#: 交易 give 候选的等概率取一件。
SITE_TRADE_GIVE_PICK = "trade.give_pick"
#: RandomLoadoutBag 价值池洗牌（PD-003·6：链本体仍在 `sim/run_engine.py`）。
SITE_RANDOM_LOADOUT_POOL_ORDER = "random_loadout.pool_order"

__all__ = [
    "SITE_EXPLODE_POOL_ORDER",
    "SITE_EXPLODE_ITEM",
    "SITE_RECOMBOBULATOR_POOL_ORDER",
    "SITE_RECOMBOBULATOR_PICK",
    "SITE_TRADE_WANT_ORDER",
    "SITE_TRADE_ACTIVATE",
    "SITE_TRADE_GIVE_PICK",
    "SITE_RANDOM_LOADOUT_POOL_ORDER",
]
