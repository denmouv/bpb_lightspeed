"""sim.character —— Character 战斗面直译（S5.144 M1；Core/Character.gd）。

对照源码行号（vanilla `825/work/decrypted_src_vanilla_1.1.10/` 实测）：
  19-44 Stat 枚举 / 49-109 字段面 / 294-322 prepare（RNG reset+段位 bias）/
  328-336 combatStart（tickTimer 1s / autoRage 5s）/ 338-347 combatEnd /
  349-399 cleanse（商店面，v0 不跑商店仅保留骨架）/ 401-415 onTick
  （再生/毒隔 tick 交替）/ 482-487 dealDamage（攻方=applyVampirism 方）/
  495-657 takeDamage（一次命中全序）/ 711-739 applySpikes/applyVampirism /
  741-773 heal（含不可治疗反噬）/ 796-851 stamina 面（use/drain/gain/
  clamp/fill）/ 999-1002 death / 1031-1038 _physics_process（耐力积分；
  DES 化见 advance_stamina_to）/ 1039-1058 invulnerable /
  1073-1099 stun/endStun/isStunned / 1124-1332 buff 网关 /
  1392-1411 critResisted/stunResisted / 1553-1604 battle rage/疲劳面。

表现面（动画/粒子/声音/label/healthbar HUD/snapshot 记录面）全部裁剪——
它们不参与胜负、不承载机制状态（视觉 rng 消费不保留：模拟器自持 rng 流）。
信号面保留 EventBus.emit（M2 物品钩子连接点；v0 无订阅者则零开销）。
"""

# ruff: noqa: PLR0912, PLR0913, PLR0915  （直译 Character.gd 长函数/签名，保源码结构对应）

from __future__ import annotations

import math
from enum import IntEnum
from typing import Any

from .balanced import BalancedRng
from .buff import Buff
from .context import GameContext
from .damage import DamageResult, DamageSource
from .events import EventType
from .gdmath import gd_int, gd_round
from .item import ItemBase

# Character.gd:46-47
AUTO_RAGE_DELAY = 5.0
AUTO_RAGE_DUR = 4.0

# Character.ID / Stat（Character.gd:14-44）
PLAYER_ID = 0
OPPONENT_ID = 1


class Stat(IntEnum):
    """``Character.gd:19-44 enum Stat`` 逐项直译（数值冻结，勿改）。

    22 项，顺序即数值：快照面（``CombatStatLogger.characterStatHistories``）
    按本枚举建史（``onPrepare`` 遍历 ``Character.Stat``）。
    """

    Health = 0
    MaxHealth = 1
    Stamina = 2
    MaxStamina = 3
    Invulnerable = 4
    Stunned = 5
    BattleRage = 6
    ReflectStacks = 7
    DebuffResistStacks = 8
    CritStacks = 9
    DodgeStacks = 10
    CritResistStacks = 11
    CritResistance = 12
    StunResistance = 13
    HealEfficiency = 14
    DamageResistance = 15
    MeleeDmgFactor = 16
    RangedDmgFactor = 17
    EffectDmgFactor = 18
    Unhealing = 19
    StaminaRegen = 20
    MaxHealthGain = 21

STAMINA_RESULT_SUFFICIENT = 0
STAMINA_RESULT_INSUFFICIENT = 1


def _signal_name_for(buff_type: int) -> str:
    """Buff 信号名：character_<type名小写>_changed（Character.gd:131-133 等价）。"""
    try:
        name = EventType(buff_type).name.lower()
    except ValueError:
        name = str(buff_type)
    return f"character_{name}_changed"


class Character:
    """单方角色（Player/Opponent 通用；ctx.player/ctx.opponent 挂两侧）。"""

    # ------------------------------------------------------------------ 字段面
    def __init__(self, ctx: GameContext, player_id: int, max_health: float = 30.0,
                 base_max_stamina: float = 5.0, base_stamina_regen: float = 1.0,
                 class_name: str = "Reaper") -> None:
        self.ctx = ctx
        self.player_id = player_id
        self.character_class = class_name
        self.opponent: Character | None = None
        self.items: list[ItemBase] = []

        self.is_dead = False
        self.buffs: dict[int, Buff] = {}
        self.max_health = float(max_health)
        self.cur_health = float(max_health)
        self.temporary_max_health = 0.0
        self.temporary_max_health_gain = 1.0
        self.base_max_stamina = float(base_max_stamina)
        self.max_stamina = float(base_max_stamina)
        self.cur_stamina = float(base_max_stamina)
        self.temporary_max_stamina = 0.0
        self.base_stamina_regen = float(base_stamina_regen)
        self.stamina_regen = float(base_stamina_regen)
        self.allow_stamina_overflow = False
        self.stunned_duration = 0.0
        self.invulnerable = False
        self.invulnerability_item = None
        # Character.gd:106：耀眼之光激活态（Lightsaber 充能循环门控）
        self.blinding_light_active = False
        self.unhealing_amount = 0.0
        self.healing_efficiency = 1.0
        self.damage_resistance = 0.0
        self.damage_reduction = 0
        self.dodge_stacks = 0
        self.crit_resistance = 0.0
        self.crit_resist_stacks = 0
        self.stun_resistance = 0.0
        self.debuff_resist_stacks = 0
        self.debuff_reflect_stacks = 0
        self.buff_protect_stacks = 0
        self.crit_tokens = 0
        self.battle_rage_bonus_dur = 0.0
        self.bonus_fatigue_damage = 0
        self.melee_spikes_limit = 1.0
        self.ranged_spikes_limit = 0.0
        self.effect_spikes_limit = 0.0
        self.melee_vampirism_limit = 1.0
        self.ranged_vampirism_limit = 0.0
        self.empower_damage = 1.0
        self.typed_damage_factors: dict[int, float] = {}

        # 每 Character 4 个 BalancedRng（Character.gd:94-97）
        self.accuracy_rng = BalancedRng(ctx.rng)
        self.crit_rng = BalancedRng(ctx.rng)
        self.crit_resistance_rng = BalancedRng(ctx.rng)
        self.stun_resistance_rng = BalancedRng(ctx.rng)

        # Character._ready（Character.gd:146-152 直译；counter 节点=表现剪）
        self.spike_damage_source = (
            DamageSource().init(self, DamageSource.Type["Spikes"], 1))
        self.spike_damage_source.flags = (
            DamageSource.chip_damage_flags + DamageSource.Flags["CanCrit"])
        self.poison_damage_source = (
            DamageSource().init(self, DamageSource.Type["Poison"], 1))
        self.poison_damage_source.flags = (
            DamageSource.chip_damage_flags + DamageSource.Flags["CanCrit"])

        for buff_type in range(EventType.Block, EventType.Cold + 1):
            self.buffs[buff_type] = Buff(ctx, buff_type, self,
                                         _signal_name_for(buff_type))
        for t in DamageSource.Type.values():
            self.typed_damage_factors[t] = 0.0

        # DES 句柄面（原 Timer 面）
        self._tick_handle: int | None = None
        self._auto_rage_handle: int | None = None
        self._rage_end_handle: int | None = None
        self._rage_active = False
        self._invul_end_handle: int | None = None
        self._stun_end_handle: int | None = None
        self._stamina_last_t = 0.0
        self.tick_counter = 0
        self.auto_rage_item: ItemBase | None = None
        self._combat_active = False

    # ================================================================== 准备面
    def prepare(self) -> None:
        """prepare（Character.gd:294-322 直译；CustomRules health multiplier=100
        → bonusHealth=0，训练语境无自定义规则）。"""
        self.stamina_regen = self.base_stamina_regen
        self.accuracy_rng.reset()
        self.crit_rng.reset()
        self.crit_resistance_rng.reset()
        self.stun_resistance_rng.reset()

        if self.ctx.below_master:
            if self.player_id == PLAYER_ID:
                self.accuracy_rng.set_bias(-0.2)
                self.crit_rng.set_bias(-0.2)
            else:
                self.accuracy_rng.set_bias(0.2)
                self.crit_rng.set_bias(0.2)

        self.auto_rage_item = None
        has_battle_rage_starter = False
        for item in self.items:
            if item.has_tag("BattleRage"):
                has_battle_rage_starter = True
                break
        if not has_battle_rage_starter:
            battle_rage_items = []
            for item in self.get_items_and_gems():
                if item.is_battle_rage_item():
                    battle_rage_items.append(item)
            if battle_rage_items:
                self.auto_rage_item = self.ctx.rng.pick_random_element(
                    battle_rage_items)

    def combat_start(self) -> None:
        """combatStart（Character.gd:328-336 直译；tickTimer 1s 循环注册）。"""
        self.stunned_duration = 0.0
        self.tick_counter = 0
        self._stamina_last_t = self.ctx.loop.now
        self._combat_active = True
        self._tick_handle = self.ctx.register(1.0, self._on_tick_event)
        if self.auto_rage_item is not None:
            self._auto_rage_handle = self.ctx.register(
                AUTO_RAGE_DELAY, self.start_auto_rage)

    def _on_tick_event(self) -> None:
        """TickTimer.timeout → onTick（每 1s，Character.tscn wait_time 默认 1）。"""
        if self.ctx.fight_ended or not self._combat_active:
            return
        self.on_tick()
        self._tick_handle = self.ctx.register(1.0, self._on_tick_event)

    def on_tick(self) -> None:
        """onTick（Character.gd:401-414：tickCounter 偶=再生 heal，奇=毒自伤）。"""
        if self.tick_counter % 2 == 0:
            regen = self.get_regeneration()
            if regen > 0:
                self.heal(regen, EventType.Regeneration)
        else:
            poison = self.get_poison()
            if poison > 0:
                self.poison_damage_source.set_damage(poison)
                self.take_damage(self.poison_damage_source)
        self.tick_counter += 1

    def combat_end(self) -> None:
        """combatEnd（Character.gd:338-347：停全部 Timer 面）。"""
        self._combat_active = False
        for handle in (self._tick_handle, self._auto_rage_handle,
                       self._rage_end_handle, self._invul_end_handle,
                       self._stun_end_handle):
            if handle is not None:
                self.ctx.loop.cancel(handle)
        self._tick_handle = self._auto_rage_handle = None
        self._rage_end_handle = self._invul_end_handle = None
        self._stun_end_handle = None
        self._rage_active = False
        for buff in self.buffs.values():
            buff.combat_end()

    # ============================================================== 耐力积分面
    def advance_stamina_to(self, now: float) -> None:
        """Character._physics_process 耐力积分（Character.gd:1031-1038）DES 化：
        事件间隙一次性积分（stun 期间耐力照常回复——源码无条件 addStamina）。"""
        if self._stamina_last_t < now:
            dt = now - self._stamina_last_t
            self._stamina_last_t = now
            if self._combat_active and dt > 0:
                self.add_stamina(self.get_stamina_regeneration() * dt)

    # ================================================================ 战斗面
    def deal_damage(self, damage_source: DamageSource,
                    trigger_event=None) -> DamageResult:
        """dealDamage（Character.gd:482-487）：打向 opponent + 攻方自吸血。"""
        res = self.opponent.take_damage(damage_source, trigger_event)
        self.apply_vampirism(res)
        return res

    def take_damage(self, damage_source: DamageSource,
                    trigger_event=None) -> DamageResult:
        """takeDamage（Character.gd:495-657 全序直译）。"""

        damage_res = DamageResult()
        damage_source = DamageSource().from_damage_source(damage_source)
        damage_res.damage_source = damage_source
        damage_res.reset()

        if self.is_dead:
            return damage_res

        item = None
        if isinstance(damage_source.origin, ItemBase):
            item = damage_source.origin

        attack_effect_count = 1
        if item is not None:
            attack_effect_count += item.roll_double_attack_effect()

        # --- 命中判定（Character.gd:522-531）
        if damage_source.can_miss():
            accuracy = damage_source.accuracy
            damage_res.hit = self.accuracy_rng.roll_percent(accuracy)
            if damage_res.hit and self.dodge_stacks > 0:
                self.change_dodge_stacks(-1)
                damage_res.hit = False
        else:
            damage_res.hit = True

        # --- preDealDamage_early（Character.gd:533-538）
        if item is not None and damage_source.is_attack():
            item.pre_deal_damage_early(damage_res)
            if item.has_pre_deal_damage_early_effect:
                for _ in range(attack_effect_count):
                    item.on_pre_deal_damage_early(damage_res)

        if damage_res.hit:
            # --- 伤害滚动 + 疲劳加成 + 暴击（Character.gd:539-567；
            # 令牌消耗按 1.1.10 语义：随机暴击 → 己方物品令牌 → 角色令牌
            # 三支 elif 链，末支只认攻击或效果来源）
            damage_res.damage += self._rand_damage(damage_source)

            if damage_source.has_type(DamageSource.Type["Fatigue"]):
                damage_res.damage += self.bonus_fatigue_damage

            if damage_source.can_crit():
                critical = False
                crit_chance_percent = damage_source.get_crit_chance_percent()
                if crit_chance_percent > 0 and self.crit_rng.roll_percent(
                        crit_chance_percent):
                    critical = True
                elif item is not None and item.get_crit_tokens() > 0:
                    item.use_crit_token()
                    critical = True
                elif (self.opponent.get_crit_tokens() > 0
                        and damage_source.is_attack_or_effect()):
                    self.opponent.use_crit_token()
                    critical = True

                if critical:
                    if self.crit_resisted():
                        pass  # spawnBuffLabel(CriticalResisted) 表现剪
                    elif item is not None:
                        damage_res.make_critical(item.get_crit_severity())
                    else:
                        damage_res.make_critical()  # 无 Item origin → BASE 2.0

            # --- 伤害抗性（Character.gd:570-581）
            active_dmg_resi = max(-10.0, min(1.0, self.damage_resistance / 100))
            damage_res.damage = gd_round(
                damage_res.damage * (1.0 - active_dmg_resi))

            if damage_source.is_attack():
                damage_res.damage -= self.damage_reduction

            if self.invulnerable:
                damage_res.damage = 0

            # --- 受方被动钩子（Character.gd:584）
            self.ctx.event_bus.emit_signal(self, "pre_take_damage",
                                           [damage_res])

            damage_res.damage -= damage_res.damage_reduction
            damage_res.damage = max(0, damage_res.damage)

            # --- preDealDamage_late（Character.gd:593-598）
            if item is not None and damage_source.is_attack():
                item.pre_deal_damage_late(damage_res)
                if item.has_pre_deal_damage_late_effect:
                    for _ in range(attack_effect_count):
                        item.on_pre_deal_damage_late(damage_res)

            self.ctx.event_bus.emit_signal(self, "pre_take_damage_late",
                                           [damage_res])
            damage_res.health_damage = damage_res.damage

            # --- block 减伤（Character.gd:604-612）
            if damage_source.can_be_blocked():
                cur_block = self.get_block()
                if damage_res.damage > cur_block:
                    damage_res.health_damage -= cur_block
                    self.lose_block(cur_block)
                else:
                    self.lose_block(damage_res.damage)
                    damage_res.health_damage = 0

            self.cur_health -= damage_res.health_damage
            # spawnLabel 表现剪（命中/暴击/疲劳/毒/尖刺分类 label）
        else:
            # 未命中（源码 spawnLabel(MissedAttack) 表现剪）
            pass

        # --- 事件面（Character.gd:633-653：hit/miss 之外统一执行）---
        # 注：chip 源（毒/尖刺/疲劳，无 Item origin）flags 无 CanMiss → 永不
        # 走 miss；miss 仅发生于 item 攻击 → createEvent_Attack 判 MissedAttack
        if item is not None:
            event = self.ctx.combat_log.create_event_attack(
                damage_res, trigger_event)
            item.dealt_damage(damage_res)
        else:
            event = self.ctx.combat_log.create_event_damage(
                damage_res, self.opponent.player_id, trigger_event)

        damage_res.event = event
        self.ctx.event_bus.emit_event(self, "character_attacked", event,
                                      [damage_res])
        self.ctx.event_bus.emit_signal(self, "character_damaged",
                                       [damage_res.health_damage,
                                        damage_res.event])

        if (item is not None and damage_source.is_attack()
                and item.has_dealt_damage_effect):
            for _ in range(attack_effect_count):
                item.on_dealt_damage(damage_res)

        if self.cur_health <= 0:
            self.death()

        self.apply_spikes(damage_res)
        return damage_res

    def _rand_damage(self, damage_source: DamageSource) -> int:
        """DamageSource.randDamage()（DamageSource.gd:153-163）：
        origin=Item → item 侧（damageRangeRng 补偿器 + min/max/critChance 同步）；
        非 Item → 直接 randi_range。"""

        if isinstance(damage_source.origin, ItemBase):
            item = damage_source.origin
            damage_source.crit_chance_percent = item.get_crit_chance_percent()
            if damage_source.is_attack():
                damage_source.set_damage(item.get_min_damage(damage_source),
                                         item.get_max_damage(damage_source))
            return item.damage_range_rng.rand_int_range(
                damage_source.min_damage, damage_source.max_damage)
        return self.ctx.rng.gen.randi_range(damage_source.min_damage,
                                            damage_source.max_damage)

    # ---------------------------------------------------------------- 尖刺/吸血
    def apply_spikes(self, damage_res: DamageResult) -> None:
        """applySpikes（Character.gd:711-727）：受方尖刺反伤（限额按类型）。"""
        if self.get_spikes() > 0 and damage_res.can_trigger_spikes():
            if damage_res.damage_source.has_type(DamageSource.Type["Ranged"]):
                spikes_limit = self.ranged_spikes_limit
            else:
                spikes_limit = self.melee_spikes_limit

            if damage_res.damage_source.has_type(DamageSource.Type["Effect"]):
                spikes_limit = max(self.effect_spikes_limit, spikes_limit)

            spike_dam = min(self.get_spikes(),
                            gd_round(damage_res.damage * spikes_limit))
            if spike_dam > 0:
                self.spike_damage_source.set_damage(spike_dam)
                self.opponent.take_damage(self.spike_damage_source,
                                          damage_res.event)

    def apply_vampirism(self, damage_res: DamageResult) -> None:
        """applyVampirism（Character.gd:728-739）：攻方吸血（限额按类型）。"""
        if self.get_vampirism() > 0 and damage_res.can_trigger_vampirism():
            if damage_res.damage_source.has_type(DamageSource.Type["Ranged"]):
                vamp_limit = self.ranged_vampirism_limit
            else:
                vamp_limit = self.melee_vampirism_limit

            heal_amount = min(self.get_vampirism(),
                              gd_round(damage_res.damage * vamp_limit))
            if heal_amount > 0:
                self.heal(heal_amount, EventType.Vampirism, damage_res.event)

    # ---------------------------------------------------------------- 治疗
    def lose_health(self, amount, item=None, trigger_event=None):
        """loseHealth（Character.gd:856-879）：直接扣血（healthToBlock 等面），
        item 非空 → LoseHealth 事件 + character_damaged 信号（amount 负值），
        归零走 death。"""
        self.cur_health -= amount
        event = None
        if item is not None:
            event = self.ctx.combat_log.create_event_lose_health(
                -amount, self.player_id, item, trigger_event)
            self.ctx.event_bus.emit_event(self, "character_damaged", event,
                                          [-amount, event])
        if self.cur_health <= 0:
            self.death()
        return event

    def heal(self, amount, origin=None, trigger_event=None):
        """heal（Character.gd:741-774）：效率乘算 + round + 上限 clamp + 事件 +
        物品 metrics（heal/overheal）+ 不可治疗（unhealing）反噬
        （Game.unhealingDamageSource 打向 opponent）。

        metrics 口径（vanilla `Character.gd:752-763` 逐行对应）：
        - `Heal` 累加值＝**效率乘算 + round 之后的治疗量 `amount`**（**含溢出部分**、
          **未经 maxHealth 截断**——截断只作用于 `curHealth`）；
        - `Overheal` ＝ `max(0, amount - (getMaxHealth()-curHealth))`（同一 `amount`
          与同一缺口的差，可能为小数：curHealth 是浮点）；
        - 只有 `origin` 是 **Item** 时才写物品 metrics（`origin.addMetric`）；
          非 Item（再生/吸血的 `EventType` 整数值）在 vanilla 走
          `CombatLog.snapshotMetric`（角色级 `CombatStatLogger` 内存时间轴，
          表现层、零落盘），sim 已裁剪该面 ⇒ **不写任何物品 metrics**，该量在事件流
          里以 `type:` 前缀 origin 出现在环境面（见 `sim/sandbag.py` ⑥⑧）。
        """
        amount *= self.get_healing_efficiency()
        amount = gd_round(amount)

        missing_health = self.get_max_health() - self.cur_health
        overheal = max(0, amount - missing_health)
        self.cur_health += amount
        self.cur_health = min(self.cur_health, self.get_max_health())

        event = self.ctx.combat_log.create_event_heal(
            amount, self.player_id, origin, trigger_event)
        # Character.gd:757-760（`if origin:` → `origin is Item` 分支）
        if isinstance(origin, ItemBase):
            origin.add_metric("heal", amount)
            origin.add_metric("overheal", overheal)
        self.ctx.event_bus.emit_event(self, "character_healed", event,
                                      [event.get_param("amount"), event])
        if overheal > 0:
            self.ctx.event_bus.emit_signal(self, "character_overhealed",
                                           [overheal, event])

        if self.get_unhealing() > 0:
            unhealing = math.ceil(amount * self.get_unhealing() * (
                1 + self.typed_damage_factors[DamageSource.Type["Unhealing"]]))
            if unhealing > 0:
                self.ctx.unhealing_damage_source.set_damage(unhealing)
                self.opponent.take_damage(self.ctx.unhealing_damage_source,
                                          event)
        return event

    # ---------------------------------------------------------------- 复活
    def reincarnate(self, heal_amount: float, is_heal: bool, item,
                    trigger_event=None):
        """reincarnate（Character.gd:781-791 直译）。

        语义：setCurrentHealth(0) → healAmount=min(getMaxHealth(),healAmount)
        → setCurrentHealth(healAmount) → createEvent_Reincarnate（EventType
        .Reincarnate=23，param health）→ item.addMetric(Heal,healAmount)
        → emitEvent "reincarnated"。

        - **is_heal 为死参**（函数体内未使用；两个调用方均传 false）——保留
          形参仅为签名对应；
        - **无 isDead 复位**（death() 已置 is_dead 时调用本函数不回滚该位）；
        - 正确性依赖 **character_damaged 早于 death()** 的信号窗口
          （takeDamage 638/648、loseHealth 854-868）：处理器内调用本函数
          抬血后 `if curHealth<=0: death()` 不成立 → 战斗继续。
        """
        del is_heal  # 死参（Character.gd:781 形参在函数体内未使用）
        self.set_current_health(0)
        heal_amount = min(self.get_max_health(), heal_amount)
        self.set_current_health(heal_amount)
        event = self.ctx.combat_log.create_event_reincarnate(
            item, heal_amount, trigger_event)
        item.add_metric("heal", heal_amount)
        self.ctx.event_bus.emit_event(self, "reincarnated", event, [event])
        return event

    # ---------------------------------------------------------------- 耐力面
    def get_max_stamina(self) -> float:
        return self.max_stamina + self.temporary_max_stamina

    def gain_stamina(self, amount: float, item=None, trigger_event=None) -> None:
        """gainStamina（Character.gd:796-810）：item 非空时事件+提示。"""
        self.cur_stamina += amount
        if not self.allow_stamina_overflow:
            self.clamp_stamina()
        if item is not None:
            event = self.ctx.combat_log.create_event_stamina(
                amount, item, self.player_id, trigger_event)
            self.ctx.event_bus.log_event(event)
            item.stamina_changed(amount, 0)  # StackChangeType.Added_Player

    def get_current_stamina(self) -> float:
        """getCurrentStamina（Character.gd:930-931）：当前耐力值。"""
        return self.cur_stamina

    def add_stamina(self, amount: float) -> None:
        self.cur_stamina += amount
        self.clamp_stamina()

    def clamp_stamina(self) -> None:
        self.cur_stamina = max(0.0, min(self.cur_stamina, self.get_max_stamina()))

    def fill_up_stamina(self) -> None:
        self.add_stamina(self.max_stamina)

    def use_stamina(self, amount: float) -> int:
        """useStamina（Character.gd:827-842）：StaminaResult.Sufficient/Insufficient。"""
        self.allow_stamina_overflow = True
        self.ctx.event_bus.emit_signal(self, "character_pre_use_stamina",
                                       [amount])
        self.allow_stamina_overflow = False

        if self.cur_stamina >= amount:
            self.cur_stamina = max(self.cur_stamina - amount, 0.0)
            self.clamp_stamina()
            self.ctx.event_bus.emit_signal(self, "character_used_stamina",
                                           [amount])
            return STAMINA_RESULT_SUFFICIENT
        self.clamp_stamina()
        return STAMINA_RESULT_INSUFFICIENT

    def drain_stamina(self, amount: float, item, trigger_event=None):
        """drainStamina（Character.gd:844-851）。"""
        drained = min(self.cur_stamina, amount)
        self.cur_stamina -= drained
        event = self.ctx.combat_log.create_event_drain_stamina(
            drained, item, self.player_id, trigger_event)
        self.ctx.event_bus.log_event(event)
        item.stamina_changed(drained, 3)  # StackChangeType.Removed_Opponent
        return event

    # ---------------------------------------------------------------- 死亡
    def death(self) -> None:
        """death（Character.gd:999-1002）：emit character_died → 终局。"""
        self.is_dead = True
        self.ctx.end_combat()

    # ---------------------------------------------------------------- 晕眩
    def stun(self, duration: float, item=None, trigger_event=None) -> None:
        """stun（Character.gd:1073-1090）：stunResisted 判定 → max 语义 +
        晕眩结束事件注册（原 Timer/帧积分；DES 化）+ cd 冻结重排。"""
        if self.stun_resisted():
            event = self.ctx.combat_log.create_event_stun_resist(
                item, self.player_id, trigger_event)
            self.ctx.event_bus.log_event(event)
            return
        self.stunned_duration = max(self.stunned_duration, duration)
        event = self.ctx.combat_log.create_event_stun(
            item, duration, self.player_id, trigger_event)
        self.ctx.event_bus.emit_event(self, "character_stunned", event,
                                      [event])
        # 重排：stun 延长（更晚 end）则替换；更短则原样
        end_at = self.ctx.loop.now + duration
        if self._stun_end_handle is not None:
            self.ctx.loop.cancel(self._stun_end_handle)
            self._stun_end_handle = None

        def _on_stun_end() -> None:
            self._stun_end_handle = None
            self.end_stun()

        self._stun_end_handle = self.ctx.register(end_at - self.ctx.loop.now,
                                                  _on_stun_end)
        # 晕眩冻结：冷却流逝基线拨到当前 + 物品到期重排（冻结）
        self.ctx.freeze_items_cd(self)
        self.ctx.speed_dirty(self)

    def end_stun(self) -> None:
        self.stunned_duration = 0.0
        if self._stun_end_handle is not None:
            self.ctx.loop.cancel(self._stun_end_handle)
            self._stun_end_handle = None
        # 解冻：划走晕眩窗（其内冷却未流逝）后重排续跑
        self.ctx.freeze_items_cd(self)
        self.ctx.speed_dirty(self)

    def is_stunned(self) -> bool:
        return self.stunned_duration > 0

    def is_vulnerable(self) -> bool:
        """isVulnerable（Character.gd:657-658）：not isInvulnerable。"""
        return not self.invulnerable

    # ------------------------------------------------------------ 无敌/暴击面
    def make_invulnerable(self, invu_dur: float, item=None,
                          trigger_event=None) -> None:
        """makeInvulnerable（Character.gd:1039-1052）：timer 延长语义 DES 化。"""
        if not self.invulnerable:
            self.invulnerability_item = item
            self.invulnerable = True
            self._schedule_invul_end(invu_dur)
        else:
            # Util.changeTimer(timer, dur) = start(remaining + dur)
            if self._invul_end_handle is not None:
                self.ctx.loop.cancel(self._invul_end_handle)
                self._invul_end_handle = None
            self._schedule_invul_end(invu_dur)
        event = self.ctx.combat_log.create_event_invulnerable_start(
            item, invu_dur, self.player_id, trigger_event)
        self.ctx.event_bus.emit_event(self, "character_invulnerable_start",
                                      event, [event])

    def _schedule_invul_end(self, dur: float) -> None:
        def _on_invul_end() -> None:
            self._invul_end_handle = None
            self.invulnerability_ended()

        self._invul_end_handle = self.ctx.register(dur, _on_invul_end)

    def invulnerability_ended(self) -> None:
        self.invulnerable = False
        event = self.ctx.combat_log.create_event_invulnerable_end(
            self.invulnerability_item, self.player_id)
        self.ctx.event_bus.emit_event(self, "character_invulnerable_end",
                                      event, [event])

    # ------------------------------------------------------------ 耀眼之光面
    def start_blinding_light(self) -> None:
        """startBlindingLight（Character.gd:1604-1605）。"""
        self.blinding_light_active = True

    def end_blinding_light(self, event=None) -> None:
        """endBlindingLight（Character.gd:1607-1608）：置 false +
        emit blinding_light_ended（Lightsaber onBlindingLightEnded 复检再生）。"""
        self.blinding_light_active = False
        self.ctx.event_bus.emit_signal(self, "blinding_light_ended", [event])

    def crit_resisted(self) -> bool:
        """critResisted（Character.gd:1392-1400）。"""
        resisted = self.crit_resistance_rng.roll_percent(self.crit_resistance)
        if not resisted and self.crit_resist_stacks > 0:
            self.crit_resist_stacks -= 1
            return True
        return resisted

    def gain_crit_resist_stacks(self, num: int) -> None:
        """gainCritResistStacks（Character.gd:1401-1403）：形参 `num:int`
        ⇒ 实参浮点向零截断**后才**入 int 字段（S5.650）。"""
        self.crit_resist_stacks += gd_int(num)

    def stun_resisted(self) -> bool:
        return self.stun_resistance_rng.roll_percent(self.stun_resistance)

    def get_crit_tokens(self) -> int:
        return self.crit_tokens

    def gain_crit_tokens(self, amount) -> None:
        """gainCritTokens（Character.gd:1437-1439）：形参未标类型、
        `critTokens:int` 字段 ⇒ 和向零截断（S5.650）。"""
        self.crit_tokens = gd_int(self.crit_tokens + amount)

    def use_crit_token(self) -> None:
        self.crit_tokens -= 1

    # ---------------------------------------------------------------- buff 网关
    def get_stacks(self, buff_type: int) -> int:
        return self.buffs[buff_type].get_stacks()

    def get_buff_stacks(self) -> int:
        """getBuffStacks（Character.gd:1127-1131）：buff 层和（Lucky..Heat）。"""
        return sum(self.get_stacks(t)
                   for t in range(EventType.Lucky, EventType.Heat + 1))

    def get_debuff_stacks(self) -> int:
        """getDebuffStacks（Character.gd:1133-1137）：debuff 层和
        （Poison/Blind/Cold）。"""
        return sum(self.get_stacks(t)
                   for t in range(EventType.Poison, EventType.Cold + 1))

    def count_socketed_gems(self) -> int:
        """Inventory.countSocketedGems（Inventory.gd:1053-1058）：棋盘条目
        socket 内宝石数（Piggy of Riches/Shaman Mask 消费）。"""
        return sum(len(item.socket_gems) for item in self.items)

    def set_stacks(self, buff_type: int, amount: int) -> None:
        self.buffs[buff_type].set_stacks(amount)

    def set_stacks_logged(self, buff_type: int, amount: int, item=None,
                          trigger_event=None) -> None:
        cur = self.get_stacks(buff_type)
        if amount < cur:
            self.lose_stacks(buff_type, cur - amount, item, trigger_event)
        elif amount > cur:
            self.gain_stacks(buff_type, amount - cur, item, trigger_event)

    def gain_stacks(self, buff_type: int, amount: int, item=None,
                    trigger_event=None, reflect: bool = False):
        return self.buffs[buff_type].gain_stacks(amount, item, trigger_event,
                                                 reflect)

    def gain_stacks_temporary(self, buff_type: int, amount: int,
                              duration: float, item=None, trigger_event=None,
                              reflect: bool = False):
        return self.buffs[buff_type].gain_temporary(amount, duration, item,
                                                    trigger_event, reflect)

    def lose_stacks(self, buff_type: int, amount: int, item=None,
                    trigger_event=None):
        return self.buffs[buff_type].lose_stacks(amount, item, trigger_event)

    def use_stacks(self, buff_type: int, amount: int, item=None,
                   trigger_event=None):
        return self.buffs[buff_type].lose_stacks(amount, item, trigger_event,
                                                 True)

    def change_resist_chance(self, buff_type: int, chance: float) -> None:
        self.buffs[buff_type].change_resist_chance(chance)

    def change_debuff_resist_chances(self, chance: float) -> None:
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.change_resist_chance(debuff, chance)

    def change_buff_nullify_chances(self, chance: float) -> None:
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.change_resist_chance(buff, chance)

    def change_debuff_protection_chance(self, chance: float) -> None:
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.buffs[debuff].change_cleanse_protection_chance(chance)

    def change_protection_chance(self, buff_type: int, chance: float) -> None:
        self.buffs[buff_type].change_cleanse_protection_chance(chance)

    def change_buff_protection_chance(self, chance: float) -> None:
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.buffs[buff].change_cleanse_protection_chance(chance)

    def change_debuff_resist_stacks(self, amount: int) -> None:
        """changeDebuffResistStacks（Character.gd:1459-1461）：形参未标类型、
        int 字段 ⇒ 和向零截断（S5.650）。"""
        self.debuff_resist_stacks = gd_int(self.debuff_resist_stacks + amount)

    def change_debuff_reflect_stacks(self, amount: int) -> None:
        """changeDebuffReflectStacks（Character.gd:1463-1465）：同上（S5.650）。"""
        self.debuff_reflect_stacks = gd_int(self.debuff_reflect_stacks + amount)

    def change_buff_protect_stacks(self, amount: int) -> None:
        """changeBuffProtectStacks（Character.gd:1467-1468）：同上（S5.650）。"""
        self.buff_protect_stacks = gd_int(self.buff_protect_stacks + amount)

    def change_reflect_chance(self, debuff: int, amount: float) -> None:
        self.buffs[debuff].change_reflect_chance(amount)

    def change_all_debuffs_reflect_chance(self, amount: float) -> None:
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.change_reflect_chance(debuff, amount)

    # ------------------------------------------------------- stack 类型便捷族
    def get_block(self) -> int:
        return self.get_stacks(EventType.Block)

    def set_block(self, amount: int) -> None:
        # 源码 bug 直译保留：setBlock 误写 Spikes（Character.gd:1184-1186）
        self.set_stacks(EventType.Spikes, amount)

    def gain_block(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Block, amount, item, trigger_event)

    def lose_block(self, amount, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Block, amount, item, trigger_event)

    def get_spikes(self) -> int:
        return self.get_stacks(EventType.Spikes)

    def set_spikes(self, amount: int) -> None:
        self.set_stacks(EventType.Spikes, amount)

    def gain_spikes(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Spikes, amount, item, trigger_event)

    def lose_spikes(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Spikes, amount, item, trigger_event)

    def get_vampirism(self) -> int:
        return self.get_stacks(EventType.Vampirism)

    def set_vampirism(self, amount: int) -> None:
        self.set_stacks(EventType.Vampirism, amount)

    def gain_vampirism(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Vampirism, amount, item,
                                trigger_event)

    def lose_vampirism(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Vampirism, amount, item,
                                trigger_event)

    def get_poison(self) -> int:
        return self.get_stacks(EventType.Poison)

    def set_poison(self, amount: int) -> None:
        self.set_stacks(EventType.Poison, amount)

    def gain_poison(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Poison, amount, item, trigger_event)

    def lose_poison(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Poison, amount, item, trigger_event)

    def get_regeneration(self) -> int:
        return self.get_stacks(EventType.Regeneration)

    def set_regeneration(self, amount: int) -> None:
        self.set_stacks(EventType.Regeneration, amount)

    def gain_regeneration(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Regeneration, amount, item,
                                trigger_event)

    def lose_regeneration(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Regeneration, amount, item,
                                trigger_event)

    def get_lucky(self) -> int:
        return self.get_stacks(EventType.Lucky)

    def set_lucky(self, amount: int) -> None:
        self.set_stacks(EventType.Lucky, amount)

    def gain_lucky(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Lucky, amount, item, trigger_event)

    def lose_lucky(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Lucky, amount, item, trigger_event)

    def get_blind(self) -> int:
        return self.get_stacks(EventType.Blind)

    def set_blind(self, amount: int) -> None:
        self.set_stacks(EventType.Blind, amount)

    def gain_blind(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Blind, amount, item, trigger_event)

    def lose_blind(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Blind, amount, item, trigger_event)

    def get_heat(self) -> int:
        return self.get_stacks(EventType.Heat)

    def set_heat(self, amount: int) -> None:
        self.set_stacks(EventType.Heat, amount)

    def gain_heat(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Heat, amount, item, trigger_event)

    def lose_heat(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Heat, amount, item, trigger_event)

    def get_cold(self) -> int:
        return self.get_stacks(EventType.Cold)

    def set_cold(self, amount: int) -> None:
        self.set_stacks(EventType.Cold, amount)

    def gain_cold(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Cold, amount, item, trigger_event)

    def lose_cold(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Cold, amount, item, trigger_event)

    def get_mana(self) -> int:
        return self.get_stacks(EventType.Mana)

    def set_mana(self, amount: int) -> None:
        self.set_stacks(EventType.Mana, amount)

    def gain_mana(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Mana, amount, item, trigger_event)

    def use_mana(self, amount: int, item=None, trigger_event=None):
        return self.use_stacks(EventType.Mana, amount, item, trigger_event)

    def lose_mana(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Mana, amount, item, trigger_event)

    def get_empower(self) -> int:
        return self.get_stacks(EventType.Empower)

    def set_empower(self, amount: int) -> None:
        self.set_stacks(EventType.Empower, amount)

    def gain_empower(self, amount: int, item=None, trigger_event=None):
        return self.gain_stacks(EventType.Empower, amount, item,
                                trigger_event)

    def lose_empower(self, amount: int, item=None, trigger_event=None):
        return self.lose_stacks(EventType.Empower, amount, item,
                                trigger_event)

    def get_buff_damage_mod(self) -> float:
        """getBuffDamageMod（Character.gd:1352-1353）。"""
        return self.get_empower() * self.empower_damage

    def get_buff_accuracy_mod(self) -> float:
        """getBuffAccuracyMod（Character.gd:1354-1355）：(Lucky-Blind)*5。"""
        return (self.get_lucky() - self.get_blind()) * 5

    # ------------------------------------------------------------ 数值修改面
    def change_damage_resistance(self, amount: float, item=None,
                                 duration=None, trigger_event=None) -> None:
        """changeDamageResistance（Character.gd:1371-1379）。

        源码序：加抗性 → `snapshotCharacterStat`（sim 未实现快照面）
        → **仅 `item != null` 时**产 `DamReduction(17)/DamIncrease(18)`
        （传 `-amount` ⇒ 抗性↑＝`DamReduction`）→ `logEvent`。
        `isPercent` 源码在该唯一调用点硬编码 `true`；`type` 恒传 null
        （vanilla 全源 30 处调用均单参，见 S5.643 报告 §二）。
        """
        self.damage_resistance += amount
        if item is not None:
            event = self.ctx.combat_log.create_event_dam_change(
                item, -amount, True, duration, None, trigger_event)
            self.ctx.event_bus.log_event(event)

    def change_damage_reduction(self, amount: int) -> None:
        """changeDamageReduction（Character.gd:1381-1382）：平减 int，
        **vanilla 全源无事件产出点**（只写字段）⇒ sim 同样不产事件。
        形参 `amount:int` ⇒ 实参浮点向零截断后才入字段（S5.650）。"""
        self.damage_reduction += gd_int(amount)

    def change_dodge_stacks(self, amount: int) -> None:
        self.dodge_stacks = int(max(0, self.dodge_stacks + amount))

    def change_crit_resistance(self, amount: float) -> None:
        self.crit_resistance += amount

    def change_stun_resistance(self, amount: float) -> None:
        self.stun_resistance += amount

    def give_unhealing(self, amount: float) -> None:
        self.unhealing_amount += amount

    def reduce_unhealing(self, amount: float) -> None:
        self.unhealing_amount = max(0.0, self.unhealing_amount - amount)

    def get_unhealing(self) -> float:
        return self.unhealing_amount

    def get_healing_efficiency(self) -> float:
        return max(0.0, self.healing_efficiency)

    def add_healing_efficiency(self, amount: float) -> None:
        self.healing_efficiency += amount

    def reduce_healing_efficiency(self, amount: float) -> None:
        self.healing_efficiency -= amount

    def change_melee_spikes_limit(self, amount: float) -> None:
        self.melee_spikes_limit += amount

    def change_ranged_spikes_limit(self, amount: float) -> None:
        self.ranged_spikes_limit += amount

    def change_effect_spikes_limit(self, amount: float) -> None:
        self.effect_spikes_limit += amount

    def change_melee_vampirism_limit(self, amount: float) -> None:
        self.melee_vampirism_limit += amount

    def change_ranged_vampirism_limit(self, amount: float) -> None:
        self.ranged_vampirism_limit += amount

    def change_empower_damage(self, amount: float) -> None:
        self.empower_damage += amount

    def change_typed_damage_factor(self, damage_type: int,
                                   amount: float) -> None:
        self.typed_damage_factors[damage_type] += amount

    def change_effect_damage_factor(self, amount: float) -> None:
        self.typed_damage_factors[DamageSource.Type["Effect"]] += amount
        self.typed_damage_factors[DamageSource.Type["Unhealing"]] += amount

    def change_poison_crit_chance_percent(self, amount: float) -> None:
        self.poison_damage_source.add_crit_chance_percent(amount)

    def change_spikes_crit_chance_percent(self, amount: float) -> None:
        self.spike_damage_source.add_crit_chance_percent(amount)

    def change_amplification_chance_percent(self, buff_type: int,
                                            chance: float) -> None:
        pass  # Item 侧的 getAmplificationChancePercent 由物品自身持有（M2）

    # ------------------------------------------------------------ 血量面
    def get_max_health(self) -> float:
        return self.max_health + self.temporary_max_health

    def get_current_health(self) -> float:
        return self.cur_health

    def get_relative_health(self) -> float:
        return self.get_current_health() / self.get_max_health()

    def get_missing_health(self) -> int:
        return int(math.ceil(self.get_max_health() - self.get_current_health()))

    def set_current_health(self, h: float) -> None:
        self.cur_health = h

    def change_max_health_temporary(self, amount: float, item=None,
                                    trigger_event=None) -> None:
        """changeMaxHealthTemporary（Character.gd:894-903）。"""
        if amount != 0:
            self.temporary_max_health += amount
            self.cur_health += amount
            if item is not None:
                event = self.ctx.combat_log.create_event_temp_max_health(
                    item, amount, trigger_event)
                self.ctx.event_bus.log_event(event)

    def apply_temporary_max_health_gain(self, amount: float) -> float:
        return gd_round(amount * self.temporary_max_health_gain)

    def change_max_health_gain(self, amount: float) -> None:
        self.temporary_max_health_gain += amount

    def get_temporary_max_health(self) -> float:
        return self.temporary_max_health

    def reduce_max_health(self, amount: float) -> None:
        self.max_health = max(1.0, self.max_health - amount)
        self.cur_health = min(self.max_health, self.cur_health)

    def give_max_health(self, amount: float) -> None:
        self.max_health += amount
        self.cur_health += amount

    def give_max_health_temporary(self, amount: float, item=None,
                                  trigger_event=None) -> None:
        amount = self.apply_temporary_max_health_gain(amount)
        if amount > 0:
            self.change_max_health_temporary(amount, item, trigger_event)

    def gain_max_stamina_temporary(self, amount: float, item=None,
                                   trigger_event=None, filled: bool = True,
                                   ) -> None:
        if amount != 0:
            self.temporary_max_stamina += amount
            if filled and amount > 0:
                self.cur_stamina += amount
            if item is not None:
                event = self.ctx.combat_log.create_event_temp_max_stamina(
                    item, amount, trigger_event)
                self.ctx.event_bus.log_event(event)
                if filled:
                    item.stamina_changed(amount, 0)  # Added_Player

    def set_temporary_max_stamina(self, amount: float) -> None:
        self.temporary_max_stamina = amount

    def get_stamina_regeneration(self) -> float:
        return self.stamina_regen

    def give_stamina_regeneration(self, amount: float) -> None:
        self.stamina_regen += amount

    # ------------------------------------------------------------ battle rage
    def is_battle_raging(self) -> bool:
        return self._rage_active

    def start_battle_rage(self, item, duration: float, trigger_event=None,
                          apply_bonus: bool = True) -> None:
        """startBattleRage（Character.gd:1556-1567）。"""
        full_dur = duration
        if apply_bonus:
            full_dur += self.battle_rage_bonus_dur
        if self._rage_end_handle is not None:
            self.ctx.loop.cancel(self._rage_end_handle)
            self._rage_end_handle = None
        self._rage_active = True

        def _on_rage_end() -> None:
            self._rage_end_handle = None
            self.end_battle_rage()

        self._rage_end_handle = self.ctx.register(full_dur, _on_rage_end)
        event = self.ctx.combat_log.create_event_battle_rage_start(
            item, full_dur, trigger_event)
        self.ctx.event_bus.emit_event(self, "battle_rage_started", event,
                                      [event])

    def end_battle_rage(self) -> None:
        if not self._rage_active and self._rage_end_handle is None:
            return
        self._rage_active = False
        if self._rage_end_handle is not None:
            self.ctx.loop.cancel(self._rage_end_handle)
            self._rage_end_handle = None
        event = self.ctx.combat_log.create_event_battle_rage_end(
            self.player_id)
        self.ctx.event_bus.emit_event(self, "battle_rage_ended", event,
                                      [event])

    def add_battle_rage_duration(self, dur: float) -> None:
        self.battle_rage_bonus_dur += dur

    def start_auto_rage(self) -> None:
        self._auto_rage_handle = None
        if self.auto_rage_item is not None:
            self.start_battle_rage(self.auto_rage_item, AUTO_RAGE_DUR)

    # ------------------------------------------------------------ 疲劳面
    def get_bonus_fatigue_damage(self) -> int:
        return self.bonus_fatigue_damage

    def add_fatigue_damage(self, amount: int) -> None:
        """addFatigueDamage（Character.gd:1596-1598）：形参未标类型、
        `bonusFatigueDamage:=0`（推导 int）字段 ⇒ 和向零截断（S5.650）。"""
        self.bonus_fatigue_damage = gd_int(self.bonus_fatigue_damage + amount)
        self.ctx.event_bus.emit_signal(self, "fatigue_damage_changed")

    def take_fatigue_damage(self, item=None) -> None:
        """takeFatigueDamage（Character.gd:1600-1601）。"""
        self.take_damage(self.ctx.fatigue_damage_source)

    # ------------------------------------------------------------ 角色 stat 面
    def get_stat(self, stat: int) -> Any:
        """getStat（Character.gd:1652-1702）直译 —— 展示/快照面聚合读取器。

        ``CombatLog.snapshotCharacterStat``（:517-527）用它取快照值，
        ``CombatStatLogger.characterStatHistories`` 因此按 ``Stat`` 全 22 项建史。

        **类型逐位保真**（``Util.equals`` 是 typeof 严格比较 ⇒ 返回 int 还是
        float 影响历史去重）：``StaminaRegen``/``HealEfficiency``/``*DmgFactor``/
        ``Unhealing``/``MaxHealthGain`` 都是 ``(x-1)*100`` 或 ``x*100`` 的 **float**；
        ``Invulnerable``/``BattleRage`` 是 **bool**；stack 类与 ``stunnedDuration``
        随字段类型；``MaxHealth`` 返回的是 **temporaryMaxHealth**（源码即如此）。
        """
        if stat == Stat.StaminaRegen:
            return (self.get_stamina_regeneration() - 1) * 100.0
        if stat == Stat.Health:
            return self.get_current_health()
        if stat == Stat.MaxHealth:
            return self.get_temporary_max_health()
        if stat == Stat.Stamina:
            return self.get_current_stamina()
        if stat == Stat.MaxStamina:
            return self.get_max_stamina()
        if stat == Stat.Stunned:
            return self.stunned_duration
        if stat == Stat.Invulnerable:
            return self.invulnerable
        if stat == Stat.BattleRage:
            return self.is_battle_raging()
        if stat == Stat.ReflectStacks:
            return self.debuff_reflect_stacks
        if stat == Stat.DebuffResistStacks:
            return self.debuff_resist_stacks
        if stat == Stat.CritStacks:
            return self.get_crit_tokens()
        if stat == Stat.DodgeStacks:
            return self.dodge_stacks
        if stat == Stat.CritResistStacks:
            return self.crit_resist_stacks
        if stat == Stat.CritResistance:
            return self.crit_resistance
        if stat == Stat.StunResistance:
            return self.stun_resistance
        if stat == Stat.HealEfficiency:
            return (self.get_healing_efficiency() - 1) * 100
        if stat == Stat.DamageResistance:
            return self.damage_resistance
        if stat == Stat.MeleeDmgFactor:
            return self.typed_damage_factors[DamageSource.Type["Melee"]] * 100
        if stat == Stat.RangedDmgFactor:
            return self.typed_damage_factors[DamageSource.Type["Ranged"]] * 100
        if stat == Stat.EffectDmgFactor:
            return self.typed_damage_factors[DamageSource.Type["Effect"]] * 100
        if stat == Stat.Unhealing:
            return self.get_unhealing() * 100
        if stat == Stat.MaxHealthGain:
            return (self.temporary_max_health_gain - 1.0) * 100
        raise ValueError(f"get_stat：未知 Stat={stat!r}（vanilla match 无分支）")

    # ------------------------------------------------------------ 物品面帮助
    def get_items_and_gems(self):
        """Inventory.getItemsAndGems（Inventory.gd:371-375）：items.duplicate()
        + 逐件 getGemsNoNull（socket 宝石）。"""
        out = list(self.items)
        for item in self.items:
            out.extend(item.get_gems_no_null())
        return out
