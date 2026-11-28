"""sim.obs_opponent —— raw obs 的对手可见面（S5.1151）。

单源面：战斗期 obs 的 `opponent` 段（`{count, items:[{name,x,y,cells[,descriptor,rot]}]}`，
真机遍历树版；x/y = topLeft）与条目几何折算 `_opp_item_cells`。数据源 = 实战场
`RunEngine.last_opp_rd`（`fight()` 内按 (round,wins) 池抽），口径 S5.163／S5.171／S5.248／
S5.310 见 `sim/obs.py` 模块 docstring。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from layout.row_geom import VALID_ROTS

from .board_state import gid_of, occ_of_gid
from .obs_layout import _cells_sorted
if TYPE_CHECKING:  # 仅类型面（S5.1251 投影面去引擎）
    from .run_engine import RunEngine


def _opp_item_cells(it: dict[str, Any], gid: int | None) -> list[list[int]]:
    """对手条目 → cells：obs 原样优先；缺失 → gid+x+y+rot 几何重算。

    真机 obs 条目携带真实 cells（AIBridgeTrain.gd:2036-2051）；sim 内部对手
    源（l3_selfplay.items_from_obs / FixedLayoutSource 等）条目不带 cells
    → 以 item_master 形状按 rot 重算（occ_of_gid，与 occ_of 同源变换）。
    重算不可行（gid 未解析/坐标缺失/rot 非法或无几何）→ ValueError 硬报错
    （工程原则②：禁止静默 fallback——旧实现回退 [(x, y)] 单格）。
    """
    got = it.get("cells")
    if got:
        return _cells_sorted(got)
    label = str(it.get("identifier") or it.get("name") or "")
    if gid is None:
        raise ValueError("opponent item 无 cells 且 gid 不可解析（name=%r）——无法几何重算" % label)
    rot = it.get("rot")
    if rot is None and "f" in it:
        try:
            rot = int(it.get("f") or 0) * 90
        except (TypeError, ValueError) as e:
            raise ValueError(
                "opponent item f=%r 非法（gid=%s name=%r）" % (it.get("f"), gid, label)
            ) from e
    try:
        x, y, rot = int(it["x"]), int(it["y"]), int(rot)
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(
            "opponent item 无 cells 且坐标/rot 缺失或非法（gid=%s name=%r）" % (gid, label)
        ) from e
    if rot not in VALID_ROTS:
        raise ValueError(
            "opponent item rot=%r 非法（允许 %s；gid=%s name=%r）" % (rot, VALID_ROTS, gid, label)
        )
    try:
        occ = occ_of_gid(int(gid), x, y, rot)
    except KeyError as e:
        raise ValueError(
            "opponent item gid=%s 无 item_master 几何（name=%r）" % (gid, label)
        ) from e
    if not occ:
        raise ValueError("opponent item gid=%s 几何为空（name=%r）" % (gid, label))
    return _cells_sorted(occ)


def opponent_obs(eng: RunEngine) -> dict[str, Any]:
    """对手可见面（战斗期 obs 消费；商店期空——真机同构：AIBridge 仅战斗
    期组装 opponent 字段）。

    结构 {count, items:[{name,x,y,cells[,descriptor,rot]}]}（真机遍历树版；
    x/y=topLeft——对手 RoundData 的 x/y）。真机 items 仅 name/x/y/cells
    （AIBridgeTrain.gd 2036-2051），rot 不可得；**S5.248 W6**：sim 侧额外推
    descriptor（=gid）与 rot 两个**可选键**（能解析才出现）——训练消费面
    layout_from_raw 优先 descriptor（精确 gid，免 name 反查丢失），真机缺省
    路径逐位不变。

    S5.163 修正：战斗 obs 的对手轮号 = **刚打完的轮**（eng.last_fight_round，
    fight() 内 round+1 前的值）——旧实现用 eng.round（已 +1）=下一轮对手，
    战斗 obs 对手面与实战错位。

    S5.171 修正：对手数据源 = **实战场 rd**（eng.last_opp_rd，fight() 内
    按 (round,wins) 池抽）；旧实现每次重抽且不传 wins（只按 round 池）——
    sim 战报 opp_count 分布与实战场不一致（r4w0 层 TV 0.45 vs 0.05）。

    S5.310：cells 缺失 → 由 gid+x+y+rot 经 item_master 几何重算（occ_of_gid
    同源）；不可重算（gid 未解析/rot 非法/无几何）→ ValueError 硬报错
    （旧实现静默回退 [(x,y)] 1 格——禁止）。真机 obs 自带 cells 仍原样透出。"""
    rd = getattr(eng, "last_opp_rd", None)
    if rd is None and eng.opponent is not None and eng.round >= 1:
        rnum = eng.last_fight_round or eng.round
        rd = eng.opponent.round_data(max(1, rnum), wins=int(getattr(eng, "wins", 0)))
    items = []
    for it in rd.items if rd is not None else []:
        name = it.get("identifier") or ""
        # S5.248 W6：descriptor（=gid）可选键——it["gid"] 直读，否则 name→gid
        gid = it.get("gid")
        if gid is not None:
            try:
                gid = int(gid)
            except (TypeError, ValueError):
                gid = None
        if gid is None and name:
            try:
                gid = gid_of(name)
            except ValueError:
                gid = None
        if not name and gid is not None:
            from layout.item_data_csv import row_by_id

            row = row_by_id(gid)
            name = row["name"] if row is not None else ""
        cells = _opp_item_cells(it, gid)
        entry: dict[str, Any] = {"name": name, "x": it["x"], "y": it["y"], "cells": cells}
        if gid is not None:
            entry["descriptor"] = gid
        # rot 可选键：it["rot"] 直读，否则 f*90（OpponentRoundData.rows 同换算）
        rot = it.get("rot")
        if rot is None and "f" in it:
            try:
                rot = int(it.get("f", 0) or 0) * 90
            except (TypeError, ValueError):
                rot = None
        try:
            if rot is not None:
                entry["rot"] = int(rot)
        except (TypeError, ValueError):
            pass
        items.append(entry)
    # S5.163：count 用真机 obs 原始数（含宝石/背包类物品内容物——对手分层键口径对齐；
    # 宝石不参与装配，仅计数）
    cnt = len(items)
    if rd is not None and getattr(rd, "n_obs", 0):
        cnt = int(rd.n_obs)
    return {"count": cnt, "items": items}
