"""sim.run_rules —— M6 整局面轮公式（A Part 纯函数面）。

对照源码（vanilla/Core/Game.gd，行号实测）：
  - goldGain 常量（194-198）：round 1..20 每轮进商店回合奖励金（索引
    round-1，20 项；MAX_ROUNDS=18 → round 19/20 项实际不消费，保留直译）；
  - getGoldGain（917-927）：goldGain[round-1] + SUBCLASS_ROUND=8 加 10
    +（SKILLS_ENABLED=true（Game.gd:20）且 round∈{SKILL_ROUND1=3,
    SKILL_ROUND2=10}）加 5；
  - getHealthGain（936-946）：round>=15→30 / >=10→20 / >=5→15 / else 10；
  - startRound（3606-3701）数据子集：curGoldGain=getGoldGain(curRound)
    + CustomRules.getBonusGold()（训练语境 CustomRules 空 → 0，参数化）
    → max(0, ...) → gainRoundGold：PLAYER.giveMaxHealth(curHealthGain)
    + gainGold(curGoldGain)。HP 为「永久 max health 轮增」，战斗终态保留。

对局常量直译（Game.gd:186-212）：MAX_WINS=10 / MAX_ROUNDS=18 /
MAX_TRIES=5（startFreshRun 2358：tries=MAX_TRIES，失败 -1，0 → run over）。

熔炼/合成时序与 shopEntered 物品效果面不在本模块（分别属 sim.crafting
与物品族 shop 面，见 spec §M6 剪裁注记）。
"""

from __future__ import annotations

# 常量（Game.gd:186-212 直译）
MAX_WINS = 10
MAX_ROUNDS = 18
MAX_TRIES = 5
MAX_HEALTH = 999
MAX_STAMINA = 999
SUBCLASS_ROUND = 8
SKILL_ROUND1 = 3
SKILL_ROUND2 = 10
SKILLS_ENABLED = True  # Game.gd:20 const

# Game.gd:194-198 goldGain 表（round 1..20；索引 = round-1）
GOLD_GAIN: tuple[int, ...] = (
    0, 13, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15, 15, 16, 16, 16, 16, 16, 16)


def get_gold_gain(round_num: int, *, skills_enabled: bool = SKILLS_ENABLED,
                  bonus_gold: float = 0.0) -> int:
    """轮回合奖励金（getGoldGain 直译 + CustomRules bonus 参数面）。

    训练语境：CustomRules 空 → bonus_gold=0；SKILLS_ENABLED 恒 true（游戏
    const）。返回 round 1..20 之外的索引时按表界（防御，不 raise——
    公式函数纯数据）。
    """
    idx = max(0, min(len(GOLD_GAIN) - 1, round_num - 1))
    g = GOLD_GAIN[idx]
    if round_num == SUBCLASS_ROUND:   # 无条件（Game.gd:920-921）
        g += 10
    if skills_enabled and round_num in (SKILL_ROUND1, SKILL_ROUND2):
        g += 5
    return max(0, int(g) + int(bonus_gold))


def get_health_gain(round_num: int) -> int:
    """轮 HP 轮增（getHealthGain 直译：r>=15=30 / >=10=20 / >=5=15 / else 10）。"""
    if round_num >= 15:
        return 30
    if round_num >= 10:
        return 20
    if round_num >= 5:
        return 15
    return 10


# getMaxHealthInRound（Game.gd:929-935）：max health 从 base+每轮 gain
# 累积（起始 base 已含 round 1 无增——getHealthGain(1)=10 但 getMaxHealth
# 只累加 round>=2：range(2, untilRound+1)）
def max_health_at(class_health: int, until_round: int) -> int:
    """getMaxHealthInRound 直译：轮 2..until 的 getHealthGain 累加。"""
    hp = class_health
    for r in range(2, until_round + 1):
        hp += get_health_gain(r)
    return hp


def gold_at(class_gold: int, until_round: int, *,
            skills_enabled: bool = SKILLS_ENABLED) -> int:
    """getGainedGold 直译（Game.gd:910-916）：round 1..until 全累加。"""
    total = class_gold
    for r in range(1, until_round + 1):
        total += get_gold_gain(r, skills_enabled=skills_enabled)
    return total


def run_terminated(*, wins: int, tries: int, round_num: int,
                   max_wins: int = MAX_WINS,
                   max_rounds: int = MAX_ROUNDS,
                   survival_mode: bool = False,
                   mode: str = "Unranked") -> bool:
    """对局终局判定（runOver 直译 + 训练 env 胜满语义，参数化默认值）。

    Game.runOver（3029-3044）：History 恒 false；Lobbies 只看
    curRound==MAX_ROUNDS_LOBBIES+1；tries==0 → true；survival 且
    curRound==MAX_ROUNDS+1 → true。**10 胜本身不终止**——非 survival 时
    玩家在 10 胜结算界面选 Take Win（cancelSurviveMode → endRun），训练
    env 旧语义即「胜满即止」，由 survival_mode=False 表达。

    survival_mode=True（训练语境默认，见 RunConfig.survival）：10 胜续打，
    仅 tries==0 或 curRound>max_rounds 终止。
    """
    if mode == "History":
        return False
    if mode == "Lobbies":
        return round_num > max_rounds
    if tries <= 0:
        return True
    if survival_mode:
        return round_num > max_rounds
    return wins >= max_wins or round_num > max_rounds


# ======================================================================
# r8 子类轮 +1 try 与 survival 模式（S5.177-A；P1-11/P1-12）
# ======================================================================

# survival 模式轮上限（Game.gd:3029-3044：curRound==MAX_ROUNDS+1 即终局；
# 即最多打满 MAX_ROUNDS=18 场，轮 19 不再开店）
SURVIVAL_MAX_ROUNDS = MAX_ROUNDS + 1
# r8 +1 的结算轮：**该场结算界面**回调时 curRound==SUBCLASS_ROUND(8)
# → 即第 7 场结算（Combat.gd:300-321；curRound 在 combatEndDeferred 先 +1）
R8_SETTLEMENT_ROUND = SUBCLASS_ROUND - 1
ARENA_MODES = frozenset(("Unranked", "Ranked"))


def is_arena_mode(mode: str) -> bool:
    """isArenaMode（Game.gd:1616-1617）：Unranked/Ranked。"""
    return mode in ARENA_MODES


def give_try(tries: int, *, max_tries: int = MAX_TRIES) -> int:
    """giveTry（Game.gd:862-864）：tries<MAX_TRIES → +1，否则不变。"""
    return tries + 1 if tries < max_tries else tries


def r8_settlement_try(*, result: str, tries: int, round_num: int,
                      settlement_round: int | None = R8_SETTLEMENT_ROUND,
                      mode: str = "Unranked",
                      max_tries: int = MAX_TRIES) -> int:
    """r8 子类轮 +1 try 的记账点（Combat.gd:300-321 popInTrophy/loseHeart）。

    触发点=回合结算动画 1.4 s 回调（Main.tscn 轨道），**晚于 endCombat 的
    负场扣减**——参数 tries 必须是该场结算后的值（负场已扣减）。

      - 胜（popInTrophy）：0<tries<max_tries → +1；tries==0/5 不涨；
      - 负（loseHeart）：扣减后 tries>0 → +1（净 0）；扣减后 0 不涨；
      - 仅 arena 模式（Unranked/Ranked）触发。

    settlement_round：触发轮（该场结算）。默认 R8_SETTLEMENT_ROUND=7 =
    vanilla/真人路径口径（该场结算界面显示时 curRound 已 +1 为 8，与
    Combat.gd 的 curRound==SUBCLASS_ROUND 条件一致；真人池 cache 2000 局
    实证）。**None = 不触发**——AIBridge 训练路径实证（real1 300 局/1990 场）：
    快速 skip 使 shop_opened→Combat.reset() 在 1.4 s 回调前重置 roundAnimation
    （CombatToShop 动画 1.0 s + reactToRoundResult 延迟 0.5 s），r8 +1 全程
    不发生（用于与 real1 逐场对账的 L3 口径）。
    """
    if settlement_round is None or round_num != settlement_round:
        return tries
    if not is_arena_mode(mode):
        return tries
    if result == "win":
        return tries + 1 if 0 < tries < max_tries else tries
    return give_try(tries, max_tries=max_tries) if tries > 0 else tries


def can_start_survival(*, wins: int, survival_mode: bool,
                       mode: str = "Unranked",
                       max_wins: int = MAX_WINS) -> bool:
    """canStartSurvivalMode（Game.gd:869-870）：未 survival 且 arena 且 wins==MAX_WINS。"""
    return (not survival_mode) and is_arena_mode(mode) and wins == max_wins


def has_survived(*, round_num: int, tries: int,
                 max_rounds: int = MAX_ROUNDS) -> bool:
    """hasSurvived（Game.gd:3807-3808）：curRound==MAX_ROUNDS+1 且 tries>0。"""
    return round_num == max_rounds + 1 and tries > 0


def rounds_to_survive(round_num: int, *,
                      max_rounds: int = MAX_ROUNDS) -> int:
    """getRoundsToSurvive（Game.gd:888-889）：MAX_ROUNDS+1-curRound。"""
    return max_rounds + 1 - round_num


def run_over(*, tries: int, round_num: int, survival_mode: bool = False,
             mode: str = "Unranked", max_rounds: int = MAX_ROUNDS) -> bool:
    """runOver（Game.gd:3029-3047）直译（不含训练 env 胜满即止语义）。"""
    if mode == "History":
        return False
    if mode == "Lobbies":
        return round_num > max_rounds
    if tries <= 0:
        return True
    if survival_mode and round_num > max_rounds:
        return True
    return False


# ======================================================================
# 联赛 / handicap（S5.175：Game.gd:1970-2029 + 2508-2532 + 2606-2618 直译）
# ======================================================================

# Game.gd:1970-1979 leagueThresholds（9 项；Leagues 枚举 Game.gd:154-164）
LEAGUE_THRESHOLDS: tuple[int, ...] = (0, 50, 120, 200, 300, 400, 480, 550, 850)
LEAGUES: dict[str, int] = {
    "Bronze": 0, "Silver": 1, "Gold": 2, "Platinum": 3, "Diamond": 4,
    "Master": 5, "Grandmaster": 6, "Grandma": 7,
}


def get_league_exact(rating: float) -> float:
    """getLeague_exact（Game.gd:1982-1997）直译：段内线性插值。"""
    rating = max(0.0, float(rating))
    league = -1
    for threshold in LEAGUE_THRESHOLDS:
        if rating >= threshold:
            league += 1
        else:
            break
    # rating 超过最高阈值（850+）时 league=8 → 右边界取同值防御
    left = LEAGUE_THRESHOLDS[league]
    right = LEAGUE_THRESHOLDS[min(league + 1, len(LEAGUE_THRESHOLDS) - 1)]
    if right == left:
        return float(league)
    return league + (rating - left) / float(right - left)


def get_league(rating: float) -> int:
    """getLeague（Game.gd:2016-2017）：int(getLeague_exact)。"""
    return int(get_league_exact(rating))


def is_below_league(rating: float, league: int) -> bool:
    """isBelowLeague（Game.gd:2025-2026）：getLeague(curClass)<league。"""
    return get_league(rating) < league


def is_softball_round(round_num: int, *, rating: float, runs_started: int,
                      run_wins: int) -> bool:
    """isSoftballRound（Game.gd:2509-2523）直译。

    rating=getRunRating(curClass)（该职业排位分；Unranked 局不写 rating）；
    runs_started=getNumStartedRuns()（persistent.runsStarted）；run_wins=
    getRunWins()（persistent.runWins——**10 胜局计数**，Game.gd:3894-3895
    wasMaxWins() 才 +1）。
    """
    if rating > 80:
        return False
    if runs_started == 1:
        return True
    if runs_started == 2:
        return round_num % 4 != 0
    if runs_started == 3 or run_wins == 0:
        return round_num % 2 != 0
    if runs_started == 4 or run_wins == 1:
        return round_num % 4 == 0
    return False


def is_softball_stats(wins: int, losses: int) -> bool:
    """isSoftballStats（Game.gd:2525-2527）直译。"""
    return (wins == 0 and losses == 3) or (wins <= 1 and losses == 4)


def is_item_handicap_stats(wins: int, losses: int) -> bool:
    """isItemHandicapStats（Game.gd:2529-2533）直译。"""
    return ((wins == 0 and losses == 2) or (wins == 1 and losses == 3)
            or (wins == 2 and losses == 4) or (wins == 3 and losses == 4)
            or (wins == 0 and losses == 4))


def compute_handicap(round_num: int, *, wins: int, losses: int, rating: float,
                     runs_started: int, run_wins: int, beta: bool = False,
                     mode: str = "Unranked", switch_mode: bool = False,
                     diamond: int = 4) -> tuple[int, int]:
    """战斗开场 handicap 汇总（Game.gd:2609-2623 直译）→ (roundReduction, droppedItems)。

    条件（BETA=false / 非 Lobbies / 非 SwitchMode 时生效）：
      - isBelowLeague(Diamond) 且 isItemHandicapStats → droppedItems+1；
      - isSoftballRound → roundReduction+1；
      - isBelowLeague(Diamond) 且 isSoftballStats → roundReduction+1；
      - roundReduction>=curRound → roundReduction=curRound-1 且 droppedItems+1。
    """
    round_reduction = 0
    dropped_items = 0
    active = (not beta) and mode != "Lobbies" and not switch_mode
    if active:
        below_diamond = is_below_league(rating, diamond)
        if below_diamond and is_item_handicap_stats(wins, losses):
            dropped_items += 1
        if is_softball_round(round_num, rating=rating,
                             runs_started=runs_started, run_wins=run_wins):
            round_reduction += 1
        if below_diamond and is_softball_stats(wins, losses):
            round_reduction += 1
        if round_reduction >= round_num:
            round_reduction = round_num - 1
            dropped_items += 1
    return round_reduction, dropped_items
