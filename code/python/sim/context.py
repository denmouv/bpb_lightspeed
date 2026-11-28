"""sim.context —— GameContext：战斗局上下文（E10 单例耦合的剥离核心）。

对照源码：全局单例面 Game.* / Util.* / EventBus 在游戏内为静态可达对象
（Game.PLAYER/OPPONENT/combatTimer/combatLog/fightEnded/curMode + Util.rng/
time/clockTime）。规划 §1.3 E10 判定"需等价模拟"，剥离模式=抽 GameContext
注入。本模块是战斗局唯一状态容器：

  - rng：确定性单流（RngApi，种子注入）——替代 Util.rng
  - loop：DES 事件核（替代帧驱动/Timer 面）
  - event_bus / combat_log：事件通道（替代全局 EventBus/CombatLog）
  - player/opponent：双方 Character
  - fight_ended / round_result：终局面（替代 Game.fightEnded/roundResults）
  - 三全局 DamageSource（Game.gd:2142-2146 直译）：
      stealLifeDamageSource=init(null,Effect)+effectFlags
      unhealingDamageSource=init(null,Unhealing)+unhealingFlags
      fatigueDamageSource=init(self,Fatigue)+CanBeBlocked（origin=ctx）
  - below_master：段位 bias / 对手 cd 抖动窗开关
    （Character.gd:294-322 prepare bias；Item.gd:3789 adjustCooldown
     Owner.Opponent 且 below Master/Lobbies → ×randf_range(0.975,1.05)，
     否则双方 ×randf_range(0.95,1.05)）
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .damage import DamageSource
from .des import Clock, EventLoop
from .eventbus import EventBus
from .rng import RngApi, Xoshiro256StarStar

if TYPE_CHECKING:
    from .character import Character
    from .combat_timer import CombatTimer
    from .item import ItemBase

# Game.gd:192 COMBAT_DELAY=2.5（表现等待，模拟器免真实等待但时轴以 activate 为 0）
COMBAT_DELAY = 2.5


class GameContext:
    """一场战斗的上下文（每场 new；同 seed 构造 → 确定性等价场）。"""

    __slots__ = (
        "seed", "below_master", "rng", "clock", "loop", "event_bus",
        "combat_log", "combat_timer", "player", "opponent", "fight_ended",
        "round_result", "steal_life_damage_source", "unhealing_damage_source",
        "fatigue_damage_source", "_all_items", "round", "sandbag_active",
        "cube_advanced", "rope_speedups",
    )

    def __init__(self, seed: int = 0, below_master: bool = True) -> None:
        self.seed = seed
        # 当前轮（Game.curRound；S5.203 Level Up roundsPassed 输入，默认 1）
        self.round = 1
        # below_master=True 对应休闲/未到大师（游戏 Character.gd:301 bias 条件）
        self.below_master = below_master
        self.rng = RngApi(Xoshiro256StarStar(seed))
        self.clock = Clock()
        self.loop = EventLoop()
        self.event_bus = EventBus(self)
        self.combat_timer: CombatTimer | None = None
        self.player: Character | None = None
        self.opponent: Character | None = None
        self.fight_ended = False
        self.round_result: int | None = None  # Game.RoundResult：Win=0/Loss=1
        self._all_items: list[ItemBase] = []
        # Game.gd:2142-2146（fatigueDamageSource origin=self（Game 节点））
        # Game.gd:363 sandbagActive（S5.205b Sandbag：本场首个沙袋上抗性/
        # 后续沙袋只延窗；Game.gd:2973 回合结算置 false——每场 ctx 新建等价）
        self.sandbag_active = False
        # Game.gd:362 cubeAdvanced（Cube 族：受影响物→已推进来源；Game.gd:
        # 2972 回合结算 clear——每场 ctx 新建等价；S5.212）
        self.cube_advanced: dict[int, ItemBase] = {}
        # Game.gd:361 ropeSpeedups（Rope 共享账：speedUpItem→累计增量；
        # Game.gd:2971 回合结算 clear——每场 ctx 新建等价；S5.216）
        self.rope_speedups: dict = {}
        self.steal_life_damage_source = (
            DamageSource().init(None, DamageSource.Type["Effect"]))
        self.steal_life_damage_source.flags = DamageSource.effect_flags
        self.unhealing_damage_source = (
            DamageSource().init(None, DamageSource.Type["Unhealing"]))
        self.unhealing_damage_source.flags = DamageSource.unhealing_flags
        self.fatigue_damage_source = (
            DamageSource().init(self, DamageSource.Type["Fatigue"]))
        self.fatigue_damage_source.flags = DamageSource.Flags["CanBeBlocked"]

    # ------------------------------------------------------------------ 装配
    def set_sides(self, player: Character, opponent: Character) -> None:
        self.player = player
        self.opponent = opponent
        player.ctx = self
        opponent.ctx = self
        player.opponent = opponent
        opponent.opponent = player

    def register_items(self, items: list[ItemBase]) -> None:
        """战斗启动序物品全列表（player 在前，TriggerPriority desc 已排好）。"""
        self._all_items = list(items)

    # ------------------------------------------------------------- 事件调度面
    def register(self, delay: float, fn: Callable[[], None]) -> int:
        """注册 DES 事件：处理器执行前推进被动连续量（耐力积分等）。"""

        def wrapped() -> None:
            self.advance_passive(self.loop.now)
            fn()

        return self.loop.register(delay, wrapped)

    def advance_passive(self, now: float) -> None:
        """被动连续积分（Character._physics_process 面）：双方法到 now。"""
        if self.player is not None:
            self.player.advance_stamina_to(now)
        if self.opponent is not None:
            self.opponent.advance_stamina_to(now)

    def speed_dirty(self, character: Character) -> None:
        """速度面变化（heat/cold stack、stun、speedScale 等影响 getSpeed 的
        状态变化）→ 该角色全部激活物品重排冷却到期事件（Item.gd:4437
        积分语义在事件驱动下的等价处理，R3）。"""
        for item in self._all_items:
            if item.character() is character:
                item.rearm_cd(self.loop.now)

    def freeze_items_cd(self, character: Character) -> None:
        """晕眩冻结点：该角色物品冷却流逝基线拨到当前（stun 期间不递减，
        rearm 结算时自冻结点起计——见 item.rearm_cd 契约）。"""
        for item in self._all_items:
            if item.character() is character:
                item._cd_since = self.loop.now

    # ------------------------------------------------------------- 终局
    def end_combat(self) -> None:
        """由任意一方 Character.death 调用（Game.gd:2923 endCombat 前半）。

        胜负判据（训练语境无 loseNextRound/winNextRun/winNextRound 全 False，
        Game.gd:2923-2941 简化）：OPPONENT.curHealth<=0 → Win。
        """
        if self.fight_ended:
            return
        self.fight_ended = True
        if self.opponent is not None and self.opponent.cur_health <= 0:
            self.round_result = 0  # RoundResult.Win
        else:
            self.round_result = 1  # RoundResult.Loss
