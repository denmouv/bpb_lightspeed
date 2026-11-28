"""sim.shop —— 商店状态机外壳（S5.1206；生成逻辑在 `sim/shop_sampler.py` 与
`sim/generate.py`）。

本模块只留引擎侧的状态机面：进店分支（普通店／技能轮／子类轮）、技能与子类采样、
冻结暂存。生成抽样（5 槽刷新、逐槽打折、unique 槽、持有物钩子、账本累计）在
`sim/shop_sampler.py::ShopSampler`，池与规则在 `sim/shop_data.py`；购买触发的
生成面（G9 物品生成、G1 八链槽替换）在 `sim/generate.py`，本模块只把宿主交出去。
`ShopEngine` 继承 `ShopSampler`，两个面共用同一份生成实现。

对照源码（`825/work/decrypted_src_vanilla_1.1.10/`，行号实测）：
  - Core/Shop.gd：openShop（147-195，进店分支）、showSubclassShop（278-303）、
    showSkillShop（323-354）、onItemBought（836-925）、stashItems／unstashItems
    （226-263）。
  - Sheets/ItemBook.gd：getSkillPool（1746-1773）、getRandomSkills（1775-1792）。

购买后槽替换面（`Shop.onItemBought` 的 Deck of Cards/Food/Bag/Spell/Book/
Coil/Twine/Accessory 八链）单源在 `sim/generate.py::replace_descriptor`
（↔ `Shop.gd:855-925`；S5.709 批 A 回 vanilla 逐链复核 = 非缺口）。
仍裁剪：boosted 计数来源（技能/子类的商店效果，P0-4 S5.177）。

数据面键：identifier=CSV name（运行时键，同 families REGISTRY）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import chance as chance_probe
from . import generate
from .run_rules import SKILL_ROUND1, SKILL_ROUND2, SUBCLASS_ROUND
from .shop_data import (
    _CLASS_BIT,  # noqa: F401  —— 既有消费面（其它模块 from sim.shop import）
    _match_sale_rule,  # noqa: F401
    _match_weight_rule,  # noqa: F401
    _NEUTRAL_CLASSES,
    _POOL_TABLES_CACHE,  # noqa: F401
    AMULET_NAMES,  # noqa: F401
    AMULET_OF_FEASTING,
    AMULET_UNIDENTIFIED,  # noqa: F401
    ARCANE_INTELLECT,
    BAG_PITY_TIMER,  # noqa: F401
    BATTERY,
    BOOKS,
    COIL,
    DECK_OF_CARDS,
    DUAL_CLASS_WEIGHT,
    JUST_STATS,
    KING_OF_THE_BLING,
    MORE_STATS,
    NON_GENERATABLE_SKILLS,
    NORMAL_SLOTS,
    NOT_ENCOUNTERED,  # noqa: F401
    ON_BOUGHT_COUNTERS,
    ON_BOUGHT_GENERATORS,
    PUZZLE_BADGE,
    PUZZLE_BAGS,
    PUZZLEBOX,
    RARITY_ODDS,  # noqa: F401
    RESTOCK_ITEMS,
    SALE_CHANCE,  # noqa: F401
    SALES_MULTIPLIER_OVERRIDES,  # noqa: F401
    SCROLLS,
    SEWING_CASE,
    SHOP_HOOKS,  # noqa: F401
    SKILL_PICK_COUNT,
    TWINE,
    UNIDENTIFIED_SKILL,
    UNIQUE_CHANCES,  # noqa: F401
    counter_key,
    counter_value,  # noqa: F401
    cur_shop_classes,  # noqa: F401
    item_classes_bit,  # noqa: F401
    OnBoughtResult,
    rarity_odds_for_round,  # noqa: F401
    SaleRule,  # noqa: F401
    sell_price,  # noqa: F401
    shift_rarity_odds,  # noqa: F401
    ShopItem,
    ShopMemory,  # noqa: F401
    ShopOffer,  # noqa: F401
    ShopPool,
    ShopRollError,  # noqa: F401
)
from .shop_sampler import ShopSampler

if TYPE_CHECKING:
    from .rng import RngApi

_GID_CACHE: dict[str, int] = {}


def _gid_of_identifier(identifier: str) -> int:
    """identifier → gid（补货触发件记账用；未登录物品表即硬错）。"""
    got = _GID_CACHE.get(str(identifier))
    if got is None:
        from .board_state import gid_of

        got = int(gid_of(str(identifier)))
        _GID_CACHE[str(identifier)] = got
    return got


class ShopEngine(ShopSampler):
    """商店状态机：每轮 open → 5 槽 offer（生成在 `ShopSampler`）→ 动作面。

    reroll 价（getRerollCost，Shop.gd:121-127）：本轮 reroll 次数 <4 → 1
    金；<9999999 → 2 金；否则 3 金（S5.19 实证 1/1/1/1/2 序列吻合：
    阈值 4 起 2 金——4 次内 1 金即 <4 → 1；源码第 4 次后=2）。"""

    def __init__(self, pool: ShopPool, rng: "RngApi", *,
                 round_num: int = 1, board=None,
                 skills_enabled: bool = True,
                 counters: dict[str, int] | None = None,
                 on_refreshed=None, host=None) -> None:
        super().__init__(pool, rng, round_num=round_num, board=board,
                         counters=counters, on_refreshed=on_refreshed, host=host)
        self.skills_enabled = skills_enabled
        self.last_replace: tuple[int, str] | None = None  # G1 审计面
        # S5.205：Unidentified Skill 的 identify 池快照（UnidentifiedSkill.gd
        # 9-13 call_deferred("getSkillPool")——入槽时抓取，落物时 pick_random）
        self.unidentified_skill_pool: list[ShopItem] = []

    # ------------------------------------------------------------ 每轮
    def open_shop(self, round_num: int) -> None:
        """openShop 面（Shop.gd:147-195）进入商店当轮初始化 + 分支。

        生成态初始化（账本复位与首店打折槽）在 `ShopSampler.begin_round`；
        本处只做分支：round 8 → showSubclassShop（278-303）；round 3/10
        （SKILLS_ENABLED）→ showSkillShop（323-354）；否则 showNormalShop
        （311-322，由 refresh() 执行）。
        """
        self.choose_one_shop = False
        self.begin_round(round_num)
        if round_num == SUBCLASS_ROUND:
            self._show_subclass_shop()
        elif (round_num in (SKILL_ROUND1, SKILL_ROUND2)
                and self.skills_enabled):
            self._show_skill_shop()

    def _show_skill_shop(self) -> None:
        """showSkillShop（Shop.gd:323-354）：固定槽位选择轮。

        槽 [0]=技能1 [1]=Just Stats(r3)/More Stats(r10) [2]=技能2
        [3]=Unidentified Skill [4]=技能3；saleMode=Roll（→ calcPrice 的
        sale 判定仍走）。逐槽 setItem 序 [0][4][2][1][3]（333-342）。"""
        if self.choose_one_shop:
            return
        self.choose_one_shop = True
        self._refresh_owned_cache()
        self._stash_reserved()
        skills = self._get_random_skills(SKILL_PICK_COUNT)
        stats = JUST_STATS if self.round_num == SKILL_ROUND1 else MORE_STATS
        picks: list[tuple[int, str]] = []
        for idx, skill in zip((0, 4, 2), skills):
            picks.append((idx, skill.identifier))
        picks.append((1, stats))
        picks.append((3, UNIDENTIFIED_SKILL))
        for idx, ident in picks:
            item = self.pool.by_name(ident)
            if item is not None:
                self._set_offer(idx, item)
        # UnidentifiedSkill.gd:9-13（_ready，ownerType==Shop）→ 抓取
        # getSkillPool() 快照供落物时 pick_random；池过滤纯函数无 RNG。
        self.unidentified_skill_pool = self.get_skill_pool()
        self._notify_refreshed()      # Shop.gd:351（showSkillShop 末尾）
    def _show_subclass_shop(self) -> None:
        """showSubclassShop（Shop.gd:278-303）：子类选择轮。

        槽 [0]=sub[0] [4]=sub[1] [2]=sub[2]；size==5 时 [3]=sub[3]
        [1]=sub[4]（getSubclassItemDescr → subclassUniques.values()，
        CSV 行序）。"""
        if self.choose_one_shop:
            return
        subs = self.pool.subclasses.get(self.pool.class_name, [])
        if not subs:
            return
        self.choose_one_shop = True
        self._stash_reserved()
        order = [0, 4, 2]
        if len(subs) >= 5:
            order += [3, 1]
        for idx, item in zip(order, subs):
            self._set_offer(idx, item)
        self._notify_refreshed()      # Shop.gd:303（showSubclassShop 末尾）
    def on_item_bought(self, slot: int, item: ShopItem | None = None,
                       *, gold: int | None = None) -> OnBoughtResult:
        """购买成功钩子（Shop.onItemBought，Shop.gd:836-925）。

        调用序（vanilla ShopOffer.buy:307-344 → item.onBought → Shop
        .onItemBought）：
          1. G2 onBought 计数注入（S5.182；Items/Exclusive/*.gd）
             + G9 物品生成（S5.186；同 onBought 内，产物入 storage）；
          2. chooseOneShop 分支（356-360）：结束选择 → 普通刷新
             （triggeringSubclassItem 带 getGatedDescriptor → 追加 gated 槽）；
          3. 非选一：G1 八链槽替换（855-925；setItem → calcPrice）。
        item 缺省读槽内实例（既有测试直接调用的兼容面）；run_engine
        buy 已清空槽 item → 显式传入购买描述符。
        gold=购买扣价**后**金币（ChessBoard.gd:24 门槛）；None=无玩家
        金币上下文（dev 测试）→ 金币门控生成跳过。返回 OnBoughtResult
        （run_engine 扣 gold_spent + 事件记账；其它调用方忽略即可）。"""
        bought = item
        if bought is None and 0 <= slot < NORMAL_SLOTS:
            bought = self.offers[slot].item
        self.last_replace = None      # 审计面：每次购买重置
        result = self._apply_on_bought(bought, gold)
        if self.choose_one_shop:
            self.end_choose_one()
            high = self.get_high_roll_buckets()
            uniq = self.get_unique_slots()
            self.roll_items(uniq, high, triggering_item=bought)
            return result
        if bought is None:
            return result
        rep = self.get_replace_descriptor(bought)
        if rep is None:
            return result
        self._set_offer(slot, rep)
        self.offers[slot].bought_name = ""
        self.offers[slot].restock_from = _gid_of_identifier(bought.identifier)
        self.last_replace = (slot, rep.identifier)
        return result
    # ------------------------------------------------- G2 onBought 计数
    def _apply_on_bought(self, item: ShopItem | None,
                         gold: int | None = None) -> OnBoughtResult:
        """item.onBought()（ShopOffer.buy:315）——boosted 计数初值注入
        （G2）+ 物品生成（G9）。

        vanilla 计数为物品实例变量、由 onBought 设初值；sim 以 per-source
        键累加（多件同名物品=各自实例叠加，与 vanilla 逐实例行为同构）。
        G9 产物入 storage（vanilla pushToStorage）；两面子项在 vanilla 内
        无相互依赖（生成不读计数），本处顺序同源码书写序。"""
        if item is None:
            return OnBoughtResult()
        for name, value in ON_BOUGHT_COUNTERS.get(item.identifier, ()):
            key = counter_key(name, item.identifier)
            self.hook_counters[key] = self.hook_counters.get(key, 0) + value
        return generate.on_bought_products(self._require_host(), item, gold)
    # ------------------------------------------------- G1 购买后槽替换
    def get_replace_descriptor(self, item: ShopItem | None
                               ) -> ShopItem | None:
        """Shop.onItemBought 非选一分支八链（`Core/Shop.gd:855-925`）。

        实现单源在 `sim/generate.py::replace_descriptor`；本方法只把宿主交给
        生成面（链序、掷骰序与候选池都在那一处）。"""
        return generate.replace_descriptor(self._require_host(), item)

    def _require_host(self):
        """商店侧生成面所需的宿主（`sim/run_host.py::RunHost`）。

        由公开面装载的抽样器（`ShopSampler.from_state`）没有 run 级状态，走购买
        生成面即硬报错（禁静默跳过生成）。"""
        if self.host is None:
            raise ShopRollError(
                "商店生成面需要宿主（RunHost 七成员）；本实例由公开面装载，"
                "无 run 级状态（S5.1250）"
            )
        return self.host

    def on_reroll(self) -> None:
        """reroll 开头分支（Shop.gd:714-747）：chooseOneShop 期=放弃选择
        （endChooseOneShop）→ 后续正常扣费+rollItems。"""
        if self.choose_one_shop:
            self.end_choose_one()

    def end_choose_one(self) -> None:
        """endChooseOneShop（Shop.gd:362-368）：throwAllOut +
        unstashItems（恢复冻结槽）+ 结束选择态。"""
        self.choose_one_shop = False
        for o in self.offers:
            o.clear()
        self._unstash_stashed()

    def _stash_reserved(self) -> None:
        """stashItems（Shop.gd:226-242）：冻结槽内容暂存 + 全槽清空。"""
        self._stashed = []
        for o in self.offers:
            if o.reserved and o.item is not None:
                self._stashed.append((o.item, o.on_sale, o.pd))
            else:
                self._stashed.append((None, False, ""))
            o.clear()
            o.reserved = False

    def _unstash_stashed(self) -> None:
        """unstashItems（Shop.gd:251-263）：恢复暂存冻结槽。"""
        for i, (item, sale, pd) in enumerate(self._stashed):
            if item is None:
                continue
            o = self.offers[i]
            o.item = item
            o.pd = pd
            o.reserved = True
            o.on_sale = sale
            o.sale_mode = 2 if sale else 1
        self._stashed = []
    def get_skill_pool(self) -> list[ShopItem]:
        """getSkillPool（ItemBook.gd:1746-1773）：技能池（技能轮采样 +
        Unidentified Skill identify 快照共用）。

        过滤（序同源码）：
          - 排除 nonGeneratableSkills（Just/More Stats/Unidentified）；
          - `skill.isAvailableFor(Game.curClass)` = classes & 基础职业位
            （**基础位**而非 curShopClasses——徽章只影响 getRandomSkills
            的 DUAL 权重项，ItemBook.gd:1780-1788）；
          - `not isItemOnScreen(skill)` = 玩家**持有物**（ownableItems=
            棋盘+storage+socket+drag；商店槽不参与——ItemBook.gd:244-251）；
          - requiredItem 空，或已持有（isItemOwnedAndWillNotBeConsumed；
            sim 无 willBeConsumed/itemsBeingCrafted 面，持有即算）。

        roundI=0 if curRound==SKILL_ROUND1（3）else 1（Game.gd:18-20）。
        纯函数无 RNG。"""
        round_i = 0 if self.round_num == SKILL_ROUND1 else 1
        self._refresh_owned_cache()
        pool: list[ShopItem] = []
        for item in self.pool.skills.get(round_i + 1, []):
            if item.identifier in NON_GENERATABLE_SKILLS:
                continue
            if not (item.classes & self.pool.class_bit):
                continue
            if self._has_owned(item.identifier):
                continue
            if item.required_item and not self._has_owned(item.required_item):
                continue
            pool.append(item)
        return pool

    def pick_identified_skill(self) -> ShopItem | None:
        """UnidentifiedSkill.identifySkill（UnidentifiedSkill.gd:20-22）：
        `skillPool.pick_random()`——池=**入槽时**抓取的 getSkillPool()
        快照（_ready→call_deferred getSkillPool）。Array.pick_random 走
        引擎全局流；sim 以主 RngApi 近似（随机数与消费面 §二 双流近似
        口径，与既有 pick_random 消费点同）。"""
        pool = self.unidentified_skill_pool
        if not pool:
            return None
        idx = self.rng.gen.randi_range(0, len(pool) - 1)
        idx = chance_probe.site_uniform("shop.identify_skill", len(pool), idx)
        return pool[idx]

    def on_item_identified(self, identifier: str, *,
                           gold: int | None = None) -> OnBoughtResult:
        """identifySkill 末尾 `skill.onBought()`（UnidentifiedSkill.gd:38，
        inventory/storage 两路径均调）——G2 计数注入 + G9 生成链（产出入
        storage）。gold=当前金币（金币门控生成用）。"""
        return self._apply_on_bought(self.pool.by_name(identifier), gold)

    def _get_random_skills(self, num: int) -> list[ShopItem]:
        """getRandomSkills（ItemBook.gd:1775-1792）：技能池加权采样 num
        个不重复。

        池=getSkillPool（见上）；权重=CSV weight ×（非 Neutral 且非本职业
        且 curShopClasses 含该职业位 → DUAL_CLASS_WEIGHT=2.0）。"""
        pool = self.get_skill_pool()
        self._compute_cur_shop_classes()
        weights = []
        for item in pool:
            w = item.weight
            # getRandomSkills（ItemBook.gd:1780-1788）：非 Neutral 且非
            # 当前职业位且 curShopClasses 含该职业位 → ×2。
            if (not self._is_neutral(item)
                    and item.classes != self.pool.class_bit
                    and bool(self.cur_shop_classes & item.classes)):
                w *= DUAL_CLASS_WEIGHT
            weights.append(w)
        out: list[ShopItem] = []
        for _ in range(num):
            if not pool:
                break
            idx = self._weighted_index(weights, site="shop.skill_pick")
            out.append(pool.pop(idx))
            weights.pop(idx)
        return out

    @staticmethod
    def _is_neutral(item: ShopItem) -> bool:
        return item.classes == _NEUTRAL_CLASSES
