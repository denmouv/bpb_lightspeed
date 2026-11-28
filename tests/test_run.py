"""整局引擎用例：回合推进、终局与输出 schema。"""

from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

# 起始三件的固定盘面（几何合法，不随玩家成长）
FIXED_OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]


def _play(seed=1, limit=40):
    engine = RunEngine(RunConfig(seed=seed))
    engine.start_run(FixedLayoutSource(FIXED_OPPONENT, health=25, stamina=5))
    steps = 0
    while not engine.finished and steps < limit:
        engine.fight()
        steps += 1
    return engine


def test_start_state():
    engine = RunEngine(RunConfig(seed=1))
    engine.start_run(FixedLayoutSource(FIXED_OPPONENT, health=25, stamina=5))
    assert engine.round == 1
    assert engine.tries == 5
    assert len(engine.shop.offers) == 5


def test_run_terminates_and_summary():
    engine = _play()
    assert engine.finished
    outcome = engine.finish()
    assert outcome["schema"] == "m6.run_outcome.v1"
    assert outcome["terminated"] is True
    assert outcome["round"] == engine.round
    assert len(outcome["fights"]) == outcome["n_rounds"]


def test_same_seed_same_outcome():
    first = _play().finish()
    second = _play().finish()
    assert first == second
