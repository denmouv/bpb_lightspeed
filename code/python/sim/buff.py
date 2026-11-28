"""sim.buff —— Buff stack 状态机直译（S5.144 M1；Core/Buff.gd 361 行全）。

逐字直译要点（与源码行号对应，R1 防翻译错误）：
  - init：MAX_STACKS=Block→100000 / 其它 10000；isBuff=Game.isBuff(type)
    （Block<=type<=Heat，Game.gd:4941）
  - gainStacks/gainTemporary（Buff.gd:85-190）顺序敏感：
      amount>0 分支：
      ① 抵抗率 totalResistChance=resistChancePercent − item.getAmplificationChancePercent
         （反射调用 not reflect 时不减）——正：逐层 flipPercent 累计 resisted；
         负：逐层 flipPercent(-total) 使 amount+1
      ② left=amount−resisted
      ③ 非 buff（debuff）反射：逐层 flipPercent(reflectChancePercent) → reflected；
         left 扣减后 debuffReflectStacks 兜底扣（changeDebuffReflectStacks）；
         reflected>0 → amount−=reflected（反射事件与递归反射在末尾统一处理）
      ④ 自身 resistStacks 扣 → character.debuffResistStacks 扣
      ⑤ resisted>0 → amount−=resisted + createEvent_StackResistOrNullify
      ⑥ 剩余量 clamp 到 MAX_STACKS−current；为 0 → return null
         current+=amount；duration<0 → permanentStacks；否则 TemporaryStacks
         入表 + Timer 重排（DES：注册最早 timeout 事件）
      ⑦ item 存在 → stackChanged + createEvent_Stack/StackTemporary +
         emitEvent(character, signalName, event, [amount, event])
      ⑧ reflected>0 → opponent.gainStacksTemporary(type, reflected, duration,
         item, triggerEvent, reflect=true)（递归反射）
  - loseStacks/changeCurrentLogShowLabel（Buff.gd:193-290）：
      cleanseProtection 正负翻转、resistStacks/buffProtectStacks 兜底；
      扣减顺序 = permanentStacks 先、temporaryStacks 从 timeout 最远的开始
      （源码“farthest”）；used=true 路径跳过全部保护（useStacks）
  - onTimeout（Buff.gd:296-317）：处理最早 timeout 条目（Timer one_shot
    语义 → DES 事件）；清空后 timer.stop
  - combatEnd：清 temporaryStacks + 停 timer
  - 视觉面（counter.updateHud/spawn*Label）全部裁剪；表现信号不发
"""

# ruff: noqa: PLR0912, PLR0915, SIM102  （直译 Buff.gd 长函数/嵌套 if，保源码结构对应）

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .events import EventType, is_buff
from .gdmath import gd_int

if TYPE_CHECKING:
    from .context import GameContext


def _int_amount(amount) -> int:
    """stack 数量取整（S5.245）：Buff.gd 的 setStacks/gainStacks/gainTemporary/
    loseStacks 参数均为 ``amount:int``（Buff.gd:48/71/76/199），GDScript 在调用
    时隐式 float→int（截断）；sim 侧 ``ItemBase.get_p`` 恒返回 float
    （item.py:813-818 ``float(ps[index])``），直译后 float 流入 ``range(amount)``
    会抛 TypeError。此处按 vanilla 类型语义截断。"""
    return int(amount)


@dataclass
class TemporaryStacks:
    """Buff.gd 内部类 TemporaryStacks（amount/timeout/item）。"""

    amount: int
    timeout: float
    item: Any = None


class Buff:
    """单个 stack 类型的状态机（Buff.gd 直译；每 Character 每 type 一个）。"""

    __slots__ = ("ctx", "type", "is_buff", "character", "current",
                 "permanent_stacks", "resist_chance_percent", "resist_stacks",
                 "reflect_chance_percent", "cleanse_protection_chance_percent",
                 "signal_name", "max_stacks", "temporary_stacks", "_timeout_handle",
                 "_timeout_at")

    MAX_BLOCK_STACKS = 100000
    MAX_STACKS_DEFAULT = 10000

    def __init__(self, ctx: GameContext, buff_type: int, character,
                 signal_name: str = "") -> None:

        self.ctx = ctx
        self.type = buff_type
        self.is_buff = is_buff(buff_type)
        self.character = character
        self.current = 0
        self.permanent_stacks = 0
        self.resist_chance_percent = 0.0
        self.resist_stacks = 0
        self.reflect_chance_percent = 0.0
        self.cleanse_protection_chance_percent = 0.0
        self.signal_name = signal_name
        self.max_stacks = (self.MAX_BLOCK_STACKS
                           if buff_type == EventType.Block else self.MAX_STACKS_DEFAULT)
        self.temporary_stacks: list[TemporaryStacks] = []
        self._timeout_handle: int | None = None
        self._timeout_at: float | None = None

    # ------------------------------------------------------------------ 基础
    def get_stacks(self) -> int:
        return self.current

    def set_stacks(self, amount: int) -> None:
        amount = _int_amount(amount)
        self.current = amount
        self._notify_speed_dirty()

    def _notify_speed_dirty(self) -> None:
        """Heat/Cold stack 变化 → getStackSpeedMods 影响物品冷却递减速率
        （Item.gd:4437 帧积分在事件驱动下的重排钩子；契约见 spec R3）。"""

        if self.type in (EventType.Heat, EventType.Cold):
            self.ctx.speed_dirty(self.character)

    def reset(self) -> None:
        self.set_stacks(0)
        self.resist_stacks = 0
        self.resist_chance_percent = 0.0
        self.cleanse_protection_chance_percent = 0.0
        self.reflect_chance_percent = 0.0

    def change_resist_chance(self, chance: float) -> None:
        self.resist_chance_percent += chance

    def change_resist_stacks(self, amount: int) -> None:
        """changeResistStacks（Buff.gd:62-63）：形参未标类型、`resistStacks:int`
        字段 ⇒ `max(0,int+float)` 的结果向零截断（S5.650）。"""
        self.resist_stacks = gd_int(max(0, self.resist_stacks + amount))

    def change_cleanse_protection_chance(self, chance: float) -> None:
        self.cleanse_protection_chance_percent += chance

    def change_reflect_chance(self, amount: float) -> None:
        self.reflect_chance_percent += amount

    # ------------------------------------------------------------------ 获得
    def gain_stacks(self, amount: int, item=None, trigger_event=None,
                    reflect: bool = False):
        return self.gain_temporary(amount, -1, item, trigger_event, reflect)

    def gain_temporary(self, amount: int, duration: float, item=None,
                       trigger_event=None, reflect: bool = False):
        """gainTemporary（Buff.gd:85-190 直译）。"""
        amount = _int_amount(amount)
        event = None

        if amount > 0:
            resisted = 0
            total_resist_chance = self.resist_chance_percent

            if item is not None and not reflect:
                total_resist_chance -= item.get_amplification_chance_percent(
                    self.type)

            if total_resist_chance > 0:
                for _ in range(amount):
                    if self.ctx.rng.flip_percent(total_resist_chance):
                        resisted += 1
            elif total_resist_chance < 0:
                for _ in range(amount):
                    if self.ctx.rng.flip_percent(-total_resist_chance):
                        amount += 1

            left = amount - resisted
            reflected = 0

            if not self.is_buff:
                if not reflect:
                    for _ in range(amount):
                        if self.ctx.rng.flip_percent(self.reflect_chance_percent):
                            reflected += 1

                    left -= reflected

                    reflected_by_stacks = 0
                    if left > 0:
                        reflected_by_stacks = min(left,
                                                  self.character.debuff_reflect_stacks)

                    if reflected_by_stacks > 0:
                        reflected += reflected_by_stacks
                        left -= reflected_by_stacks
                        self.character.change_debuff_reflect_stacks(
                            -reflected_by_stacks)

                    if reflected > 0:
                        amount -= reflected

                own_stacks_used = min(left, self.resist_stacks)
                resisted += own_stacks_used
                left -= own_stacks_used
                self.resist_stacks -= own_stacks_used

                if left > 0:
                    character_stacks_used = min(
                        left, self.character.debuff_resist_stacks)
                    resisted += character_stacks_used
                    self.character.change_debuff_resist_stacks(
                        -character_stacks_used)

            if resisted > 0:
                amount -= resisted
                resisted_event = self.ctx.combat_log.create_event_stack_resist_or_nullify(
                    self.type, item, resisted, self.character.player_id,
                    trigger_event, reflect)
                self.ctx.event_bus.log_event(resisted_event)

            if amount > 0:
                amount = int(min(amount, self.max_stacks - self.current))
                if amount == 0:
                    return None

                self.current += amount

                if duration < 0:
                    self.permanent_stacks += amount
                else:
                    timeout = self.ctx.loop.now + duration
                    temp = TemporaryStacks(amount, timeout, item)
                    self.temporary_stacks.append(temp)
                    self._schedule_timeout()

                if item is not None:
                    is_player = (self.character == self.ctx.player)
                    if not self.is_buff:
                        is_player = not is_player

                    item.stack_changed(self.type, amount, is_player)

                    if duration <= 0:
                        event = self.ctx.combat_log.create_event_stack(
                            self.type, item, amount, self.character.player_id,
                            trigger_event, False, reflect)
                    else:
                        event = self.ctx.combat_log.create_event_stack_temporary(
                            self.type, item, amount, duration,
                            self.character.player_id, trigger_event, reflect)

                    if self.signal_name:
                        self.ctx.event_bus.emit_event(
                            self.character, self.signal_name, event,
                            [event.get_param("amount"), event])
            self._notify_speed_dirty()

            if reflected > 0:
                self.character.opponent.gain_stacks_temporary(
                    self.type, reflected, duration, item, trigger_event, True)

        return event

    # ------------------------------------------------------------------ 失去
    def lose_stacks(self, amount: int, item=None, trigger_event=None,
                    used: bool = False):
        """loseStacks（Buff.gd:193-266 直译）。"""
        amount = _int_amount(amount)
        amount = min(self.current, amount)

        if not used:
            protected = 0

            if self.cleanse_protection_chance_percent > 0:
                for _ in range(amount):
                    if self.ctx.rng.flip_percent(
                            self.cleanse_protection_chance_percent):
                        protected += 1
            elif self.cleanse_protection_chance_percent < 0:
                for _ in range(amount):
                    if self.ctx.rng.flip_percent(
                            -self.cleanse_protection_chance_percent):
                        protected -= 1

            amount -= protected
            amount = max(0, min(amount, self.current))

            if amount > 0 and self.resist_stacks > 0:
                protected_by_stacks = min(amount, self.resist_stacks)
                protected += protected_by_stacks
                amount -= protected_by_stacks
                self.resist_stacks -= protected_by_stacks

            if (self.is_buff
                    and self.type != EventType.Block
                    and amount > 0
                    and self.character.buff_protect_stacks > 0):
                protected_by_stacks = min(amount,
                                          self.character.buff_protect_stacks)
                protected += protected_by_stacks
                amount -= protected_by_stacks
                self.character.buff_protect_stacks -= protected_by_stacks

            if protected > 0:
                protected_event = self.ctx.combat_log.create_event_stack_protect(
                    self.type, item, protected, self.character.player_id,
                    trigger_event)
                self.ctx.event_bus.log_event(protected_event)

        if self.permanent_stacks >= amount:
            self.permanent_stacks -= amount
        else:
            temp_to_cleanse = amount - self.permanent_stacks
            self.permanent_stacks = 0

            while temp_to_cleanse > 0:
                if not self.temporary_stacks:
                    # 源码 print("current < cleanse amount") —— 防御分支
                    break

                farthest_timeout = 0.0
                farthest_index = -1
                for i, stacks in enumerate(self.temporary_stacks):
                    if stacks.timeout > farthest_timeout:
                        farthest_timeout = stacks.timeout
                        farthest_index = i

                farthest = self.temporary_stacks[farthest_index]
                if farthest.amount > temp_to_cleanse:
                    farthest.amount -= temp_to_cleanse
                    temp_to_cleanse = 0
                else:
                    temp_to_cleanse -= farthest.amount
                    self.temporary_stacks.pop(farthest_index)
                    if not self.temporary_stacks:
                        self._cancel_timeout()

        return self.change_current_log_show_label(False, amount, item,
                                                  trigger_event, used)

    def change_current_log_show_label(self, is_timeout: bool, amount: int,
                                      item=None, trigger_event=None,
                                      used: bool = False):
        """changeCurrentLogShowLabel（Buff.gd:268-294 直译）。"""
        change = min(self.current, amount)

        if change > 0:
            self.current -= change

            if item is not None:
                is_player = (self.character == self.ctx.player)
                if not used and self.is_buff:
                    is_player = not is_player

                item.stack_changed(self.type, -change, is_player, used)

                if is_timeout:
                    event = self.ctx.combat_log.create_event_stack_timeout(
                        self.type, item, -change, self.character.player_id,
                        trigger_event)
                else:
                    event = self.ctx.combat_log.create_event_stack(
                        self.type, item, -change, self.character.player_id,
                        trigger_event, used)

                if self.signal_name:
                    self.ctx.event_bus.emit_event(
                        self.character, self.signal_name, event,
                        [event.get_param("amount"), event])
                return event
            self._notify_speed_dirty()

        return None

    # ------------------------------------------------------------------ 超时
    def _earliest_timeout_index(self) -> int:
        best_i = -1
        best_t: float | None = None
        for i, ts in enumerate(self.temporary_stacks):
            if best_t is None or ts.timeout < best_t:
                best_t = ts.timeout
                best_i = i
        return best_i

    def _cancel_timeout(self) -> None:
        if self._timeout_handle is not None:
            self.ctx.loop.cancel(self._timeout_handle)
            self._timeout_handle = None
            self._timeout_at = None

    def _schedule_timeout(self) -> None:
        """Timer 单 timer 重排语义（Buff.gd:150-160 等效：新条目更早 → 重设）。"""
        idx = self._earliest_timeout_index()
        if idx < 0:
            self._cancel_timeout()
            return
        t_at = self.temporary_stacks[idx].timeout
        if (self._timeout_handle is not None and self._timeout_at is not None
                and t_at >= self._timeout_at):
            return  # 现有计划不晚于新条目
        self._cancel_timeout()
        delay = max(0.0, t_at - self.ctx.loop.now)
        self._timeout_at = t_at

        def on_timeout() -> None:
            self._timeout_handle = None
            self._timeout_at = None
            self._handle_timeout()

        self._timeout_handle = self.ctx.register(delay, on_timeout)

    def _handle_timeout(self) -> None:
        """onTimeout（Buff.gd:296-317 直译：处理最早 timeout 条目后重排）。"""
        while self.temporary_stacks:
            idx = self._earliest_timeout_index()
            if idx < 0:
                break
            ts = self.temporary_stacks[idx]
            if ts.timeout > self.ctx.loop.now + 1e-9:
                break
            self.temporary_stacks.pop(idx)
            self.change_current_log_show_label(True, ts.amount, ts.item)
        if self.temporary_stacks:
            self._schedule_timeout()
        else:
            self._cancel_timeout()

    def combat_end(self) -> None:
        self._cancel_timeout()
        self.temporary_stacks.clear()
