"""sim.damage —— DamageSource/DamageResult 直译（S5.144 M1 伤害解析链数据面）。

对照源码：Utility/DamageSource.gd（171 行全）/ DamageResult.gd（70 行全）。
数值：Type 枚举含 Unhealing=98/Fatigue=99/Spikes=104/Poison=108（与
EventType 同值段——Game.gd:413 起 EventType 亦同值；源码即如此嵌套设计）。

flags（DamageSource.Flags，位或组合）：
  CanBeBlocked=1 CanTriggerSpikes=2 CanTriggerVampirism=4 CanTriggerItems=8
  CanMiss=16 CanCrit=32 All=63
标准组合常量：chipDamageFlags=CanBeBlocked；meleeFlags=rangedFlags=All；
effectFlags=CanBeBlocked+CanTriggerItems+CanCrit；
unhealingFlags=CanBeBlocked+CanTriggerItems；selfDamageFlags 同 unhealing。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .gdmath import gd_int

if TYPE_CHECKING:
    from .rng import RngApi


class DamageSource:
    """DamageSource.gd 直译（origin/flags/types/minDamage/maxDamage/...）。"""

    # enum Type（DamageSource.gd:6-12）
    Type = {  # 源码顺序枚举 → dict 保序且具名
        "Melee": 0,
        "Ranged": 1,
        "Effect": 2,
        "SelfDamage": 3,
        "Unhealing": 98,
        "Fatigue": 99,
        "Spikes": 104,
        "Poison": 108,
    }
    TYPE_NAMES = {v: k for k, v in Type.items()}

    # enum Flags（DamageSource.gd:16-24）
    Flags = {
        "None": 0,
        "CanBeBlocked": 1,
        "CanTriggerSpikes": 2,
        "CanTriggerVampirism": 4,
        "CanTriggerItems": 8,
        "CanMiss": 16,
        "CanCrit": 32,
        "All": 63,
    }

    chip_damage_flags = Flags["CanBeBlocked"]
    melee_flags = Flags["All"]
    ranged_flags = Flags["All"]
    effect_flags = Flags["CanBeBlocked"] + Flags["CanTriggerItems"] + Flags["CanCrit"]
    unhealing_flags = Flags["CanBeBlocked"] + Flags["CanTriggerItems"]
    self_damage_flags = Flags["CanBeBlocked"] + Flags["CanTriggerItems"]

    def __init__(self) -> None:
        self.min_damage = 0
        self.max_damage = 0
        self.types: list[int] = []
        self.accuracy: float = 100.0
        self.crit_chance_percent: float = 0.0
        self.origin: Any = None
        self.flags = self.Flags["All"]

    def set_item(self, item) -> DamageSource:
        """setItem（DamageSource.gd:44-73）：由 Item 静态类型决定 types 与 flags
        （Melee→meleeFlags/Ranged→rangedFlags/SelfDamage→selfDamageFlags/
        否则 effectFlags）；随后 init(item, types, getMinDamage, getMaxDamage,
        getAccuracy)。"""
        if item.spec.types:
            types = []
            if item.has_type("Ranged"):
                types.append(self.Type["Ranged"])
            if item.has_type("Melee"):
                types.append(self.Type["Melee"])
            if item.has_type("Effect"):
                types.append(self.Type["Effect"])
            if not types:
                types.append(self.Type["Effect"])
        else:
            types = [self.Type["Effect"]]

        if self.Type["Melee"] in types:
            self.flags = self.melee_flags
        elif self.Type["Ranged"] in types:
            self.flags = self.ranged_flags
        elif self.Type["SelfDamage"] in types:
            self.flags = self.self_damage_flags
        else:
            self.flags = self.effect_flags
        return self.init(item, types, item.get_min_damage(self),
                         item.get_max_damage(self), item.get_accuracy())

    def update_item(self, item) -> None:
        """updateItem（DamageSource.gd:141-145）：每击前同步 accuracy。"""
        self.accuracy = item.get_accuracy()

    def update_effect(self, item, damage: float) -> None:
        """updateEffect（DamageSource.gd:118-121）：effect 源（stealLife 等）——
        origin=item + getModifiedEffectDamage 数值 + crit 同步。"""
        self.origin = item
        self.set_damage(item.get_modified_effect_damage(damage))
        self.crit_chance_percent = item.get_crit_chance_percent()

    # -- 构造链 ---------------------------------------------------------------
    def from_damage_source(self, other: DamageSource) -> DamageSource:
        self.min_damage = other.min_damage
        self.max_damage = other.max_damage
        self.types = list(other.types)
        self.accuracy = other.accuracy
        self.crit_chance_percent = other.crit_chance_percent
        self.flags = other.flags
        self.origin = other.origin
        return self

    def init(self, origin: Any = None, dmg_type: Any = 2, min_damage: int = 0,
             max_damage: int | None = None, accuracy: float = 100.0) -> DamageSource:
        self.origin = origin
        if isinstance(dmg_type, list):
            self.types = list(dmg_type)
        else:
            self.types = [dmg_type]
        self.set_damage(min_damage, max_damage)
        self.accuracy = accuracy
        return self

    # -- 查询/修改 ------------------------------------------------------------
    def has_type(self, t: int) -> bool:
        return t in self.types

    def set_damage(self, min_damage: int, max_damage: int | None = None) -> None:
        """setDamage（DamageSource.gd:100-105）：`minDamage/maxDamage:int` 字段，
        形参未标类型 ⇒ 写入时按 GDScript int 字段语义向零截断（S5.650）。"""
        self.min_damage = gd_int(min_damage)
        if max_damage:
            self.max_damage = gd_int(max_damage)
        else:
            self.max_damage = gd_int(min_damage)

    def add_damage(self, amount: int) -> None:
        """addDamage（DamageSource.gd:107-109）：int 字段 += 未标类型实参
        ⇒ 和向零截断（S5.650）。"""
        self.min_damage = gd_int(self.min_damage + amount)
        self.max_damage = gd_int(self.max_damage + amount)

    def get_crit_chance_percent(self) -> float:
        return max(0.0, min(100.0, self.crit_chance_percent))

    def add_crit_chance_percent(self, amount: float) -> None:
        self.crit_chance_percent += amount

    def set_flag(self, flag: int) -> None:
        self.flags |= flag

    def unset_flag(self, flag: int) -> None:
        self.flags &= ~flag

    def can_miss(self) -> bool:
        return bool(self.flags & self.Flags["CanMiss"])

    def can_trigger_spikes(self) -> bool:
        return bool(self.flags & self.Flags["CanTriggerSpikes"])

    def can_trigger_vampirism(self) -> bool:
        return bool(self.flags & self.Flags["CanTriggerVampirism"])

    def can_be_blocked(self) -> bool:
        return bool(self.flags & self.Flags["CanBeBlocked"])

    def can_crit(self) -> bool:
        return bool(self.flags & self.Flags["CanCrit"])

    def is_attack(self) -> bool:
        return self.has_type(self.Type["Melee"]) or self.has_type(self.Type["Ranged"])

    def is_effect_damage(self) -> bool:
        return self.has_type(self.Type["Effect"]) or self.has_type(self.Type["Unhealing"])

    def is_attack_or_effect(self) -> bool:
        return self.is_attack() or self.is_effect_damage()

    def can_apply_lifesteal(self) -> bool:
        return self.is_attack() or self.has_type(self.Type["Effect"])

    def make_spectral(self) -> None:
        self.unset_flag(self.Flags["CanBeBlocked"])

    def rand_damage(self, rng: RngApi) -> int:
        """DamageSource.gd randDamage()：origin 为 Item 时走 item.damageRangeRng
        补偿器（数值先经 item.getMinDamage(self)/getMaxDamage(self) 重算并同步
        critChancePercent）；非 Item（疲劳/毒等 chip 源）→ Util.rng.randi_range。

        v0 Item 侧实现在 item.py 的 rand_damage 包装；此处只处理非 Item 直路。
        """
        return rng.gen.randi_range(self.min_damage, self.max_damage)


class DamageResult:
    """DamageResult.gd 直译。

    `attack_cut`（S5.831，**装置标记、非 vanilla 字段**）＝该结果由「被断的
    攻击」构造（`EffectMask` 断掉该件 `<gid>.attack` ⇒ 攻击整体不发生）；只让
    `Item.activate()` 区分「出手宣告」与「同体其他载荷面的普通激活」，不参与任何战斗
    计算、不进事件流。
    """

    __slots__ = ("event", "damage_source", "damage", "health_damage", "hit",
                 "critical", "damage_reduction", "attack_cut")

    def __init__(self) -> None:
        self.event = None
        self.damage_source: DamageSource | None = None
        self.damage = 0
        self.health_damage = 0
        self.hit = False
        self.critical = False
        self.damage_reduction = 0
        self.attack_cut = False

    def reset(self) -> None:
        self.hit = False
        self.damage = 0
        self.health_damage = 0
        self.critical = False
        self.event = None

    def get_damage(self) -> int:
        return self.damage

    def has_hit(self) -> bool:
        return self.hit

    def was_critical_hit(self) -> bool:
        return self.hit and self.critical

    def make_critical(self, crit_severity: float | None = None,
                      base_crit_severity: float = 2.0) -> None:
        """DamageResult.gd makeCritical：origin 为 Item → origin.getCritSeverity()
        （由调用方传 crit_severity）；否则 BASE_CRIT_SEVERITY=2。"""
        if crit_severity is not None:
            self.damage = int(self.damage * crit_severity)
        else:
            self.damage = int(self.damage * base_crit_severity)
        self.critical = True

    def trigger_on_hit(self) -> bool:
        return self.has_hit() and self.can_trigger_items()

    def trigger_on_damaged(self) -> bool:
        return self.get_damage() > 0 and self.can_trigger_items()

    def trigger_on_melee_attacked(self) -> bool:
        """triggerOnMeleeAttacked（DamageResult.gd:50-53）：盾牌/反应面——
        hit + CanTriggerItems + 源含 Melee。"""
        return (self.has_hit() and self.can_trigger_items()
                and self.damage_source.has_type(DamageSource.Type["Melee"]))

    def trigger_on_attacked(self) -> bool:
        """triggerOnAttacked（DamageResult.gd:54-57）：hit + CanTriggerItems +
        源 isAttack（Melee/Ranged 任一）。"""
        return (self.has_hit() and self.can_trigger_items()
                and self.damage_source.is_attack())

    def apply_damage_reduction(self, amount: int, item) -> None:
        """applyDamageReduction（DamageResult.gd:35-41）：盾/防具 block 面——
        只叠加 damageReduction（后续统一扣减），被挡量入 metrics。

        类型面（S5.650）：`damageReduction:int` 字段 + `amount` 形参**未标类型**
        ⇒ 本行 `damageReduction+=amount` 是 GDScript 的 int 字段写入，和为 float
        时**向零截断**（例：amount=8.5 → 记为 8）。`left_over`/`actual`
        都是未标类型局部量，**不截断**（vanilla 同）；metrics 落点
        `itemMetrics` 是无类型 Array，同样不截断。
        """
        left_over = max(0, self.damage - self.damage_reduction)
        actual = min(amount, left_over)
        if item is not None:
            item.metrics["damage_blocked"] += actual
        self.damage_reduction = gd_int(self.damage_reduction + amount)

    def can_trigger_items(self) -> bool:
        return bool(self.damage_source.flags & DamageSource.Flags["CanTriggerItems"])

    def can_trigger_spikes(self) -> bool:
        return (self.has_hit() and self.get_damage() > 0
                and self.damage_source.can_trigger_spikes())

    def can_trigger_vampirism(self) -> bool:
        return (self.has_hit() and self.get_damage() > 0
                and self.damage_source.can_trigger_vampirism())

    def will_be_lethal(self, character) -> bool:
        return self.damage >= (character.get_current_health() + character.get_block())
