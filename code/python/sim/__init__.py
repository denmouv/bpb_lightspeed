"""sim —— bpb_lightspeed v0 战斗模拟器包（S5.144 M0+M1）。

包结构（对照 vanilla 源码文件）：
  rng.py        Util.rng 采样面 + xoshiro256** 确定性流（rng 三件之一）
  balanced.py   BalancedRandom.gd/BalancedRange.gd 全文直译（rng 三件之二/三）
  events.py     EventType 43 数值 + CombatEvent + 事件流 schema v0.1
  eventbus.py   EventBus.gd 直译（信号注册/分发/终局剪断）
  damage.py     DamageSource.gd/DamageResult.gd 直译
  gdmath.py     GDScript round/clamp 语义（round half away from zero）
  buff.py       Buff.gd 全文直译（stack 状态机/resist/reflect/temporary）
  character.py  Character.gd 战斗面直译（伤害链/tick/耐力/buff 网关/rage）
  item.py       Item.gd 战斗面基类（冷却 DES 化/数值面/三 pass/事件面）
  weapon.py     Weapon.gd 直译
  combat_timer.py CombatTimer.gd 疲劳直译（FATIGUE_TIME=17 调度）
  combat_log.py CombatLog.gd 事件面直译（createEvent_* / Win/Loss）
  des.py        DES 事件核（绝对时间全序，R3）
  context.py    GameContext（E10 单例剥离落点）
  combat.py     SimEngine（装配/主循环/终局）
  spec/         M0 机制 spec 文档（API 盘点/rng 字段盘点/事件 schema）

单测：sim/test_*.py（pytest）；确定性：同 seed 双跑逐位一致（test_combat）。
"""

from .combat import CombatResult, SimEngine, SimSetup
from .context import GameContext

__all__ = ["CombatResult", "SimEngine", "SimSetup", "GameContext"]
