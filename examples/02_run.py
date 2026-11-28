"""一局整局：固定对手，回合推进到终局。

运行（仓库根）：
    PYTHONPATH=code/python python examples/02_run.py
"""

from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

# 固定对手盘面：[[gid, x, y, rot], ...]，取起始三件（储物棺／毒蝇伞／皮包），
# 几何合法且不随玩家成长，用于演示回合推进与终局
FIXED_OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]


def main() -> int:
    engine = RunEngine(RunConfig(seed=1))
    engine.start_run(FixedLayoutSource(FIXED_OPPONENT, health=25, stamina=5))
    while not engine.finished:
        engine.fight()
    print(
        "轮 %d；胜 %d；负 %d；剩余尝试 %d；终局 %s"
        % (engine.round, engine.wins, engine.losses, engine.tries, engine.finished)
    )
    outcome = engine.finish()
    print("整局输出 schema：", outcome["schema"], "；战斗场数：", len(outcome["fights"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
