"""sim.run_host —— 生成面与动作面的宿主协议（S5.1250，解析推进第四步 4a）。

本模块只做两件事：**声明宿主契约**（`RunHost` 七成员）与**给出读宿主的单源辅助**
（金币／轮次／职业位／持有扫描／掷点）。生成面（`sim/generate.py`）与动作面
（`sim/item_actions.py`）都经本模块读宿主，双方不再互相猜对方的字段名。

宿主 ＝ 一局的运行期状态集合，`sim/run_engine.py::RunEngine` 结构化满足该协议：
`board` 与 `counters` 都是引擎自身视图、`log` 是引擎的回合事件流单点。

七成员（语义与读写方向）：

======================  ======  ==================================================
成员                    读写    语义
======================  ======  ==================================================
``board``               读写    盘面面（`sim/board_state.PlayerBoard`）：条目表、
                                几何与放置判定、镶嵌槽位查询、破坏性移除、
                                `add_item`（落板或入储物箱）。
``shop``                读写    商店状态机（`sim/shop.py::ShopEngine`，可为 None）：
                                槽位与悬挂报价、卖出记忆、钩子计数、商店侧
                                生成面入口。
``crafting``            读写    合成候选面（`sim/crafting.py::CraftingManager`，可为
                                None）：`item_added`／`item_removed` 断链单点。
``rng``                 读写    run 级随机流（`sim/rng.py::RngApi`）：全部可变状态
                                ＝`(seed, consumed)` 两整数。
``counters``            读写    动作期与 run 级标量（`RunCounters`）：金币、轮次、
                                编辑模式、背包连带登记、自动找位开关。
``log``                 写      回合事件流单点：`log(type_, **kw)` 落一条事件并返回它。
``cfg``                 读      对局参数面（`RunConfigFace`）：职业名、是否载入
                                exclusive 内容。
======================  ======  ==================================================

**随机面口径**（`825/端到端训练计划.md §三`、`825/解析差异台账.md` PD-003）：机制与
分布确定，但池序洗牌与分位抽取不可解析，只保「分布同源 ＋ 同流位置可复现」。本模块的
掷点辅助把「用哪条流、按哪个先后、在哪个判决点名上登记」收成一份实现；登记走
`sim/chance.py` 的 ``site_*``／``site_nonenumerable``，无探针时是零开销恒等。
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Protocol, runtime_checkable

from . import chance as chance_probe
from .shop_data import _CLASS_BIT

if TYPE_CHECKING:  # 仅类型面（运行期不导入，避免与 shop／crafting 形成环）
    from .board_state import EditMode, PlayerBoard
    from .crafting import CraftingManager
    from .rng import RngApi
    from .shop import ShopEngine
    from .shop_data import ShopItem, ShopPool


# ==========================================================================
# 协议面
# ==========================================================================
@runtime_checkable
class RunCounters(Protocol):
    """run 级标量与动作期计数（`RunHost.counters` 的成员结构）。

    `sim/run_engine.py::RunEngine.counters` 返回引擎自身（同 `board` 视图写法）：
    这些量是 run 级标量与登记面，不是盘面条目，故与盘面视图分开表达。
    """

    gold: int
    """金币（`meta.gold`，读写）：买入扣款、卖出回款、生成面扣款、钩子加金。"""

    round: int
    """当前轮次（`meta.round`，只读）：稀有度表、阈值与轮次门的输入。"""

    class_name: str
    """本局有效职业名（读写，`random_character` 开局在 `start_run` 内定值）：
    职业位掩码、职业可用判据的取值来源。"""

    edit_mode: EditMode
    """编辑模式（`meta.edit_mode`，读写）：拾取门控与放置判据的输入。"""

    bag_carry: dict[str, list[str]]
    """背包内容物连带登记（背包 uid → 内容 uid 列表，读写）：编辑模式切回
    Default 时自动带回。"""

    auto_place: bool
    """自动找位开关（`RunConfig.auto_place`，只读）：买入未给坐标时按 `find_place`
    兜底。"""


@runtime_checkable
class RunConfigFace(Protocol):
    """对局参数面（`RunHost.cfg` 的成员结构，只读）。"""

    class_name: str
    """配置面职业名（`RunConfig.class_name`）：只用于开局选职业；生成面与动作面
    的职业判据一律读 run 级有效职业（`RunCounters.class_name`）。"""

    load_exclusive: bool
    """是否载入 exclusive 内容（`RunConfig.load_exclusive`）：已发布判据的输入。"""


@runtime_checkable
class RunHost(Protocol):
    """生成面与动作面的宿主协议（七成员逐条见模块 docstring）。"""

    board: PlayerBoard
    shop: ShopEngine | None
    crafting: CraftingManager | None
    rng: RngApi
    counters: RunCounters
    log: Callable[..., dict[str, Any]]
    cfg: RunConfigFace


# ==========================================================================
# 金面／轮次面／职业面（读宿主的单源）
# ==========================================================================
def host_gold(host: RunHost) -> int:
    """宿主金币（`meta.gold`）。"""
    return int(host.counters.gold)


def host_set_gold(host: RunHost, value: int) -> None:
    """写宿主金币（下界 0 由调用方决定，本函数不夹钳）。"""
    host.counters.gold = int(value)


def host_round(host: RunHost) -> int:
    """宿主当前轮次（`meta.round`）。"""
    return int(host.counters.round)


def host_class_name(host: RunHost) -> str:
    """宿主本局有效职业名（`RunCounters.class_name`）。"""
    return str(host.counters.class_name)


def host_class_bit(host: RunHost) -> int:
    """宿主职业位掩码（`_CLASS_BIT[职业名]`；未知职业名给 0，同既有判据）。"""
    return int(_CLASS_BIT.get(host_class_name(host), 0))


def host_load_exclusive(host: RunHost) -> bool:
    """宿主是否载入 exclusive 内容（`cfg.load_exclusive`）。"""
    return bool(host.cfg.load_exclusive)


# ==========================================================================
# 宿主的具体载体（只有零件、没有引擎时用：解析面装载与用例）
# ==========================================================================
@dataclass
class CountersState:
    """`RunCounters` 的具体载体（七成员里的 run 级标量）。"""

    gold: int = 0
    round: int = 1
    class_name: str = "Reaper"
    edit_mode: Any = None
    bag_carry: dict[str, list[str]] = field(default_factory=dict)
    auto_place: bool = False

    def __post_init__(self) -> None:
        if self.edit_mode is None:
            from .board_state import EditMode

            self.edit_mode = EditMode.Default


@dataclass
class ConfigState:
    """`RunConfigFace` 的具体载体（职业与已发布判据）。"""

    class_name: str = "Reaper"
    load_exclusive: bool = True


@dataclass
class HostState:
    """`RunHost` 的具体载体：七成员直接持有，不包装引擎对象。

    用途：解析面（从公开面重建）与用例在只有盘面／商店／随机流等零件时，按同一份
    宿主契约驱动生成面与动作面。生产推进路径的宿主是 `sim/run_engine.py::RunEngine`。
    """

    board: Any
    shop: Any = None
    crafting: Any = None
    rng: Any = None
    counters: CountersState = field(default_factory=CountersState)
    cfg: ConfigState = field(default_factory=ConfigState)
    events: list[dict[str, Any]] = field(default_factory=list)

    def log(self, type_: str, **kw: Any) -> dict[str, Any]:
        """回合事件流单点（与引擎同形：落一条事件并返回它）。"""
        event = {"type": type_, **kw}
        self.events.append(event)
        return event


# ==========================================================================
# 持有面扫描（`ItemBook` 三张计数表的单源）
# ==========================================================================
@dataclass(frozen=True)
class OwnedScan:
    """持有面扫描结果（`ItemBook` 的 owned／inventoryDict／storage 三张表）。

    `owned` ＝ 棋盘 ＋ 储物箱 ＋ 镶嵌态宝石（`isItemOwned`）；`inventory` ＝
    只在盘面的条目（`getItemsInInventoryOfType`）；`storage` ＝ 只在储物箱的条目
    （`StorageBox` 面）。三张表都按件数计数，键为物品名。

    `common_melee` 是 `#common_melee` 计数（在盘面的 Common 近战武器件数），
    消费面为商店打折钩子的 `_owned_cache["#common_melee"]`；本类把该派生量
    与三张计数表放在同一份结果里，避免第二处扫描。
    """

    owned: dict[str, int]
    inventory: dict[str, int]
    storage: dict[str, int]
    common_melee: int

    def count(self, identifier: str, *, inventory_only: bool = False) -> int:
        """取某物品的件数（`inventory_only=True` 只数在盘面条目）。"""
        src = self.inventory if inventory_only else self.owned
        return int(src.get(identifier, 0))

    def has(self, identifier: str, *, inventory_only: bool = False) -> bool:
        """某物品是否存在（`isItemOwned`／`isItemInInventory`）。"""
        return self.count(identifier, inventory_only=inventory_only) > 0

    def as_owned_cache(self) -> dict[str, int]:
        """商店侧缓存形状（`_owned_cache` ＋ `#common_melee` 派生键）。"""
        out = dict(self.owned)
        out["#common_melee"] = int(self.common_melee)
        return out


_COMMON_MELEE_KEY = "#common_melee"


def scan_owned(items: Any, pool: ShopPool | None) -> OwnedScan:
    """扫描持有面（`items` ＝ 盘面条目列表，含镶嵌态宝石；插座条目不计）。

    `pool` 用于判「Common 近战武器」（`rarity == 0` 且主类型 `Melee Weapon`）；
    缺池时 `common_melee` 计 0。
    """
    owned: dict[str, int] = {}
    inventory: dict[str, int] = {}
    storage: dict[str, int] = {}
    common_melee = 0
    for it in items or ():
        if getattr(it, "is_socketed", False):
            continue
        name = getattr(it, "identifier", None)
        if not name:
            continue
        owned[name] = owned.get(name, 0) + 1
        if getattr(it, "placed", False):
            inventory[name] = inventory.get(name, 0) + 1
            if pool is not None:
                item = pool.by_name(name)
                if (
                    item is not None
                    and item.types
                    and item.types[0] == "Melee Weapon"
                    and item.rarity == 0
                ):
                    common_melee += 1
        else:
            storage[name] = storage.get(name, 0) + 1
    return OwnedScan(owned=owned, inventory=inventory, storage=storage, common_melee=common_melee)


# ==========================================================================
# 掷点面（用哪条流、按哪个先后、在哪个判决点名上登记——单源）
# ==========================================================================
def roll_span(rng: RngApi, lo: int, hi: int, *, site: str) -> int:
    """闭区间整数等概率抽取（`randi_range` 语义）＋ 判决点登记。"""
    chosen = int(rng.gen.randi_range(int(lo), int(hi)))
    return chance_probe.site_int(site, int(lo), int(hi), chosen)


def roll_index(rng: RngApi, n: int, *, site: str) -> int:
    """`[0, n)` 均匀取下标（`Util.pickRandomElement` 的索引面）＋ 判决点登记。"""
    if n <= 0:
        raise ValueError("roll_index 的候选数为零（%r）" % (n,))
    return roll_span(rng, 0, int(n) - 1, site=site)


def roll_flip(rng: RngApi, p: float, *, site: str) -> bool:
    """二值判决 `randf() <= p` ＋ 判决点登记（概率钳到 [0, 1] 后登记）。"""
    hit = bool(rng.flip(float(p)))
    return chance_probe.site_bernoulli(site, min(1.0, max(0.0, float(p))), hit)


def roll_flip_percent(rng: RngApi, chance_percent: float, *, site: str) -> bool:
    """二值判决 `Util.rng.randf_range(0, 100) <= p` ＋ 判决点登记。

    `flip_percent` 与 `flip(p/100)` 抽取次数相同但比较量不同（前者比百分数刻度），
    故两者各留一条实现，生成面按源码原样取值。"""
    hit = bool(rng.flip_percent(float(chance_percent)))
    p = float(chance_percent) / 100.0
    return chance_probe.site_bernoulli(site, min(1.0, max(0.0, p)), hit)


def roll_weighted(rng: RngApi, weights: list[float], *, site: str) -> int:
    """加权抽取（`WeightedBag.rollOnce`：累计和 + `bisect_left`）＋ 判决点登记。"""
    total = float(sum(weights))
    value = float(rng.gen.randf_range(0.0, total))
    sums: list[float] = []
    acc = 0.0
    for w in weights:
        acc += float(w)
        sums.append(acc)
    idx = int(bisect.bisect_left(sums, value))
    return chance_probe.site_weights(site, weights, idx)


def roll_shuffle(rng: RngApi, arr: list, *, site: str | None = None) -> None:
    """`Array.shuffle` 等价（Fisher-Yates 从尾到头，`randi_range(0, i)`）。

    `site` 给定时登记为不可解析判决点（池序洗牌 n! 种顺序；口径见
    `825/解析差异台账.md` PD-003）。
    """
    if site is not None and len(arr) > 1:
        chance_probe.site_nonenumerable(site, "Fisher-Yates 池序（%d 项）" % len(arr))
    for i in range(len(arr) - 1, 0, -1):
        j = int(rng.gen.randi_range(0, i))
        arr[i], arr[j] = arr[j], arr[i]


__all__ = [
    "RunHost",
    "RunCounters",
    "RunConfigFace",
    "HostState",
    "CountersState",
    "ConfigState",
    "OwnedScan",
    "scan_owned",
    "host_gold",
    "host_set_gold",
    "host_round",
    "host_class_name",
    "host_class_bit",
    "host_load_exclusive",
    "roll_span",
    "roll_index",
    "roll_flip",
    "roll_flip_percent",
    "roll_weighted",
    "roll_shuffle",
]
