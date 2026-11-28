"""sim.state_face —— 状态面（raw obs 的严格超集）与「状态面 → 引擎」重建入口（S5.1159）。

口径（`825/设计-观测面-v8.md §十`、`825/端到端训练计划.md §三`、用户 2026-11-18/19 定案）：

1. **状态面 = raw obs**。`sim/obs.py::project_shop_obs` 的产物是唯一状态载体：引擎的每个
   可变字段都必须在 raw obs 中有取值面（`STATE_FIELDS` 逐条登记 `raw` 路径，机械遍历
   `__dict__`／`__slots__` 对拍零遗漏）。观测编码（`sim/obs_encode*.py`）只导出其中一个子集。
2. **随机流进状态面但不导出**：`meta._internal.rng_state = {"seed", "consumed"}`（种子 ＋ 消费序），
   不存生成器内部四字状态；编码不消费该键，模型输入里看不到随机数。
3. **导出面与内部面显式分区**：raw obs 的内部字段统一归在 `meta._internal`（引擎级）与逐条目
   `_internal`（条目级），`EXPORT_FACE` 逐路径给出「是否导出」，是观测编码取面的单源依据；
   编码模块读内部字段即判红（`sim/test_s51159_export_face.py`）。逐条目的镶嵌关系三键
   （`socketed`／`socket_host`／`gems`，S5.1185 起在条目顶层）属公开面，按条目键登记为导出。
4. **重建入口**：`build_state(raw)` 取重建所需的状态子集，`build_engine(state, opponent=…)`
   从该子集（含 `rng_state` 注入）造出与原文逐位同构的 `RunEngine`。

`STATE_FIELDS` 的 `status` 分档（逐字段一句）：

====================  ==========================================================
`obs`                 已在 raw obs（取值面见 `raw` 列）
`merge`               需并入（本次并入 raw obs；`raw` 列为并入位置）
`rng`                 随机流（进状态面但不导出给编码）
`static`              不进状态：构造后只读的池／静态表／配置项
`derived`             不进状态：消费点重算的缓存／纯派生量
`history`             不进状态：只追加的审计档案与上战投影缓存
`dead`                不进状态：写后无读点的死面（登记以证明盘点完整）
====================  ==========================================================

`verify_coverage(engines)` 是判据①的对拍器：遍历给定引擎实例（覆盖新鲜态／商店态／战后态／
技能轮态）的 `__dict__`／`__slots__`，与 `STATE_FIELDS` 双向核对——`missing`（遍历到但表内
未登记）与 `extra`（表内登记但从未出现）任一非空即红灯。
"""

from __future__ import annotations

import ast
import copy
import inspect
import textwrap
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .board_state import EditMode, PlayerBoard, occ_of
from .crafting import BoardItem, BondState, CraftingManager, Recipe, recipes_of_base, recipe_key
from .mutable_state import MutableState
from .run_engine import OpponentSource, RunConfig, RunEngine
from .run_state_io import config_of_state, load_core_into
from .run_face import (
    CLASS_NAMES,
    STATE_SCHEMA,
    StateFaceError,
    _item_record,
    _need,
    build_state,
    offboard_socket_gems,
    opponent_state,
    recipe_from_key,
    restore_opponent_face,
    rng_state_of,
    run_state_of,
    shop_state_of,
)
from .shop import ShopEngine, ShopMemory, ShopOffer, ShopPool
from .trade import TradeEngine, TradeState

#: 整局状态面的类链（S5.1251：推进本体在 `MutableState`，`RunEngine` 是其子类）——
#: `RunEngine.*` 登记项的取值面＝这条链上各 `__init__` 的赋值并集
_ENGINE_INIT_CLASSES: tuple[type, ...] = (RunEngine, MutableState)

#: 状态分档
OBS = "obs"
MERGE = "merge"
RNG = "rng"
STATIC = "static"
DERIVED = "derived"
HISTORY = "history"
DEAD = "dead"

STATUS_LABELS: dict[str, str] = {
    OBS: "已在 raw obs",
    MERGE: "需并入",
    RNG: "随机流（进状态面、不导出）",
    STATIC: "不进状态·只读",
    DERIVED: "不进状态·派生",
    HISTORY: "不进状态·历史",
    DEAD: "不进状态·死面",
}


@dataclass(frozen=True)
class FieldDecl:
    """一个引擎字段的登记项（`key` = `OwnerClass.attr`）。"""

    key: str
    status: str
    raw: str = ""
    note: str = ""

    @property
    def owner(self) -> str:
        return self.key.split(".", 1)[0]

    @property
    def attr(self) -> str:
        return self.key.split(".", 1)[1]


def _f(key: str, status: str, raw: str = "", note: str = "") -> FieldDecl:
    return FieldDecl(key=key, status=status, raw=raw, note=note)


# ======================================================================
# 字段登记表（175 条；机械遍历逐条对拍见 verify_coverage）
# ======================================================================
STATE_FIELDS: tuple[FieldDecl, ...] = (
    # ---------------- RunEngine ----------------
    _f("RunEngine.cfg", STATIC, note="对局参数面；逐项见 RunConfig.*"),
    _f("RunEngine.rng", RNG, "meta._internal.rng_state"),
    _f("RunEngine.round", OBS, "meta.round"),
    _f("RunEngine.gold", OBS, "meta.gold"),
    _f("RunEngine.max_health", OBS, "meta.hp_max"),
    _f("RunEngine.cur_health", OBS, "hp.player"),
    _f(
        "RunEngine.stamina",
        MERGE,
        "meta._internal.run_state.stamina_base",
        "职业基础耐力（战斗开场重取满值）",
    ),
    _f("RunEngine.wins", OBS, "meta.wins"),
    _f("RunEngine.losses", MERGE, "meta._internal.run_state.losses"),
    _f("RunEngine.tries", OBS, "meta.tries"),
    _f("RunEngine.survival_mode", MERGE, "meta._internal.run_state.survival_mode"),
    _f(
        "RunEngine.round_results",
        MERGE,
        "meta._internal.run_state.round_results",
        "逐场胜负序列（终局结果面）",
    ),
    _f(
        "RunEngine.round_steps_used",
        OBS,
        "meta.round_steps_used",
        "本回合商店期已用策略决策步数（预算关＝恒 0）",
    ),
    _f("RunEngine.crafting", STATIC, note="合成管理器；唯一字段 items 与 board.items 同一列表"),
    _f("RunEngine.shop", STATIC, note="商店状态机；逐项见 ShopEngine.*"),
    _f(
        "RunEngine.hook_counters",
        MERGE,
        "meta._internal.run_state.hook_counters",
        "run 级商店钩子计数（与 shop 同一 dict）",
    ),
    _f("RunEngine.trade", STATIC, note="交易引擎；逐项见 TradeEngine.*／TradeState.*"),
    _f("RunEngine.pool", STATIC, note="商店池（class_name + load_exclusive 派生，构造后只读）"),
    _f("RunEngine.class_name", OBS, "meta.selected_class", "职业位（0..6）"),
    _f("RunEngine.random_class_index", MERGE, "meta._internal.run_state.random_class_index"),
    _f(
        "RunEngine._title_hooks_done",
        MERGE,
        "meta._internal.run_state.title_hooks_done",
        "首店 TitleToShop 钩子已触发",
    ),
    _f("RunEngine.fight_log", HISTORY, note="战斗结果档案（回放/评估消费；不进转移）"),
    _f("RunEngine.round_logs", HISTORY, note="轮摘要档案（finish().rounds 来源）"),
    _f("RunEngine._cur_round_events", HISTORY, note="当前轮事件累积（轮结时并入 round_logs）"),
    _f("RunEngine._cur_round_summary", HISTORY, note="当前轮摘要累积（轮结时并入 round_logs）"),
    _f("RunEngine.opponent", STATIC, note="对手源；可变面见 OpponentSource.*"),
    _f("RunEngine.run_started", MERGE, "meta._internal.run_state.run_started"),
    _f("RunEngine.finished", MERGE, "meta._internal.run_state.finished"),
    _f(
        "RunEngine.last_fight_outcome",
        HISTORY,
        note="上战终态投影（战斗 obs 即产即用，重建后由新战斗重算）",
    ),
    _f("RunEngine.last_fight_result", HISTORY, note="上战 CombatResult（含注册闭包，不可序列化）"),
    _f("RunEngine.last_fight_round", HISTORY, note="上战轮号（战斗 obs 投影面）"),
    _f("RunEngine.last_opp_rd", HISTORY, note="上战对手 RoundData（战斗 obs 对手面）"),
    _f(
        "RunEngine.last_fight_stats",
        MERGE,
        "meta.combat_stats",
        "上战事件聚合（商店 obs 的 combat_stats 来源）",
    ),
    _f("RunEngine.edit_mode", OBS, "meta.edit_mode"),
    _f(
        "RunEngine.bag_carry", MERGE, "meta._internal.run_state.bag_carry", "背包类物品连带内容登记"
    ),
    # ---------------- RunConfig ----------------
    _f("RunConfig.class_name", OBS, "meta.selected_class"),
    _f("RunConfig.loadout", OBS, "meta.configured_loadout"),
    _f("RunConfig.seed", RNG, "meta._internal.rng_state.seed"),
    _f("RunConfig.consumed", RNG, "meta._internal.rng_state.consumed"),
    _f("RunConfig.max_rounds", MERGE, "meta._internal.run_state.cfg.max_rounds"),
    _f("RunConfig.max_tries", MERGE, "meta._internal.run_state.cfg.max_tries"),
    _f("RunConfig.max_wins", MERGE, "meta._internal.run_state.cfg.max_wins"),
    _f("RunConfig.skills_enabled", MERGE, "meta._internal.run_state.cfg.skills_enabled"),
    _f("RunConfig.load_exclusive", MERGE, "meta._internal.run_state.cfg.load_exclusive"),
    _f("RunConfig.auto_place", MERGE, "meta._internal.run_state.cfg.auto_place"),
    _f("RunConfig.mode", MERGE, "meta._internal.run_state.cfg.mode"),
    _f("RunConfig.survival", MERGE, "meta._internal.run_state.cfg.survival"),
    _f(
        "RunConfig.round_step_budget",
        MERGE,
        "meta._internal.run_state.cfg.round_step_budget",
        "回合决策步预算（0＝关）；公开面 meta.round_step_budget 是它的投影",
    ),
    _f("RunConfig.r8_settlement_round", MERGE, "meta._internal.run_state.cfg.r8_settlement_round"),
    _f("RunConfig.random_character", MERGE, "meta._internal.run_state.cfg.random_character"),
    _f("RunConfig.last_random_class", MERGE, "meta._internal.run_state.cfg.last_random_class"),
    # ---------------- PlayerBoard ----------------
    _f(
        "PlayerBoard.items",
        OBS,
        "board.items＋storage＋meta._internal.run_state.socket_gems_offboard",
        "条目表序 = uid 升序 = 创建序（obs 两段按 (y,x) 排序，重建按 uid 还原）",
    ),
    _f("PlayerBoard._uid_counter", MERGE, "meta._internal.run_state.uid_counter"),
    _f("PlayerBoard.rng", RNG, "meta._internal.rng_state", "指向 run 级流的同一实例"),
    _f("PlayerBoard.on_item_removed", STATIC, note="断链钩子（重建时接回 crafting.item_removed）"),
    # ---------------- BoardItem ----------------
    _f("BoardItem.uid", OBS, "board.items[].instance_id／storage[].instance_id"),
    _f("BoardItem.identifier", OBS, "board.items[].name／storage[].name"),
    _f(
        "BoardItem.x",
        OBS,
        "board.items[].x／storage[]._internal.x",
        "储物箱段不导出位姿 → 并入内部面",
    ),
    _f("BoardItem.y", OBS, "board.items[].y／storage[]._internal.y"),
    _f("BoardItem.rot", OBS, "board.items[].rot／storage[]._internal.rot"),
    _f("BoardItem.occ", OBS, "board.items[].cells", "储物箱条目 occ 由 (name,0,0,0) 复算"),
    _f("BoardItem.is_bag", STATIC, note="CSV type 派生"),
    _f("BoardItem.is_gem", STATIC, note="CSV type 派生"),
    _f("BoardItem.gems", OBS, "board.items[].attrs.gems／storage[].attrs.gems"),
    _f("BoardItem.socket_host", OBS, "attrs.gem_host（宝石段）"),
    _f("BoardItem.socket_slot", MERGE, "*[]._internal.socket_slot", "宿主 gems 名表下标"),
    _f("BoardItem.pd", OBS, "attrs.pd"),
    _f(
        "BoardItem.state",
        MERGE,
        "*[]._internal.state",
        "跨轮私有持久位（DragonEgg roundsToHatch 等）",
    ),
    _f(
        "BoardItem.bond",
        OBS,
        "attrs.cur_recipe／bonded／base",
        "配方串可还原四字段（`recipe_from_key`）",
    ),
    _f(
        "BoardItem.placed",
        MERGE,
        "*[]._internal.placed",
        "段落位置给出盘面/储物箱，镶嵌态宝石的 placed 需并入",
    ),
    _f("BoardItem.sold", DEAD, note="赋 False 后全库无读点"),
    _f("BoardItem.locked", OBS, "attrs.locked"),
    _f("BoardItem.fusing", OBS, "attrs.fusing"),
    # ---------------- BondState ----------------
    _f("BondState.cur_recipe", OBS, "attrs.cur_recipe"),
    _f("BondState.bonded", OBS, "attrs.bonded"),
    _f("BondState.bound_to", OBS, "attrs.base"),
    # ---------------- CraftingManager ----------------
    _f("CraftingManager.items", STATIC, note="与 PlayerBoard.items 同一列表（别名）"),
    # ---------------- ShopEngine ----------------
    _f("ShopEngine.pool", STATIC, note="只读池（同 RunEngine.pool）"),
    _f("ShopEngine.rng", RNG, "meta._internal.rng_state"),
    _f("ShopEngine.on_refreshed", STATIC, note="shop_refreshed 订阅（重建时接回 trade 掷骰）"),
    _f("ShopEngine.memory", STATIC, note="商店记忆；逐项见 ShopMemory.*"),
    _f("ShopEngine.offers", OBS, "shop[]", "5 槽定长段"),
    _f("ShopEngine.rerolls_this_round", OBS, "meta.rerolls_this_round"),
    _f("ShopEngine.rerolls_this_run", OBS, "meta.rerolls_this_run"),
    _f("ShopEngine.rolls_this_run", OBS, "meta.shop_ledger.rolls_this_run"),
    _f("ShopEngine.sale_acc", OBS, "meta.shop_ledger.sale_acc"),
    _f("ShopEngine.unique_acc", OBS, "meta.shop_ledger.unique_acc"),
    _f(
        "ShopEngine.items_bought_this_round",
        DEAD,
        note="写后无读点（选一轮门控走 choose_one_shop）",
    ),
    _f("ShopEngine.round_num", OBS, "meta.round", "决策态恒等于 meta.round"),
    _f("ShopEngine.rolled_items", DEAD, note="只写记录面（无读点）"),
    _f("ShopEngine.unique_slots", DEAD, note="只写记录面（每次 roll 由 get_unique_slots 重算）"),
    _f(
        "ShopEngine.sold_before",
        MERGE,
        "meta._internal.shop_state.sold_before",
        "卖过标记（储物箱价格反推面）",
    ),
    _f("ShopEngine._sale_slots", OBS, "meta.sale_slots", "首店强制打折槽（S5.1251 进公开面）"),
    _f("ShopEngine.board", STATIC, note="玩家盘面只读引用（alias）"),
    _f("ShopEngine.skills_enabled", MERGE, "meta._internal.run_state.cfg.skills_enabled"),
    _f("ShopEngine.choose_one_shop", OBS, "meta.choose_one_shop"),
    _f(
        "ShopEngine._stashed",
        MERGE,
        "meta._internal.shop_state.stashed",
        "技能轮/子类轮暂存的保留槽",
    ),
    _f(
        "ShopEngine.hook_counters",
        MERGE,
        "meta._internal.run_state.hook_counters",
        "与 RunEngine 同一 dict",
    ),
    _f(
        "ShopEngine.chance_accumulators",
        MERGE,
        "meta._internal.shop_state.chance_accumulators",
        "钩子保底累加（King chanceAcc）",
    ),
    _f("ShopEngine.host", STATIC, note="生成面宿主（RunHost；值为 RunEngine 自身）"),
    _f("ShopEngine.last_replace", DEAD, note="G1 审计面（每次购买重置，无机制读点）"),
    _f("ShopEngine._owned_cache", DERIVED, note="消费点 _refresh_owned_cache 重算"),
    _f("ShopEngine._inventory_cache", DERIVED, note="同上"),
    _f("ShopEngine._storage_cache", DERIVED, note="同上"),
    _f("ShopEngine._common_melee", DEAD, note="只写（_refresh_owned_cache 内派生后无读点）"),
    _f("ShopEngine.last_gate_candidates", DEAD, note="只写记录面（gate 抽样审计）"),
    _f(
        "ShopEngine.unidentified_skill_pool",
        MERGE,
        "meta._internal.shop_state.unidentified_skill_pool",
        "Unidentified Skill 的 identify 池快照",
    ),
    _f("ShopEngine.cur_shop_classes", DERIVED, note="_compute_cur_shop_classes 在消费点重算"),
    # ---------------- ShopMemory ----------------
    _f("ShopMemory.encountered", OBS, "meta.shop_ledger.memory_encountered"),
    _f("ShopMemory.rerolled", DEAD, note="源码只写不读（Shop.gd:745；实证死面）"),
    # ---------------- ShopOffer ----------------
    _f("ShopOffer.slot_index", OBS, "shop[].slot"),
    _f("ShopOffer.item", OBS, "shop[].name", "ShopItem 为 frozen 数据面，重建按 name 从池反查"),
    _f("ShopOffer.bought", OBS, "shop[].bought"),
    _f("ShopOffer.reserved", OBS, "shop[].reserved"),
    _f("ShopOffer.on_sale", OBS, "shop[].on_sale"),
    _f(
        "ShopOffer.sale_mode",
        MERGE,
        "meta._internal.shop_state.offer_sale_mode",
        "0=Roll 1=NoSale 2=Sale 3=Free",
    ),
    _f("ShopOffer.bought_name", MERGE, "meta._internal.shop_state.offer_bought_name"),
    _f(
        "ShopOffer.pd",
        OBS,
        "shop[].pd",
        "报价实例持久位（环 randEffects；S5.1251 进公开面）",
    ),
    _f(
        "ShopOffer.restock_from",
        OBS,
        "shop[].restock_from_gid",
        "购买补货触发件 gid（`Shop.onItemBought` 替换分支写入；S5.1363 进公开面）",
    ),
    # ---------------- ShopPool ----------------
    _f("ShopPool.class_name", STATIC, note="(class_name, load_exclusive) 决定全表"),
    _f("ShopPool.class_bit", STATIC),
    _f("ShopPool.load_exclusive", STATIC),
    _f("ShopPool.shop_items", STATIC),
    _f("ShopPool.other_shop_items", STATIC),
    _f("ShopPool._cand_cache", DERIVED, note="纯函数 memo"),
    _f("ShopPool.bags", STATIC),
    _f("ShopPool.unique_items", STATIC),
    _f("ShopPool.skills", STATIC),
    _f("ShopPool.subclasses", STATIC),
    _f("ShopPool.gems_by_rarity", STATIC),
    _f("ShopPool.gems_for_rarity", STATIC),
    _f("ShopPool.foods_by_rarity", STATIC),
    _f("ShopPool.staffs", STATIC),
    _f("ShopPool.pets_by_rarity", STATIC),
    _f("ShopPool.crafted_by_rarity", STATIC),
    _f("ShopPool._by_name", STATIC),
    # ---------------- TradeEngine ----------------
    _f("TradeEngine.host", STATIC, note="生成面宿主（RunHost；值为 RunEngine 自身）"),
    _f("TradeEngine.pool", STATIC),
    _f("TradeEngine.state", STATIC, note="交易状态面；逐项见 TradeState.*"),
    # ---------------- TradeState ----------------
    _f("TradeState.active", OBS, "trade.active"),
    _f("TradeState.want", OBS, "trade.want_item"),
    _f("TradeState.give", OBS, "trade.give_item"),
    _f("TradeState.want_price", OBS, "trade.want_price"),
    _f("TradeState.give_price", OBS, "trade.give_price"),
    _f("TradeState.live_chance", OBS, "trade.live_chance"),
    _f(
        "TradeState.bonus_value",
        MERGE,
        "meta._internal.shop_state.trade_bonus",
        "Seal the Deal 加成（下一对 A/B 池的价值差）",
    ),
    _f("TradeState.give_data", OBS, "meta.trade_face.give_data"),
    # ---------------- OpponentSource ----------------
    _f("OpponentSource.rows", STATIC, note="FixedLayoutSource：只读布局行"),
    _f("OpponentSource.health", STATIC, note="FixedLayoutSource：只读"),
    _f("OpponentSource.stamina", STATIC, note="FixedLayoutSource：只读"),
    _f("OpponentSource.class_name", STATIC, note="FixedLayoutSource：只读"),
    _f("OpponentSource.rounds", STATIC, note="RoundTableSource：只读轮表"),
    _f("OpponentSource.runs", STATIC, note="MockPoolSource：只读子源表"),
    _f(
        "OpponentSource._cursor",
        MERGE,
        "meta._internal.run_state.opponent.cursor",
        "MockPoolSource 游标",
    ),
    _f("OpponentSource.mm", STATIC, note="MatchmakingSource：匹配器；逐项见 Matchmaker.*"),
    _f("OpponentSource.player_snapshot", STATIC, note="MatchmakingSource：当轮快照回调"),
    _f(
        "OpponentSource.cache",
        STATIC,
        note="MatchmakingSource：候选索引缓存（池版本 × 回合 × 段位档；无随机消费的派生面）",
    ),
    _f("OpponentSource._last_round", MERGE, "meta._internal.run_state.opponent.last_round"),
    _f("OpponentSource.last_handicap", MERGE, "meta._internal.run_state.opponent.last_handicap"),
    _f("OpponentSource.last_round_data", HISTORY, note="上战对手 roundData（战斗 obs 投影面）"),
    _f("OpponentSource.last_reflection", HISTORY, note="上战是否 dark reflection"),
    # ---------------- Matchmaker ----------------
    _f("Matchmaker.pool", STATIC, note="只读对手池"),
    _f("Matchmaker.profile", STATIC, note="匹配参数面（构造期定）"),
    _f("Matchmaker.rng", RNG, "meta._internal.run_state.opponent.rng", "对手抽取流（seed ＋ consumed）"),
    _f("Matchmaker.shuffle_rng", RNG, "meta._internal.run_state.opponent.rng"),
    _f("Matchmaker.validator", STATIC, note="逐轮校验器（DB 只读）"),
    _f("Matchmaker.validate", STATIC),
    _f(
        "Matchmaker.feasible_runs",
        STATIC,
        note="每场 sortOpponents 重排（机会节点抽样面，不逐位复现）",
    ),
    _f("Matchmaker.cur_opponent_index", STATIC, note="同上（池游标为机会节点面）"),
    _f(
        "Matchmaker.recent_opponent_runs",
        MERGE,
        "meta._internal.run_state.opponent.recent",
        "上战场次表（rematch 惩罚与职业均衡的输入）",
    ),
    _f(
        "Matchmaker.recent_opponent_names",
        MERGE,
        "meta._internal.run_state.opponent.recent",
        "同上（名表）",
    ),
    _f("Matchmaker.face_dark_reflection", STATIC, note="同上"),
    _f("Matchmaker.faced_no_connection_dark_reflection", STATIC, note="同上"),
    _f("Matchmaker.cur_round", STATIC, note="每次 sortOpponents 覆写"),
    _f("Matchmaker.stats", STATIC, note="审计统计"),
)

FIELD_BY_KEY: dict[str, FieldDecl] = {f.key: f for f in STATE_FIELDS}

#: `PlayerBoard.items` 的条目表在 raw obs 里的三段位置（盘面／储物箱／离板镶嵌宝石）
_BOARD_SEG = "board.items"
_STORAGE_SEG = "storage"


# ======================================================================
# 机械遍历（判据①对拍面）
# ======================================================================
def _attrs_of(obj: Any) -> dict[str, Any]:
    """对象属性面：`__slots__` 与 `__dict__` 合并（遍历不做白名单）。"""
    out: dict[str, Any] = {}
    slots = getattr(type(obj), "__slots__", ())
    if isinstance(slots, str):
        slots = (slots,)
    for name in slots:
        if hasattr(obj, name):
            out[name] = getattr(obj, name)
    d = getattr(obj, "__dict__", None)
    if isinstance(d, dict):
        out.update(d)
    return out


class _InitAttrsCache:
    """类 `__init__` 内 `self.<attr> = …` 的赋值面（owner 归属判据）。"""

    def __init__(self) -> None:
        self._cache: dict[type, frozenset[str]] = {}

    def of(self, cls: type) -> frozenset[str]:
        got = self._cache.get(cls)
        if got is not None:
            return got
        src = textwrap.dedent(inspect.getsource(cls.__init__))
        out: set[str] = set()
        for node in ast.walk(ast.parse(src)):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            ):
                out.add(node.attr)
        got = frozenset(out)
        self._cache[cls] = got
        return got


_INIT_ATTRS = _InitAttrsCache()


def _owner_instances(eng: RunEngine) -> list[tuple[str, Any]]:
    """引擎可达的登记面实例（登记项 key 的 owner 段取值来源）。"""
    out: list[tuple[str, Any]] = [
        ("RunEngine", eng),
        ("RunConfig", eng.cfg),
        ("PlayerBoard", eng.board),
        ("CraftingManager", eng.crafting),
    ]
    for it in eng.board.items:
        out.append(("BoardItem", it))
        out.append(("BondState", it.bond))
    if eng.shop is not None:
        out.append(("ShopEngine", eng.shop))
        out.append(("ShopMemory", eng.shop.memory))
        out.append(("ShopPool", eng.shop.pool))
        for offer in eng.shop.offers:
            out.append(("ShopOffer", offer))
    if eng.trade is not None:
        out.append(("TradeEngine", eng.trade))
        out.append(("TradeState", eng.trade.state))
    if eng.opponent is not None:
        out.append(("OpponentSource", eng.opponent))
        mm = getattr(eng.opponent, "mm", None)
        if mm is not None:
            out.append(("Matchmaker", mm))
    return [(owner, obj) for owner, obj in out if obj is not None]


def walk_fields(engines: Iterable[RunEngine]) -> dict[str, str]:
    """遍历若干引擎实例的属性面 → `{OwnerClass.attr: 值类型名}`（键集并集）。

    `eng.board` 是引擎自身（S5.1207：`RunEngine` 继承 `PlayerBoard`）——同一对象按
    owner 分面：`RunEngine.*` 收整局状态面各类 `__init__` 赋值的字段（S5.1251 起
    推进本体在 `MutableState`，故按 MRO 并集），`PlayerBoard.*` 收 `PlayerBoard.__init__`
    赋值的字段（类源判定，逐类一次缓存）。
    """
    seen: dict[str, str] = {}
    engine_owners = set(_ENGINE_INIT_CLASSES)
    for eng in engines:
        for owner, obj in _owner_instances(eng):
            attrs = _attrs_of(obj)
            if obj is eng:
                if owner == "RunEngine":
                    allowed: set[str] = set()
                    for cls in engine_owners:
                        allowed |= set(_INIT_ATTRS.of(cls))
                else:
                    allowed = set(_INIT_ATTRS.of(PlayerBoard))
                attrs = {k: v for k, v in attrs.items() if k in allowed}
            for attr, val in attrs.items():
                seen["%s.%s" % (owner, attr)] = type(val).__name__
    return seen


def verify_coverage(engines: Iterable[RunEngine]) -> dict[str, list[str]]:
    """`STATE_FIELDS` 与机械遍历的双向核对（判据①）。

    返回 `{"walked": [...], "missing": [...], "extra": [...]}`：`missing` = 遍历到
    但表内未登记的字段（零遗漏判据），`extra` = 表内登记但遍历从未出现的字段。
    """
    seen = walk_fields(engines)
    declared = set(FIELD_BY_KEY)
    walked = set(seen)
    return {
        "walked": sorted(walked),
        "missing": sorted(walked - declared),
        "extra": sorted(declared - walked),
    }


def field_status_counts() -> dict[str, int]:
    """各分档的字段条数（报告表头用）。"""
    out: dict[str, int] = {key: 0 for key in STATUS_LABELS}
    for decl in STATE_FIELDS:
        out[decl.status] += 1
    return out


# ======================================================================
# 导出面清单（raw obs 字段路径 → 是否导出给模型）
# ======================================================================
#: 内部面统一分区键（raw obs 里以 `_` 前缀标识；观测编码只读导出面）
INTERNAL_KEY = "_internal"

#: 导出面（raw obs → 模型输入）。逐段列出；`_internal` 整段不导出。
_EXPORTED_TOP = (
    "type",
    "seq",
    "ts",
    "meta",
    "shop",
    "board",
    "storage",
    "placable_cells",
    "trade",
    "mask",
    "hp",
    "opponent",
)
_EXPORTED_META = (
    "round",
    "gold",
    "tries",
    "state",
    "in_combat",
    "phase",
    "edit_mode",
    "wins",
    "selected_class",
    "configured_loadout",
    "effective_mode",
    "rerolls_this_round",
    "rerolls_this_run",
    "reroll_cost",
    "reroll_progress",
    "choose_one_shop",
    "treasure_chance",
    "treasure_capacity",
    "treasure_count",
    "combat_stats",
    "opponent_src",
    "opponent_id",
    "survival_mode",
    "survival_prompt",
    "run_over",
    "shop_ledger",
    "hp_max",
    "stamina_max",
    "stamina_usage",
    "gold_next",
    "rating",
    "rarity_odds",
    "trade_face",
    "storage_total",
    "storage_exported",
)
_EXPORTED_ENTRY = (
    "name",
    "instance_id",
    "locked",
    "descriptor",
    "x",
    "y",
    "rot",
    "w",
    "h",
    "cells",
    "floating",
    "attrs",
    "socketed",
    "socket_host",
    "gems",
)
_EXPORTED_STORAGE = (
    "idx",
    "name",
    "instance_id",
    "locked",
    "descriptor",
    "placed",
    "price",
    "attrs",
    "socketed",
    "socket_host",
    "gems",
)
_EXPORTED_SHOP = (
    "slot",
    "bought",
    "name",
    "instance_id",
    "descriptor",
    "price",
    "sale_price",
    "on_sale",
    "reserved",
    "rarity",
    "pd",
    "restock_from_gid",
)
_EXPORTED_ATTRS = (
    "pd",
    "locked",
    "fusing",
    "bonded",
    "base",
    "gems",
    "gem_host",
    "deck",
    "chain_position",
    "cur_recipe",
    "recipe_progress",
    "ready_to_fuse",
    "available_for_crafting",
)
#: 内部面叶子（`_internal` 下逐键；均不导出）
_INTERNAL_LEAVES = {
    "rng_state": ("seed", "consumed"),
    "run_state": (
        "losses",
        "survival_mode",
        "round_results",
        "stamina_base",
        "uid_counter",
        "title_hooks_done",
        "random_class_index",
        "run_started",
        "finished",
        "hook_counters",
        "bag_carry",
        "socket_gems_offboard",
        "opponent",
        "cfg",
    ),
    "shop_state": (
        "sold_before",
        "stashed",
        "chance_accumulators",
        "unidentified_skill_pool",
        "offer_sale_mode",
        "offer_bought_name",
        "trade_bonus_cached",
    ),
}
_INTERNAL_ENTRY_LEAVES = ("x", "y", "rot", "placed", "state", "socket_slot")

#: 内部面的三段前缀（整段不导出；覆盖其下所有叶子与变长键表）
INTERNAL_PREFIXES: tuple[str, ...] = (
    "meta." + INTERNAL_KEY,
    "board.items[]." + INTERNAL_KEY,
    "storage[]." + INTERNAL_KEY,
)


@dataclass(frozen=True)
class ExportField:
    """一个 raw obs 路径的导出面判定。"""

    path: str
    exported: bool
    note: str = ""


def _export_face() -> tuple[ExportField, ...]:
    rows: list[ExportField] = []
    for key in _EXPORTED_TOP:
        rows.append(ExportField(key, True))
    for key in _EXPORTED_META:
        rows.append(ExportField("meta." + key, True, "状态量（模型可见）"))
    for key in _EXPORTED_ENTRY:
        rows.append(ExportField("board.items[]." + key, True))
    for key in _EXPORTED_STORAGE:
        rows.append(ExportField("storage[]." + key, True))
    for key in _EXPORTED_SHOP:
        rows.append(ExportField("shop[]." + key, True))
    for key in _EXPORTED_ATTRS:
        rows.append(ExportField("board.items[].attrs." + key, True))
        rows.append(ExportField("storage[].attrs." + key, True))
    rows.append(ExportField("meta." + INTERNAL_KEY, False, "状态面内部段（不导出）"))
    for group, leaves in _INTERNAL_LEAVES.items():
        for leaf in leaves:
            rows.append(
                ExportField(
                    "meta.%s.%s.%s" % (INTERNAL_KEY, group, leaf), False, "状态面内部字段（不导出）"
                )
            )
    for leaf in _INTERNAL_ENTRY_LEAVES:
        rows.append(
            ExportField(
                "board.items[].%s.%s" % (INTERNAL_KEY, leaf), False, "状态面内部字段（不导出）"
            )
        )
        rows.append(
            ExportField("storage[].%s.%s" % (INTERNAL_KEY, leaf), False, "状态面内部字段（不导出）")
        )
    for prefix in INTERNAL_PREFIXES:
        rows.append(ExportField(prefix, False, "内部面整段（导出面清单分组前缀）"))
    return tuple(rows)


EXPORT_FACE: tuple[ExportField, ...] = _export_face()

#: 内部面路径（导出面清单里 exported=False 的路径；供编码回归与模型侧接线用）
INTERNAL_PATHS: tuple[str, ...] = tuple(f.path for f in EXPORT_FACE if not f.exported)

#: 内部面独有键名（编码模块里出现即视为越界读取；`placed`/`state`/`cfg` 等
#: 通用词不入本表——它们在导出面上也有合法同名键）
INTERNAL_ONLY_KEYS: tuple[str, ...] = (
    INTERNAL_KEY,
    "rng_state",
    "run_state",
    "shop_state",
    "uid_counter",
    "socket_gems_offboard",
    "stamina_base",
    "hook_counters",
    "bag_carry",
    "title_hooks_done",
    "random_class_index",
    "run_started",
    "sold_before",
    "stashed",
    "chance_accumulators",
    "unidentified_skill_pool",
    "offer_sale_mode",
    "offer_bought_name",
    "trade_bonus_cached",
    "socket_slot",
)


def export_face_map() -> dict[str, Any]:
    """导出面清单（`retain/export_face_map.json` 的生成面；编码取面的单源依据）。"""
    return {
        "schema": "bpb.state_face.export.v1",
        "internal_key": INTERNAL_KEY,
        "internal_prefixes": list(INTERNAL_PREFIXES),
        "internal_only_keys": list(INTERNAL_ONLY_KEYS),
        "n_exported": sum(1 for f in EXPORT_FACE if f.exported),
        "n_internal": sum(1 for f in EXPORT_FACE if not f.exported),
        "fields": [
            {"path": f.path, "exported": bool(f.exported), "note": f.note} for f in EXPORT_FACE
        ],
    }


def is_internal_path(path: str) -> bool:
    """路径是否落在内部面（`_internal` 段或逐条目内部键）。"""
    return any(seg == INTERNAL_KEY for seg in path.split("."))


# ======================================================================
# 状态面 → 引擎（装载面单源 `sim/run_face.py`；本模块只留引擎侧重建入口）
# ======================================================================
# ======================================================================
def _offer_item(pool: ShopPool, name: str):
    if not name:
        return None
    item = pool.by_name(name)
    if item is None:
        raise StateFaceError("商店槽物品不在池内：%r" % (name,))
    return item


def build_engine(state: Mapping[str, Any], *, opponent: OpponentSource) -> RunEngine:
    """状态面 → 引擎（正式重建入口；`opponent` 为外部只读对手源）。

    重建出的引擎与原文逐位同构：条目表序（uid 升序）、bond 图、商店槽／账本／记忆、
    交易邀约、钩子计数、背包连带、随机流位置（seed + consumed）全部按状态面取值。
    对手源的候选池为只读面由调用方给出；池标识（两层池版本）、抽取种子、匹配流位置与
    上战场次表随状态面恢复（`sim.run_face.restore_opponent_face`），版本不符即硬错
    （S5.1261）。

    装载本体单源在 `sim/run_state_io.load_core_into`（S5.1251：`MutableState` 与引擎
    共用同一份「状态面 → 运行态」实现），本函数只补引擎侧的两段：对手源注入与恢复。
    """
    cfg = config_of_state(state)
    eng = RunEngine(cfg)
    load_core_into(eng, state)
    eng.opponent = opponent
    _restore_opponent(eng, opponent, dict(state["run"].get("opponent") or {}))
    return eng


def _restore_opponent(eng: RunEngine, opponent: OpponentSource, state: Mapping[str, Any]) -> None:
    """对手源恢复（池标识核对 ＋ 抽取面回填，单源 `sim.run_face.restore_opponent_face`）。"""
    restore_opponent_face(opponent, state)
    eng.opponent = opponent


def verify_rebuild(state: Mapping[str, Any], eng: RunEngine) -> None:
    """重建后自检：条目表序、uid 计数、随机流位置与账本逐项相等。"""
    board_uids = [it.uid for it in eng.board.items]
    want_uids = [str(rec["uid"]) for rec in state["items"]]
    want_uids += [str(rec["uid"]) for rec in state.get("socket_gems_offboard") or ()]
    want_uids.sort(key=lambda u: int(u[1:]))
    if board_uids != want_uids:
        raise StateFaceError("条目表序与状态面不符")
    if int(eng.board._uid_counter) != int(state["run"]["uid_counter"]):
        raise StateFaceError("uid 计数与状态面不符")
    if eng.rng.state() != dict(state["rng"]):
        raise StateFaceError(
            "随机流位置与状态面不符：%r ≠ %r" % (eng.rng.state(), dict(state["rng"]))
        )
