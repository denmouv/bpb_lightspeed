"""sim.events —— EventType 43 数值 + CombatEvent + 事件流 schema v0.1（S5.144 M1）。

对照源码：
  - Game.gd:413-462 enum EventType（43 型：0-24 连续 + 98-112 特殊段）
  - Core/CombatEvent.gd 全文（id/timestamp/parentEvent/origin/type/target/params）
  - Core/CombatLog.gd:240-250 createEvent / 653-860 createEvent_* 系列
  - 历史实测（S5.62/S5.73）：1=伤害 2=暴击伤害 3=未命中 12=治疗 21/22=狂战
    100-110=buff/debuff 逐项 111=胜利 112=失败 23=reborn 与源码数值一致 ✓

schema v0.1 原则（825/历史-设计/bpb_lightspeed规划-v1.md §3.4 / §3.2 第 4 条）：
  - type 数值沿 Game.gd EventType，不引入新类型；
  - dense 备料键（{2:crit,5:bleed,23:reborn}）所需字段齐备：crit=type==2、
    amount/damage 投影、target/side 齐、疲劳/毒/尖刺段以 damage_type 标志；
  - origin 统一为字符串记录（物品名 或 "type:N"），v0 无 descriptor 表依赖。
"""

from __future__ import annotations

from enum import IntEnum
from typing import TYPE_CHECKING, Any

from .damage import DamageSource

if TYPE_CHECKING:
    pass


class EventType(IntEnum):
    """Game.gd:413-457 enum EventType 逐项直译（数值冻结，勿改）。"""

    Activation = 0
    DealDamage = 1
    CriticalDamage = 2
    MissedAttack = 3
    TakeDamage = 4
    LoseHealth = 5
    AttackSpeed = 6
    InvulnerableStart = 7
    InvulnerableEnd = 8
    Stun = 9
    StunResisted = 10
    CriticalResisted = 11
    Health = 12
    Stamina = 13
    DrainStamina = 14
    OutofStamina = 15
    DamageBuff = 16
    DamReduction = 17
    DamIncrease = 18
    TemporaryMaxHealth = 19
    TemporaryMaxStamina = 20
    BattleRageStart = 21
    BattleRageEnd = 22
    Reincarnate = 23
    CooldownAdvance = 24
    Unhealing = 98
    Fatigue = 99
    Block = 100
    Lucky = 101
    Regeneration = 102
    Vampirism = 103
    Spikes = 104
    Mana = 105
    Empower = 106
    Heat = 107
    Poison = 108
    Blind = 109
    Cold = 110
    Win = 111
    Loss = 112


# Game.gd 帮助函数直译（4933-4955）
def is_buff(t: int) -> bool:
    return EventType.Block <= t <= EventType.Heat


def is_debuff(t: int) -> bool:
    return EventType.Poison <= t <= EventType.Cold


def is_stack(t: int) -> bool:
    return EventType.Block <= t <= EventType.Cold


# Character.ID / 阵营语义（Character.gd:14-17）
PLAYER_ID = 0
OPPONENT_ID = 1


class CombatEvent:
    """Core/CombatEvent.gd 直译（无表现字段 formatParams 弃用）。

    side/damage_type 为 v0.1 schema 附加字段（非源码字段）：side=施放方
    playerId、damage_type=damageSource.types[0]（命中类事件），由调用点
    （CombatLogSim.create_event_attack/damage）显式填写，避免直译派生的歧义。
    """

    __slots__ = ("id", "timestamp", "parent_event", "origin", "type", "target",
                 "params", "side", "damage_type")

    def __init__(self, event_id: int, timestamp: float = 0.0,
                 parent_event: CombatEvent | None = None, origin: Any = None,
                 event_type: int = EventType.Activation) -> None:
        self.id = event_id
        self.timestamp = timestamp
        self.parent_event = parent_event
        self.origin = origin
        self.type = event_type
        self.target: int | None = None
        self.params: dict[str, Any] = {}
        self.side: int | None = None
        self.damage_type: int | None = None

    def set_target(self, target: int | None) -> None:
        self.target = target

    def set_param(self, name: str, val: Any) -> None:
        self.params[name] = val

    def get_param(self, name: str, default: Any = None) -> Any:
        return self.params.get(name, default)

    def get_amount(self) -> Any:
        return self.params["amount"]

    def has_param(self, name: str) -> bool:
        return name in self.params

    def get_origin_type(self) -> Any:
        """origin 的语义等价物：int（DamageSource.Type/EventType 数值）或对象。"""
        o = self.origin

        if isinstance(o, DamageSource):
            return o.types[0]
        return o

    def depth(self) -> int:
        if self.parent_event is not None:
            return self.parent_event.depth() + 1
        return 0


# ---------------------------------------------------------------------------
# 事件流 schema v0.1：to_record（JSON 友好 dict，逐事件可序列化）
# ---------------------------------------------------------------------------

_SCHEMA_VERSION = "0.1"


def origin_record(origin: Any) -> tuple[str | None, int | None]:
    """origin → (记录串, 施放方 playerId)。origin 语义见 CombatLog.createEvent_*。"""
    if isinstance(origin, DamageSource):
        return f"type:{origin.types[0]}", None
    if isinstance(origin, int):
        # createEvent_Damage 的 origin=DamageSource.Type 数值（98/99/104/108 …）
        return f"type:{origin}", None
    # Item origin（子类带 get_name()/character()）
    ch = getattr(origin, "character", None)
    if ch is not None and ch() is not None:
        return origin.get_name(), ch().player_id
    return None, None


def to_record(ev: CombatEvent, damage_type: int | None = None) -> dict[str, Any]:
    """CombatEvent → schema v0.1 记录（dense 字段投影 + 全量 params 备份）。

    damage_type：命中类事件（1/2/3）的 damageSource.types[0]（调用方填充，
    对应 DamageSource.Type：Melee=0/Ranged=1/Effect=2/SelfDamage=3/Fatigue=99
    /Unhealing=98/Poison=108/Spikes=104）。
    """
    o, side = origin_record(ev.origin)
    if ev.side is not None:
        side = ev.side  # 显式 side 优先（CombatLogSim 调用点直填）
    params = ev.params
    amount = params.get("amount")
    damage = params.get("damage")
    rec: dict[str, Any] = {
        "schema": _SCHEMA_VERSION,
        "seq": ev.id,
        "t": round(ev.timestamp, 6),
        "type": int(ev.type),
        "parent": ev.parent_event.id if ev.parent_event is not None else None,
        "origin": o,
        "side": side,
        "target": ev.target,
        "amount": amount,
        "damage": damage,
        "damage_type": ev.damage_type if ev.damage_type is not None else damage_type,
        "crit": ev.type == EventType.CriticalDamage,
        "fatigue": (ev.damage_type if ev.damage_type is not None else damage_type)
        == DamageSource.Type["Fatigue"]
        or ev.type == EventType.Fatigue,
        "params": dict(params),
    }
    return rec


def log_win(player_win: bool) -> dict[str, Any]:
    """终局胜利事件（CombatLog.logWin/logLoss 对应 Win=111/Loss=112）。"""
    return {"schema": _SCHEMA_VERSION, "seq": None, "t": None,
            "type": int(EventType.Win if player_win else EventType.Loss),
            "parent": None, "origin": None, "side": None, "target": None,
            "amount": None, "damage": None, "damage_type": None, "crit": False,
            "fatigue": False, "params": {}}
