"""sim.cache_l1 —— S5.159 B：cache 真实 run L1 规则面对账（HP 曲线 + 轮转/终止）。

L1 判据（spec §21.1，m6.whole_recon.v1 引用面）在 cache 输入源上的可执行子集：

  cache（Run.serialize 产物）每轮只含 health/stamina/items（serializeRound
  RunDatabase.gd:580-600：health=PLAYER.getBaseMaxHealth()=Player.maxHealth
  Character.gd:883-884；items 布局）——**金/reroll/buy/sell/合成事件无观测
  面**（cache 无商店序列，S5.156 结论）→ cache L1 对账面=：
   1. HP 曲线（逐轮断言）：round r 的 health == max_health_at(base, r)
      （max health=职业 base + Σ getHealthGain(2..r) 轮增，Game.gd:929-935
      getMaxHealthInRound 直译 = run_rules.max_health_at；base=25 全职业
      实测锚点，S5.159 B 2000 条全量 27141 轮 100% 吻合）；
   2. 轮转/终止记账：results 已打段（非 RunOver）胜负序列 → tries 记账
      模拟（初始 5、loss 扣 1、tries0 即终；**subclass 轮(8) 后 tries
      ∈(0,5) 回 1**——Combat.gd:305-322；**第 10 win → survival +1 try
      可续至 18 轮满**——Game.gd:869-877/3028-3046）→ 预期终止轮与实际
      已打轮数一致断言；未打段=RunOver(3) 尾随（initRoundResults fill，
      Game.gd:2472）。loss>5 的 run 由 subclass/survival 两条回复源解释
      （S5.159 B 实证：2000 条中 1348 条 loss>5）。
  RoundResult 值：Win=0/Loss=1/Draw=2/RunOver=3（Game.gd:115-121；
  cache 2000 条 Draw 零实例）。

判定：per-round / per-run 逐位相等（无统计判据，L1 口径）——全 pass →
verdict pass；diffs 逐条列。输出 report 与 whole_recon FROZEN_REPORT_KEYS
同构（schema/mode/accounting/layers/diffs/summary，mode="cache_l1"）。
"""

from __future__ import annotations

from typing import Any, Sequence

from .run_rules import MAX_ROUNDS, MAX_TRIES, get_health_gain

REPORT_SCHEMA = "m6.whole_recon.v1"
MODE = "cache_l1"

# RoundResult（Game.gd:115-121 enum）
RR_WIN = 0
RR_LOSS = 1
RR_DRAW = 2
RR_RUNOVER = 3

# 职业基础 HP=25（S5.159 B 实测锚点：7 职业 2000 条全量 HP 曲线 100% 吻合；
# getMaxHealthInRound 起点=classResources[forClass].health，Game.gd:929-935）
BASE_HEALTH = 25
SUBCLASS_ROUND = 8          # 子类选择轮（Combat.gd:305-322 送 try 窗口）
WIN_SURVIVAL = 10           # 10 胜 → survival 模式（Game.gd:869-877）


def _max_health_expected(round_num: int, base: int = BASE_HEALTH) -> int:
    """getMaxHealthInRound 直算（Game.gd:929-935；= run_rules.max_health_at）。"""
    hp = base
    for r in range(2, round_num + 1):
        hp += get_health_gain(r)
    return hp


def _run_segment(results: Sequence[int], n_rounds: int
                 ) -> tuple[list[int], list[int]]:
    """已打段（前 n_rounds 个非 RunOver）+ 尾随段。RunOver 中断即异常。"""
    seg = [int(x) for x in results[:n_rounds]]
    tail = [int(x) for x in results[n_rounds:]]
    return seg, tail


def _expected_end_round(seg: Sequence[int], *, max_tries: int = MAX_TRIES
                        ) -> int | None:
    """轮序段（Win/Loss 序列）→ tries 记账模拟的终止轮（endRun 轮）。

    规则链（vanilla 锚点）：初始 tries=MAX_TRIES=5（Game.gd:2365）；
    每 loss 扣 1（Game.gd:2943 endCombat），tries==0 → runOver→endRun
    （Game.gd:3036 runOver / 3373 调用）；subclass 轮（round 8）结束
    tries∈(0,5) 回 1（Combat.gd:305-322 popInTrophy/loseHeart——subclass
    轮胜负皆送）；第 10 win 达成 → startSurvivalMode giveTry +1 且 run 可
    续至 18 轮满（Game.gd:869-877；runOver survival 面=curRound 满 18 即
    止，Game.gd:3039-3043）。返回 None=序列非法（回复窗口外的多余 loss
    /Draw/自然耗尽）——真实 run 中不该出现（S5.159 B 全量实证 2000 条）。
    """
    tries = max_tries
    wins = 0
    survival = False
    for i, res in enumerate(seg):
        r = i + 1
        if res == RR_LOSS:
            tries -= 1
        elif res == RR_WIN:
            wins += 1
        else:
            return None                     # Draw/非法值
        # subclass 轮（round 8）结束复活：胜负皆 giveTry（UI 在 deferred
        # runOver 判定前执行——扣至 0 也回 1，Combat.gd:305-322）
        if r == SUBCLASS_ROUND and tries < max_tries:
            tries += 1
        # 第 10 win → startSurvivalMode giveTry（Game.gd:869-877），
        # survival 下可续打至 18 轮满（runOver survival 面）
        if not survival and wins >= WIN_SURVIVAL:
            survival = True
            if tries < max_tries:
                tries += 1
        if tries == 0:
            return r                        # runOver→endRun（败轮即止）
        if r >= MAX_ROUNDS:
            return r                        # 18 轮满必然终止
    return None                             # 玩家主动终止（毕业/退出，无规则轮）


def cache_l1_report(runs: Sequence[dict[str, Any]],
                    *, max_rounds: int = MAX_ROUNDS) -> dict[str, Any]:
    """cache 解码 run 列表（cache_runs.parse_cache 输出结构）→ L1 对账 report。

    逐 round：health == base+轮增曲线；逐 run：轮转段语义（无 Draw /
    RunOver 仅尾随 / 规则终止面：tries 记账模拟（subclass 轮复活 + survival
    giveTry）归零轮/18 满轮 == 实际已打轮数；模拟返回 None=玩家主动终止
    （毕业退出/中途放弃，无规则轮）→ 不做轮数强断言（计数）。
    """
    assert_report: list[dict[str, Any]] = []
    n_round = 0
    n_hp_pass = 0
    term_fail = 0
    for run_no, run in enumerate(runs):
        results = [int(x) for x in (run.get("results") or [])]
        rounds = [rd for rd in (run.get("rounds") or [])]
        n_run = len(rounds)
        # ---- round 级：HP 曲线 ----
        for i, rd in enumerate(rounds):
            n_round += 1
            r = i + 1
            h_obs = int(rd.get("health", -1))
            h_exp = _max_health_expected(r)
            ok = h_obs == h_exp
            n_hp_pass += 1 if ok else 0
            assert_report.append({
                "run": run_no, "round": r, "assertion": "hp_curve",
                "expected": h_exp, "observed": h_obs, "pass": ok})
        if not rounds:
            continue
        # ---- run 级：轮转/终止 ----
        seg, tail = _run_segment(results, n_run)
        if RR_DRAW in seg:
            assert_report.append({
                "run": run_no, "round": -1, "assertion": "no_draw",
                "expected": 0, "observed": seg.count(RR_DRAW),
                "pass": False})
            continue
        if any(x == RR_RUNOVER for x in seg):
            assert_report.append({
                "run": run_no, "round": -1, "assertion": "runover_in_seg",
                "expected": 0, "observed": seg.count(RR_RUNOVER),
                "pass": False})
            continue
        if any(x != RR_RUNOVER for x in tail):
            assert_report.append({
                "run": run_no, "round": -1, "assertion": "tail_runover",
                "expected": RR_RUNOVER, "observed": 0, "pass": False})
            continue
        wins = seg.count(RR_WIN)
        exp_term = _expected_end_round(seg)
        if exp_term is None:
            # 无规则终止轮=玩家主动终止（毕业/退出）→ 终止面不判（pass）
            assert_report.append({
                "run": run_no, "round": n_run,
                "assertion": "termination_manual", "expected": None,
                "observed": n_run,
                "detail": "wins=%d loss=%d (manual end)"
                % (wins, seg.count(RR_LOSS)), "pass": True})
            continue
        ok = exp_term == n_run
        if not ok:
            term_fail += 1
        assert_report.append({
            "run": run_no, "round": n_run, "assertion": "termination",
            "expected": exp_term, "observed": n_run,
            "detail": "wins=%d loss=%d" % (wins, seg.count(RR_LOSS)),
            "pass": ok})
    diffs = [a for a in assert_report if not a["pass"]]
    return {
        "schema": REPORT_SCHEMA,
        "mode": MODE,
        "threshold": None,
        "accounting": {"runs": len(runs), "rounds": n_round,
                       "hp_pass": n_hp_pass, "hp_fail": n_round - n_hp_pass,
                       "term_pass": len(assert_report) - len(diffs),
                       "term_fail": term_fail},
        "layers": [],
        "diffs": diffs[:200],
        "summary": {"verdict": "pass" if not diffs else "fail",
                    "note": "L1 cache 规则面：HP 曲线逐轮 + tries 记账轮转逐位"
                            "（金/商店/合成面 cache 无观测，见 spec §21.2）"},
    }
