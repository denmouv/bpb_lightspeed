"""sim.combat_timer —— 疲劳（CombatTimer.gd 直译；S5.144 M1 疲劳面）。

对照源码：Interface/CombatTimer/CombatTimer.gd（232 行）：
  - FATIGUE_TIME=17（4-5 行）；MAX_SPEED=3（倍速面=引擎 time_scale，模拟器无关）
  - start()（114-121）：fatigueStartTimer.start(FATIGUE_TIME-3=14)
    （Main.tscn：FatigueStartTimer one_shot timeout → startFatigue）
  - startFatigue（145-152）：counter=0 + fatigueTickTimer.start(3)
  - dealFatigueDamage（153-180）：
      fatigueCounter==0 → emit fatigue_start（首 tick 标志）
      combatTime<60 → counter += 1+floor(0.1*counter)；否则 += 1+floor(0.2*counter)
      （60s 换档 +20%/tick）
      setDamage(counter) → **先 OPPONENT 后 PLAYER** takeFatigueDamage()
      fatigueTickTimer.start(1)（此后每 1s）
  - combatEnd（98-113）：counter=0 + fatigueDamageSource.setDamage(0)
  - advanceTime（184-197）：时间加速物品推进疲劳启动（M2 面；v0 保留接口，
    timeAdvance 累计 + 提前调度）

触发时刻（t=0=activateItems）：t=14 startFatigue → t=17 首疲劳伤害 1 →
t=18,19,…；与 FATIGUE_TIME=17 对齐。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import GameContext

FATIGUE_TIME = 17.0
FATIGUE_START_AT = FATIGUE_TIME - 3.0  # 14s：startFatigue（对应 FATIGUE_TIME-3）
FATIGUE_FIRST_TICK = 3.0               # 首 tick 间隔
FATIGUE_TICK = 1.0                     # 此后每秒
FATIGUE_STEP_SLOW = 0.1                # combatTime<60
FATIGUE_STEP_FAST = 0.2                # combatTime>=60
FATIGUE_SWITCH_AT = 60.0
# S5.350 数值护栏：疲劳 counter 指数增长；在「双方互相打不死」僵局（如受方
# damage_resistance>=100 → 疲劳伤害乘 0）下会越过 float64 上界，后续
# take_damage 的 int→float 转换抛 OverflowError（S5.350 跑批现场）。封顶
# 在数值安全域：任何有效 HP 远小于此值 → 判定与未封顶一致；僵局仍由引擎
# max_events 截断处置（不在此静默结束战斗）。
FATIGUE_COUNTER_CAP = 10 ** 15


class CombatTimer:
    """疲劳调度（DES：绝对时刻事件，直译源码 Timer 链）。"""

    __slots__ = ("ctx", "fatigue_counter", "time_advance",
                 "_fatigue_start_handle", "_fatigue_tick_handle")

    def __init__(self, ctx: GameContext) -> None:
        self.ctx = ctx
        # 实例化即注册到 ctx（源码 CombatTimer 为 Main.tscn 常驻节点，
        # Game.combatTimer 在 prepareItems 前即存在——Pumpkin onPrepare
        # connectForCombat(Game.combatTimer,"fatigue_start") 依赖此序）
        ctx.combat_timer = self
        self.fatigue_counter = 0
        self.time_advance = 0.0
        self._fatigue_start_handle: int | None = None
        self._fatigue_tick_handle: int | None = None

    def start(self) -> None:
        """combatTimer.start（CombatTimer.gd:114-121）：t=+14 注册 startFatigue。"""
        self.fatigue_counter = 0
        self._fatigue_start_handle = self.ctx.register(
            FATIGUE_START_AT, self._on_fatigue_start)

    def _on_fatigue_start(self) -> None:
        self._fatigue_start_handle = None
        self.start_fatigue()

    def start_fatigue(self) -> None:
        """startFatigue（CombatTimer.gd:145-152）。"""
        self.fatigue_counter = 0
        self._fatigue_tick_handle = self.ctx.register(
            FATIGUE_FIRST_TICK, self._on_fatigue_tick)

    def _on_fatigue_tick(self) -> None:
        self._fatigue_tick_handle = None
        self.deal_fatigue_damage()

    def deal_fatigue_damage(self) -> None:
        """dealFatigueDamage（CombatTimer.gd:153-180 直译）。"""
        if self.fatigue_counter == 0:
            self.ctx.event_bus.emit_signal(self, "fatigue_start")

        now = self.ctx.loop.now
        if now < FATIGUE_SWITCH_AT:
            self.fatigue_counter += 1 + int(self.fatigue_counter * FATIGUE_STEP_SLOW)
        else:
            self.fatigue_counter += 1 + int(self.fatigue_counter * FATIGUE_STEP_FAST)
        if self.fatigue_counter > FATIGUE_COUNTER_CAP:
            self.fatigue_counter = FATIGUE_COUNTER_CAP

        self.ctx.fatigue_damage_source.set_damage(self.fatigue_counter)
        self.ctx.event_bus.emit_signal(self, "fatigue_damage_changed")

        # 源码顺序：先 OPPONENT 后 PLAYER（死亡判定时序敏感）
        self.ctx.opponent.take_fatigue_damage()
        self.ctx.player.take_fatigue_damage()

        if self.ctx.fight_ended:
            return
        self._fatigue_tick_handle = self.ctx.register(
            FATIGUE_TICK, self._on_fatigue_tick)

    def has_fatigue_started(self) -> bool:
        return self.fatigue_counter > 0

    def advance_time(self, amount: float) -> None:
        """advanceTime（CombatTimer.gd:184-197 的疲劳启动推进语义；M2 物品面
        时间加速用；仅在疲劳启动前有效——源码 Timer 重启语义同）。"""
        self.time_advance += amount
        if self.fatigue_counter > 0:
            return  # 疲劳已启动：源码 Timer 已停，无再推进目标
        if self._fatigue_start_handle is not None:
            self.ctx.loop.cancel(self._fatigue_start_handle)
            self._fatigue_start_handle = None
        remaining = FATIGUE_START_AT - amount  # 源码：timeLeft - time
        if remaining > 0:
            self._fatigue_start_handle = self.ctx.register(
                max(0.0, remaining), self._on_fatigue_start)
        else:
            self.start_fatigue()

    def combat_end(self) -> None:
        """combatEnd（CombatTimer.gd:98-113 逻辑面）。"""
        self.fatigue_counter = 0
        if self._fatigue_start_handle is not None:
            self.ctx.loop.cancel(self._fatigue_start_handle)
            self._fatigue_start_handle = None
        if self._fatigue_tick_handle is not None:
            self.ctx.loop.cancel(self._fatigue_tick_handle)
            self._fatigue_tick_handle = None
        self.ctx.fatigue_damage_source.set_damage(0)
