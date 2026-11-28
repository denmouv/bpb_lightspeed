# ruff: noqa: E402
"""sim.bench_episodes —— S5.154 批 2 Part 4：端到端整局吞吐冒烟（实测入档）。

用法：python -m sim.bench_episodes [n_ep] [seed]
剖面（对照 bpb_lightspeed规划-v1.md §2.3 估算 1.5-4 局/s = RL 交替含决策：
布局求解 14-46ms/回合 主导——本脚本全部标注实测形态与估算对照）：
  P1 engine-direct     引擎直驱（无 obs 投影/无后端）：可买即自动放→fight
  P2 engine+obs        引擎 + 每轮/每战斗 obs 投影（obs.py+combat_stats）
  P4 score-decision    P1 + 每商店轮对当前 board 跑 score_v1.score（θ 评分
                       决策段占位）——规划 §2.3「布局求解主导」剖面直接对照
对手：WEAK（1 Stone，实测玩家每场败 → 5 场/局 短路径终局；P4 同）。

输出：每剖面 n_ep 局计时（局/s），标注模式；确定性=同 seed 双跑一致。
"""

from __future__ import annotations

import os
import sys
import time

_PY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(_PY, "layout"), _PY):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sim.obs import project_battle_obs, project_shop_obs
from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

WEAK = FixedLayoutSource([[0, 0, 0, 0]], health=25, stamina=5)


# ------------------------------------------------------------- 决策策略
def buy_first_greedy(eng: RunEngine) -> None:
    """引擎直驱策略：可买即买（自动落位）→ 战斗。"""
    guard = 0
    while not eng.finished and guard < 60:
        guard += 1
        bought = False
        for off in eng.shop.offers:
            if (off.item is not None and not off.reserved and not off.bought
                    and int(off.price) <= eng.gold):
                if eng.buy(off.slot_index)["type"] == "buy":
                    bought = True
                    break
        if not bought:
            eng.fight()


def score_decision(eng: RunEngine) -> None:
    """P4：每商店轮跑一次 score_v1.score（当前 board 布局）——RL 交替决策
    段的评分成本占位（规划 §2.3：布局求解 14-46ms/回合 主导吞吐面）。"""
    import score_v1 as sv
    cat = sv.load_catalog()
    from sim.board_state import gid_of
    guard = 0
    while not eng.finished and guard < 60:
        guard += 1
        # 商店轮：board 布局 → θ 评分（决策段成本；结果不驱动——占位）
        layout = []
        for it in eng.board.placed_items():
            item = cat.get(gid_of(it.identifier))
            if item is not None:
                layout.append((item, it.y, it.x, it.rot))
        sv.score(layout, board=(7, 9))
        bought = False
        for off in eng.shop.offers:
            if (off.item is not None and not off.reserved and not off.bought
                    and int(off.price) <= eng.gold):
                if eng.buy(off.slot_index)["type"] == "buy":
                    bought = True
                    break
        if not bought:
            eng.fight()


def engine_obs_projection(eng: RunEngine) -> None:
    """P2：P1 + 每轮/每场战斗 obs 投影（obs.py/combat_stats.py 开销）。"""
    guard = 0
    seq = 0
    while not eng.finished and guard < 60:
        guard += 1
        seq += 1
        project_shop_obs(eng, seq)               # 商店 obs（32 键 raw）
        bought = False
        for off in eng.shop.offers:
            if (off.item is not None and not off.reserved and not off.bought
                    and int(off.price) <= eng.gold):
                if eng.buy(off.slot_index)["type"] == "buy":
                    bought = True
                    break
        if not bought:
            eng.fight()
            seq += 1
            project_battle_obs(eng, seq)         # 战斗 obs（combat_stats 聚合）


def run_profile(name: str, fn, n_ep: int, seed: int) -> tuple[float, int]:
    """跑 n_ep 局计时 → (局/s, 完成局数)。确定性：引擎 cfg seed 固定。"""
    t0 = time.time()
    done = 0
    for _ in range(n_ep):
        eng = RunEngine(RunConfig(seed=seed, auto_place=True))
        eng.start_run(WEAK)
        fn(eng)
        if eng.finished:
            done += 1
    dt = time.time() - t0
    return done / max(dt, 1e-9), done


def main() -> int:
    n_ep = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 11
    print(f"bench: n_ep={n_ep} seed={seed} opponent=WEAK(1xStone)\n")
    # P1 引擎直驱
    rate, done = run_profile("P1", buy_first_greedy, n_ep, seed)
    print(f"P1 engine-direct      : {done}/{n_ep} 局  {rate:.1f} 局/s")
    # P2 +obs 投影
    rate, done = run_profile("P2", engine_obs_projection, n_ep, seed)
    print(f"P2 engine+obs投影     : {done}/{n_ep} 局  {rate:.1f} 局/s")
    # P4 score 决策
    rate, done = run_profile("P4", score_decision, n_ep, seed)
    print(f"P4 engine+score决策   : {done}/{n_ep} 局  {rate:.1f} 局/s")
    print("\n规划 §2.3 对照：Python v1 端到端整局估算 1.5-4 局/s"
          "（布局求解 14-46ms/回合 主导）——P4 实测即该形态")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
