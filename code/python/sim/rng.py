"""sim.rng —— 确定性 PRNG + Godot 语义采样面（bpb_lightspeed v0，S5.144）。

对照源码（行号 = 825/work/decrypted_src_vanilla_1.1.9b 实测）：
  Utility/Util.gd:4-6（rng=RandomNumberGenerator.new()，系统熵无固定 seed）、
  Util.gd:679-682（randRange/randPitch）、Util.gd:1005-1031
  （roll/flip/flipPercent/flipRound/flipWeighted）。

设计（规划 §2.2/§6.2 R2/R4 + 附录 A RNG 三件）：
  1. 游戏侧 = Godot RandomNumberGenerator + 全局单例 Util.rng，机制与表现层
     共享同一条流 → 与游戏比特对齐物理不可行（R4 定论）→ 模拟器自带确定性
     流，只保分布保真（各采样独立均匀，次序无需对齐游戏）。
  2. 本模块 = 种子可注入的确定性 PRNG。选型 xoshiro256**（splitmix64 种子
     扩展，v2 Rust 协议冻结友好：算法三语言标准实现，无 Python random 的
     MT19937 依赖）。
  3. 语义对齐 Godot 3.x：
     - randf() ∈ [0, 1)（Godot 3.5+ RandomNumberGenerator.randf 同为 [0,1)）
     - randf_range(a, b) = a + (b - a) * randf()（Godot 3.x 在 a>b 时先交换
       两参——见 BalancedRandom.gd:5 `randf_range(0.2, -0.2)` 的合法用法；
       本实现同样交换，保证 `Util.flip` 等边界行为一致）
     - randi_range(a, b) 闭区间整数（含两端）
     - flip(chance=0.5) = randf() <= chance；flipPercent = roll() <= chance
     - roll(maximum=100.0) = randf_range(0, maximum)
     - flipWeighted(weights) = randf_range(0, sum)；subsum 首个 >= val 的
       index；遍历完返回 len(weights)（不会发生，防御保留）
     - flipRound(chance) = floor(chance) + int(flip(fmod(chance, 1.0)))
  4. 每次机制采样必须经 GameContext.rng（唯一流实例），模拟器内消费次序
     即源码机制调用次序（表现层采样全部剔除）。
  5. S5.1159：流的**全部可变状态＝`(seed, cursor)` 两个整数**（`cursor` =
     已消费的 u64 抽样次数，计数点在 `Xoshiro256StarStar.next_u64`，覆盖
     `.gen.xxx` 直连调用）。引擎侧不再持有不透明 rng 状态：构造参数给种子与
     消费序（`RunConfig.seed`／`RunConfig.consumed`），状态面内无随机数字段；
     重建时用 `RngApi(seed=…, consumed=…)` 回到同一消费位置（`seek`）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

# Godot 常量语义：Util.flip / roll 的默认参
FLIP_DEFAULT = 0.5
ROLL_DEFAULT = 100.0

_MASK64 = (1 << 64) - 1
_MASK32 = (1 << 32) - 1


def _splitmix64(x: int) -> int:
    """splitmix64 单步（种子扩展用，v2 冻结协议内实现）。"""
    x = (x + 0x9E3779B97F4A7C15) & _MASK64
    z = x
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return z ^ (z >> 31)


class Xoshiro256StarStar:
    """xoshiro256**（确定性，种子经 splitmix64 展开为 4×u64 状态）。

    `seed`／`cursor` 与四字状态同权公开：`cursor` 是**已消费的 u64 抽样次数**，
    逐次 `next_u64` 递增（`.gen.randi_range(…)` 等直连调用同样计数）。
    """

    __slots__ = ("s0", "s1", "s2", "s3", "seed", "cursor")

    def __init__(self, seed: int) -> None:
        seed &= _MASK64
        self.seed = seed
        self.cursor = 0
        # 零状态会退化为恒零输出 → splitmix64 展开保证非退化
        self.s0 = _splitmix64(seed)
        self.s1 = _splitmix64(self.s0)
        self.s2 = _splitmix64(self.s1)
        self.s3 = _splitmix64(self.s2)

    def next_u64(self) -> int:
        self.cursor += 1
        s0 = self.s0
        s1 = self.s1
        s2 = self.s2
        s3 = self.s3
        result = ((s1 * 5) & _MASK64)
        result = ((result << 7) | (result >> 57)) & _MASK64
        result = (result * 9) & _MASK64
        t = (s1 << 17) & _MASK64
        s2 ^= s0
        s3 ^= s1
        s1 ^= s2
        s0 ^= s3
        s2 ^= t
        s3 = (s3 << 45) | (s3 >> 19) & _MASK64
        s3 &= _MASK64
        self.s0, self.s1, self.s2, self.s3 = s0, s1, s2, s3
        return result & _MASK64

    def _u53(self) -> int:
        """53 位均匀整数（最高 53 位，避开 float 精度损失）。"""
        return self.next_u64() >> 11

    def randf(self) -> float:
        """∈ [0, 1)。"""
        return self._u53() / float(1 << 53)

    def randf_range(self, a: float, b: float) -> float:
        if a > b:
            a, b = b, a
        return a + (b - a) * self.randf()

    def randi(self) -> int:
        return self.next_u64() & _MASK32

    def randi_range(self, a: int, b: int) -> int:
        if a > b:
            a, b = b, a
        span = b - a + 1
        return a + int(self.randf() * span)  # 均匀于 [a, b] 闭区间


# ---------------------------------------------------------------------------
# Godot Util 采样面（原全局静态 → 实例方法；每场战斗一个实例，见 GameContext）
# ---------------------------------------------------------------------------


class RngApi:
    """Util.rng 采样面的模拟器等价：所有机制 rng 消费都走这里。

    字段面（对照 Util.gd:3-6）：frameCounter/time/clockTime 属于表现/整局
    调度面，由 GameContext/SimClock 承担，不在此。

    **状态面（S5.1159，用户 2026-11-19 口径）**：`seed`（种子）与 `consumed`
    （消费序 = 已消费的 u64 抽样次数）两个整数即流的全部可变状态；`seek` 从种子
    重放到该序号。二者作为 `raw obs.meta.rng_state` 进状态面（观测编码不导出），
    重建引擎时从状态面注入——引擎内部不持有独立于状态面的随机状态。

    `gen` 参数保留为测试替身注入点（替代生成器只需实现 `randf` 面）。
    """

    __slots__ = ("gen",)

    def __init__(
        self,
        gen: Xoshiro256StarStar | None = None,
        *,
        seed: int = 0,
        consumed: int = 0,
    ) -> None:
        if gen is not None:
            self.gen = gen
            return
        self.gen = Xoshiro256StarStar(int(seed))
        if consumed:
            self.seek(int(consumed))

    # -- 状态面 ---------------------------------------------------------------
    @property
    def seed(self) -> int:
        got = getattr(self.gen, "seed", None)
        if got is None:
            raise RuntimeError("该流实例不携带种子（测试替身不可进状态面）")
        return int(got)

    @property
    def consumed(self) -> int:
        """已消费的 u64 抽样次数（构造参数 `consumed` 的当前值）。"""
        got = getattr(self.gen, "cursor", None)
        if got is None:
            raise RuntimeError("该流实例不计数消费序（测试替身不可进状态面）")
        return int(got)

    def seek(self, consumed: int) -> None:
        """从种子重放到第 `consumed` 次抽样之后（同一种子 + 同一消费序 ⇒ 同一位置）。"""
        target = int(consumed)
        if target < 0:
            raise ValueError("consumed 不得为负：%r" % (consumed,))
        self.gen = Xoshiro256StarStar(self.seed)
        for _ in range(target):
            self.gen.next_u64()

    def state(self) -> dict[str, int]:
        """流状态（种子 + 消费序）＝`raw obs.meta.rng_state` 的取值面。"""
        return {"seed": self.seed, "consumed": self.consumed}

    # -- 底层（Godot RandomNumberGenerator 面） ---------------------------------
    def randf(self) -> float:
        return self.gen.randf()

    def randf_range(self, a: float, b: float) -> float:
        return self.gen.randf_range(a, b)

    def randi_range(self, a: int, b: int) -> int:
        return self.gen.randi_range(a, b)

    def next_u64(self) -> int:
        """原始 64 位抽样（派生战斗种子的取用面；同样计入消费序）。"""
        return self.gen.next_u64()

    # -- Util 便利面（Util.gd:679-682, 1005-1031 逐行直译） --------------------
    def rand_range(self, a: float, b: float) -> float:
        return self.gen.randf_range(a, b)

    def rand_pitch(self, variation: float = 0.05) -> float:
        return self.gen.randf_range(1 - variation, 1 + variation)

    def roll(self, maximum: float = ROLL_DEFAULT) -> float:
        return self.gen.randf_range(0.0, maximum)

    def flip(self, chance: float = FLIP_DEFAULT) -> bool:
        return self.gen.randf() <= chance

    def flip_percent(self, chance: float) -> bool:
        return self.roll() <= chance

    def flip_round(self, chance: float) -> int:
        return int(math.floor(chance) + int(self.flip(chance % 1.0)))

    def flip_weighted(self, weights: Sequence[float]) -> int:
        total = 0.0
        for w in weights:
            total += w
        val = self.gen.randf_range(0.0, total)
        subsum = 0.0
        for i, w in enumerate(weights):
            subsum += w
            if subsum >= val:
                return i
        return len(weights)

    def pick_random_element(self, arr: Sequence) -> object:
        """Util.pickRandomElement(array)（Util.gd:452-454 = arr[randi_range(0,size-1)]）。"""
        if not arr:
            return None
        return arr[self.gen.randi_range(0, len(arr) - 1)]

    def shuffle(self, arr: list) -> None:
        """Godot Array.shuffle 等价（Fisher-Yates 从尾到头，
        randi_range(0,i)；combat.build_item_order 同构）。"""
        for i in range(len(arr) - 1, 0, -1):
            j = self.gen.randi_range(0, i)
            arr[i], arr[j] = arr[j], arr[i]
