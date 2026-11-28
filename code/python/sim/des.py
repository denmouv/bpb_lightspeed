"""sim.des —— DES 离散事件核（S5.144 M1；规划 §6.2 R3/E1/E2 纯逻辑化落点）。

对照源码的帧驱动事实（战斗期无集中循环，三个 _physics_process + Timer）：
  - Item.gd:4437 _physics_process：stun 假时 triggerTime -= delta*getSpeed()；
    triggerTime<=0 → trigger()（连环语义在 advanceCooldown* 的 while 循环，
    Item.gd:4470-4494）
  - Core/Character.gd:1031 _physics_process：stun 倒计时 + curStamina += regen*delta
  - Timer 面（E2）：TickTimer 1s（Character.tscn）/ Buff timeout（Buff.gd:317）/
    CombatTimer 疲劳（14s/3s/1s）/ invulnerability / battleRage / autoRage 5s

本核语义（R3 处理）：
  1. 绝对时间全序：heap（(t, seq, 处理器)），seq=登记序 → 同 t 事件按登记序
     处理（游戏同帧序的确定性近似；游戏内帧级 tie 由节点树序决定，模拟器取
     "先注册先处理"，spec §R3 记录）。
  2. 线性递减/积分全部改为**到期时刻注册 + 事件间全量推进**：每个事件处理前
     把双方 Character 耐力积分/物品冷却推进到 now（advance_to），增量只做一次
     乘法，杜绝 60Hz 逐帧累积（统计等价；60Hz 只是积分步进不是语义，E1 判定）。
  3. 连环触发（while triggerTime<=0）在 item.trigger() 内原样保留：trigger 后
     triggerTime+=新 cd，若仍 <=0 继续（advanceCooldownSeconds 减速推进场景）。
  4. 帧级节流（Item activationsThisFrame<=3）按"逻辑帧"语义：源码
     `Util.time` 由 `_physics_process` 每帧 `time+=delta` 累加
     （Util.gd:152），**帧内为常量** → `Util.time>lastActivationTime`
     等价于"帧号单调递增"（Item.gd:4681-4686）。模拟器以
     `EventLoop.frame`（=floor(now×PHYSICS_FPS) 的单调度钟）作帧号，
     限额绑帧号而非事件钟。checkTriggerCount（Item.gd:4400-4409）判据
     是 `Util.time > triggersThisFrame`（时间与会话计数值比较）——会话
     时间 ≫ 计数 ⇒ 恒走重置分支（权威 战斗时序 §一）；sim 取
     `EventLoop.session_time`（会话时钟下界近似，S5.433 O-04）。
  5. 晕眩：stunnedDuration 冻结被晕方物品冷却推进；晕眩结束注册为事件
     （stun 设定取 max：后到 stun 若短于剩余晕眩则无效果，Character.gd:1073）。
"""

from __future__ import annotations

import heapq
from collections.abc import Callable

# Godot 物理帧率（Util.gd:152 `_physics_process` 每帧 time+=delta；帧内常量=
# 同帧所有连锁共享同一 Util.time → "每帧每件 ≤3 次激活"的语义基准）。
PHYSICS_FPS = 60.0
# checkTriggerCount 的会话时钟下界（秒）：Util.time（Util.gd:4/151-152）
# = 游戏会话累计秒值（含菜单/商店），进入战斗时已 ≫ 限额计数（count ≤ limit+1）
# → 恒走重置分支（权威 战斗时序 §一 checkTriggerCount 行）。sim 无会话前缀
# 时间模型（商店阶段不流逝时间）→ 以「开局到首战 ≥60s」下界等价（60 ≫ 10）。
SESSION_TIME_BASE = 60.0


class EventLoop:
    """最小 DES 调度核：heap 全序 + 注册序 tie-break + 支持取消。"""

    __slots__ = ("now", "_heap", "_seq", "_cancelled")

    def __init__(self) -> None:
        self.now = 0.0
        self._heap: list[tuple[float, int, int, Callable[[], None], int]] = []
        self._seq = 0
        self._cancelled: set[int] = set()

    @property
    def frame(self) -> int:
        """逻辑帧号（单调；=floor(now×PHYSICS_FPS)）。

        S5.356：替代源码 `Util.time`（墙钟累加值，帧内常量、跨帧严格递增）
        作激活限额判据——DES 事件钟（now）在连锁内每步推进 ε，直接用它
        判 "now>last" 会把限额恒重置（S5.354 发散根因）。
        帧内所有事件（含同刻连锁）共享同一帧号；now 单调 ⇒ 帧号单调。"""
        return int(self.now * PHYSICS_FPS)

    @property
    def session_time(self) -> float:
        """会话时钟近似（Util.time，Util.gd:4/151-152）。

        真机 = 游戏会话累计秒值（_physics_process 每帧 time+=delta，含菜单/
        商店）；checkTriggerCount 判据 `Util.time > triggersThisFrame` 在
        会话时间 ≫ 计数时恒走重置分支（权威 战斗时序 §一）。sim 无会话前缀
        时间模型 → now + SESSION_TIME_BASE 作下界等价（S5.433 O-04）。"""
        return self.now + SESSION_TIME_BASE

    def register(self, delay: float, fn: Callable[[], None]) -> int:
        """delay 秒后执行 fn（delay=0 = 下一轮处理；返回句柄可 cancel）。"""
        seq = self._seq
        self._seq += 1
        entry = (self.now + delay, seq, len(self._heap), fn, seq)
        # len 作 tie 第三键防重复登记同 seq 的比较歧义
        heapq.heappush(self._heap, (entry[0], entry[1], entry[2], entry[3], entry[4]))
        return seq

    def cancel(self, handle: int) -> None:
        self._cancelled.add(handle)

    def next_time(self) -> float | None:
        """堆顶事件时刻（不含已取消）。"""
        while self._heap:
            head = self._heap[0]
            if head[4] not in self._cancelled:
                return head[0]
            heapq.heappop(self._heap)
        return None

    def pop_next(self) -> tuple[float, Callable[[], None]] | None:
        while self._heap:
            t, _seq, _i, fn, handle = heapq.heappop(self._heap)
            if handle not in self._cancelled:
                return t, fn
        return None

    def run_next(self) -> bool:
        """推进并执行最早事件（含同刻连环：while 弹取同 t 事件直至空）。"""
        item = self.pop_next()
        if item is None:
            return False
        t, fn = item
        self.now = t
        fn()
        return True
    def drain(self) -> None:
        while self.run_next():
            pass


class Clock:
    """战斗秒轴（= CombatTimer.combatTime 语义，activateItems 时刻为 0）。"""

    __slots__ = ("t",)

    def __init__(self) -> None:
        self.t = 0.0

    @property
    def now(self) -> float:
        return self.t

    def advance_to(self, t: float) -> None:
        self.t = max(self.t, t)
