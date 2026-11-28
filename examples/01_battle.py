"""一场战斗：两侧位姿集 → 事件流与结果。

位姿集格式 ``[[gid, x, y, rot], ...]``：
  * ``gid``：物品图鉴号（`data/catalogs/ItemData_e.csv` 的 id 列）
  * ``x``／``y``：左上角格坐标（y 向下）
  * ``rot``：旋转角，0／90／180／270

运行（仓库根）：
    PYTHONPATH=code/python python examples/01_battle.py
"""

from sim.board_parse import assemble, parse_layout
from sim.combat import SimEngine, SimSetup

PLAYER = [[1, 0, 0, 0], [4, 3, 0, 0], [5, 6, 0, 0]]      # 木剑／木盾／香蕉
OPPONENT = [[15, 0, 0, 0], [19, 3, 0, 0], [208, 6, 0, 0]]  # 匕首／治疗药水／火把


def setup(rows):
    placements, problems = parse_layout(rows)
    if problems:
        raise SystemExit(f"布局不合法：{problems}")
    built = assemble(placements)
    return SimSetup(items=built.items, placements=built.placements)


def main() -> int:
    result = SimEngine(seed=7).run(setup(PLAYER), setup(OPPONENT))
    print(
        "胜方 %d；余命 %.1f／%.1f；事件 %d；时长 %.3f 秒"
        % (result.winner, result.player_hp, result.opponent_hp,
           result.n_events, result.duration)
    )
    first = result.records[0]
    print("首事件：", {k: first[k] for k in ("t", "type", "origin", "target", "amount")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
