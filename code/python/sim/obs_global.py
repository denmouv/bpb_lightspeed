"""sim.obs_global —— raw obs 的全局面解析量与交易面解析量（S5.1151）。

单源面：`meta` 中由引擎现算的全局量——商店账本（S5.1123 原始四项 + S5.1149 派生两项）、
耐力上限与消耗速率、下回合金币、段位分、本轮商店稀有度分布（观测面 v8 G3–G6／G9／G11），
以及交易面解析量 `trade_face`（v8 §八 T1／T2／T3 的取值面）。取值口径见
`825/设计-观测面-v8.md`；`meta` 的键序与固定值在 `sim/obs.py::meta_obs`。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 仅类型面（S5.1251 投影面去引擎）
    from .run_engine import RunEngine


def _shop_ledger(eng: RunEngine) -> dict[str, Any]:
    """商店账本（S5.1123；`825/端到端训练计划.md §九`「隐藏账本先全进状态」）。

    面＝bagPityCounter（`Shop.gd:570-584`／`Game.gd:200` 周期 9、清零值 0–2）、
    saleAcc／uniqueAcc 保底累加器（`Shop.gd:774-786`／`321-389`）、
    rollsThisRun 与逐件记忆游标 `encountered`（`Shop.gd:74-75/115-119`）。
    真机 obs 面无此段（隐藏账本不可见）；编码侧用它作全局 token 特征。

    S5.1149 派生两项（观测面 v8 G17）：
      - `bag_pity_left` ＝ `BAG_PITY_TIMER − bag_pity`（0 = 下一件非背包类槽必出背包）；
      - `next_sale_chance` ＝ `sale_acc ＋ min{getSaleChance(未购槽件)}`（`Shop.gd:778-786`
        先 flip 后累加的次序 ⇒ 该值 > 1.3 时任一未购槽都必出打折；无未购槽 → 基础
        `SALE_CHANCE`）。
    """
    from .shop import BAG_PITY_TIMER, SALE_CHANCE

    shop = eng.shop
    if shop is None:
        return {
            "bag_pity": 0,
            "sale_acc": 0.0,
            "unique_acc": 0.0,
            "rolls_this_run": 0,
            "memory_encountered": {},
            "bag_pity_left": BAG_PITY_TIMER,
            "next_sale_chance": float(SALE_CHANCE),
            "sold_before": {},
        }
    mem = dict(getattr(shop.memory, "encountered", {}) or {})
    pity = int(shop._bag_pity())
    # S5.1206：派生量按**当前持有面**取值（钩子计数与持有件构成决定 bonusSaleChance）；
    # 缓存陈旧会让 `next_sale_chance` 与解析视图的重算分叉（买卖后未刷新即取 obs）。
    shop._refresh_owned_cache()
    chances = [
        float(shop._sale_chance(offer.item))
        for offer in shop.offers
        if offer.item is not None and not offer.bought
    ]
    return {
        "bag_pity": pity,
        "sale_acc": float(shop.sale_acc),
        "unique_acc": float(shop.unique_acc),
        "rolls_this_run": int(shop.rolls_this_run),
        "memory_encountered": {str(k): int(v) for k, v in sorted(mem.items())},
        "bag_pity_left": int(BAG_PITY_TIMER - pity),
        "next_sale_chance": float(shop.sale_acc)
        + (min(chances) if chances else float(SALE_CHANCE)),
        # S5.1206：卖出记忆面（`Shop.gd` 的 Sellbox 面）——`rollItems` 的 Forging
        # Hammer 首遇概率与储物箱 price 投影都读它；解析抽样器的装载量。
        "sold_before": {
            str(k): bool(v) for k, v in sorted(shop.sold_before.items())
        },
    }


#: 基础耐力（`classes_data._BASE` 七职业一致）
STAMINA_BASE = 5.0

#: 逐件每秒耐力消耗缓存（identifier → 值；只由描述符静态列决定，热路径逐件取用）
_STAMINA_USAGE_CACHE: dict[str, float] = {}


def _stamina_usage_one(identifier: str) -> float:
    """单件每秒耐力消耗：`staminaCost ÷ 主 cd`（`Character.gd:1109-1116` 的逐件项）。

    取值单源 `sim/catalog.py::item_spec` 的 `ItemSpec`：主 cd 取 CSV `cd` 列逗号首段、
    其余进 `extra_cds`（与 `sim/item.py::get_base_cooldown_index` 同源），故四件多值 cd
    物品（454 Laboratory `2,4,6,8,12`／482 Hogus Bogus `3,6,9`／490 Lightning Potion
    `2,7`／495 Wisp `12,5`）按主 cd 取值。cd ≤ 0 时取 `staminaCost` 原值。
    表外 identifier 不进耐力合计（与 CSV 缺行同口径）。
    """
    got = _STAMINA_USAGE_CACHE.get(identifier)
    if got is not None:
        return got
    from .catalog import item_spec

    try:
        spec = item_spec(identifier)
    except ValueError:
        use = 0.0
    else:
        use = float(spec.stamina_cost)
        if float(spec.cd) > 0:
            use /= float(spec.cd)
    _STAMINA_USAGE_CACHE[identifier] = use
    return use


def stamina_usage_of(identifiers) -> float:
    """getTotalStaminaUsage（`Character.gd:1109-1116`）：Σ 每件 staminaCost ÷ cd。

    口径：cd > 0 时按 `staminaCost / cd` 折算每秒消耗，否则取 `staminaCost` 原值；
    逐件取值走 `_stamina_usage_one`（描述符面 `ItemSpec` 单源）。
    """
    total = 0.0
    for name in identifiers:
        total += _stamina_usage_one(str(name))
    return float(total)


def _global_face(eng: RunEngine, rating: float) -> dict[str, Any]:
    """全局面解析量（G3–G6／G9／G11 的取值面）：血量上限、耐力上限与消耗速率、
    下回合金币、rating、本轮商店稀有度分布。"""
    from .classes_data import base_stats
    from .inventory_hooks import max_stamina_of
    from .run_rules import get_gold_gain
    from .shop import rarity_odds_for_round

    placed = [it.identifier for it in eng.board.placed_items()]
    base_sta = float(base_stats(eng.class_name)[1])
    return {
        "hp_max": int(eng.max_health),
        "stamina_max": float(max_stamina_of(placed, base=base_sta)),
        "stamina_usage": stamina_usage_of(placed),
        "gold_next": int(get_gold_gain(int(eng.round) + 1, skills_enabled=eng.cfg.skills_enabled)),
        "rating": float(rating),
        "rarity_odds": [float(v) for v in rarity_odds_for_round(int(eng.round))],
    }


def _trade_place(eng: RunEngine, want: str | None) -> str:
    """交易 A 件所在处（`board`／`storage`／空串）。

    判据：盘面侧＝有条目已放置且（自身名等于 A 或宿主的 `gems` 名表含 A）；
    储物箱侧＝未放置且非镶嵌态的条目同理。两侧都不命中 → 空串（编码侧拒绝）。
    """
    name = str(want or "")
    if not name:
        return ""
    items = list(eng.board.items)
    for it in items:
        if not it.placed or it.is_socketed:
            continue
        if it.identifier == name or name in (it.gems or ()):
            return "board"
    for it in items:
        if it.placed or it.is_socketed:
            continue
        if it.identifier == name or name in (it.gems or ()):
            return "storage"
    return ""


def _trade_face(eng: RunEngine) -> dict[str, Any]:
    """交易面解析量（观测面 v8 §八 T1／T2／T3 的取值面）。

    `chance`／`bonus` 取当期解析值（`TradeEngine.trade_chance` 重算，等于
    `Sellbox.getTradeChance()`），与 `trade.live_chance`（上次掷骰缓存）分开登记：
    缓存值在购买或出售后不随盘面重算（`Sellbox.gd:251` 的清零点在
    `getTradeChance()` 内部），观测面消费解析值。
    """
    trade = getattr(eng, "trade", None)
    if trade is None:
        return {"chance": 0.0, "bonus": 0, "want_place": "", "give_data": None}
    chance, bonus = trade.trade_chance()
    state = trade.state
    return {
        "chance": float(chance),
        "bonus": int(bonus),
        "want_place": _trade_place(eng, state.want),
        "give_data": state.give_data,
    }
