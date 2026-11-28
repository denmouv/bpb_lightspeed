"""战斗核用例：确定性与结果字段面。"""

from sim.board_parse import assemble, parse_layout
from sim.combat import SimEngine, SimSetup

PLAYER = [[1, 0, 0, 0], [4, 3, 0, 0], [5, 6, 0, 0]]
OPPONENT = [[15, 0, 0, 0], [19, 3, 0, 0], [208, 6, 0, 0]]


def _setup(rows):
    placements, problems = parse_layout(rows)
    assert problems == []
    built = assemble(placements)
    return SimSetup(items=built.items, placements=built.placements)


def test_same_seed_same_records():
    """同盘面同种子两跑：事件流逐字段一致。"""
    first = SimEngine(seed=7).run(_setup(PLAYER), _setup(OPPONENT))
    second = SimEngine(seed=7).run(_setup(PLAYER), _setup(OPPONENT))
    assert first.records == second.records
    assert first.n_events == second.n_events
    assert (first.winner, first.player_hp, first.opponent_hp) == (
        second.winner,
        second.player_hp,
        second.opponent_hp,
    )


def test_different_seed_changes_events():
    """换种子后事件流不保证相同（防止种子未生效）。"""
    first = SimEngine(seed=7).run(_setup(PLAYER), _setup(OPPONENT))
    second = SimEngine(seed=11).run(_setup(PLAYER), _setup(OPPONENT))
    assert first.records != second.records


def test_result_fields():
    result = SimEngine(seed=7).run(_setup(PLAYER), _setup(OPPONENT))
    assert result.winner in (0, 1)
    assert result.round_result in (0, 1)
    assert result.n_events == len(result.records)
    assert result.player_hp >= 0 and result.opponent_hp >= 0
    assert result.duration > 0
    record = result.records[0]
    for key in ("schema", "seq", "t", "type", "origin", "target"):
        assert key in record
