"""sim.room_league —— S5.269 房间联赛：原版 Lobbies 大厅语义的 cross-play 复刻。

权威源码（行号 = 825/work/decrypted_src_vanilla_1.1.9b/Utility/）：
  * Lobbies.gd:1400-1403 五个罚表常量 + hostRematch；
  * Lobbies.gd:1407-1483 pickOpponent（候选过滤/2 人房/prioritizeHost/
    五模式 score/防背靠背 +100/score 最小者当选）；
  * Lobbies.gd:1485-1493 getRematchPenalty（按「上次相遇至今轮数」查表）；
  * Lobbies.gd:429-442 getNextOpponentData（非空 pick → opponentHistory
    push_back；null → dark reflection 兜底，不进历史）；
  * Lobbies.gd:1663-1680 recalculateRanking（按 currentWins 降序，同分并列）；
  * Interface/Lobbies/LobbyMemberData.gd:71-99 getWinsAtRound/getLossesAtRound
    （前 roundNum 轮结果区间的胜/负计数）+ :96-131 setResultsFromString
    （tries 记账：Win 保持、Loss −1、下限 0）；
  * Utility/CustomRules.gd:17-38 九项规则默认值。

本模块语义（P0 cross-play 离线联赛）：
  * member = 名字 + 每回合 build（`MemberRound`：rows 行表 + health/stamina，
    与 `sim.duel_batch` / 池 `PoolRun` 口径互通）；
  * 每轮：每个成员**独立**调用 pickOpponent（原版每客户端本地匹配——
    配对不必两两对称），得到自己的攻击对象；无候选 → None（原版回落
    dark reflection，本模块记「轮空」不占历史）；
  * 对战 = 双朝向固定种子（`seeds_per_duel` 个 seed × 两朝向；side0
    系统性优势在等强度处相消——同 layout_pair_experiment 口径），
    聚合给攻击方：胜场多 → Win / 相等 → Draw / 少 → Loss；
  * 记分板 = wins/losses/draws/HP 收支 + tries 记账 + 名次（同分并列）；
  * 统计 = 逐轮曲线 + 有序对 WR 矩阵（Wilson CI）+ Bradley-Terry 排名。

确定性：同 seed + 同成员/轮次顺序 → 逐场结果一致（battle seed 由
`room_seed, round, 攻方 id, 守方 id` 派生的独立流生成，不依赖 dict 序）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable, Iterable, Sequence

from .board_parse import assemble, bag_first_order, parse_layout
from .combat import MAX_EVENTS_DEFAULT, SimEngine, SimSetup
from .complete_graph import canonical_layout
from .duel_stats import wilson_ci
from .inventory_hooks import max_stamina_of_placements
from .rng import RngApi, Xoshiro256StarStar

# ---------------------------------------------------------------------------
# 常量（逐字对齐 Lobbies.gd:1400-1403）
# ---------------------------------------------------------------------------

WIN = 0        # Game.RoundResult.Win（Game.gd:115-120）
LOSS = 1       # Game.RoundResult.Loss
DRAW = 2       # Game.RoundResult.Draw
RUN_OVER = 3   # Game.RoundResult.RunOver（未打/终局）

REMATCH_PENALTY = [1.0, 0.7, 0.4, 0.1, 0.0]
REMATCH_ROUND_ROBIN = [float(x) for x in range(18, 1, -1)]   # 18..2
REMATCH_EVEN_STATS = [3.0, 2.0, 1.0, 0.0]
REMATCH_STRONGEST = [0.8, 0.4, 0.2, 0.0]   # 源码定义；pickOpponent 未用（见下）
HOST_REMATCH = [0.0, 0.0, 0.0, 0.0, 0.2, 0.4, 0.6, 0.8, 1.0]

BACK_TO_BACK_PENALTY = 100.0               # Lobbies.gd:1445-1448
MAX_TRIES_LOBBIES = 5                      # Game.MAX_TRIES_LOBBIES=MAX_TRIES


class MatchMode(IntEnum):
    """Lobbies.gd:108 MatchMaking 枚举（PrioritizeHost=16 是独立位）。"""

    RANDOM = 0
    ELIMINATION = 1
    ROUND_ROBIN = 2
    EVEN_STATS = 3
    STRONGEST = 4


PRIORITIZE_HOST_BIT = 16


def get_array_element(array: Sequence[Any], index: int,
                      default: Any = None) -> Any:
    """Util.getArrayElement（Util.gd:455-459）：越上界 → default；
    负索引沿用 Godot/Python 的「从尾取」（-1 = 末元素）。"""
    if index > len(array) - 1:
        return default
    if index < -len(array):
        return default
    return array[index]


def _flip(rng: Any, chance: float) -> bool:
    """Util.flip（Util.gd:1010-1011）= Util.rng.randf() <= chance。"""
    return float(rng.randf()) <= float(chance)


def _randf_range(rng: Any, a: float, b: float) -> float:
    """Util.rng.randf_range（sim.rng.RngApi 同 Godot 语义：a + (b-a)*randf）。"""
    return float(rng.randf_range(a, b))


# ---------------------------------------------------------------------------
# 成员与单轮 build
# ---------------------------------------------------------------------------

@dataclass
class MemberRound:
    """成员单轮 build（rows=[[gid,x,y,rot],...]，与 duel_batch 行口径一致）。"""

    rows: list[list[int]] = field(default_factory=list)
    health: float = 25.0
    # None = 由装配面派生（5 + Stamina Sack 数，duel_batch 同款）；池
    # 来源轮数据显式给值（RunDatabase.gd:575 序列化口径）
    stamina: float | None = None

    @classmethod
    def from_pool_round(cls, rd: Any) -> "MemberRound":
        """池 `PoolRound`（sim.matchmaking）→ MemberRound（f→rot 换算）。"""
        rows: list[list[int]] = []
        for it in getattr(rd, "items", []) or []:
            if "gid" not in it:
                continue
            rot = it.get("rot")
            if rot is None:
                rot = int(it.get("f", 0)) * 90
            rows.append([int(it["gid"]), int(it["x"]), int(it["y"]),
                         int(rot)])
        return cls(rows=rows, health=float(rd.health),
                   stamina=float(rd.stamina))


class RoomMember:
    """房间成员 = 名字 + 每轮 build + 本轮记分（原版 LobbyMemberData 子集）。

    rounds：1-based dict {round: MemberRound}（缺轮 = 该轮无 build，原版
    memberData.getRoundData(r) 为空 → 不进入候选池）；
    results：1-based dict {round: RoundResult}（未打默认 RUN_OVER）；
    tries：-loss 递减（setResultsFromString 记账：Win 保持 / Loss −1 /
    下限 0）；steam_id 用于与原版罚表语义对齐（历史记录存 id）。
    """

    def __init__(self, name: str, rounds: dict[int, MemberRound] | None = None,
                 *, steam_id: int | None = None, class_name: str = "Reaper",
                 max_tries: int = MAX_TRIES_LOBBIES) -> None:
        self.name = str(name)
        self.rounds: dict[int, MemberRound] = dict(rounds or {})
        self.steam_id = (abs(hash(self.name)) % (2 ** 31)
                         if steam_id is None else int(steam_id))
        self.class_name = class_name
        self.max_tries = int(max_tries)
        self.results: dict[int, int] = {}
        self.tries = int(max_tries)
        # 记分累计（HP 收支为逐场战斗双方 HP 之和）
        self.hp_for = 0.0
        self.hp_against = 0.0
        self.fights = 0

    # ------------------------------------------------------------ 数据面
    def build_at(self, round_num: int) -> MemberRound | None:
        return self.rounds.get(int(round_num))

    def has_round(self, round_num: int) -> bool:
        return int(round_num) in self.rounds

    def result_at(self, round_num: int) -> int:
        return int(self.results.get(int(round_num), RUN_OVER))

    def wins_at_round(self, round_num: int) -> int:
        """getWinsAtRound（LobbyMemberData.gd:71-76）：前 roundNum 轮中 Win 数。

        调用惯例 = 当前轮 Game.curRound（本轮尚未出结果 → RUN_OVER 不计数）。"""
        return sum(1 for r in range(1, int(round_num) + 1)
                   if self.result_at(r) == WIN)

    def losses_at_round(self, round_num: int) -> int:
        """getLossesAtRound（:90-95）：前 roundNum 轮中 Loss 数。"""
        return sum(1 for r in range(1, int(round_num) + 1)
                   if self.result_at(r) == LOSS)

    def current_wins(self) -> int:
        return sum(1 for x in self.results.values() if x == WIN)

    def current_losses(self) -> int:
        return sum(1 for x in self.results.values() if x == LOSS)

    def current_draws(self) -> int:
        return sum(1 for x in self.results.values() if x == DRAW)

    # ------------------------------------------------------------ 记分
    def record_result(self, round_num: int, result: int) -> None:
        """setResultsFromString 单轮记账（LobbyMemberData.gd:110-131）。"""
        self.results[int(round_num)] = int(result)
        if int(result) == LOSS:
            self.tries = max(0, self.tries - 1)


# ---------------------------------------------------------------------------
# 匹配层（pickOpponent 逐步对齐）
# ---------------------------------------------------------------------------

class LobbyMatchmaker:
    """逐字对齐 Lobbies.pickOpponent（跨成员独立匹配）。

    每个成员一条独立 rng 流（原版每客户端一条 Util.rng；sim 里按
    成员序号从 room seed 派生，消费次序 = 成员加入序 × 轮序）。
    histories[i] = 成员 i 的 opponentHistory（steam_id 列表，非空选择
    逐轮 push；轮空不占位——与 getNextOpponentData 一致）。
    """

    _TABLES = {
        MatchMode.RANDOM: REMATCH_PENALTY,
        MatchMode.ELIMINATION: REMATCH_PENALTY,
        MatchMode.ROUND_ROBIN: REMATCH_ROUND_ROBIN,
        MatchMode.EVEN_STATS: REMATCH_EVEN_STATS,
        MatchMode.STRONGEST: REMATCH_PENALTY,   # 源码同用基础表（_Strongest 未接线）
    }

    def __init__(self, members: Sequence[RoomMember], *,
                 mode: MatchMode | int = MatchMode.RANDOM,
                 prioritize_host: bool = False, host: int = 0,
                 seed: int = 0) -> None:
        self.members = list(members)
        self.mode = MatchMode(int(mode) & 0xFF)
        self.prioritize_host = bool(prioritize_host)
        self.host = int(host)
        self.histories: list[list[int]] = [[] for _ in self.members]
        self.rngs = [RngApi(Xoshiro256StarStar((int(seed) * 1000003 + i)
                                               & ((1 << 64) - 1)))
                     for i in range(len(self.members))]

    # ------------------------------------------------------------ 查询
    def _possible(self, chooser: int, cur_round: int) -> list[int]:
        """候选池（Lobbies.gd:1409-1417）：非自己 + 本轮有 build。"""
        return [i for i in range(len(self.members))
                if i != chooser and self.members[i].has_round(cur_round)]

    def rematch_penalty(self, chooser: int, opp: int, cur_round: int) -> float:
        """getRematchPenalty（Lobbies.gd:1485-1493）。"""
        penalties = self._TABLES.get(self.mode, REMATCH_PENALTY)
        hist = self.histories[chooser]
        default = get_array_element(penalties, len(hist), penalties[-1])
        last = _find_last(hist, self.members[opp].steam_id)
        if last == -1:
            return float(default)
        ago = int(cur_round) - (last + 1) - 1
        return float(get_array_element(penalties, ago, default))

    def score(self, chooser: int, opp: int, cur_round: int
              ) -> tuple[float, dict[str, float]]:
        """候选 score（Lobbies.gd:1443-1480，逐步对齐；rng 已在外部消费）。

        返回 (score, components)；components 便于单测断言各项贡献。
        注意：随机噪声在 pick_opponent 内、按候选序逐次消费 randf_range
        （与源码 for 循环内调用一致）；本函数不含随机项消费。"""
        me = self.members[chooser]
        other = self.members[opp]
        comp: dict[str, float] = {"back_to_back": 0.0, "noise": 0.0,
                                  "even_stats": 0.0, "elimination": 0.0,
                                  "win_rate": 0.0, "rematch": 0.0}
        score = 0.0
        hist = self.histories[chooser]
        # 防背靠背（:1445-1448）：本地历史最近两轮均为同一对手 → +100
        if len(hist) >= 2 and hist[-1] == other.steam_id \
                and hist[-2] == other.steam_id:
            score += BACK_TO_BACK_PENALTY
            comp["back_to_back"] = BACK_TO_BACK_PENALTY
        rng = self.rngs[chooser]
        if self.mode == MatchMode.RANDOM:
            noise = [0.5]
            upper = get_array_element(noise, len(self.members) - 3, noise[-1])
            noise_v = _randf_range(rng, 0.0, float(upper))
            score += noise_v
            comp["noise"] = noise_v
            pen = self.rematch_penalty(chooser, opp, cur_round)
            score += pen
            comp["rematch"] = pen
        elif self.mode == MatchMode.ROUND_ROBIN:
            noise_v = _randf_range(rng, 0.0, 0.1)
            score += noise_v
            comp["noise"] = noise_v
            pen = self.rematch_penalty(chooser, opp, cur_round)
            score += pen
            comp["rematch"] = pen
        elif self.mode == MatchMode.EVEN_STATS:
            noise_v = _randf_range(rng, 0.0, 0.1)
            score += noise_v
            comp["noise"] = noise_v
            win_dif = (other.wins_at_round(cur_round)
                       - me.wins_at_round(cur_round))
            score += abs(win_dif)
            comp["even_stats"] = float(abs(win_dif))
            pen = self.rematch_penalty(chooser, opp, cur_round)
            score += pen
            comp["rematch"] = pen
        elif self.mode == MatchMode.ELIMINATION:
            noise_v = _randf_range(rng, 0.0, 0.5)
            score += noise_v
            comp["noise"] = noise_v
            pen = self.rematch_penalty(chooser, opp, cur_round)
            score += pen
            comp["rematch"] = pen
            if other.losses_at_round(cur_round) > 5:
                score += 0.5
                comp["elimination"] = 0.5
        elif self.mode == MatchMode.STRONGEST:
            noise_v = _randf_range(rng, 0.0, 0.1)
            score += noise_v
            comp["noise"] = noise_v
            win_rate = other.wins_at_round(cur_round) / float(cur_round)
            score += win_rate
            comp["win_rate"] = win_rate
            pen = self.rematch_penalty(chooser, opp, cur_round)
            score += pen
            comp["rematch"] = pen
        else:  # pragma: no cover - IntEnum 防越界
            raise ValueError(f"未知 MatchMode: {self.mode!r}")
        return score, comp

    # ------------------------------------------------------------ 选择
    def pick_opponent(self, cur_round: int, chooser: int) -> int | None:
        """pickOpponent（Lobbies.gd:1407-1483）→ 成员下标；无候选 = None。"""
        if len(self.members) == 1:
            return None
        possible = self._possible(chooser, cur_round)
        if not possible:
            return None
        if len(self.members) == 2:
            return possible[0]
        if self.prioritize_host and chooser != self.host \
                and self.host in possible:
            hist = self.histories[chooser]
            host_id = self.members[self.host].steam_id
            last_met = _find_last(hist, host_id)
            ago = len(hist) if last_met == -1 else \
                int(cur_round) - (last_met + 1) - 1
            # 原版直接 hostRematch[ago]；越界防御（ago≥表长 → 末元素=1.0）
            prob = get_array_element(HOST_REMATCH, int(ago), HOST_REMATCH[-1])
            if _flip(self.rngs[chooser], float(prob)):
                return self.host
        min_score = 1000000.0
        best: int | None = None
        for opp in possible:          # 迭代序 = 成员加入序（确定性）
            sc, _comp = self.score(chooser, opp, cur_round)
            if sc < min_score:        # 严格小于 → 平局保首个（源码同）
                min_score = sc
                best = opp
        return best

    def record_pick(self, chooser: int, opp: int | None) -> None:
        """getNextOpponentData（Lobbies.gd:434-442）：非空选择 → push 历史。"""
        if opp is not None:
            self.histories[chooser].append(self.members[opp].steam_id)


def _find_last(hist: Sequence[int], value: int) -> int:
    """Array.find_last：最后一个匹配下标；无 → -1。"""
    for i in range(len(hist) - 1, -1, -1):
        if hist[i] == value:
            return i
    return -1


# ---------------------------------------------------------------------------
# 对战（双朝向固定种子）
# ---------------------------------------------------------------------------

def _mix_seed(*parts: int) -> int:
    x = 0x9E3779B97F4A7C15
    for p in parts:
        x = (x ^ (int(p) & ((1 << 64) - 1))) & ((1 << 64) - 1)
        x = (x * 0xBF58476D1CE4E5B9) & ((1 << 64) - 1)
    return x


def battle_seeds(seed: int, round_num: int, a_id: int, b_id: int,
                 n: int) -> list[int]:
    """派生 (room_seed, round, 攻方, 守方) 的 n 个战斗 seed（确定性）。"""
    rng = RngApi(Xoshiro256StarStar(_mix_seed(seed, round_num, a_id, b_id)))
    return [int(rng.gen.next_u64() % (2 ** 32)) for _ in range(int(n))]


def _build_side(mr: MemberRound, *, side: str
                ) -> tuple[SimSetup, list[str]]:
    """一方装配。duel-3：卡链键双侧装；背包类物品先序只作用于 **b 侧（对手位）**
    ——a 侧=side0/player 保序（主链 Game.gd:2792/2844 语义）。"""
    from .combat_prepare import _attach_card_chain_specs, _attach_charge_specs
    rows = [list(r) for r in mr.rows]
    placements, problems = parse_layout(rows)
    # S5.464：装配面按图内规范序重排——同图 ⇒ 同序；parse 剔行先按 keep
    # 对齐（同 duel_batch 口径）再经同一 `perm` 重排。
    keep: list[int] | None = None
    if len(placements) != len(rows):
        keep = []
        for i, row in enumerate(rows):
            pl_i, pb_i = parse_layout([row])
            if pl_i and not pb_i:
                keep.append(i)
        if len(keep) != len(placements):
            raise ValueError(
                f"{side} 侧平行列表与 placements 对齐失败"
                f"（rows={len(rows)} placements={len(placements)}"
                f" kept={len(keep)}）")
    rows_k = [rows[i] for i in keep] if keep is not None else rows
    cl = canonical_layout(rows_k)
    perm = list(cl.perm)
    placements = [placements[i] for i in perm]
    if side == "b":
        placements, bf = bag_first_order(placements)
        perm = [perm[i] for i in bf]
    setup = assemble(placements)
    # S5.454 duel-2：charge 反查面默认装配（对齐主链 M6；room_league 无
    # socket/pd 数据面——已知缺口见 S5.454 报告 §一）
    _attach_charge_specs(setup.items, placements, 0)
    # S5.454 duel-3：卡链实例键（Deck of Cards 链几何面）
    _attach_card_chain_specs(setup.items, placements, 0)
    stamina = max_stamina_of_placements(placements)
    if mr.stamina is not None:
        stamina = float(mr.stamina)
    out = SimSetup(items=setup.items, placements=placements,
                   health=float(mr.health), stamina=float(stamina),
                   src_perm=perm)
    return out, [f"{side}: {p}" for p in problems]


def duel(a: MemberRound, b: MemberRound, seeds: Sequence[int], *,
         below_master: bool = True, max_events: int = MAX_EVENTS_DEFAULT
         ) -> dict[str, Any]:
    """a(side0) vs b(side1) × seeds → 聚合读数（a 视角）。

    返回：{seeds, wins_a, wins_b, draws, hp_a, hp_b, duration, problems,
    per_seed}（win_a = side0 胜场数；Draw 只在 max_events 截断时出现）。
    """
    sa, pa = _build_side(a, side="a")
    sb, pb = _build_side(b, side="b")
    engine = SimEngine(seed=0, below_master=below_master,
                       max_events=max_events)
    wins_a = wins_b = draws = 0
    hp_a = hp_b = 0.0
    duration = 0.0
    per_seed: list[dict[str, Any]] = []
    for s in seeds:
        engine.seed = int(s)
        # 双朝向（同 seed 两次）：layout_pair_experiment.run_duel 口径——
        # sim 战斗核 side0 系统性优势在等强度处相消
        r1 = engine.run(sa, sb)      # a = side0
        r2 = engine.run(sb, sa)      # a = side1
        tr1 = bool(r1.ctx is not None and not r1.ctx.fight_ended)
        tr2 = bool(r2.ctx is not None and not r2.ctx.fight_ended)
        wa = int(r1.winner == 0) + int(r2.winner == 1)
        wb = int(r1.winner == 1) + int(r2.winner == 0)
        if tr1 or tr2:
            draws += 1
        wins_a += wa
        wins_b += wb
        hp_a += float(r1.player_hp) + float(r2.opponent_hp)
        hp_b += float(r1.opponent_hp) + float(r2.player_hp)
        duration += float(r1.duration) + float(r2.duration)
        per_seed.append({"seed": int(s), "wins_a": wa, "wins_b": wb,
                         "winner0": int(r1.winner),
                         "winner1": int(r2.winner),
                         "hp_a": float(r1.player_hp) + float(r2.opponent_hp),
                         "hp_b": float(r1.opponent_hp) + float(r2.player_hp),
                         "truncated": tr1 or tr2})
    n = max(1, len(seeds))
    return {
        "seeds": [int(s) for s in seeds],
        "wins_a": int(wins_a), "wins_b": int(wins_b), "draws": int(draws),
        "hp_a": float(hp_a), "hp_b": float(hp_b),
        "duration": float(duration) / (2 * n),
        "problems": pa + pb,
        "per_seed": per_seed,
    }


def aggregate_result(wins_a: int, wins_b: int, draws: int = 0) -> int:
    """双朝向聚合 → 攻方 RoundResult（Win/Draw/Loss）。"""
    if draws and wins_a == wins_b:
        return DRAW
    if wins_a > wins_b:
        return WIN
    if wins_a < wins_b:
        return LOSS
    return DRAW


# ---------------------------------------------------------------------------
# 房间驱动（P0 cross-play 离线）
# ---------------------------------------------------------------------------

@dataclass
class RoomConfig:
    mode: MatchMode | int = MatchMode.RANDOM
    prioritize_host: bool = False
    host: int = 0
    rounds: int = 18
    seed: int = 20260913
    seeds_per_duel: int = 8
    max_events: int = MAX_EVENTS_DEFAULT
    collect_per_seed: bool = False


class RoomLeague:
    """P0 房间联赛：逐轮独立匹配 + 双朝向对战 + 记分板。"""

    def __init__(self, members: Sequence[RoomMember], *,
                 config: RoomConfig | None = None) -> None:
        self.cfg = config or RoomConfig()
        self.members = list(members)
        self.mm = LobbyMatchmaker(self.members, mode=self.cfg.mode,
                                  prioritize_host=self.cfg.prioritize_host,
                                  host=self.cfg.host, seed=self.cfg.seed)
        self.round_logs: list[dict[str, Any]] = []
        # 有序对累计（i→j 的逐场胜负，双朝向 per seed 记两场）
        n = len(self.members)
        self.pair_wins = [[0] * n for _ in range(n)]
        self.pair_losses = [[0] * n for _ in range(n)]
        self.hp_for = [0.0] * n
        self.hp_against = [0.0] * n

    # ------------------------------------------------------------ 单轮
    def play_round(self, round_num: int) -> dict[str, Any]:
        """一轮：逐成员 pick → 对战 → 记分；返回该轮日志。"""
        picks: dict[int, int | None] = {}
        for i in range(len(self.members)):
            if not self.members[i].has_round(round_num):
                picks[i] = None
                continue
            if self.members[i].tries <= 0:
                picks[i] = None          # 淘汰（tries 归零）不再出战
                continue
            pick = self.mm.pick_opponent(round_num, i)
            if pick is not None and self.members[pick].tries <= 0:
                pick = None              # 淘汰者不接战
            if pick is not None and not self.members[pick].has_round(
                    round_num):
                pick = None
            picks[i] = pick
            self.mm.record_pick(i, pick)
        duels: list[dict[str, Any]] = []
        for i in sorted(picks):
            j = picks[i]
            if j is None:
                continue
            mr_i = self.members[i].build_at(round_num)
            mr_j = self.members[j].build_at(round_num)
            if mr_i is None or mr_j is None:
                continue
            seeds = battle_seeds(self.cfg.seed, round_num,
                                 self.members[i].steam_id,
                                 self.members[j].steam_id,
                                 self.cfg.seeds_per_duel)
            d = duel(mr_i, mr_j, seeds, max_events=self.cfg.max_events)
            res = aggregate_result(d["wins_a"], d["wins_b"], d["draws"])
            self.members[i].record_result(round_num, res)
            # 有序对矩阵按**逐场**累计（双朝向每 seed 2 场）
            self.pair_wins[i][j] += d["wins_a"]
            self.pair_losses[i][j] += d["wins_b"]
            self.pair_wins[j][i] += d["wins_b"]
            self.pair_losses[j][i] += d["wins_a"]
            self.hp_for[i] += d["hp_a"]
            self.hp_against[i] += d["hp_b"]
            self.hp_for[j] += d["hp_b"]
            self.hp_against[j] += d["hp_a"]
            self.members[i].hp_for += d["hp_a"]
            self.members[i].hp_against += d["hp_b"]
            self.members[j].hp_for += d["hp_b"]
            self.members[j].hp_against += d["hp_a"]
            self.members[i].fights += 2 * len(seeds)
            self.members[j].fights += 2 * len(seeds)
            entry = {
                "a": i, "b": j,
                "a_name": self.members[i].name, "b_name": self.members[j].name,
                "result_a": res,
                "wins_a": d["wins_a"], "wins_b": d["wins_b"],
                "draws": d["draws"], "hp_a": d["hp_a"], "hp_b": d["hp_b"],
                "n_fights": 2 * len(seeds),
                "seeds": d["seeds"] if self.cfg.collect_per_seed else None,
                "per_seed": d["per_seed"] if self.cfg.collect_per_seed
                else None,
                "problems": d["problems"],
            }
            duels.append(entry)
        log = {"round": int(round_num), "picks": picks, "duels": duels,
               "standings": self.standings()}
        self.round_logs.append(log)
        return log

    def run(self, rounds: int | None = None) -> dict[str, Any]:
        n_rounds = int(self.cfg.rounds if rounds is None else rounds)
        for r in range(1, n_rounds + 1):
            self.play_round(r)
        return self.outcome()

    # ------------------------------------------------------------ 输出
    def standings(self) -> list[dict[str, Any]]:
        """名次表（recalculateRanking 口径：按 wins 降序，同分并列）。"""
        rows = [{
            "index": i, "name": m.name, "steam_id": m.steam_id,
            "wins": m.current_wins(), "losses": m.current_losses(),
            "draws": m.current_draws(), "tries": m.tries,
            "hp_for": m.hp_for, "hp_against": m.hp_against,
            "n_fights": m.fights,
        } for i, m in enumerate(self.members)]
        rows.sort(key=lambda x: (-x["wins"], x["name"]))
        last_rank, last_wins = 1, None
        for it, row in enumerate(rows):
            if row["wins"] == last_wins:
                row["rank"] = last_rank
            else:
                row["rank"] = it + 1
                last_rank, last_wins = it + 1, row["wins"]
        return rows

    def curve(self) -> list[dict[str, Any]]:
        """逐轮累计曲线：{round, per_member[wins,...]}（按成员下标）。"""
        out = []
        for log in self.round_logs:
            r = int(log["round"])
            out.append({
                "round": r,
                "wins": [m.wins_at_round(r) for m in self.members],
                "losses": [m.losses_at_round(r) for m in self.members],
                "tries": [m.tries for m in self.members],
            })
        return out

    def pairwise_wr(self) -> list[dict[str, Any]]:
        """有序对 WR（i 视角 vs j；双朝向合并）+ Wilson 95% CI。"""
        out = []
        n = len(self.members)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                w = self.pair_wins[i][j]
                l = self.pair_losses[i][j]
                tot = w + l
                if tot <= 0:
                    continue
                lo, hi = wilson_ci(w, tot)
                out.append({
                    "a": i, "b": j,
                    "a_name": self.members[i].name,
                    "b_name": self.members[j].name,
                    "wins": int(w), "losses": int(l), "n": int(tot),
                    "wr": float(w) / tot, "ci95": [lo, hi],
                })
        return out

    def outcome(self) -> dict[str, Any]:
        return {
            "schema": "bpb.room_league.v1",
            "config": {
                "mode": int(self.mm.mode),
                "mode_name": self.mm.mode.name,
                "prioritize_host": bool(self.mm.prioritize_host),
                "host": int(self.mm.host),
                "seed": int(self.cfg.seed),
                "rounds": int(len(self.round_logs)),
                "seeds_per_duel": int(self.cfg.seeds_per_duel),
            },
            "standings": self.standings(),
            "curve": self.curve(),
            "rounds": self.round_logs,
            "pairwise": self.pairwise_wr(),
            "bt": bt_ratings(self.pair_wins, self.pair_losses),
        }


# ---------------------------------------------------------------------------
# 统计（BT 排名 / 汇总）
# ---------------------------------------------------------------------------

def bt_ratings(pair_wins: Sequence[Sequence[int]],
               pair_losses: Sequence[Sequence[int]], *,
               iters: int = 200, tol: float = 1e-9
               ) -> list[dict[str, Any]]:
    """Bradley-Terry MLE（MM 迭代；对数域稳定化）。

    数据 = 有序对逐场胜负（w_ij / n_ij）；排名 = 估计强度降序。
    未出场成员 → rating 1.0（初始值）。"""
    n = len(pair_wins)
    if n == 0:
        return []
    rate = [1.0] * n
    wins_total = [0.0] * n
    for i in range(n):
        for j in range(n):
            if i != j:
                wins_total[i] += float(pair_wins[i][j])
    # Jeffreys 伪计数（0 胜成员不塌到 0 → 避免对数域爆炸）
    wins_total = [w + 0.5 for w in wins_total]
    for _ in range(int(iters)):
        new = [0.0] * n
        delta = 0.0
        for i in range(n):
            denom = 0.0
            for j in range(n):
                if i == j:
                    continue
                n_ij = pair_wins[i][j] + pair_losses[i][j]
                if n_ij <= 0:
                    continue
                denom += n_ij / (rate[i] + rate[j])
            new[i] = (wins_total[i] / denom) if denom > 0 else rate[i]
        new = [min(max(x, 1e-6), 1e6) for x in new]
        # 归一化（几何均值 = 1）避免尺度漂移
        if any(x <= 0 for x in new):
            new = [max(1e-12, x) for x in new]
        logmean = sum(math.log(x) for x in new) / n
        for i in range(n):
            new[i] = math.exp(math.log(new[i]) - logmean)
            delta = max(delta, abs(new[i] - rate[i]))
        rate = new
        if delta < tol:
            break
    order = sorted(range(n), key=lambda i: (-rate[i], i))
    out = []
    for rank, i in enumerate(order, start=1):
        out.append({"index": i, "rating": rate[i], "rank": rank})
    return out


def room_summary(outcome: dict[str, Any]) -> str:
    """房间结果 → 文本摘要（CLI 用）。"""
    lines = []
    cfg = outcome["config"]
    lines.append(f"room_league mode={cfg['mode_name']} "
                 f"prioritize_host={cfg['prioritize_host']} "
                 f"seed={cfg['seed']} rounds={cfg['rounds']} "
                 f"seeds/duel={cfg['seeds_per_duel']}")
    lines.append("rank name                     W  L  D  tries   HP+ / HP-")
    for row in outcome["standings"]:
        lines.append(
            f"{row['rank']:>4} {row['name'][:22]:<22} {row['wins']:>3}"
            f" {row['losses']:>2} {row['draws']:>2} {row['tries']:>5}"
            f"   {row['hp_for']:.0f} / {row['hp_against']:.0f}")
    bt = outcome.get("bt") or []
    if bt:
        lines.append("BT: " + ", ".join(
            f"{outcome['standings'][x['index']]['name']}={x['rating']:.3f}"
            for x in bt))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# P1：live 房间（RunEngine 实跑整局，锁定回合推进）
# ---------------------------------------------------------------------------

class EngineMember:
    """RunEngine 的成员代理（供 LobbyMatchmaker 打分/过滤读取）。

    has_round：引擎未终局且已推进到该轮（build 已就绪）→ True。
    """

    def __init__(self, name: str, engine: Any, steam_id: int,
                 class_name: str = "Reaper") -> None:
        self.name = str(name)
        self.engine = engine
        self.steam_id = int(steam_id)
        self.class_name = class_name

    def has_round(self, round_num: int) -> bool:
        eng = self.engine
        return (not eng.finished) and int(round_num) <= int(eng.round)

    def wins_at_round(self, round_num: int) -> int:
        return sum(1 for x in self.engine.round_results[:int(round_num)]
                   if int(x) == WIN)

    def losses_at_round(self, round_num: int) -> int:
        return sum(1 for x in self.engine.round_results[:int(round_num)]
                   if int(x) == LOSS)


def simple_shop_policy(engine: Any, *, rerolls: int = 0) -> list[str]:
    """原型策略：按槽序买得起就买（auto_place），全空则 reroll（≤rerolls）。

    返回成交事件 type 列表（"buy"/"reroll"，便于测试断言）。确定性：无
    agent 采样，buy 只用引擎 rng 的既有机制面。"""
    events: list[str] = []
    for attempt in range(int(rerolls) + 1):
        bought = False
        for slot in range(5):
            ev = engine.buy(slot)
            if ev.get("type") == "buy":
                events.append("buy")
                bought = True
        if bought or attempt >= int(rerolls):
            break
        engine.reroll()
        events.append("reroll")
    return events


def _engine_rows(engine: Any) -> list[list[int]]:
    """引擎当前棋盘 → 行表（fight() 内部同款投影）。"""
    from .board_state import gid_of
    return [[gid_of(it.identifier), it.x, it.y, it.rot]
            for it in engine.board.placed_items()]


def _engine_opponent_data(engine: Any, *, reflection: bool = False
                          ) -> Any:
    """引擎当前棋盘 → OpponentRoundData（外部对手 build 注入面）。"""
    from .run_engine import OpponentRoundData
    placed = list(engine.board.placed_items())
    items = [{"gid": r[0], "x": r[1], "y": r[2], "rot": r[3]}
             for r in _engine_rows(engine)]
    stamina = max_stamina_of_placements(
        placed) if placed else float(engine.stamina or 5)
    return OpponentRoundData(
        health=float(engine.max_health), stamina=float(stamina),
        class_name=str(engine.class_name), name="",
        items=items, n_obs=len(items), is_reflection=bool(reflection))


@dataclass
class LiveRoomConfig:
    """live 房间参数（成员 RunConfig 由 members 逐项给出）。"""

    mode: MatchMode | int = MatchMode.RANDOM
    prioritize_host: bool = False
    host: int = 0
    rounds: int = 18
    seed: int = 20260913
    battle_seed_base: int = 0
    rerolls: int = 0


class LiveRoom:
    """P1 原型：N 个 RunEngine 锁定回合推进的 live 房间（客户端权威记账）。

    每轮：①每个引擎跑商店相位（policy，默认 simple_shop_policy）；
    ②读各自棋盘行表；③LobbyMatchmaker 逐成员 pick（复用 P0 语义）；
    ④把对手行表写入各引擎的 RoundTableSource（无对手 → dark reflection
    =自身快照，is_reflection=True）；⑤逐引擎 fight(battle_seed=固定派生)
    ——每引擎按自身战斗结果记账（wins/losses/tries/HP），与原版大厅
    「各客户端本地结算并上报」的客户端权威语义一致。

    members：List[{"name","seed","class_name","loadout"[,"max_tries"]]]。
    """

    def __init__(self, members: Sequence[dict[str, Any]], *,
                 config: LiveRoomConfig | None = None,
                 policy: Callable[[Any], Any] | None = None) -> None:
        from .run_engine import RoundTableSource, RunEngine
        from .run_engine import RunConfig as EngineRunConfig
        self.cfg = config or LiveRoomConfig()
        self.policy = policy or simple_shop_policy
        self.engines: list[Any] = []
        self.sources: list[Any] = []
        for entry in members:
            eng = RunEngine(EngineRunConfig(
                class_name=str(entry.get("class_name", "Reaper")),
                loadout=int(entry.get("loadout", 0)),
                seed=int(entry.get("seed", 0)),
                max_tries=int(entry.get("max_tries", MAX_TRIES_LOBBIES)),
                survival=False, mode="Unranked"))
            src = RoundTableSource({})
            eng.start_run(src)
            self.engines.append(eng)
            self.sources.append(src)
        self.engine_members = [
            EngineMember(str(entry.get("name", f"engine{i}")),
                         self.engines[i],
                         int(entry.get("steam_id", 1000 + i)),
                         str(entry.get("class_name", "Reaper")))
            for i, entry in enumerate(members)]
        self.mm = LobbyMatchmaker(self.engine_members, mode=self.cfg.mode,
                                  prioritize_host=self.cfg.prioritize_host,
                                  host=self.cfg.host, seed=self.cfg.seed)
        self.round_logs: list[dict[str, Any]] = []
        self._battle_counter = 0

    def play_round(self, round_num: int) -> dict[str, Any]:
        picks: dict[int, int | None] = {}
        for i in range(len(self.engines)):
            eng = self.engines[i]
            if eng.finished or int(eng.round) != int(round_num):
                picks[i] = None
                continue
            self.policy(eng)
            pick = self.mm.pick_opponent(round_num, i)
            if pick is not None and (self.engines[pick].finished
                                     or int(self.engines[pick].round)
                                     != int(round_num)):
                pick = None
            picks[i] = pick
            self.mm.record_pick(i, pick)
        # 注入对手 build（先全部写入，再逐引擎开打——避免中途读到半更新表）
        for i, j in picks.items():
            if j is None:
                self.sources[i].rounds[int(round_num)] = \
                    _engine_opponent_data(self.engines[i], reflection=True)
            else:
                self.sources[i].rounds[int(round_num)] = \
                    _engine_opponent_data(self.engines[j])
        results: list[dict[str, Any]] = []
        for i in range(len(self.engines)):
            eng = self.engines[i]
            if int(eng.round) != int(round_num):
                continue
            seed = int((self.cfg.battle_seed_base + 7919 * round_num
                        + 104729 * i) % (2 ** 32))
            before = len(eng.round_results)
            eng.fight(battle_seed=seed)
            rr = int(eng.round_results[before]) if \
                len(eng.round_results) > before else RUN_OVER
            results.append({"index": i, "name": self.engine_members[i].name,
                            "opponent": picks[i], "result": rr,
                            "round_result": rr,
                            "wins": int(eng.wins),
                            "losses": int(eng.losses),
                            "tries": int(eng.tries),
                            "round": int(eng.round),
                            "finished": bool(eng.finished)})
        log = {"round": int(round_num), "picks": picks, "engines": results}
        self.round_logs.append(log)
        return log

    def run(self, rounds: int | None = None) -> dict[str, Any]:
        n_rounds = int(self.cfg.rounds if rounds is None else rounds)
        for r in range(1, n_rounds + 1):
            if all(e.finished for e in self.engines):
                break
            self.play_round(r)
        return self.outcome()

    def outcome(self) -> dict[str, Any]:
        rows = []
        for i, eng in enumerate(self.engines):
            rows.append({
                "index": i, "name": self.engine_members[i].name,
                "wins": int(eng.wins), "losses": int(eng.losses),
                "tries": int(eng.tries), "round": int(eng.round),
                "finished": bool(eng.finished),
                "round_results": [int(x) for x in eng.round_results],
                "board": [[gid, x, y, rot]
                          for gid, x, y, rot in _engine_rows(eng)],
            })
        rows.sort(key=lambda x: (-x["wins"], x["name"]))
        return {
            "schema": "bpb.live_room.v1",
            "config": {"mode": int(self.mm.mode),
                       "mode_name": self.mm.mode.name,
                       "prioritize_host": bool(self.mm.prioritize_host),
                       "seed": int(self.cfg.seed),
                       "rounds": int(len(self.round_logs))},
            "engines": rows,
            "rounds": self.round_logs,
        }
