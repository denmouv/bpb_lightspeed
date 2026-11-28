"""一次观测投影：整局面 → 商店态观测。

观测面按游戏进程内的原始状态面逐键组织（meta／shop／board／storage／
placable_cells／trade／mask／hp／opponent），可作为状态载体直接读取或自行编码。

运行（仓库根）：
    PYTHONPATH=code/python python examples/03_obs.py
"""

import json

from sim.obs import project_shop_obs
from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

FIXED_OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]


def main() -> int:
    engine = RunEngine(RunConfig(seed=1))
    engine.start_run(FixedLayoutSource(FIXED_OPPONENT, health=25, stamina=5))
    obs = project_shop_obs(engine, 0)
    print("观测顶层键：", sorted(obs))
    print(
        "轮 %d；金 %d；生命 %d／%d；商店槽 %d；盘面件 %d"
        % (
            obs["meta"]["round"],
            obs["meta"]["gold"],
            obs["hp"]["player"],
            obs["meta"]["hp_max"],
            len(obs["shop"]),
            len(obs["board"]["items"]),
        )
    )
    print("首个商店槽：", json.dumps(obs["shop"][0], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
