"""sim.balanced —— BalancedRng/BalancedRange 逐字直译（S5.144 M0，R2 风险面）。

对照源码：Utility/BalancedRandom.gd（112 行全）/ BalancedRange.gd（56 行全）。
逐分支语义（测试向量见 test_balanced.py）：

BalancedRng（= Game 内 `BalancedRng` 类名，源码字段名直译）：
  - expectedWins 初始化 = Util.rng.randf_range(0.2, -0.2)（Godot 3.x 交换参数
    → 均匀 [-0.2, 0.2]）＋ _init(startBias)；但战斗前 Character/Item.prepare()
    都调 reset()（expectedWins=0）→ 初始随机仅影响未 reset 直用场景。
  - roll(target)：
      1. target<=0 → false；target>=1 → true（均不消费 rng、不改状态）
      2. chance=target
      3. 平衡校正：dif=expectedWins-wins；dif>0.3 → chance*=balancedness*min(1,dif)；
         dif<-0.3 → chance/=balancedness*min(1,-dif)（balancedness 恒 3.0，源码未改）
      4. expectedWins+=target（**校正后、lastResult 补偿前**，顺序敏感）
      5. lastResult 补偿：lastResult and target<0.4 → chance*=0.5；
         not lastResult and target>0.6 → chance*=2.0
      6. result=Util.flip(chance)；lastResult=result；wins+=1 if result
  - rollPercent(target)=roll(target/100.0)
  - roll2/roll1：源码遗留的另两套补偿器（extraLuck/luckBalance=0.2、
    accChance/lastTarget），grep 全库无调用点 → 实现保留（供逐字对照/未来
    M2 深挖），但 v0 战斗不消费。
  - reset()：expectedWins=0/wins=0/lastResult=false/extraLuck/accChance/lastTarget=0

BalancedRange（damageRangeRng，Item.gd:473）：
  - acc 补偿器：randIntRange(from,to)：
      1. raw=Util.rng.randi_range(from,to)；expected=0.5*(from+to)；dif=raw-expected
      2. acc>=1：malus=min(raw-from, int(acc)) → acc-=malus; raw-=malus
      3. acc<=-1：bonus=min(to-raw, int(abs(acc))) → acc+=bonus; raw+=bonus
      4. acc+=dif；返回 raw
  - reset()：acc=0

注意：两类的采样均来自共享流（构造时注入的 RngApi/GameContext），与游戏
Util.rng 单流语义一致；每 Item 2 个（chanceRng/damageRangeRng）+ 每
Character 4 个（accuracy/crit/critResistance/stunResistance），见 spec。
"""

# ruff: noqa: PLR2004  （BalancedRng 补偿阈值 0.3/0.4/0.6 等为源码常量直译）

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .rng import RngApi


class BalancedRng:
    """BalancedRandom.gd 全文直译（类名/字段名保留源码名便于对账）。"""

    __slots__ = (
        "rng",
        "expectedWins",
        "wins",
        "balancedness",
        "lastResult",
        "extraLuck",
        "lastTarget",
        "accChance",
    )
    luck_balance = 0.2  # 源码 const luckBalance=0.2（仅 roll2 用）

    def __init__(self, rng: RngApi, start_bias: float = 0.0) -> None:
        self.rng = rng
        # GDScript 字段初始化式：expectedWins=Util.rng.randf_range(0.2,-0.2)
        self.expectedWins = rng.gen.randf_range(0.2, -0.2)
        self.wins = 0
        self.balancedness = 3.0
        self.lastResult = False
        # roll1/roll2 遗留字段
        self.extraLuck = 0.0
        self.lastTarget = 0.0
        self.accChance = 0.0
        self.expectedWins += start_bias

    def set_bias(self, bias: float) -> None:
        self.expectedWins += bias

    def roll_percent(self, target: float) -> bool:
        return self.roll(target / 100.0)

    def roll(self, target: float) -> bool:
        if target <= 0:
            return False
        if target >= 1:
            return True

        chance = target

        dif = self.expectedWins - self.wins
        if dif > 0.3:
            chance *= self.balancedness * min(1.0, dif)
        elif dif < -0.3:
            chance /= self.balancedness * min(1.0, -dif)

        self.expectedWins += target

        if self.lastResult and target < 0.4:
            chance *= 0.5
        elif not self.lastResult and target > 0.6:
            chance *= 2.0

        result = self.rng.flip(chance)

        self.lastResult = result

        if result:
            self.wins += 1
            return True
        return False

    # -- roll2/roll1（源码遗留，无调用点，逐字保留） ---------------------------

    def roll2(self, target: float) -> bool:
        if target <= 0:
            return False
        if target >= 1:
            return True

        chance = target + self.extraLuck * 0.3

        if self.rng.flip(chance):
            self.extraLuck -= 1.0 - target
            return True
        else:  # noqa: RET505 —— 源码结构直译
            self.extraLuck += target
            return False

    def roll1(self, target: float) -> bool:
        if target <= 0:
            return False
        if target >= 1:
            return True

        self.accChance += target - self.lastTarget
        self.extraLuck += max(0.0, min(1.0, self.accChance)) - target

        self.lastTarget = target

        if self.rng.flip(self.accChance):
            self.accChance = target - self.extraLuck
            return True
        else:  # noqa: RET505
            self.accChance += self.luck_balance
            return False

    def reset(self) -> None:
        self.expectedWins = 0.0
        self.wins = 0
        self.lastResult = False
        self.extraLuck = 0.0
        self.accChance = 0.0
        self.lastTarget = 0.0


class BalancedRange:
    """BalancedRange.gd 全文直译（damageRangeRng，acc 补偿器）。"""

    __slots__ = ("rng", "acc")

    def __init__(self, rng: RngApi) -> None:
        self.rng = rng
        self.acc = 0.0

    def reset(self) -> None:
        self.acc = 0.0

    def rand_int_range(self, from_: int, to: int) -> int:
        raw = self.rng.gen.randi_range(from_, to)
        expected: float = 0.5 * (from_ + to)

        dif: float = raw - expected

        if self.acc >= 1:
            malus = min(raw - from_, int(self.acc))
            self.acc -= malus
            raw -= malus
        elif self.acc <= -1:
            bonus = min(to - raw, int(abs(self.acc)))
            self.acc += bonus
            raw += bonus

        self.acc += dif

        return raw
