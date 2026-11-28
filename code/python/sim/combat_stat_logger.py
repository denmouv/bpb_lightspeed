# -*- coding: utf-8 -*-
"""sim.combat_stat_logger —— CombatStatLogger / StatHistory 直译（S5.704）。

对照源码（vanilla 1.1.9b）：

  * ``Core/StatHistory.gd``（41 行**全文**平移）：分段常数状态历史——
    ``addValue`` / ``getValueAt`` / ``addValueAcc`` / ``getLastEntryBefore`` /
    ``hasData`` / ``clear``；
  * ``Core/CombatStatLogger.gd``（152 行）：每侧一个实例，持有
    ``characterStatHistories``（``Character.Stat`` 全 22 项）/
    ``stackHistories``（``Game.getStacks()`` 全 11 项：Block + 7 buff + 3 debuff）/
    ``itemMetricHistories``（逐物品逐 metric，**opt-in**）；
  * 调用面（**vanilla 六处挂钩全部在位**）：S5.704 平移 `CombatLog.gd:467
    snapshotStack` / `:517 snapshotCharacterStat` / `:174-192 onPrepare`（开局
    全量）/ `:246-248`（每事件 stamina）/ `:672-673`、`:698-699`（攻/伤结算处
    Health+Block）；S5.702 补 `:710`（heal 记 Health）/ `:719`（loseHealth 记
    Health）/ `:731`（createEvent_Stack 记 stack）。落地均在
    ``sim/combat_log.py``，**未新增任何事件型、未改战斗结算**。

**逐位一致的四条语义（勿"优化"，每条都是坑）**：

1. ``addValue`` 只在 ``not Util.equals(values[-1], value)`` 时追加；
   ``Util.equals`` = **typeof 相同且 ==**（``Utility/Util.gd``）⇒ int ``30``
   与 float ``30.0`` **不相等**，Python 裸 ``!=`` 会多吞一条记录
   ⇒ 必须走 :func:`_equals`（类型严格比较）；
2. ``getValueAt(eventNum)``：``eventNum<0`` → ``values[0]``；末条目事件号
   ``<= eventNum`` → ``values[-1]``；否则 ``eventNumbers.bsearch(x,false)-1``
   —— GDScript ``bsearch(x, false)`` = **第一个 > x 的下标** ⇒ 命中「最后一个
   ``<= x`` 的条目」= Python ``bisect_right(...)-1``；
3. ``getLastEntryBefore`` 的 ``idx<0`` 分支在 GDScript 里是**负下标**（取尾部），
   Python 负下标语义相同 ⇒ 逐字直译即等价（vanilla 怪癖，保留不"修"）；
4. 每侧 logger 只记**自己侧**的 stack / stat；攻/伤事件的 Block+Health 快照
   记的是**受击方**的 logger（``CombatLog.gd:673/699`` 传 ``attackedCharacter``）。

**未平移面（显式缺口，禁当 0、禁用别面冒充——见 L1 `机制观测面口径` §二）**：

* ``itemTooltipHistories`` / ``getItemStatAt`` / ``getLastEventForStat``（UI
  tooltip 数值面）、``itemStateHistories`` / ``hasStateData``（UI 状态面）；
* ``metricHistories`` / ``logMetric`` / ``getMetricAt``（vanilla Damage/Heal/
  Overheal 的**累计型**历史，走 ``addValueAcc``）与 ``GlobalStat`` 面；
* vanilla 另有 20+ 处 ``snapshotCharacterStat`` / ``snapshotStack`` 调用点
  （``Character.gd:907/1052/1062/1083/1089/1107/1375/1386/1390/1397/1403/1407/
  1414/1418/1428/1432/1439/1443…``，多为 setMaxHealth/tempMaxHealth/Debuff 面）
  ——**S5.702 只补任务书列明的 ``:710``/``:719``/``:731`` 三处**，其余点位
  登记为缺口（health_curve 在这些点位之间仍为分段常数：这是「采样格点」差异
  不是回放算法差异；补点位＝后续卡）。

opt-in item metric 时间线（默认**关**）：

* ``CombatLogSim(item_metrics=True)``（或 ``SimEngine(item_metrics=True)``）
  才在攻/伤事件处对**双方全部物品**（含 socket 宝石，口径 =
  ``Inventory.getItemsAndGems``）逐 metric 调 :meth:`CombatStatLogger
  .log_item_metric`，并在 ``on_prepare`` 里调 :meth:`~CombatStatLogger
  .prepare_item`（vanilla ``:69-85``，含 ``addValue(-1, item.getMetric(m))``）；
* vanilla 1.1.9b 的 ``snapshotItemMetric``（``CombatLog.gd:476-484``）**零调用点**
  ⇒ 本开关＝「装置替 vanilla 调它的 logger」，语义归装置侧（不冒充 vanilla 产出）；
* 关时：不建任何 item metric 历史、不写一条记录、零行为影响（判据 2）。

读数出口见 :func:`curves`（``block_curve`` / ``block_gain`` / ``block_lost`` /
``health_curve`` / ``stamina_curve`` / ``damage_blocked[eventNum]``）
与 :func:`damage_blocked_timeline`（闭合：Σ 逐事件增量 == 终值 metric）。
"""
from __future__ import annotations

import bisect
from typing import TYPE_CHECKING, Any

from .character import Stat
from .events import EventType

if TYPE_CHECKING:
    from .item import ItemBase

#: ``Game.ItemMetrics``（Game.gd）里 sim 实际维护的 7 键（顺序同源码前段；
#: ``MaxHealth`` 面 sim 未实现 ⇒ 不臆造）。数值口径与 ``ItemBase.metrics`` 一致。
ITEM_METRICS: tuple[str, ...] = (
    "damage", "heal", "overheal", "misses", "activations", "damage_blocked",
    "out_of_stamina",
)

#: 读数 schema（JSON 友好 dict 的版本标签）
STAT_CURVES_SCHEMA = "bpb.stat_curves.v1"


class SimStatHistoryError(RuntimeError):
    """StatHistory 面硬报错（空历史无定义 / 口径误用）——禁静默回落。"""


def game_stack_types() -> tuple[int, ...]:
    """``Game.getStacks()``（Game.gd）直译：``[Block] + getBuffs() + getDebuffs()``。

    ``getBuffs()`` = ``range(Lucky, Heat+1)``（101-107），``getDebuffs()`` =
    ``range(Poison, Cold+1)``（108-110）⇒ 全 11 项。
    """
    return ((int(EventType.Block),)
            + tuple(range(int(EventType.Lucky), int(EventType.Heat) + 1))
            + tuple(range(int(EventType.Poison), int(EventType.Cold) + 1)))


def _gd_typeof(value: Any) -> str:
    """GDScript ``typeof`` 等价分组（只覆盖本面会出现的值域）。

    GDScript 的 ``TYPE_BOOL``/``TYPE_INT``/``TYPE_FLOAT`` 是**三个不同类型**
    ⇒ bool 必须排在 int 之前判定（Python 里 ``bool`` 是 ``int`` 子类）。
    """
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return type(value).__name__


def _equals(val1: Any, val2: Any) -> bool:
    """``Util.equals``（Utility/Util.gd）直译：``typeof`` 相同 **且** ==。"""
    return _gd_typeof(val1) == _gd_typeof(val2) and val1 == val2


class StatHistory:
    """``Core/StatHistory.gd``（41 行全文）直译：分段常数历史。

    ``event_numbers`` 严格递增（值变才追加 ⇒ 同值区间被压缩成一个点），
    回放 = 「最后一个 ``<= eventNum`` 的条目」。
    """

    __slots__ = ("event_numbers", "values")

    def __init__(self) -> None:
        self.event_numbers: list[int] = []
        self.values: list[Any] = []

    # ------------------------------------------------------------- 写
    def add_value(self, event_num: int, value: Any) -> None:
        """``addValue``（StatHistory.gd:7-10）：值变（类型严格）才追加。"""
        if not self.values or not _equals(self.values[-1], value):
            self.event_numbers.append(int(event_num))
            self.values.append(value)

    def add_value_acc(self, event_num: int, value: Any) -> None:
        """``addValueAcc``（StatHistory.gd:37-41）：累计型追加。"""
        cur_value = self.values[-1] if self.values else 0
        self.add_value(event_num, cur_value + value)

    def clear(self) -> None:
        self.event_numbers.clear()
        self.values.clear()

    # ------------------------------------------------------------- 读
    def has_data(self) -> bool:
        """``hasData``（StatHistory.gd:12-13）：条目数 > 1（即发生过变化）。"""
        return len(self.event_numbers) > 1

    def get_value_at(self, event_num: int) -> Any:
        """``getValueAt``（StatHistory.gd:19-28）直译。

        空历史 ⇒ 硬报错：vanilla 此处是 ``values[0]`` 越界（无定义），
        sim 不回落成 0（L1 观测面口径 §二·4「禁当 0」）。
        """
        if not self.values:
            raise SimStatHistoryError(
                "StatHistory.get_value_at：历史为空（vanilla `values[0]` 无定义）"
                "——先 on_prepare 快照或补 log 调用点")
        if event_num < 0:
            return self.values[0]
        if self.event_numbers[-1] <= event_num:
            return self.values[-1]
        idx = bisect.bisect_right(self.event_numbers, event_num) - 1
        return self.values[idx]

    def get_last_entry_before(self, event_num: int) -> list[Any]:
        """``getLastEntryBefore``（StatHistory.gd:30-35）直译。

        注意 vanilla 的 ``idx<0`` 分支是**负下标取尾部**（GDScript 与 Python
        同语义）⇒ 逐字直译即等价，不额外加保护。
        """
        if not self.values:
            raise SimStatHistoryError(
                "StatHistory.get_last_entry_before：历史为空")
        idx = bisect.bisect_right(self.event_numbers, event_num) - 1
        return [self.event_numbers[idx], self.values[idx]]

    # ------------------------------------------------------------- 视图
    def entries(self) -> list[list[Any]]:
        """曲线视图 ``[[event_num, value], ...]``（只读副本）。"""
        return [[int(e), v] for e, v in zip(self.event_numbers, self.values)]


class CombatStatLogger:
    """``Core/CombatStatLogger.gd`` 的战斗面等价体（每侧一个）。

    构造即建全部历史容器（**空**历史，vanilla 同）：``characterStatHistories``
    22 项 / ``stackHistories`` 11 项；``on_prepare`` 时由 CombatLogSim 灌初值。
    item metric 面（``item_metric_histories``）仅在 opt-in 时填充，默认恒空。
    """

    __slots__ = ("player_id", "character_stat_histories", "stack_histories",
                 "item_metric_histories")

    def __init__(self, player_id: int) -> None:
        self.player_id = int(player_id)
        self.character_stat_histories: dict[int, StatHistory] = {
            int(stat): StatHistory() for stat in Stat}
        self.stack_histories: dict[int, StatHistory] = {
            stack: StatHistory() for stack in game_stack_types()}
        # item → {metric 名: StatHistory}（vanilla 用 metric 下标；sim 用 7 键名）
        self.item_metric_histories: dict[Any, dict[str, StatHistory]] = {}

    # ------------------------------------------------------------- 清理
    def clear(self) -> None:
        """``clear``（CombatStatLogger.gd:41-54）的战斗面子集。"""
        for history in self.character_stat_histories.values():
            history.clear()
        for history in self.stack_histories.values():
            history.clear()
        self.item_metric_histories.clear()

    # ------------------------------------------------------------- 角色 stat
    def log_character_stat(self, stat: int, event_num: int,
                           value: Any) -> None:
        """``logCharacterStat``（CombatStatLogger.gd:56-58）。"""
        self.character_stat_histories[int(stat)].add_value(event_num, value)

    def get_character_stat_at(self, stat: int, event_num: int) -> Any:
        """``getCharacterStatAt``（:60-61）。"""
        return self.character_stat_histories[int(stat)].get_value_at(event_num)

    # ------------------------------------------------------------- stack
    def log_stack(self, stack_type: int, event_num: int, value: Any) -> None:
        """``logStack``（:63-64）。"""
        self.stack_histories[int(stack_type)].add_value(event_num, value)

    def get_stack_at(self, stack_type: int, event_num: int) -> Any:
        """``getStackAt``（:66-67）。"""
        return self.stack_histories[int(stack_type)].get_value_at(event_num)

    # ------------------------------------------------------------- item metric
    def prepare_item(self, item: ItemBase) -> None:
        """``prepareItem``（:69-85）的 metric 面：逐 metric 建历史并灌
        ``addValue(-1, item.getMetric(metric))``。

        ``itemTooltipHistories``/``itemStateHistories``（tooltip/状态面）不在
        本卡平移范围（见模块 docstring「未平移面」）。
        """
        self.item_metric_histories[item] = {
            metric: self._seeded_history(item, metric) for metric in ITEM_METRICS}

    @staticmethod
    def _seeded_history(item: ItemBase, metric: str) -> StatHistory:
        history = StatHistory()
        history.add_value(-1, item.get_metric(metric))
        return history

    def log_item_metric(self, item: ItemBase, metric: str, event_num: int,
                        value: Any) -> None:
        """``logItemMetric``（:105-106）。"""
        histories = self.item_metric_histories.get(item)
        if histories is None:
            raise SimStatHistoryError(
                f"log_item_metric：物品未 prepare（{metric}）——"
                "item metric 时间线为 opt-in，须先 prepare_item")
        histories[metric].add_value(event_num, value)

    def get_item_metric_at(self, item: ItemBase, metric: str,
                           event_num: int) -> Any:
        """``getItemMetricAt``（:108-109）。"""
        histories = self.item_metric_histories.get(item)
        if histories is None:
            raise SimStatHistoryError(f"get_item_metric_at：物品未 prepare（{metric}）")
        return histories[metric].get_value_at(event_num)


# ---------------------------------------------------------------------------
# 读数出口（本卡的六个量；口径见 L1 `机制基与曲线评分` §五·14 三层观测面）
# ---------------------------------------------------------------------------

def stat_entries(logger: CombatStatLogger, stat: int) -> list[list[Any]]:
    """角色 stat 曲线（单侧）：``[[event_num, value], ...]``。"""
    return logger.character_stat_histories[int(stat)].entries()


def stack_entries(logger: CombatStatLogger, stack_type: int) -> list[list[Any]]:
    """stack 曲线（单侧）：``[[event_num, value], ...]``。"""
    return logger.stack_histories[int(stack_type)].entries()


def _delta_split(entries: list[list[Any]]) -> tuple[float, float]:
    """曲线 → ``(累计正增量, 累计负增量绝对值)``（**派生量**，公式见 docstring）。

    派生公式：``gain = Σ max(0, v_i - v_{i-1})``，``lost = Σ max(0, v_{i-1} - v_i)``
    （``v_{-1}`` 取首条目值 ⇒ 首点到基线不算增量）。失效条件：曲线是
    **采样格点**（受击消耗等无事件变更只在下一采样点体现）⇒ ``gain/lost``
    是「格点间可见增量」，不是逐笔精确流水；Block 层与 DamageBlocked 层
    **不得相加**（L1 §五·14·④）。
    """
    gain = 0.0
    lost = 0.0
    for prev, cur in zip(entries, entries[1:]):
        d = float(cur[1]) - float(prev[1])
        if d > 0:
            gain += d
        elif d < 0:
            lost += -d
    return gain, lost


def _metric_side_series(logger: CombatStatLogger,
                        metric: str) -> tuple[dict[int, float], float]:
    """单侧某 metric 的**聚合**时间线：``({event_num: 累计值}, 终值 metric)``。

    聚合口径：同一事件号上 Σ 该侧全部物品的历史值（分段常数 ⇒ 只在任一分量
    变化的点需要取值）。``终值`` 直接读 ``item.metrics``（不是历史末项），
    用于闭合校验（二者差 = 覆盖缺口，禁静默抹平）。
    """
    histories = [h[metric] for h in logger.item_metric_histories.values()
                 if metric in h]
    if not histories:
        return {}, 0.0
    events = sorted({e for h in histories for e in h.event_numbers if e >= 0})
    series: dict[int, float] = {}
    for event_num in events:
        series[event_num] = float(sum(h.get_value_at(event_num)
                                      for h in histories))
    final = float(sum(float(it.metrics.get(metric, 0))
                      for it in logger.item_metric_histories))
    return series, final


def damage_blocked_timeline(log: Any) -> dict[str, Any]:
    """``damage_blocked[eventNum]`` 时间线（**需 item metric 时间线开启**）。

    口径：``damage_blocked`` = ``sim/damage.py:271-275`` 的**实扣量**
    ``min(amount, left_over)``（不是配置 damblock；S5.644 高估坑）。
    ``per_event`` 是**逐事件增量**（相邻采样点差分，基线 0）；闭合判据
    ``Σ per_event == final``（容差 0）。``enabled=False`` 时 ``per_event``
    为空且 ``not_computable`` 有值 —— 缺口显式登记，禁当 0。
    """
    enabled = bool(getattr(log, "item_metrics", False))
    out: dict[str, Any] = {
        "schema": STAT_CURVES_SCHEMA, "metric": "damage_blocked",
        "enabled": enabled, "per_event": {}, "curve": {}, "final": {},
        "closure": {}, "by_item": {}, "not_computable": None,
    }
    if not enabled:
        out["not_computable"] = (
            "item_metric_timeline_off（opt-in 开关默认关：不建 item metric "
            "历史 ⇒ 逐事件 damage_blocked 无产出）")
        return out
    for logger in log.stat_loggers:
        side = logger.player_id
        series, final = _metric_side_series(logger, "damage_blocked")
        per_event: dict[int, float] = {}
        prev = 0.0
        for event_num in sorted(series):
            per_event[event_num] = series[event_num] - prev
            prev = series[event_num]
        out["curve"][side] = [[e, series[e]] for e in sorted(series)]
        out["per_event"][side] = per_event
        out["final"][side] = final
        out["closure"][side] = float(sum(per_event.values())) - final
        out["by_item"][side] = {
            it.get_name(): float(it.metrics.get("damage_blocked", 0))
            for it in logger.item_metric_histories}
    return out


def curves(result: Any) -> dict[str, Any]:
    """读数出口：Block/Health/Stamina 曲线 + ``damage_blocked`` 时间线。

    入参 = ``CombatResult``（``result.ctx.combat_log``）；键名即任务书 ①-4：
    ``block_curve`` / ``block_gain`` / ``block_lost`` / ``health_curve`` /
    ``stamina_curve`` / ``damage_blocked``（逐事件，见
    :func:`damage_blocked_timeline`）。侧键 = ``player_id``（0=player）。

    ``block_gain``/``block_lost`` 是**曲线派生量**（公式见 :func:`_delta_split`），
    不是事件账本；差额即「无事件的受击消耗」（vanilla 同构缺口，见 L1
    `机制观测面口径` §三与 `机制基与曲线评分` §五·14）。
    """
    ctx = getattr(result, "ctx", None)
    log = getattr(ctx, "combat_log", None)
    if log is None:
        raise SimStatHistoryError(
            "curves()：result.ctx.combat_log 缺失（非 SimEngine 产物？）")
    out: dict[str, Any] = {
        "schema": STAT_CURVES_SCHEMA,
        "tolerance": 0.0,
        "block_curve": {}, "block_gain": {}, "block_lost": {},
        "health_curve": {}, "stamina_curve": {},
    }
    for logger in log.stat_loggers:
        side = logger.player_id
        block = stack_entries(logger, int(EventType.Block))
        out["block_curve"][side] = block
        gain, lost = _delta_split(block)
        out["block_gain"][side] = gain
        out["block_lost"][side] = lost
        out["health_curve"][side] = stat_entries(logger, int(Stat.Health))
        out["stamina_curve"][side] = stat_entries(logger, int(Stat.Stamina))
    out["damage_blocked"] = damage_blocked_timeline(log)
    return out
