"""sim.generate —— 生成面单源（S5.1250，解析推进第四步 4a）。

生成面＝「随机结果产出哪些物品」的那部分机制。本模块是对外入口，四类生成面各在
一个子模块，全部经 `sim/run_host.py::RunHost` 七成员（board／shop／crafting／rng／
counters／log／cfg）读宿主，不持有引擎对象、不 import `sim/run_engine.py`／
`sim/backend.py`／`sim/shop.py`：

======================  ==================================================  =============================
类                      单源入口                                            对照源码
======================  ==================================================  =============================
熔炼产物                `explode_generate`（砸开熔炼＋进店炸开共用）          `Items/Piggybank.gd:47-73`
                        `recombobulator_generate`                           `Items/Exclusive/Recombobulator.gd:37-72`
                        `anvil_generate`                                    `Items/Exclusive/Anvil.gd:11-15`
买后生成                `on_bought_products`（G9 物品生成）                  `Sheets/ItemBook.gd:415-422`
                        `replace_descriptor`（G1 八链槽替换）                `Core/Shop.gd:836-925`
交易生成                `trade_want_candidates`／`trade_want_order`          `Interface/ChestnutTrade.gd:57-110`
                        `trade_give_pool`                                   `Sheets/ItemBook.gd:1526-1616`
                        `trade_display_pd`（环展示三掷）                      `ChestnutTrade.gd:118-122`
五型替换池              `replacement_products`                              `Items/{Snowman,Hypercube,Lootbox}.gd`
                                                                            `Items/AmuletUnidentified.gd:9-36`
                                                                            `Items/UnidentifiedSkill.gd:8-40`
======================  ==================================================  =============================

模块分工：`generate_pool`（生成表＋判据＋生成池）／`generate_context`（进店钩子宿主
上下文）／`generate_craft`（熔炼产物与五型替换池）／`generate_buy`（买后生成）／
`generate_trade`（交易生成）／`generate_sites`（判决点名）。

**随机面口径**（`825/解析差异台账.md` PD-003 家族）：机制与分布确定，不可解析的判决点
（池序洗牌、依赖池序的分位抽取）只保「分布同源 ＋ 同流位置可复现」，逐点经
`sim/chance.py` 的 ``site_nonenumerable`` 打点，并在台账逐条登记。掷点本身一律走
`sim/run_host.py` 的 ``roll_*``。

**职业位单源**：宿主职业取 run 级有效职业（`RunCounters.class_name`），不读配置面，
`random_character` 局的生成判据因此与商店池同一职业。
"""

from __future__ import annotations

from .generate_buy import (
    _first_inventory,
    _food_of_rarity,
    _roll_king_shop_chance,
    _roll_shop_chance,
    on_bought_products,
    replace_descriptor,
)
from .generate_context import ShopEnterContext
from .generate_craft import (
    HYPER_CUBES,
    LOOTBOX_VALUE_PARAM,
    ReplacementProducts,
    anvil_generate,
    explode_generate,
    explode_on_shop_entered,
    explode_pool,
    recombobulator_generate,
    replacement_products,
)
from .generate_pool import (
    FILTER_AMULETS,
    FILTER_ANY_RARITY,
    FILTER_CRAFTED,
    FILTER_GATED,
    FILTER_GEMS,
    FILTER_IGNORE_WEIGHT,
    FILTER_ONLY_CRAFTED,
    FILTER_OTHER_CLASSES,
    FILTER_TREASURES,
    TRADE_EXCLUDES,
    TRADE_FILTERS,
    UNIQUE_RARITY,
    GenDescriptor,
    ItemPool,
    _gen_descriptor,
    _gen_list,
    _is_released,
    _threshold_weight,
    can_be_generated,
    sell_price,
    gem_of_rarity,
    gen_pool,
    owned_scan_of,
    random_bag_descriptor,
    _classes_of,
    _shop_chance_value,
)
from .generate_sites import (
    SITE_EXPLODE_ITEM,
    SITE_EXPLODE_POOL_ORDER,
    SITE_RANDOM_LOADOUT_POOL_ORDER,
    SITE_RECOMBOBULATOR_PICK,
    SITE_RECOMBOBULATOR_POOL_ORDER,
    SITE_TRADE_ACTIVATE,
    SITE_TRADE_GIVE_PICK,
    SITE_TRADE_WANT_ORDER,
)
from .generate_buy import RESTOCK_ITEMS  # noqa: F401
from .run_host import scan_owned  # noqa: F401  —— 生成面读面（用例与解析面共用）
from .generate_trade import (
    SPIRIT_COMPANIONS,
    num_ring_effects,
    trade_available_for_classes,
    trade_can_be_generated,
    trade_can_have_more_companions,
    trade_classes_of,
    trade_display_pd,
    trade_give_pool,
    trade_is_owned,
    trade_item_counter,
    trade_on_screen_names,
    trade_owned_entries,
    trade_owned_names,
    trade_stashed_names,
    trade_want_candidates,
    trade_want_order,
)
