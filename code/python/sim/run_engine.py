"""sim.run_engine —— M6 整局面回合引擎（v1 批 1 核心：A+D+E 装配面）。

回合状态机对照（vanilla/Core/Game.gd，行号实测）：
  - startFreshRun（2358-2401）：curRound=1/wins=0/losses=0/tries=
    MAX_TRIES=5/bagPity=0；initStartInventory（2293-2318）：gold=
    class.gold + 起始物品铺主棋盘（addItemByTopLeft）；
  - startRound（3606-3701）：PLAYER.shopEntered → 轮金/HP 增
    （gainRoundGold：giveMaxHealth(healthGain)（max+cur 同增）+ gainGold）
    → 熔炼链（readyToFuse 检测+结算）→ 每 placed 物 shopEntered
    （物品商店面 v1 裁剪注记）→ shop_opened；
  - Shop 动作期（本引擎 action 面）：buy/reroll/sell/freeze/place；
  - switchToCombat（2555-2692）：sortOpponents→initOpponent（对手
    roundData → 满血满耐开战）；战斗=sim.combat.SimEngine 复用（M0-M5
    全部效果面）；endCombat（2923-2951）+combatEndDeferred（2953-2977）：
    胜负记 roundResults、tries-1（负）、HP 终态（胜 max(1,hp)/负 0）
    → curRound+=1 → round_result → 下轮 Shop（CombatToShop 3589-3604，
    3599 调 startRound）；
  - r8 子类轮 +1 try（S5.177-A；Combat.gd:300-321）：结算回调记账点
    （负场扣减后；默认 settlement_round=7=vanilla 路径，None=AIBridge 口径）；
  - survival 模式（S5.177-A；Game.gd:869-877、3029-3044）：10 胜自动续打
    （+1 try，giveTry 上限）→ 轮上限 19（最多 18 场）；RunConfig.survival
    默认 on（训练语境=AIBridge 固定「继续」）；
  - runOver（3029-3044）+endRun：tries==0 / survival 轮满（胜满即止仅
    survival=False 时，见 run_rules.run_terminated）。

**v1 裁剪注记（spec §M6，决策面转用户/调度器）**：
  1. 物品 shopEntered 跨轮效果面：已实装（SHOP_ENTERED 84 descriptor；
     families.py:4813-5232 + 类型族；run_engine._shop_entered_all:1533）。
  2. 技能轮/子类轮（round 3/8/10 chooseOneShop）：已实装（openShop
     分支 shop.py:1177-1185 → showSkillShop/showSubclassShop；reroll=
     放弃选择+正常扣费，Shop.gd:714-747）。r8 的 tries+1 记账面已实现
     （S5.177-A，与商店选择无关）。
  3. storage=物品挂载区（真机 STORAGEBOX）：不参与战斗/几何/合成；
     卖/合成产物兜底去处。
  4. 玩家 HP：回合间保留（combat 终态修正面），startRound +轮增。
  5. 放置合法性（L1 §一/三）：bag 层互斥+63 格内；普通物品每格 ∈
     bag 容器格并集；背包类物品上禁叠背包类物品。auto_place=findPlaceForItem 语义
     （Inventory.gd:667-675：free cells × UP/RIGHT 面序）。

**S5.229 搜索接口（分叉 + 叶子评估）**：
  - `eng.snapshot(*, share_history=True)` → 独立副本（共享只读大对象
    =pool/对手源池数据/DB；深拷 rng 流与游标态；每次新建 memo）；
    `RunEngine.restore(snap)` = `snap.snapshot()`（可多次，三方独立）；
  - 叶子评估：`snap.fight(battle_seed=s, resample_opponent=k)`——
    显式 seed 可复现且不消耗 run rng；`resample_opponent` True=1 次/
    int n≥1=n 次额外对手抽取（同一分布的偏移采样，用于叶多样性）；
  - 跨进程：`pickle.dumps(eng.to_pickleable())`（战后快照的
    last_fight_result 含局部闭包，不可 pickle → to_pickleable 剥离）；
  - 自定义 OpponentSource 需实现 `_state_view()/_state_memo()`（或
    公开 `snapshot_state()`），否则退化整图 deepcopy（正确但慢）。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .board_state import gid_of
from .combat_prepare import card_chain_positions, card_chain_walk  # noqa: F401  (单源在 combat_prepare；走链消费面在此)
from .mutable_state import MutableState, RunConfig

SCHEMA_ROUND = "m6.round_outcome.v1"
SCHEMA_RUN = "m6.run_outcome.v1"

# 事件流类型（回合级，对齐 Shop.gd/Game.gd 动作面；数值冻结供批 2 obs）
EVT_ROLL = 1  # 当轮免费刷新（openShop 的 rollItems）
EVT_REROLL = 2  # 花金 reroll
EVT_BUY = 3  # 买槽
EVT_FREEZE = 4  # 冻结槽（reserve）
EVT_UNFREEZE = 5
EVT_SELL = 6  # 卖出自己物品
EVT_PLACE = 7  # 放置（buy 后落板）
EVT_FUSE = 8  # 熔炼结算（shopEnter）
EVT_COMBAT = 9  # 战斗（fight 动作）


class OpponentRoundData:
    """对手单轮数据（RunData.deserializeRound dict 面简化）。

    items：每件 {identifier/gid, x, y, rot 或 f}（gems/pd 数据面 B4——
    v1 保留字段但战斗装配不消费 socket 机制）。
    """

    def __init__(
        self,
        *,
        health: int = 25,
        stamina: int = 5,
        class_name: str = "Reaper",
        name: str = "",
        items: list[dict[str, Any]] | None = None,
        n_obs: int = 0,
        is_reflection: bool = False,
    ) -> None:
        self.health = health
        self.stamina = stamina
        self.class_name = class_name
        self.name = name
        self.items = items or []
        # S5.163：真机 obs 原始物品数（含宝石/背包类物品内容物；宝石不入装配面）——
        # opp obs 的 count 与之对齐（对手强度分层键不被宝石丢失干扰）。
        self.n_obs = int(n_obs)
        # S5.178：dark reflection（checkValidity=false，Game.gd:2780）→
        # 装配几何校验免检（vanilla "reflection" in roundData）。
        self.is_reflection = bool(is_reflection)

    def rows(self) -> list[list[int]]:
        """→ M4 布局行 [[gid, x, y, rot], ...]（f 面=rot=f*90 换算）。"""
        out = []
        for it in self.items:
            if "gid" in it:
                gid = it["gid"]
            else:
                gid = gid_of(it["identifier"])
            x, y = it["x"], it["y"]
            rot = it.get("rot")
            if rot is None:
                rot = it.get("f", 0) * 90
            out.append([gid, x, y, rot])
        return out


class OpponentSource:
    """对手源抽象（D Part）：按轮号提供对手 roundData。

    实现：
      - RoundTableSource：预置每轮对手数据（真 run cache/评测布局转）；
      - FixedLayoutSource：每轮同一定布局（M5 布局对风格评测）；
      - MockPoolSource：池内轮询（模拟 RunDatabase feasibleRuns 顺序取）；
      - MatchmakingSource：vanilla 匹配全链复刻（S5.175——sortOpponents
        + 游标顺序取 + isValid + handicap + dark reflection）；
      - EmpiricalOppSource（l3_selfplay）：真机战报 (round, wins) 分层池。

    wins 参数（S5.163）：玩家当前 wins——真机 matchmaking 以 wins 差为主
    项（RunDatabase.sortOpponents），经验对手源按 (round, wins) 分层采样；
    旧实现忽略该参数（默认 None）。

    **快照协议（S5.229，Search 前置）**：
      - ``snapshot_state()``：可变状态面（rng 流/游标/recent/handicap——
        不含只读大池）。返回对象内的引用可与本实例共享，需要独立性时
        由调用方 deepcopy（``snapshot_copy`` 已内建）；无状态源 → None；
      - ``restore_state(state)``：就地恢复上述状态（None → no-op）；
      - ``snapshot_copy(memo)``：快照用轻量副本——共享只读大数据
        （池/行数据），只拷可变状态。``RunEngine.snapshot()`` 传入与引擎
        同一 memo，保证跨对象共享/别名（如 mm.rng 与 run rng 同流）在
        副本图中保持一致。默认实现=整图 deepcopy（未知源保守路径）。
    """

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRoundData:
        raise NotImplementedError

    # ------------------------------------------------------------ 快照协议
    def snapshot_state(self) -> Any:
        """该源的**值快照**（不含只读大池；可跨时间保存/恢复）。

        实现契约（S5.229）：
          - 返回对象独立于本实例（内部引用已深拷）——调用后继续推进源
            不影响返回值；只读大池（对手池/行数据/validator.db）按
            引用共享，不进状态本体；
          - ``_state_view()`` = 活引用视图（内部）；`snapshot_copy` 走
            同一视图 + 引擎 memo，保证跨对象别名（如 mm.rng 与 run rng
            同流）在副本图内一致。
        """
        return copy.deepcopy(self._state_view(), self._state_memo({}))

    def restore_state(self, state: Any) -> None:
        """就地恢复 ``snapshot_state()`` / ``snapshot_copy`` 产出的状态。"""
        if state is None:
            return
        raise NotImplementedError(f"{type(self).__name__} 未实现 restore_state")

    def snapshot_copy(self, memo: dict[int, object] | None = None) -> "OpponentSource":
        """快照用轻量副本：共享只读大数据，独立可变状态。

        分派（按实现深度）：
          - ``_state_view()`` 非空（内置有状态源）→ 浅拷实例 + 状态值
            深拷；memo 与 ``RunEngine.snapshot()`` 共用——跨对象共享/别名
            保持一致；
          - ``_SNAPSHOT_STATELESS``（内置只读无状态源）→ 浅拷实例；
          - 其余自定义源：已实现公开 ``snapshot_state()`` 则用之（浅拷
            +状态深拷），否则整图 deepcopy（保守）。
        """
        memo = {} if memo is None else memo
        view = self._state_view()
        if view is not None:
            clone = copy.copy(self)
            memo[id(self)] = clone
            clone.restore_state(copy.deepcopy(view, self._state_memo(memo)))
            return clone
        if self._SNAPSHOT_STATELESS:
            clone = copy.copy(self)
            memo[id(self)] = clone
            return clone
        state = self.snapshot_state()
        if state is None:
            return copy.deepcopy(self, memo)
        clone = copy.copy(self)
        memo[id(self)] = clone
        clone.restore_state(copy.deepcopy(state, memo))
        return clone

    def _state_view(self) -> Any:
        """状态活引用视图（内部；默认无状态 → None）。"""
        return None

    def _state_memo(self, memo: dict[int, object]) -> dict[int, object]:
        """向 memo 注册可共享的只读大对象（子类覆写；默认无）。"""
        return memo

    _SNAPSHOT_STATELESS = False  # 只读无状态源标记（子类置 True）

    def next_candidate(self, round_num: int, wins: int | None = None) -> OpponentRoundData | None:
        """S5.178 装配几何重试：同轮下一候选（vanilla Game.gd:2641-2647
        再调 getNextOpponentData）。默认 None = 无候选（经验源/固定源/
        池尽 → fight() 接受当前候选并记账 problems）。

        MatchmakingSource 覆写：推进已排序池游标取下一只（**不重排**——
        sortOpponents 会重置 curOpponentIndex 并多耗引擎 shuffle 流）。
        """
        return None


class RoundTableSource(OpponentSource):
    """rounds dict {round: OpponentRoundData}；缺轮 → 末轮兜底。

    无状态源：rounds 行数据构造后只读 → 状态面为空（快照=浅拷实例）。"""

    _SNAPSHOT_STATELESS = True

    def __init__(self, rounds: dict[int, OpponentRoundData]) -> None:
        self.rounds = rounds

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRoundData:
        if round_num in self.rounds:
            return self.rounds[round_num]
        if not self.rounds:
            return OpponentRoundData(items=[])
        # 取 <=round 的最大轮（真机 feasibleRuns 过滤 getNumRounds()>=
        # curRound 后不存在的兜底=无候选 → dark reflection=同玩家快照；
        # 简化=末轮）
        avail = sorted(r for r in self.rounds if r <= round_num)
        if not avail:
            avail = sorted(self.rounds)
        return self.rounds[avail[-1]]


class FixedLayoutSource(OpponentSource):
    """每轮同一对手布局（M5 pairs 风格：rows [[gid,x,y,rot],...]）。

    无状态源：rows 构造后只读 → 状态面为空（快照=浅拷实例）。"""

    _SNAPSHOT_STATELESS = True

    def __init__(
        self,
        rows: list[list[int]],
        *,
        health: int = 25,
        stamina: int = 5,
        class_name: str = "Reaper",
    ) -> None:
        self.rows = rows
        self.health = health
        self.stamina = stamina
        self.class_name = class_name

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRoundData:
        items = []
        for r in self.rows:
            gid, x, y, rot = r
            items.append({"gid": gid, "x": x, "y": y, "rot": rot})
        return OpponentRoundData(
            health=self.health, stamina=self.stamina, class_name=self.class_name, items=items
        )


class MockPoolSource(OpponentSource):
    """模拟池轮询源：runs=[{(round): round_data}]，按轮号过滤取首个
    有效（RunDatabase.getNextOpponentDataFromPool 顺序取语义子集）。

    状态面=``_cursor``（runs 池只读共享）。"""

    def __init__(self, runs: list[RoundTableSource]) -> None:
        self.runs = runs
        self._cursor = 0

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRoundData:
        n = len(self.runs)
        for _ in range(n):
            run = self.runs[self._cursor % n]
            self._cursor += 1
            if self._has_round(run, round_num):
                return run.round_data(round_num)
        if n:
            return self.runs[0].round_data(round_num)
        return OpponentRoundData(items=[])

    def snapshot_state(self) -> dict[str, Any]:
        """游标态（runs 池只读共享，不进状态）。"""
        return {"cursor": int(self._cursor)}

    def restore_state(self, state: Any) -> None:
        if state is None:
            return
        self._cursor = int(state["cursor"])

    def _state_view(self) -> dict[str, Any]:
        return {"cursor": int(self._cursor)}

    @staticmethod
    def _has_round(run: RoundTableSource, round_num: int) -> bool:
        return round_num in run.rounds


class MatchmakingSource(OpponentSource):
    """vanilla 匹配全链对手源（S5.175 P0-1/P0-2）。

    每场战斗开场（Game.gd:2641 switchToCombat）时序：
      sortOpponents（feasible 过滤 + 引擎流 shuffle + 13 项 mmScore +
      升序）→ handicap（Game.gd:2607-2619）→ getNextOpponentData
      （游标顺序取首个 isValid；roundReduction 用上轮 items）→
      initOpponent 丢件（Game.gd:2776-2822）。

    参数：
      - pool：PoolRun 列表（sim.cache_runs.load_pool_runs / 测试构造）；
      - profile：MatchmakingProfile（模式/评分/runsStarted/runWins/身份）；
      - rng：Util.rng 面（mmScore 噪声/flip/丢件/职业平衡）；
      - shuffle_rng：引擎 shuffle 流（默认共用 rng；vanilla 双流独立）；
      - validator：RunValidator（isValid 逐轮校验；None → 不过滤）；
      - player_snapshot：Callable[[], dict] | None —— 玩家当轮快照
        {"health","stamina","items":[{"gid","x","y","rot"[,"gems"]}]}，
        dark reflection 数据源（serializeRound 口径）。

    每局开始调用 begin_run()（清 recentOpponent 记录；profile.runs_started
    由调用方推进）；未调用时 round 回退自动识别新局（防御）。
    """

    def __init__(
        self,
        pool: list[Any],
        *,
        profile: Any,
        rng: Any,
        shuffle_rng: Any = None,
        validator: Any = None,
        player_snapshot: Any = None,
        validate: bool = True,
        cache: Any = None,
    ) -> None:
        from .matchmaking import Matchmaker

        self.mm = Matchmaker(
            pool,
            profile=profile,
            rng=rng,
            shuffle_rng=shuffle_rng,
            validator=validator,
            validate=validate,
        )
        self.player_snapshot = player_snapshot
        self.cache = cache
        self._last_round = 0
        self.last_handicap: tuple[int, int] = (0, 0)
        self.last_round_data: dict[str, Any] | None = None
        self.last_reflection = False

    def begin_run(self) -> None:
        self.mm.start_run()
        self._last_round = 0

    def cache_salt(self, round_num: int) -> str:
        """候选集的附加键（默认空串＝整池）。

        同一池版本下候选集另有切分的源（按回合取档的课程池）覆写本方法，
        使各切分各自物化；空串表示该回合候选集就是整池。
        """
        return ""

    # ------------------------------------------------------------ 快照协议
    def _state_view(self) -> dict[str, Any]:
        """活引用视图：Matchmaker 实例 + source 级 last_* 字段。

        Matchmaker 内可变面：游标 cur_opponent_index / feasible_runs 列表
        （条目=PoolRun 引用）/ recent_opponent_runs 与 names / face_dark_
        reflection / faced_no_connection_dark_reflection / cur_round /
        stats / rng 与 shuffle_rng 流 / validator（含 _cache 与统计）/
        profile。只读大对象（pool、feasible/recent 内 PoolRun、
        validator.db）经 ``_state_memo`` 共享。
        """
        return {
            "mm": self.mm,
            "last_round": int(self._last_round),
            "last_handicap": tuple(self.last_handicap),
            "last_round_data": self.last_round_data,
            "last_reflection": bool(self.last_reflection),
        }

    def _state_memo(self, memo: dict[int, object]) -> dict[int, object]:
        """共享 PoolRun 池/条目与 validator.db（只读大数据）。"""
        mm = self.mm
        memo.setdefault(id(mm.pool), mm.pool)
        for run in mm.feasible_runs:
            memo.setdefault(id(run), run)
        for run in mm.recent_opponent_runs:
            memo.setdefault(id(run), run)
        v = mm.validator
        db = getattr(v, "db", None) if v is not None else None
        if db is not None:
            memo.setdefault(id(db), db)
        return memo

    def restore_state(self, state: Any) -> None:
        if state is None:
            return
        self.mm = state["mm"]
        self._last_round = int(state["last_round"])
        self.last_handicap = tuple(state["last_handicap"])
        self.last_round_data = state["last_round_data"]
        self.last_reflection = bool(state["last_reflection"])

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRoundData:
        if int(round_num) <= self._last_round:
            self.mm.start_run()  # 新局兜底（begin_run 未调时）
        self._last_round = int(round_num)
        wins_i = int(wins or 0)
        losses = max(0, int(round_num) - 1 - wins_i)
        self._match(int(round_num), wins_i)
        rr, drop = self.mm.handicap(int(round_num), wins=wins_i, losses=losses)
        self.last_handicap = (rr, drop)
        snap = self._snapshot()
        rd = self.mm.next_opponent(int(round_num), rr)
        if "reflection" in rd and snap is not None:
            rd["health"] = snap["health"]
            rd["stamina"] = snap["stamina"]
            rd["items"] = snap["items"]
        self.last_reflection = "reflection" in rd
        rd = self.mm.apply_handicap(rd, drop)
        self.last_round_data = rd
        return _pool_round_to_opponent(rd)

    def _match(self, round_num: int, wins_i: int) -> None:
        """按缓存取候选（命中走合成路径；未命中先物化档位再走旧算法）。

        缓存键 =（池版本 × 回合 × 段位档 × 模式门控），池版本由缓存承载；
        未命中时该键的首次开战由 `Matchmaker.sort_opponents` 逐位复现旧算法，
        之后的同键开战走 `sort_opponents_cached`。
        """
        if self.cache is None:
            self.mm.sort_opponents(int(round_num), wins_i)
            return
        cur_rating, we_are_unranked = self.mm._mode_gates()
        index, hit = self.cache.get(self.mm, int(round_num), cur_rating,
                                    we_are_unranked,
                                    self.cache_salt(int(round_num)))
        if hit:
            self.mm.sort_opponents_cached(index, int(round_num), wins_i)
        else:
            self.mm.sort_opponents(int(round_num), wins_i)

    def next_candidate(self, round_num: int, wins: int | None = None) -> OpponentRoundData | None:
        """S5.178 装配几何重试：同轮下一候选（不重排 feasible_runs）。

        vanilla Game.gd:2641-2647 while 循环内重复 getNextOpponentData：
        游标继续推进（本只已入 recentOpponentRuns——真机同样入表）。
        reflection 已面对过（last_reflection）或无轮次缓存 → None。
        """
        if self.last_round_data is None or self.last_reflection:
            return None
        rr, drop = self.last_handicap
        rd = self.mm.next_opponent(int(round_num), rr)
        snap = self._snapshot()
        if "reflection" in rd and snap is not None:
            rd["health"] = snap["health"]
            rd["stamina"] = snap["stamina"]
            rd["items"] = snap["items"]
        self.last_reflection = "reflection" in rd
        rd = self.mm.apply_handicap(rd, drop)
        self.last_round_data = rd
        return _pool_round_to_opponent(rd)

    def _snapshot(self) -> dict[str, Any] | None:
        if self.player_snapshot is None:
            return None
        from .matchmaking import encode_round_items

        raw = self.player_snapshot() or {}
        return {
            "health": int(raw.get("health", 25)),
            "stamina": int(raw.get("stamina", 5)),
            "items": encode_round_items(raw.get("items", [])),
        }


def _pool_round_to_opponent(rd: dict[str, Any]) -> OpponentRoundData:
    """匹配池 roundData（RunData 口径）→ OpponentRoundData。

    items：gid/x/y/f → gid/x/y/rot；socket 宝石下标（"g"）→ 宝石 identifier
    列表（DescriptorDB.gem_by_index 反查；空 socket 跳过）——与 fight() 的
    rd.items["gems"] 消费面（str 过滤）对齐。
    """
    from .matchmaking import DescriptorDB

    db = _POOL_DB
    if db is None:
        db = DescriptorDB()
        globals()["_POOL_DB"] = db
    items = []
    for it in rd.get("items") or []:
        entry: dict[str, Any] = {
            "gid": int(it["gid"]),
            "x": int(it["x"]),
            "y": int(it["y"]),
            "rot": int(it.get("f", 0)) * 90,
        }
        gems = it.get("g") or []
        names = []
        for gi in gems:
            if int(gi) == db.empty_socket_id:
                continue
            gid = db.gem_by_index.get(int(gi))
            info = db.get(gid) if gid is not None else None
            if info is not None:
                names.append(info.name)
        if names:
            entry["gems"] = names
        pd = it.get("pd")
        if isinstance(pd, str) and pd:
            entry["pd"] = pd  # S5.178 MagicRing 持久位（RunData 字符串）
        items.append(entry)
    cls_idx = rd.get("class", 1)
    from .matchmaking import CLASS_NAMES

    if isinstance(cls_idx, str):
        cls_name = cls_idx
    else:
        cls_name = CLASS_NAMES[int(cls_idx)] if 0 <= int(cls_idx) < len(CLASS_NAMES) else "Reaper"
    return OpponentRoundData(
        health=int(rd["health"]),
        stamina=int(rd["stamina"]),
        class_name=cls_name,
        name=str(rd.get("name") or ""),
        items=items,
        is_reflection=("reflection" in rd),
    )


_POOL_DB = None


# ======================================================================
# 整局引擎
# ======================================================================


class RunEngine(MutableState):
    """一局完整模拟（shop 动作期 + 战斗期交替）。

    用法：
      eng = RunEngine(RunConfig(seed=1))
      act = eng.start_run(opponent_source)
      每轮动作：eng.buy(slot, x, y, rot) / eng.reroll() / eng.freeze(slot)
      / eng.sell(uid) / eng.fight() —— 每动作返回事件 dict；fight 结束
      推进到下一轮（自动 start_round+刷新）。
      终局：run_terminated → eng.finish() → run_outcome dict（E 面冻结）。
      survival 状态：eng.survival_mode（10 胜续打中）/ eng.has_survived()
      （打到轮 19 且 tries>0）；默认 RunConfig.survival=True（训练语境）。

    推进本体在 `sim/mutable_state.py::MutableState`（盘面几何 `sim.board_state.PlayerBoard`、
    物品操作 `sim.item_actions.ItemActions`、战斗装配 `sim.combat_prepare.CombatPrepare`
    三处单源组合）。本类只补整局引擎特有的三面：**对手源**（按轮取对手数据）、
    **快照面**（分叉与跨进程）与**终局档案面**（`finish`／`board_view`）。
    """


    def start_run(self, opponent: OpponentSource) -> dict[str, Any]:
        """注入对手源并开始新局（`startFreshRun` ＋ 第 1 轮开 shop）。"""
        self.opponent = opponent
        return self.start()


    # ------------------------------------------------------------ 快照面
    def snapshot(self, *, share_history: bool = True) -> "RunEngine":
        """快速快照（fast path；S5.227 原型固化，S5.229 P1）。

        成本量级 0.2-0.4 ms（naive deepcopy 67-71 ms；共享池代替重拷）。

        共享/独立语义：
          - **共享（只读）**：``self.pool``（ShopPool 构造后只读；
            ``_cand_cache`` 是纯函数 memo）、对手源的只读大池/行数据
            （见 ``OpponentSource.snapshot_copy``）；``share_history=True``
            时另共享 obs 历史面 ``last_fight_result`` / ``last_fight_stats``
            / ``last_opp_rd``（只读引用，不参与后续机制推进）；
          - **独立**：run rng 流、对手源游标/采样 rng/recent/handicap、
            金币/HP/棋盘/shop/trade/crafting 全部状态。

        每次调用新建 memo（内部细节，不对外暴露）——禁止复用 memo
        （S5.227 实测：复用会把首轮副本当已拷贝对象返回，出现伪 0.0 ms
        假象与状态串流）。返回副本可独立推进，原文不受影响。
        跨进程序列化见 ``to_pickleable()``；从快照恢复见 ``restore()``。
        """
        memo: dict[int, object] = {}
        if self.pool is not None:
            memo[id(self.pool)] = self.pool
        if self.opponent is not None:
            memo[id(self.opponent)] = self.opponent.snapshot_copy(memo)
        if share_history:
            for attr in ("last_fight_result", "last_fight_stats", "last_opp_rd"):
                obj = getattr(self, attr, None)
                if obj is not None:
                    memo[id(obj)] = obj
        return copy.deepcopy(self, memo)

    @classmethod
    @classmethod
    def restore(cls, snapshot: "RunEngine") -> "RunEngine":
        """从快照恢复出全新独立引擎（可重复调用；快照自身不被推进）。

        恢复出的引擎与快照、原文三方独立（RNG/游标/金币/棋盘/shop 状态
        全独立，只读池共享）——等价于 ``snapshot.snapshot()``。
        """
        return snapshot.snapshot()

    def to_pickleable(self) -> "RunEngine":
        """返回可跨进程 pickle 的快照副本（S5.229 P4，路线 C 前置）。

        ``last_fight_result`` 携带 ``GameContext.register`` 的局部闭包
        （``<locals>.wrapped``，S5.227 实测 8 个）——Python pickle 无法
        序列化局部对象；本方法快照后剔除该字段（``last_fight_stats`` /
        ``last_opp_rd`` 保留，obs 战斗统计/对手面不缺失）。其余字段
        （含 ``shop.on_refreshed`` bound method）pickle 实测通过；
        战斗历史不可传时的替代：重放到该时点或接受叶评估无历史。

        注意：对手源以 lambda/闭包作 ``player_snapshot`` 时仍不可 pickle
        （改用模块级函数或 bound method）。
        """
        snap = self.snapshot()
        snap.last_fight_result = None
        return snap

    # ------------------------------------------------------------ 熔炼
    # ------------------------------------------------------------ 输出面
    def board_view(self) -> dict[str, Any]:
        """玩家棋盘快照（E 面/批 2 obs 引用；镶嵌态宝石经宿主 `gems` 面表达）。"""
        return {
            "items": [
                {
                    "uid": it.uid,
                    "item": it.identifier,
                    "x": it.x,
                    "y": it.y,
                    "rot": it.rot,
                    "bag": it.is_bag,
                    "placed": it.placed,
                    "gems": list(it.gems),
                }
                for it in self.board.items
                if not it.is_socketed
            ],
        }

    def finish(self) -> dict[str, Any]:
        """run_outcome schema（m6.run_outcome.v1，键序冻结）。"""
        return {
            "schema": SCHEMA_RUN,
            "seed": self.cfg.seed,
            "class": self.class_name,
            "round": self.round,
            "wins": self.wins,
            "losses": self.losses,
            "tries": self.tries,
            "gold": self.gold,
            "max_health": self.max_health,
            "cur_health": self.cur_health,
            "terminated": self.finished,
            "n_rounds": len(self.round_logs),
            "round_results": list(self.round_results),
            "rounds": list(self.round_logs),
            "fights": list(self.fight_log),
            "board": self.board_view(),
        }
