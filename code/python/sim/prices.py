"""sim.prices —— 物品价格与售价的单源（S5.1195）。

售价判据静态可得：`getSellPrice`／`getSalePrice`（`ItemDescriptor.gd:236-243`）
＝`ceil(price*0.5)`，全 `Items/**` 只有 Cog 覆写（`Cog.gd:22-23`，恒 0）。
商店买价在打折时即半价（`Shop.gd` 的 `sale_price = sell_price(item.price)`），
走同一公式。两式都只吃 descriptor 数据面（CSV `price` 列）与那张覆写表，
与引擎状态无关，故本模块只 import `layout.item_data_csv`。

消费面：`sim/run_engine`（卖出结算与起始库存计价）、`sim/shop`（打折价）、
`sim/analytic_view`（逐件售价）、`sim/replay_viz`（可视化）、`sim/families`
（砸开熔炼的池内售价排序）——五处共用本模块，不再各自实现公式。解析视图
（`sim/analytic_view`）的纪律禁 import 引擎模块，本模块不含引擎依赖，可直接调用。
"""

from __future__ import annotations

import math

from layout.item_data_csv import row_by_name

COG = "Cog"
#: `getSellPrice` 覆写表（B1/S5.185；全 Items/** 仅 Cog 覆写为 0）
_SELL_PRICE_OVERRIDE: dict[str, float] = {COG: 0.0}


def sell_price(price: float) -> float:
    """`getSellPrice`／`getSalePrice`（`ItemDescriptor.gd:236-243`）：`ceil(price*0.5)`。"""
    return float(math.ceil(price * 0.5))


def price_of(identifier: str) -> float:
    """identifier（CSV `name` 列）→ 原价（CSV `price` 列）；未知 → 0.0。"""
    row = row_by_name(identifier)
    return float(row["price"]) if row is not None else 0.0


def sell_price_of(identifier: str) -> float:
    """identifier → 逐件售价：覆写表优先（Cog 恒 0），否则 `sell_price(原价)`。"""
    if identifier in _SELL_PRICE_OVERRIDE:
        return _SELL_PRICE_OVERRIDE[identifier]
    return sell_price(price_of(identifier))


__all__ = ["COG", "price_of", "sell_price", "sell_price_of"]
