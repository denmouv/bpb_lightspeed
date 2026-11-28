"""sim.combat_log —— CombatLog 事件面 + 快照面直译（S5.144 M1；S5.704 补快照面；
S5.702 补全采样格点）。

对照源码：Core/CombatLog.gd（1279 行）createEvent（240-250）+ createEvent_*
系列（653-860）+ logEvent（266-279，fightEnded 拒收，afterFightAllowed 例外）
+ logWin/logLoss（875-884）。

快照面（S5.704 平移结构；结构在 `sim/combat_stat_logger.py`，语义见该模块
docstring）。**vanilla 的六处挂钩全部在位**（S5.704 三处 + S5.702 补三处，均为
vanilla 既有调用点，未新增任何事件型）：
  - `on_prepare()`（CombatLog.gd:174-192）：开局全量快照——双侧
    `Character.Stat` 全 22 项 + `Game.getStacks()` 全 11 项（含 Block），
    事件号 = 当前 `event_num`（开局 = -1，vanilla 同）；
  - `create_event()`（:246-248）：每事件记**双侧 Stamina**（值 = `getStat`）；
  - `create_event_attack()`（:672-673）/ `create_event_damage()`（:698-699）：
    命中结算后记**受击方** Health + Block（`SelfDamage` ⇒ 受击方=攻方自身，
    与 :668-671 一致）；
  - `create_event_heal()`（:710）/ `create_event_lose_health()`（:719）：
    记**当事方** Health（S5.702 补；`loseHealth(item=None)` 无事件 ⇒ 无格点）；
  - `create_event_stack()`（:731）：记**该方**该 stack 值（S5.702 补；
    `StackTemporary`/`Timeout`/`ResistOrNullify`/`Protect` 在 vanilla 都走本函数
    ⇒ 只挂这一处）；
  - item metric 时间线（vanilla `snapshotItemMetric` :476-484 在 1.1.9b
    **零调用点**）：opt-in（`item_metrics=True`，默认**关**），关时零记录零影响。

v0 仍裁剪的面（记录面，不消费 rng、不参与胜负）：
  - delayedLogList/logLines/UI/回放面；itemTooltip/itemState/metricHistories
    （Damage/Heal/Overheal 累计型）与 GlobalStat 面；vanilla 其余
    `snapshotCharacterStat`/`snapshotStack` 调用点（`Character.gd` 20+ 处
    setMaxHealth/tempMaxHealth 等）——**本卡只补任务书列明的三处**，其余为显式缺口。
保留语义：
  - event.id = eventNum 全局自增（createEvent 时 +1，首个事件 id=0）
  - event.timestamp = combatTime（ctx.loop.now，战斗秒）
  - log_event 在 ctx.fight_ended 后拒收（Win/Loss 用 after_fight_allowed）
  - schema 附加字段 side/damage_type 在 create_* 调用点直填（攻击=施放方、
    target=受方 playerId，DamageSource.Type 数值）
  - `create_event_dam_change` 的 `amount` = **传入值本身**（调用方已取反）；
    见该函数 docstring（S5.643 兑现 S5640b-1 挂账）。
"""

# ruff: noqa: PLR0913  （直译 createEvent_* 多参签名，保源码参数序对应）

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .character import Stat
from .combat_stat_logger import (ITEM_METRICS, CombatStatLogger,
                                 game_stack_types)
from .damage import DamageSource
from .events import CombatEvent, EventType, to_record

if TYPE_CHECKING:
    from .context import GameContext


class CombatLogSim:
    """CombatLog 事件面 + 快照面（每场一个实例，挂在 ctx.combat_log）。"""

    __slots__ = ("ctx", "event_num", "events", "stat_loggers", "item_metrics",
                 "_metric_items")

    def __init__(self, ctx: GameContext, *,
                 item_metrics: bool = False) -> None:
        self.ctx = ctx
        self.event_num = -1
        self.events: list[CombatEvent] = []
        # CombatLog.gd:63 statLoggers=[CombatStatLogger.new(0),…(1)]
        self.stat_loggers: list[CombatStatLogger] = [
            CombatStatLogger(0), CombatStatLogger(1)]
        # opt-in item metric 时间线（默认关；关时 _metric_items 恒空）
        self.item_metrics = bool(item_metrics)
        self._metric_items: list = []

    # ------------------------------------------------------------- 基础
    def create_event(self, trigger_event: CombatEvent | None, origin: Any,
                     event_type: int) -> CombatEvent:
        """CombatLog.createEvent（CombatLog.gd:240-250）。

        事件号先 +1，再对**双方** snap 当前 Stamina（源码 :246-248 顺序）：
        ⇒ 该事件自身的效果此刻尚未落地（快照点语义，勿挪到返回后）。
        """
        self.event_num += 1
        ev = CombatEvent(self.event_num, self.ctx.loop.now, trigger_event,
                         origin, event_type)
        for character in (self.ctx.player, self.ctx.opponent):
            self.snapshot_character_stat(character, int(Stat.Stamina))
        return ev

    def log_event(self, event: CombatEvent | None,
                  after_fight_allowed: bool = False) -> None:
        """CombatLog.logEvent（CombatLog.gd:266-279）。"""
        if event is None:
            return
        if self.ctx.fight_ended and not after_fight_allowed:
            return
        self.events.append(event)

    def get_character_from_id(self, player_id: int):
        if player_id == 0:
            return self.ctx.player
        return self.ctx.opponent

    # ------------------------------------------------------------- 快照面
    def snapshot_stack(self, character, stack_type: int) -> None:
        """CombatLog.snapshotStack（CombatLog.gd:467-468）。

        记的是**该角色自己**的 logger（`statLoggers[character.playerId]`）：
        Block 快照永远落在受击/变更方的历史上，不是施放方。
        """
        self.stat_loggers[character.player_id].log_stack(
            stack_type, self.event_num, character.get_stacks(stack_type))

    def snapshot_character_stat(self, character, stat: int) -> None:
        """CombatLog.snapshotCharacterStat（CombatLog.gd:517-527）。

        源码的 `withNextEvent`/`event` 两个可选参数面（把条目挂到相邻/指定
        事件号）在三处挂钩里**都走缺省**（= 当前 `eventNum`）⇒ sim 不引入
        未用的分支（工程原则 1：不留双路径）。UI 面 `statsDisplay.onStatChanged`
        属表现层，裁剪（见 character.py 模块 docstring）。
        """
        self.stat_loggers[character.player_id].log_character_stat(
            stat, self.event_num, character.get_stat(stat))

    def snapshot_item_metrics(self) -> None:
        """装置侧 item metric 采样（vanilla `snapshotItemMetric` :476-484）。

        vanilla 1.1.9b **零调用点**（`logItemMetric`/`getItemMetricAt` 只有
        UI 侧读者）⇒ 本方法＝「开关打开时由装置替 vanilla 调它的 logger」，
        语义归装置侧，不冒充 vanilla 产出。关时**零记录**（早退，无副作用）。
        采样点＝攻/伤事件（`apply_damage_reduction` 发生在 `pre_take_damage`，
        先于事件创建 ⇒ 该点能完整看到本事件的实扣量变化）。
        """
        if not self.item_metrics:
            return
        for item in self._metric_items:
            logger = self.stat_loggers[item.character().player_id]
            metrics = item.metrics
            for metric in ITEM_METRICS:
                logger.log_item_metric(item, metric, self.event_num,
                                       metrics.get(metric, 0))

    def on_prepare(self) -> None:
        """CombatLog.onPrepare（CombatLog.gd:174-192）直译。

        调用点 = vanilla `Game.connect("shop_closed", self, "onPrepare")`
        （Game.gd:2652 emit 于 `prepareItems` 之前）⇒ sim 在 `p_ch.prepare()`
        **之前**调（见 combat.SimEngine.run）。此时 `event_num` = -1（源码
        :141 reset 后未创建事件）⇒ 全部初值条目挂 -1，`getValueAt(-1)` 取
        `values[0]`（StatHistory.gd:21-22）。

        平移面：双侧 `Character.Stat` 全 22 项 + `Game.getStacks()` 全 11 项 +
        （opt-in）逐物品 `prepareItem` 的 metric 历史。
        未平移面（显式缺口）：`metricHistories`（:188-190 的 Damage/Heal/
        Overheal 累计型初始化）与 `globalStatHistories[TimeAdvance]`（:192）。
        """
        for character in (self.ctx.player, self.ctx.opponent):
            for stat in Stat:
                self.snapshot_character_stat(character, int(stat))
            for stack_type in game_stack_types():
                self.snapshot_stack(character, stack_type)
        if not self.item_metrics:
            return
        items: list = []
        for character in (self.ctx.player, self.ctx.opponent):
            items.extend(character.get_items_and_gems())
        self._metric_items = items
        for item in items:
            self.stat_loggers[item.character().player_id].prepare_item(item)

    def _fill_attack_meta(self, ev: CombatEvent, damage_res) -> None:
        ds = damage_res.damage_source
        ev.damage_type = ds.types[0] if ds and ds.types else None

    # ------------------------------------------------------------- createEvent_*
    def create_event_attack(self, damage_res, trigger_event=None) -> CombatEvent:
        """createEvent_Attack（CombatLog.gd:653-681）：命中→DealDamage/
        CriticalDamage + param damage；未命中→MissedAttack。

        命中分支尾（源码 :672-673）：记**受击方** Health + Block 快照——
        受击方 = 施放方自身当且仅当 `DamageSource.Type.SelfDamage`（:668-671）；
        未命中**不记**（源码 else 分支无快照）。
        """
        origin = damage_res.damage_source.origin
        attacker = origin.character()
        victim = attacker.opponent
        if damage_res.has_hit():
            if damage_res.was_critical_hit():
                ev = self.create_event(trigger_event, origin,
                                       EventType.CriticalDamage)
            else:
                ev = self.create_event(trigger_event, origin, EventType.DealDamage)
            ev.set_param("damage", damage_res.damage)
            attacked = (attacker
                        if damage_res.damage_source.has_type(
                            DamageSource.Type["SelfDamage"])
                        else attacker.opponent)
            self.snapshot_character_stat(attacked, int(Stat.Health))
            self.snapshot_stack(attacked, int(EventType.Block))
            self.snapshot_item_metrics()
        else:
            ev = self.create_event(trigger_event, origin, EventType.MissedAttack)
        self._fill_attack_meta(ev, damage_res)
        ev.side = attacker.player_id
        ev.target = victim.player_id
        return ev

    def create_event_damage(self, damage_res, damaging_player_id: int,
                            trigger_event=None) -> CombatEvent:
        """createEvent_Damage（CombatLog.gd:683-701）：无 Item origin 的
        chip 伤害（毒/尖刺/疲劳/不可治疗）——origin=types[0] 数值。

        尾（源码 :698-699）：记**受击方**（= 施放方对手）Health + Block 快照。
        """
        if damage_res.was_critical_hit():
            ev = self.create_event(trigger_event, damage_res.damage_source.types[0],
                                   EventType.CriticalDamage)
        else:
            ev = self.create_event(trigger_event, damage_res.damage_source.types[0],
                                   EventType.DealDamage)
        ev.set_param("damage", damage_res.damage)
        ev.set_target(damaging_player_id)
        attacker = self.get_character_from_id(damaging_player_id)
        damaged = attacker.opponent
        self.snapshot_character_stat(damaged, int(Stat.Health))
        self.snapshot_stack(damaged, int(EventType.Block))
        self.snapshot_item_metrics()
        ev.side = damaging_player_id
        ev.target = attacker.opponent.player_id
        self._fill_attack_meta(ev, damage_res)
        return ev

    def create_event_heal(self, amount: int, player_id: int, origin,
                          trigger_event=None) -> CombatEvent:
        """createEvent_Heal（CombatLog.gd:704-711）：尾（源码 :710）记**受治疗方**
        Health 快照——此刻 `cur_health` 已加过（`Character.heal` 先改值再建事件）。"""
        ev = self.create_event(trigger_event, origin, EventType.Health)
        ev.set_param("amount", amount)
        ev.set_target(player_id)
        self.snapshot_character_stat(self.get_character_from_id(player_id),
                                     int(Stat.Health))
        # origin=Item → 施放方；int（Regeneration 等 EventType）→ 无 side
        ch = getattr(origin, "character", None)
        ev.side = ch().player_id if ch is not None and ch() is not None else None
        return ev

    def create_event_lose_health(self, amount: int, player_id: int, origin,
                                 trigger_event=None) -> CombatEvent:
        """createEvent_LoseHealth（CombatLog.gd:713-720）：尾（源码 :719）记
        **失血方** Health 快照（`loseHealth` 只在 `item != null` 时建事件 ⇒
        `item=None` 的扣血仍无格点，vanilla 同构）。"""
        ev = self.create_event(trigger_event, origin, EventType.LoseHealth)
        ev.set_param("amount", amount)
        ev.set_target(player_id)
        self.snapshot_character_stat(self.get_character_from_id(player_id),
                                     int(Stat.Health))
        return ev

    def create_event_stack(self, stack_type: int, item, amount: int,
                           player_id: int, trigger_event=None, used: bool = False,
                           reflected: bool = False) -> CombatEvent:
        """createEvent_Stack（CombatLog.gd:722-750）：尾（源码 :731）记**该方**
        stack 快照——此刻 `Buff.current` 已变（`addStacks`/`loseStacks` 先改值
        再建事件）；`Temporary`/`Timeout`/`ResistOrNullify`/`Protect` 四个包装
        在 vanilla 里都走本函数 ⇒ 快照只在此一处，不重复挂。

        源码 :733-748 的 `snapshotItemTooltipStat`（Empower/Heat/Cold/Lucky/
        Blind 的 tooltip 面）未平移（`itemTooltipHistories` 缺口，见
        `combat_stat_logger.py` 模块 docstring）。"""
        ev = self.create_event(trigger_event, item, stack_type)
        ev.set_param("amount", amount)
        ev.set_param("used", used)
        ev.set_param("reflected", reflected)
        ev.set_target(player_id)
        self.snapshot_stack(self.get_character_from_id(player_id),
                            int(stack_type))
        ev.side = player_id
        return ev

    def create_event_stack_temporary(self, stack_type: int, item, amount: int,
                                     duration: float, player_id: int,
                                     trigger_event, reflected: bool = False,
                                     ) -> CombatEvent:
        ev = self.create_event_stack(stack_type, item, amount, player_id,
                                     trigger_event)
        ev.set_param("duration", duration)
        ev.set_param("reflected", reflected)
        return ev

    def create_event_stack_timeout(self, stack_type: int, item, amount: int,
                                   player_id: int, trigger_event) -> CombatEvent:
        ev = self.create_event_stack(stack_type, item, amount, player_id,
                                     trigger_event)
        ev.set_param("timeout", True)
        return ev

    def create_event_stack_resist_or_nullify(self, stack_type: int, item,
                                             amount: int, player_id: int,
                                             trigger_event,
                                             reflect: bool = False) -> CombatEvent:
        ev = self.create_event_stack(stack_type, item, amount, player_id,
                                     trigger_event)
        ev.set_param("resisted", True)
        ev.set_param("reflected", reflect)
        return ev

    def create_event_stack_protect(self, stack_type: int, item, amount: int,
                                   player_id: int, trigger_event) -> CombatEvent:
        ev = self.create_event_stack(stack_type, item, amount, player_id,
                                     trigger_event)
        ev.set_param("protected", True)
        return ev

    def create_event_stun(self, item, duration: float, player_id: int,
                          trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.Stun)
        ev.set_param("duration", duration)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_stun_resist(self, item, player_id: int,
                                 trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.StunResisted)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_invulnerable_start(self, item, duration: float,
                                        player_id: int, trigger_event=None,
                                        ) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.InvulnerableStart)
        ev.set_param("duration", duration)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_invulnerable_end(self, item, player_id: int,
                                      trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.InvulnerableEnd)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_stamina(self, amount: float, item, player_id: int,
                             trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.Stamina)
        ev.set_param("stamina", _stamina_param(amount))
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_drain_stamina(self, amount: float, item, player_id: int,
                                   trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.DrainStamina)
        ev.set_target(player_id)
        ev.set_param("stamina", _stamina_param(amount))
        ev.side = player_id
        return ev

    def create_event_out_of_stamina(self, item, player_id: int,
                                    trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.OutofStamina)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_temp_max_health(self, item, amount: int,
                                     trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.TemporaryMaxHealth)
        ev.set_param("amount", amount)
        ev.side = item.character().player_id
        return ev

    def create_event_temp_max_stamina(self, item, amount: int,
                                      trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.TemporaryMaxStamina)
        ev.set_param("stamina", amount)
        ev.side = item.character().player_id
        return ev

    def create_event_battle_rage_start(self, item, duration: float,
                                       trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.BattleRageStart)
        ev.set_param("duration", duration)
        if item is not None:
            ev.side = item.character().player_id
        return ev

    def create_event_battle_rage_end(self, player_id: int,
                                     trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, EventType.BattleRageEnd,
                               EventType.BattleRageEnd)
        ev.set_target(player_id)
        ev.side = player_id
        return ev

    def create_event_reincarnate(self, item, health: int,
                                 trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.Reincarnate)
        ev.set_param("health", health)
        ev.side = item.character().player_id
        return ev

    def create_event_activation(self, item, trigger_event=None) -> CombatEvent:
        ev = self.create_event(trigger_event, item, EventType.Activation)
        ev.side = item.character().player_id
        return ev

    def create_event_dam_change(self, item, amount: float, is_percent: bool,
                                duration: float | None = None,
                                type_: int | None = None,
                                trigger_event=None) -> CombatEvent:
        """createEvent_DamChange（CombatLog.gd:858-873）。

        `amount` ＝ **传入值本身**（调用方已按源码取反：`Character.gd:1377`
        传 `-抗性变化量`）——抗性↑ ⇒ amount<0 ⇒ `DamReduction(17)`；
        抗性↓ ⇒ amount>0 ⇒ `DamIncrease(18)`。**勿在函数内再取反**。
        仅 `amount>0` 分支产 `DamIncrease`，**=0 归 `DamReduction`**
        （源码 `if amount>0 … else …` 的字面语义；调用点 amount 恒非零）。
        `isPercent`/`duration`/`type_` 与源码同名（`type` 为 Python 内建名，
        加尾下划线）；后两者**仅非 None 时写入 params**（源码条件写）。
        源码无 `setTarget` ⇒ sim 不设 target（target 保持 None，不臆造）。
        """
        if amount > 0:
            ev = self.create_event(trigger_event, item, EventType.DamIncrease)
        else:
            ev = self.create_event(trigger_event, item, EventType.DamReduction)
        ev.set_param("amount", amount)
        ev.set_param("isPercent", is_percent)
        if duration is not None:
            ev.set_param("duration", duration)
        if type_ is not None:
            ev.set_param("type", type_)
        ev.side = item.character().player_id
        return ev

    # ------------------------------------------------------------- 终局
    def log_win(self) -> CombatEvent:
        ev = self.create_event(None, EventType.Win, EventType.Win)
        self.log_event(ev, after_fight_allowed=True)
        return ev

    def log_loss(self) -> CombatEvent:
        ev = self.create_event(None, EventType.Loss, EventType.Loss)
        self.log_event(ev, after_fight_allowed=True)
        return ev

    def on_combat_end(self, round_result: int) -> CombatEvent | None:
        """CombatLog.onCombatEnd 的事件面（CombatLog.gd:194-209）。"""
        if round_result == 0:  # RoundResult.Win
            return self.log_win()
        return self.log_loss()

    # ------------------------------------------------------------- schema 输出
    def to_records(self) -> list[dict[str, Any]]:

        return [to_record(ev) for ev in self.events]


def _stamina_param(amount: float) -> float:
    """createEvent_Stamina：floor(amount*10)/10.0（CombatLog.gd:798-808）。"""

    return math.floor(amount * 10) / 10.0
