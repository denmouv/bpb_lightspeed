"""sim.duel_batch —— M5 sim 批跑器：布局对 × 多 seed 复用 SimEngine（S5.151）。

职责链：board_parse.parse_layout/assemble（几何→装配表，宽容 problems
收集）→ SimEngine(seed).run（每 seed 一局）→ battle_outcome 投影 → 
duel_table canonical 行（side='sim'，fight_no=seed）。

纪律：
- **确定性**：同对布局同 seeds 列表重跑产出逐行一致（引擎纯函数：
  每局新建 GameContext/EventLoop，无跨局共享可变态——SimSetup 内
  (类,ItemSpec) 元组可跨局复用，装配每对一次缓存）；
- **防 drain**：引擎疲劳保证可终结（combat_timer），批跑器不额外
  drain 判定；max_events 截断防御保留（engine.run 默认 500k，正常场
  远小于），截断行（ctx.fight_ended=False）记 problem + 行内
  n_events 保留——报告层可审计，不静默吞；
- **宽容**：parse problems（坏 gid/越界等）按对收集，不阻断（剔除
  行不参与装配——sim 侧 n = assemble placements 数，与布局条目数的
  差在 problems/meta 单独立账；层口径用布局条目数 p_n，两侧同源）。
- **状态/宝石面（S5.350）**：`sim_pair(..., health=…, round=…,
  p_sockets=…, o_sockets=…)` 显式参数——默认值（25/1/无宝石）=
  M5 基线口径；`state=f(r,items)` 调用方传轮次 HP/round 与 socket
  宝石名列表（与 rows 逐项对齐；经 `combat_prepare._attach_socket_specs`
  入宿主 socket_gems 参与战斗）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .battle_metrics import battle_outcome
from .board_parse import assemble, bag_first_order, parse_layout
from .combat import MAX_EVENTS_DEFAULT, SimEngine, SimSetup
from .complete_graph import canonical_layout
from .duel_table import make_row
from .inventory_hooks import max_stamina_of_placements
from .versioning import duel_version

# charge 归属 id 基址（同主链惯例：两侧不撞；同侧内下标唯一即可）
CHARGE_BASE_P = 0
CHARGE_BASE_O = 1 << 20


@dataclass
class PairSim:
    """一对布局的 sim 批跑产物。"""

    pair_id: str
    rows: list[dict[str, Any]] = field(default_factory=list)  # 每 seed 一行
    problems: list[str] = field(default_factory=list)  # parse/截断问题
    meta: dict[str, Any] = field(default_factory=dict)  # 装配面（差异定位）


def sim_pair(pair_id: str, p_rows: Sequence[Sequence[int]],
             o_rows: Sequence[Sequence[int]], seeds: Iterable[int],
             *, below_master: bool = True,
             max_events: int = MAX_EVENTS_DEFAULT,
             collect_outcomes: bool = False,
             health: float = 25.0, round: int = 1,
             p_sockets: Sequence[Sequence[str] | None] | None = None,
             o_sockets: Sequence[Sequence[str] | None] | None = None,
             p_pd: Sequence[str | None] | None = None,
             o_pd: Sequence[str | None] | None = None,
             charge: bool = True,
             card: bool = True,
             bag_first: bool = True,
             ) -> PairSim:
    """单布局对 × seeds：逐 seed 一局 → canonical sim 行。

    装配每对一次（跨 seed 复用）；seeds 迭代序=行序（调用方给定序；
    报告/单测以升序 seed 惯例调用）。outcome 可选收集（battle_outcome
    dict 按 seed 键，调试/事件级对账副判据用）。

    S5.350 状态/宝石面（显式参数，默认=M5 基线口径）：
      - ``health``：双方初始 max HP（默认 25=M5 Reaper 基线；
        `state=f(r,items)` 调用方传 `run_rules.max_health_at(25, r)`）；
      - ``round``：当前轮（默认 1；Level Up 等轮次数值面消费，见 SimSetup.round）；
      - ``p_sockets`` / ``o_sockets``：与 rows 逐项对齐的 socket 宝石名列表
        （None 或元素空 = 无宝石）——非空时经 `combat_prepare._attach_socket_specs`
        装配三元组，宝石挂宿主 socket_gems 参与三 pass（S5.160 B4 链）。
        长度必须等于对应 rows 长度（错位 → ValueError，不静默）。
      - ``p_pd`` / ``o_pd``（S5.428）：与 rows 逐项对齐的 ring pd 字符串
        （None=调用方无 pd 面；空串=该件无 pd）——非空且环（PD_RING_NAMES）
        时经 `combat_prepare._attach_pd_specs` 写入 spec.desc_named["pd"]；
        长度错位→ ValueError。判据/硬错（含「环无 pd」）由调用方负责
        （如 fightlib.fightable 强制环必须携带 pd）。
      - ``charge``（S5.454 duel-2 默认 True）：两侧装 charge 反查面
        （`combat_prepare._attach_charge_specs`；p base=0 / o base=1<<20）——
        对齐主链 M6 语义；显式 False 仅用于对拍/历史复现。
      - ``card``（S5.454 duel-3 默认 True）：两侧装卡链实例键
        （`combat_prepare._attach_card_chain_specs`；基址同 charge 惯例）。
      - ``bag_first``（duel-3 默认 True）：**o 侧（对手位）**装配前背包类物品先序
        （`board_parse.bag_first_order` = Game.gd:2792/2844 对手侧
        `ItemSort.sort_BagOrder`）；p 侧（player）始终保序（主链语义）。
        显式 False 仅用于对拍/历史复现。
    """
    out = PairSim(pair_id=pair_id)
    p_setup = _build_side(p_rows, "p", out, health=health, round=round,
                          sockets=p_sockets, pd=p_pd,
                          charge=charge, charge_base=CHARGE_BASE_P,
                          card=card)
    o_setup = _build_side(o_rows, "o", out, health=health, round=round,
                          sockets=o_sockets, pd=o_pd,
                          charge=charge, charge_base=CHARGE_BASE_O,
                          card=card, bag_first=bag_first)
    out.meta["health"] = float(health)
    out.meta["round"] = int(round)
    out.meta["charge"] = bool(charge)
    out.meta["card"] = bool(card)
    out.meta["bag_first"] = bool(bag_first)   # = o（对手）侧背包类物品先序
    out.meta["duel_version"] = duel_version()
    engine = SimEngine(seed=0, below_master=below_master,
                       max_events=max_events)
    outcomes: dict[int, dict[str, Any]] = {}
    for seed in seeds:
        engine.seed = int(seed)
        result = engine.run(p_setup, o_setup)
        if result.ctx is not None and not result.ctx.fight_ended:
            out.problems.append(
                f"seed {seed}: max_events={max_events} 截断"
                "（ctx.fight_ended=False）——结果不可信保留待审计")
        if collect_outcomes:
            outcomes[int(seed)] = battle_outcome(
                result, include_records=False)
        out.rows.append(make_row(
            pair_id=pair_id, side="sim", fight_no=int(seed),
            winner=result.winner,
            p_n=len(p_rows), o_n=len(o_rows),
            p_reg=out.meta.get("p_reg"), o_reg=out.meta.get("o_reg"),
            duration=result.duration, n_events=result.n_events,
            source="sim",
        ))
    if collect_outcomes:
        out.meta["outcomes"] = outcomes
    return out


def _build_side(rows: Sequence[Sequence[int]], side: str,
                out: PairSim, *, health: float = 25.0, round: int = 1,
                sockets: Sequence[Sequence[str] | None] | None = None,
                pd: Sequence[str | None] | None = None,
                charge: bool = True, charge_base: int = 0,
                card: bool = True, bag_first: bool = False,
                ) -> SimSetup:
    """rows（+面）→ SimSetup（S5.464：装配面按图内规范序重排——同图 ⇒
    同序；parse 剔行先按 keep 对齐平行列表再经同一 `perm` 重排；`bag_first`
    在规范序之上稳定重排）。"""
    rows = list(rows)
    placements, problems = parse_layout(rows)
    for problem in problems:
        out.problems.append(f"{side} 侧: {problem}")
    socket_lists: list[list[str]] | None = None
    pd_list: list[str] | None = None
    if sockets is not None and len(sockets) != len(rows):
        raise ValueError(
            f"{side} 侧 sockets 长度 {len(sockets)} != rows {len(rows)}"
            "（逐项对齐口径，不静默截断）")
    if pd is not None and len(pd) != len(rows):
        raise ValueError(
            f"{side} 侧 pd 长度 {len(pd)} != rows {len(rows)}"
            "（逐项对齐口径，不静默截断）")
    keep: list[int] | None = None
    if len(placements) != len(rows):          # parse 剔行 → 平行列表同步对齐
        keep = []
        for i, row in enumerate(rows):
            pl_i, pb_i = parse_layout([row])
            if pl_i and not pb_i:
                keep.append(i)
        if len(keep) != len(placements):
            raise ValueError(
                f"{side} 侧平行列表与 placements 对齐失败"
                f"（rows={len(rows)} placements={len(placements)}"
                f" kept={len(keep)}）")
    # S5.464 序接线：图内规范序（同图 ⇒ 同序；外部索引经 perm 显式映射）
    rows_k = [rows[i] for i in keep] if keep is not None else list(rows)
    if sockets is not None:
        socket_lists = [list(s or ()) for s in sockets]
        if keep is not None:
            socket_lists = [socket_lists[i] for i in keep]
    if pd is not None:
        pd_list = []
        for k, v in enumerate(pd):
            if v is None:
                pd_list.append(None)
            elif isinstance(v, str) and v:
                pd_list.append(str(v))
            elif isinstance(v, str):
                # fightlib 等调用面用 `''` 表示「该行无持久位」；canonical 面
                # 的等价表示是 None（layout_ir.normalize_pd 口径）。
                pd_list.append(None)
            else:
                raise ValueError(
                    f"{side} 侧 pd[{k}] 须为字符串或 None"
                    f"（得到 {v!r}）")
        if keep is not None:
            pd_list = [pd_list[i] for i in keep]
    cl = canonical_layout(rows_k, sockets=socket_lists, pd=pd_list)
    perm = list(cl.perm)
    placements = [placements[i] for i in perm]
    if bag_first:            # duel-3：对手侧背包类物品先序（Game.gd:2792/2844）
        placements, bf = bag_first_order(placements)
        perm = [perm[i] for i in bf]
    if socket_lists is not None:
        socket_lists = [socket_lists[i] for i in perm]
    if pd_list is not None:
        pd_list = [pd_list[i] for i in perm]
    setup = assemble(placements)
    items = setup.items
    if socket_lists is not None:
        from .combat_prepare import _attach_socket_specs
        items = _attach_socket_specs(items, socket_lists)
        out.meta[f"{side}_gem_hosts"] = sum(1 for s in socket_lists if s)
        out.meta[f"{side}_gem_n"] = sum(len(s) for s in socket_lists)
    if pd_list is not None:
        from .combat_prepare import _attach_pd_specs
        _attach_pd_specs(items, placements, pd_list)
        out.meta[f"{side}_pd_n"] = sum(1 for p in pd_list if p)
    if charge:
        from .combat_prepare import _attach_charge_specs
        _attach_charge_specs(items, placements, int(charge_base))
    if card:
        from .combat_prepare import _attach_card_chain_specs
        _attach_card_chain_specs(items, placements, int(charge_base))
    out.meta[f"{side}_card"] = bool(card)
    out.meta[f"{side}_bag_first"] = bool(bag_first)
    out.meta[f"{side}_n"] = len(rows)  # 布局条目数（层口径）
    out.meta[f"{side}_placements"] = setup.meta["n_items"]  # 实际参与数
    out.meta[f"{side}_problems"] = len(problems)
    out.meta[f"{side}_reg"] = setup.meta["n_registered"]
    out.meta[f"{side}_unreg"] = setup.meta["unregistered"]
    out.meta[f"{side}_bag"] = setup.meta["n_bag"]
    out.meta[f"{side}_star"] = setup.meta["n_affected_star"]
    # S5.184 B2：两侧初始耐力 = 5 + 各侧 Stamina Sack 数（玩家=重算派生
    # Character.gd:972-979；对手=roundData.stamina 序列化面 RunDatabase.gd:575）。
    stamina = max_stamina_of_placements(placements)
    out.meta[f"{side}_stamina"] = stamina
    return SimSetup(items=items, placements=placements,
                    stamina=stamina, health=float(health), round=int(round))


def sim_batch(
    pairs: dict[str, dict[str, Any]], seeds: Iterable[int], *,
    collect_outcomes: bool = False,
) -> list[PairSim]:
    """布局对表（duel_table.read_layout_pairs 产物）→ 逐对 sim 批跑。

    遍历序 sorted(pairs)（确定性）；返回 PairSim 列表按 pair_id 升序。
    任一对 parse 全失败也跑（空装配局=疲劳局，可终结——见测试）。"""
    seed_list = list(seeds)
    out: list[PairSim] = []
    for pair_id in sorted(pairs):
        entry = pairs[pair_id]
        out.append(sim_pair(pair_id, entry["p"], entry["o"], seed_list,
                            collect_outcomes=collect_outcomes))
    return out


def all_rows(batch: Iterable[PairSim]) -> list[dict[str, Any]]:
    """批跑 → 拍平 canonical 行（pair_id 升序、seed 升序）。"""
    return [row for pair in batch for row in pair.rows]
