# bpb_lightspeed

Backpack Battles 机制模拟器（Python）。给定双方盘面，输出逐事件战斗流、战斗结果；给定整局种子与商店策略，输出回合推进、商店状态与整局结果。只覆盖逻辑层，不含表现层与游戏资源文件。

- **确定性**：同一盘面、同一随机种子，两次运行的战斗事件流逐字段一致。
- **覆盖**：战斗（触发与冷却、增益、宝石镶嵌、充能、伤害链、晕眩、疲劳）、商店（池生成、稀有度、折扣、冻结、熔炼）、整局（轮金、生命、尝试次数、子类轮、终局判定）、匹配与联赛统计、观测投影。
- **纯数据驱动**：物品数值与几何取自 `data/catalogs/`，来源与再分发说明见 [`NOTICE.md`](NOTICE.md)。

> 非官方项目，与游戏开发者无隶属或合作关系。

## 目录

```
code/python/sim/      模拟器包（战斗核、商店、整局、观测、对局工具）
code/python/layout/   物品数据表与几何（sim 的依赖面）
data/catalogs/        物品数值表、几何表与星位真值表
examples/             三个最小示例
tests/                冒烟用例
tools/check_tree.py   仓库自检（文件清单与指纹）
VERSION.json          版本与清单指纹
```

## 环境

- Python 3.10 以上（开发与验证使用 3.12）。
- 战斗、商店、整局核只依赖标准库。
- 观测编码与动作面需要 numpy（`sim/obs_encode*`、`sim/obs_tensor*`、`sim/action_face.py`、`sim/joint_face.py`、`sim/matchmaking.py`、`sim/rel_channels.py`、`sim/g_r_model.py`）。
- 用例需要 pytest。两者见 `requirements.txt`。

## 快速开始

在仓库根执行（POSIX 用 `export PYTHONPATH=code/python`，cmd 用 `set PYTHONPATH=code/python`）：

```powershell
$env:PYTHONPATH = "code/python"
python examples/01_battle.py
python examples/02_run.py
python examples/03_obs.py
```

### 一场战斗

位姿集格式 `[[gid, x, y, rot], ...]`：`gid` 为 `data/catalogs/ItemData_e.csv` 的 id 列，`x`／`y` 为左上角格坐标（y 向下），`rot` 取 0／90／180／270。

```python
from sim.board_parse import assemble, parse_layout
from sim.combat import SimEngine, SimSetup

PLAYER = [[1, 0, 0, 0], [4, 3, 0, 0], [5, 6, 0, 0]]      # 木剑／木盾／香蕉
OPPONENT = [[15, 0, 0, 0], [19, 3, 0, 0], [208, 6, 0, 0]]  # 匕首／治疗药水／火把


def setup(rows):
    placements, problems = parse_layout(rows)
    if problems:
        raise SystemExit(problems)
    built = assemble(placements)
    return SimSetup(items=built.items, placements=built.placements)


result = SimEngine(seed=7).run(setup(PLAYER), setup(OPPONENT))
print(result.winner, result.player_hp, result.opponent_hp, result.n_events)
```

输出：

```text
1 0 16.0 81
```

`result.records` 为逐事件记录，字段下标固定：`seq`／`t`／`type`／`origin`／`side`／`target`／`amount`／`damage`／`damage_type`／`crit`／`fatigue`／`params`。事件类型编号沿用原版 `EventType`（43 型）。

### 一局整局

```python
from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]

engine = RunEngine(RunConfig(seed=1))
engine.start_run(FixedLayoutSource(OPPONENT, health=25, stamina=5))
while not engine.finished:
    engine.fight()
print(engine.round, engine.wins, engine.losses, engine.tries)
outcome = engine.finish()
```

`engine` 的动作面：`buy(slot, x, y, rot)`／`sell(uid)`／`place_item(uid, ...)`／`unplace_item(uid)`／`place_socket(uid, host_uid, k)`／`freeze(slot)`／`reroll()`／`fight(battle_seed=None)`，商店槽、盘面与血量分别经 `engine.shop`、`engine.board`、`engine.gold`／`engine.cur_health` 读取。终局输出 `m6.run_outcome.v1`（键序固定）。

### 一次观测投影

```python
from sim.obs import project_shop_obs
from sim.run_engine import FixedLayoutSource, RunConfig, RunEngine

OPPONENT = [[68, 3, 2, 0], [21, 4, 3, 0], [11, 5, 4, 0]]
engine = RunEngine(RunConfig(seed=1))
engine.start_run(FixedLayoutSource(OPPONENT, health=25, stamina=5))
obs = project_shop_obs(engine, seq=0)
print(sorted(obs))
# ['board', 'hp', 'mask', 'meta', 'opponent', 'placable_cells', 'seq', 'shop', 'storage', 'trade', 'ts', 'type']
```

观测面按游戏进程内的原始状态面逐键组织。`project_battle_obs`／`project_run_over_obs` 分别给战斗终态与终局态。

## 模块索引

| 分组 | 代表模块 | 作用 |
|---|---|---|
| 战斗核 | `des.py`、`context.py`、`combat.py`、`events.py`、`eventbus.py` | 离散事件调度、上下文、单场战斗装配与主循环、事件流 |
| 物品与角色 | `item.py`、`weapon.py`、`character.py`、`buff.py`、`damage.py`、`combat_timer.py`、`combat_log.py`、`families.py` | 物品基类与各族实现、角色伤害链、增益、疲劳、战斗日志 |
| 随机数 | `rng.py`、`balanced.py`、`chance.py` | 随机流、命中／伤害补偿器、概率工具 |
| 数据与几何 | `catalog.py`、`board_parse.py`、`combat_prepare.py`、`board_state.py`、`prices.py` | 物品数据读取、位姿解析、装配、盘面状态、售价 |
| 商店与合成 | `shop.py`、`shop_data.py`、`shop_sampler.py`、`crafting.py`、`generate*.py`、`trade.py` | 商店池与刷新、折扣与冻结、熔炼与随机生成、交易 |
| 整局 | `run_engine.py`、`run_rules.py`、`run_turn.py`、`run_round.py`、`run_config.py`、`run_host.py`、`run_codec.py`、`run_state_io.py` | 回合状态机、轮金与生命公式、动作执行、存档编解码 |
| 对手与匹配 | `matchmaking.py`、`league.py`、`room_league.py`、`duel_batch.py`、`duel_stats.py`、`duel_table.py`、`lineup_std.py` | 匹配分、联赛统计、批量对打与对局表 |
| 观测 | `obs.py`、`obs_board.py`、`obs_global.py`、`obs_layout.py`、`obs_opponent.py`、`obs_encode*.py`、`obs_tensor*.py`、`rel_channels.py` | 状态面投影；观测编码与关系通道张量（numpy） |
| 动作面 | `action_face.py`、`action_rw.py`、`joint_face.py`、`face_delta.py` | 原子动作定义、读写面、动作面联合表示 |
| 分析工具 | `ablation.py`、`combat_stats.py`、`fight_readout.py`、`shield_readout.py`、`battle_metrics.py`、`analytic_view.py`、`player_state.py`、`state_face.py` | 消融实验、事件聚合读数、结果摘要、解析视图 |
| 对账与重放 | `event_recon.py`、`pool_recon.py`、`l3_selfplay.py`、`whole_recon.py`、`reconcile.py`、`replay_viz.py`、`sandbag.py`、`synth_capture.py` | 事件级与分布级对账、自对弈、重放可视化、固定靶装置 |
| 版本与实验脚本 | `versioning.py`、`m5_*.py`、`audit_*.py`、`coop_dict.py`、`g_r_model.py`、`roster_value.py`、`real_pool.py`、`cache_l1.py` | 版本戳、开发期实验与审计脚本 |

部分模块是开发期对账与实验脚本（`*_recon`、`m5_*`、`audit_*`、`shop_dev_recon` 等），保留原样以便追溯当时的判定口径；它们依赖外部语料或实验产物，单独运行可能缺数据。

## 确定性与随机数

- 战斗随机流由战斗种子派生（`sim/rng.py`，`xoshiro256**`）；同一盘面与种子两跑，事件流逐字段一致（`tests/test_battle.py` 锁定）。
- 整局随机流由 `RunConfig.seed` 给定，推进商店生成与对手抽取；每场战斗的种子默认从整局流派生，也可用 `fight(battle_seed=…)` 显式指定（显式指定不消耗整局流）。同一 `RunConfig.seed` 两跑整局输出一致（`tests/test_run.py` 锁定）。
- 随机数的抽取次数参与机制判定，因此**不要**在两次可比运行之间改动随机消费顺序。

## 已知缺陷

以下四条已确认与原版机制不一致，本仓库代码尚未修复。D1、D2 改变触发时机，D3 改变同优先级物品的处理序与注册序，D4 改变事件发射；与原版逐事件对照时表现为事件、帧号或数值差异。

| 编号 | 缺陷 | 与原版的差异 |
|---|---|---|
| D1 | 镶嵌宝石的开战冷却抖动缺失 | 原版每颗镶嵌在武器／护甲上的宝石在开战期无条件抽一次冷却抖动并写入触发时间（`Items/Gems/Gem.gd:312-315`）；本实现 `GemFamilyItem.combat_start`（`code/python/sim/families.py:3266`）直接进入模式分派，不抽该值。宝石的首次触发时机不随抖动分布变化。 |
| D2 | 晕眩起点吞掉清醒段的冷却流逝 | 原版物品冷却逐帧递减（`Items/Item.gd:4439`），进入晕眩前已流逝的部分照常计入；本实现 `Character.stun`（`code/python/sim/character.py:612`）直接冻结冷却，不先结算该段。被晕眩武器的下一次触发整体后移（实测约 32 帧）。 |
| D3 | 装配三 pass 的物品处理序无法复现 | 原版进入战斗时按 `duplicate → shuffle → sort_custom(sort_TriggerPriority)` 重排（`Core/Game.gd:2659-2667`），打乱走引擎全局随机流；本实现 `build_item_order`（`code/python/sim/combat.py:105`）用战斗内随机流打乱后按触发优先级稳定排序。同优先级物品的 `prepare`／`pre_combat_start`／`combat_start` 调用序、开战冷却抖动归属与事件总线注册序因此与原版不同，且不能由战斗种子复原。 |
| D4 | 少数盘面整段事件缺失 | 同帧激活上限（每帧每件至多 3 次，`code/python/sim/item.py:280`）与末刻窗口方向上的事件发射条件仍有未闭合差异：部分盘面在首个差异之后整段事件缺失，事件总数少于原版。根因尚未定位。 |

## 已知差异（设计取舍）

以下差异来自实现方式的选择，不列为缺陷，但会影响与原版的逐位对照。

| 项 | 说明 |
|---|---|
| 随机数只保分布 | 战斗随机流为自带伪随机数发生器，按分布复刻原版；原版为 Godot 随机数发生器加逐实例补偿器。同一战斗种子能复现本实现自己的结果，不复现原版的逐位结果。 |
| 表现层随机消费不复刻 | 攻击音效变体、伤害飘字抖动等表现层抽取不建模。 |
| 同帧次序取登记序 | 原版同帧多个到期事件按场景树节点序处理；本实现按登记序（先注册先处理，`code/python/sim/des.py:12`）。 |
| 连续量闭式积分 | 耐力与冷却在事件之间以闭式乘法推进，与原版逐帧浮点减法存在 1e-12 量级末位差异。 |
| 低段位让分不实现 | 原版在钻石以下按战绩给对手让子与减轮，本实现不实现。 |
| 战斗期锁定与解锁不实现 | 本实现没有战斗期动作，锁定态在开战瞬间定格。 |

## 用例

```powershell
$env:PYTHONPATH = "code/python"
python -m pytest tests
```

用例覆盖：同种子战斗确定性、换种子后事件流变化、事件记录字段面、整局终局与输出 schema、观测键面、三个示例脚本可运行。

## 版本与自检

```powershell
python tools/check_tree.py          # 校验文件清单指纹与禁用目录
python tools/check_tree.py --write  # 重算并写回 VERSION.json
```

`VERSION.json` 记录模拟器版本（1.995）、文件计数与清单指纹；`check_tree.py` 同时拒绝禁用目录（内部治理面、网页与评测面）与游戏资源类文件。

## 数据来源与许可

物品数据来源、再分发说明与撤回渠道见 [`NOTICE.md`](NOTICE.md)。仓库代码未声明开源许可，保留所有权利。
