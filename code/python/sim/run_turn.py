"""sim.run_turn —— 开战执行与结算（S5.1251，解析推进第四步 4b）。

`RunTurnMixin` 承载「开战」一段：`combat_prepare`（装配，单源 `sim/combat_prepare`）→
`combat_execute`（战斗核 `sim/combat.SimEngine`）→ `settle_combat`（胜负记账、r8 结算
回调、survival 起手、满血回店、轮次推进、终局判定）→ 下一轮开店。方法体以 `self`
（`MutableState`）为宿主；战斗本体是模拟器唯二出现处之一。四段的计时点在本模块的
`fight`（`prepare`／`combat`／`settle`／`open_round`；段实体 `sim/combat_split.py`）。

**本模块不 import `run_engine`／`backend`**。
"""

from __future__ import annotations

import time
from typing import Any

from .combat_split import CombatSplit
from .run_rules import (
    can_start_survival,
    give_try,
    has_survived,
    r8_settlement_try,
    run_terminated,
)


def _combat_outcome_dict(result, build_p, build_o) -> dict[str, Any]:
    """m4.battle_outcome.v1 同构子集（战斗结果 → dict；M5 接口对齐）。"""
    from .battle_metrics import battle_outcome

    return battle_outcome(result)


class RunTurnMixin:
    """开战执行与结算（宿主＝`MutableState`）。"""

    #: 开战步五段计时钩子（S5.1271）：类默认 None＝关；测量方按实例改成 `CombatSplit`。
    #: 属计时槽位、不属状态面（不进 `__dict__`，`from_raw`／`to_raw` 不承载）。
    combat_split: CombatSplit | None = None

    def combat_execute(self, ctx: dict[str, Any]) -> dict[str, Any]:
        """开战执行（`fight` 第二段）：跑战斗核 → 战斗结果入历史面。"""
        result = ctx["engine"].run(ctx["p_setup"], ctx["o_setup"])
        # 终态（combatEndDeferred 修正面已含 result hp）
        outcome = _combat_outcome_dict(result, ctx["build_p"], ctx["build_o"])
        outcome["round"] = self.round
        outcome["problems_p"] = ctx["problems_p"]
        outcome["problems_o"] = ctx["problems_o"]
        outcome["geo_problems_o"] = ctx["geo_problems_o"]
        outcome["assembly_retries_o"] = ctx["retries_o"]
        self.last_fight_outcome = outcome
        self.last_fight_result = result
        ctx["result"] = result
        from .combat_stats import battle_combat_stats

        self.last_fight_stats = battle_combat_stats(result)
        self.fight_log.append(outcome)
        return outcome

    def settle_combat(self, winner: int, *, result: Any = None) -> dict[str, Any]:
        """开战结算（`fight` 第三段）：按给定胜负结算，不跑战斗、不开下一轮。

        胜 → 胜场 +1、`round_results` 记 0；负 → 败场 +1、tries −1；r8 子类轮
        结算回调与 survival 起手为两条目派生量；战斗后回商店满血
        （`Character.gd:349-359`）；金币与掉落不随胜负变化
        （`825/权威/整局持久与规则机制.md §二`）。终局判定在此置 `finished`。
        """
        # 结算（Game.endCombat+combatEndDeferred）：胜负记账 → 负场扣 try
        # → r8 结算回调（Combat.gd:300-321，晚于扣减）→ survival 起手
        # （Game.gd:869-877 canStartSurvivalMode → startSurvivalMode +1 try）
        if int(winner) == 0:
            self.wins += 1
            self.round_results.append(0)  # RoundResult.Win
            r8_result = "win"
        else:
            self.losses += 1
            self.tries = max(0, self.tries - 1)
            self.round_results.append(1)
            r8_result = "loss"
        # r8 子类轮 +1 try（结算回调记账点：tries 已扣减）
        r8_tries = r8_settlement_try(
            result=r8_result,
            tries=self.tries,
            round_num=self.round,
            settlement_round=self.cfg.r8_settlement_round,
            mode=self.cfg.mode,
            max_tries=self.cfg.max_tries,
        )
        if r8_tries != self.tries:
            self.log(
                "r8_try",
                result=r8_result,
                tries_before=self.tries,
                tries_after=r8_tries,
                round=self.round,
            )
            self.tries = r8_tries
        # survival 起手：10 胜且开启 survival → 自动续打（+1 try，giveTry 上限）
        if self.cfg.survival and can_start_survival(
            wins=self.wins,
            survival_mode=self.survival_mode,
            mode=self.cfg.mode,
            max_wins=self.cfg.max_wins,
        ):
            self.survival_mode = True
            before = self.tries
            self.tries = give_try(self.tries, max_tries=self.cfg.max_tries)
            self.log("survival_start", tries_before=before, tries=self.tries, round=self.round)
        # S5.163 修正：战斗后回商店 cleanse() → healToFull()（Character.gd:349-359，
        # combatToShop deferred 调用）——真机每场战斗满血开局（实证：真机战斗准备期
        # hp_p 恒 35/45/55/70/85/100 = 当轮 max）。旧实现保留残血 → sim 玩家逐轮
        # 带伤（L3 对账面 win rate 系统性偏低主因）。
        self.cur_health = int(self.max_health)
        self.round += 1
        ev = self.log(
            "fight",
            winner=int(winner),
            player_hp=(None if result is None else int(result.player_hp)),
            opponent_hp=(None if result is None else int(result.opponent_hp)),
            round_result=self.round_results[-1],
        )
        # 轮结：round 摘要入账
        if self._cur_round_summary is not None:
            summary = dict(self._cur_round_summary)
            summary["events"] = list(self._cur_round_events)
            summary["result"] = self.round_results[-1]
            self.round_logs.append(summary)
        self._cur_round_events = []
        self._cur_round_summary = None
        # 终局判定（未终局由 fight 继续开下一轮）
        if run_terminated(
            wins=self.wins,
            tries=self.tries,
            round_num=self.round,
            max_wins=self.cfg.max_wins,
            max_rounds=self.cfg.max_rounds,
            survival_mode=self.survival_mode,
            mode=self.cfg.mode,
        ):
            self.finished = True
        return ev

    def fight(
        self,
        battle_seed: int | None = None,
        resample_opponent: bool | int = False,
        *,
        open_next_round: bool = True,
    ) -> dict[str, Any]:
        """战斗：开战准备 → 战斗核 → 结算 → 下一轮开店（机会节点拆三段）。

        ``open_next_round=False`` 时停在结算态（不开下一轮），供机会节点对拍；
        默认行为与既有调用方一致（一场战斗推进到下一轮商店）。

        ``self.combat_split`` 非 None 时按五段记时（段实体 `sim/combat_split.py`）：对手
        抽样在 `combat_prepare` 内记入 `opponent`，本方法把该次装配的余量记入 `prepare`，
        再依次记 `combat`／`settle`／`open_round`。
        """
        split = self.combat_split
        mark = time.perf_counter() if split is not None else 0.0
        ctx = self.combat_prepare(battle_seed, resample_opponent)
        if split is not None:
            now = time.perf_counter()
            split.add("prepare", (now - mark) - split.cur["opponent"])
            mark = now
        outcome = self.combat_execute(ctx)
        if split is not None:
            mark = split.book("combat", mark)
        ev = self.settle_combat(int(outcome["winner"]), result=ctx.get("result"))
        if split is not None:
            mark = split.book("settle", mark)
        if open_next_round and not self.finished:
            self._open_round()
            if split is not None:
                split.book("open_round", mark)
        return ev

    def has_survived(self) -> bool:
        """存活判据（Game.gd:3807-3808）：curRound==MAX_ROUNDS+1 且 tries>0。"""
        return has_survived(round_num=self.round, tries=self.tries, max_rounds=self.cfg.max_rounds)
