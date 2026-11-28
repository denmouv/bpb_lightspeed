"""观测投影用例：键面与固定形状。"""

from sim.obs import project_battle_obs, project_shop_obs
from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

FIXED_OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]

TOP_KEYS = {
    "type",
    "seq",
    "ts",
    "meta",
    "shop",
    "board",
    "storage",
    "placable_cells",
    "trade",
    "mask",
    "hp",
    "opponent",
}


def _engine():
    engine = RunEngine(RunConfig(seed=1))
    engine.start_run(FixedLayoutSource(FIXED_OPPONENT, health=25, stamina=5))
    return engine


def test_shop_obs_shape():
    engine = _engine()
    obs = project_shop_obs(engine, 0)
    assert set(obs) == TOP_KEYS
    assert obs["type"] == "obs"
    assert obs["seq"] == 0
    assert len(obs["shop"]) == 5
    assert obs["board"]["w"] == 9 and obs["board"]["h"] == 7
    assert obs["meta"]["round"] == 1
    assert obs["hp"]["player"] == engine.cur_health


def test_battle_obs_shape():
    engine = _engine()
    engine.fight()
    obs = project_battle_obs(engine, 1)
    assert set(obs) == TOP_KEYS
    assert obs["meta"]["in_combat"] is True
    assert obs["board"]["items"] == []
