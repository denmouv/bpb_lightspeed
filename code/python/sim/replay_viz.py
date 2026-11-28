# ruff: noqa: E402
"""sim.replay_viz —— S5.236 对局回放可视化（只读工具面：逐步导出 + HTML 自绘）。

定位
====
把 sim 一局（``RunEngine`` 直驱）**逐步**导出为 JSON，并生成自包含 HTML
（内嵌 JSON + 原生 JS/CSS，无外部依赖/无网络）供**机制目检**：用户核对
sim 的商店/布局/交易/收箱语义与游戏是否一致（大规模训练前的人工验收）。
未来第二用途=策略审核（AI 学会后对照人类经验）。

**只读 sim**：不 import 训练栈、不改任何 sim/训练语义；产物写 ``825/work/``。
数据源=引擎状态直读（不经 obs 投影——obs 是训练契约面，本工具是目检面，
取引擎真值 + CSV 元数据；口径与 ``sim.obs`` 一致处已对齐：board.cells/
shop 槽三态/storage idx/trade 键）。

导出 schema（``m6.replay.v1``）
==============================
::

  {
    "schema": "m6.replay.v1",
    "meta":   {seed, class, loadout, scenario, policy, opponent, max_steps,
               round_limit, notes},
    "grid":   {"w": 9, "h": 7},
    "run":    {round, wins, losses, tries, terminated, survival_mode,
               round_results: [0=Win/1=Loss], n_fights, truncated},
    "steps": [ Step, ... ]
  }

Step 键序冻结（``test_replay_viz`` 锁）：

- ``seq`` / ``round`` / ``kind``（``round_start`` | ``shop`` | ``combat`` |
  ``note`` | ``run_over``）
- ``action``：{name, label, params, ok, detail}（detail=引擎动作事件原样，
  ``offers`` 字段剥离——商店态在 ``after`` 里）
- ``before`` / ``after``：状态视图（``state_view``）或战斗视图（
  ``battle_view``）/终局视图（``run_over_view``）
- ``events``：本步期间引擎新写入 ``_cur_round_events`` 的回合事件
  （含 fuse/trade/identify 等 note 事件）
- ``result``：战斗步的战斗结果面（其余 None）

状态视图键：phase/round/gold/tries/wins/losses/cur_health/max_health/
rerolls_this_round/reroll_cost/survival_mode/classes/class_mask/gate/shop/
board/storage/trade。board.items 含 cells/stars（world (x,y)=(列,行)，
HTML 直接画格），shop 槽含三态（正常/空/已购残留）与折扣/冻结标记。

场景（P3 机制示例，``--scenario``）
===================================
``mixed``（演示策略随机一局）/ ``trade``（会员卡→交易出现→接受换物）/
``box``（Box of Riches：gate 宝石槽 + 收箱后池变化 + 进店产宝石）/
``leaf``（Leaf Badge：职业位并入 Ranger→收箱移除）/
``cog``（Cog 主动熔炼/进店自动熔炼 + Cog Box/Badge 门控演示）/
``storage``（买入收箱 → 箱件上场 → 板件收箱对偶流）/ ``editmode``
（三模式 × 背包类物品连带/悬空/拾取门控/开战归位）。

CLI
===
::

  # 导出 N 局（JSON + HTML + index.html），产物目录自定
  python -m sim.replay_viz --episodes 3 --seed 1 --scenario mixed \\
      --out 825/work/replay_viz/s5236
  # 单场景示例（机制核对）
  python -m sim.replay_viz --episodes 1 --scenario trade --out DIR
  # 真实对手池（经验源；缺省 weak=空对手）
  python -m sim.replay_viz --episodes 2 --opponent pool \\
      --pool 825/work/real_data/real4-multiclass/Mage-b1/runlog --out DIR
  # 已有 JSON 重渲染 HTML（调试）
  python -m sim.replay_viz --from-json DIR/ep0.json --out DIR
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import zlib
from pathlib import Path
from typing import Any

_PY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # code/python
if _PY not in sys.path:
    sys.path.insert(0, _PY)

from layout.item_data_csv import row_by_id, row_by_name  # noqa: E402
from sim.board_parse import BOARD_COLS, BOARD_ROWS, parse_layout  # noqa: E402
from sim.board_state import EditMode, gid_of  # noqa: E402
from sim.prices import sell_price_of  # noqa: E402
from sim.run_engine import (FixedLayoutSource,  # noqa: E402
                            RunConfig, RunEngine)
from sim.shop import _CLASS_BIT, _NEUTRAL_CLASSES  # noqa: E402

SCHEMA_REPLAY = "m6.replay.v1"
GRID = {"w": BOARD_COLS, "h": BOARD_ROWS}
# 演示对手（固定小布局：木剑+皮甲，25 血——玩家会真实输赢，不至于全胜满轮）
FIXED_ROWS = [[0, 0, 0, 0]]        # gid 于 build 时替换（见 _fixed_rows）
_TEMPLATE_NAME = "replay_template.html"


# ======================================================================
# 物品数据面（CSV 元数据；只读）
# ======================================================================

def item_type(name: str) -> str:
    row = row_by_name(name)
    return str(row["type"]) if row is not None else ""


def item_price(name: str) -> int:
    row = row_by_name(name)
    return int(float(row["price"])) if row is not None else 0


def item_view(it: Any, *, prefix: str = "") -> dict[str, Any]:
    """棋盘/对手条目 → 视图（cells/stars=world (x,y) 列行序）。"""
    gid = gid_of(it.identifier)
    pl, _problems = parse_layout([[gid, it.x, it.y, it.rot]])
    p0 = pl[0] if pl else None
    return {
        "uid": f"{prefix}{it.uid}",
        "gid": gid,
        "name": it.identifier,
        "x": int(it.x), "y": int(it.y), "rot": int(it.rot),
        "cells": _cells(it.occ),
        "stars": _cells(p0.stars) if p0 is not None else [],
        "bag": bool(it.is_bag),
        "gem": bool(getattr(it, "is_gem", False)),
        "gems": [str(g) for g in (getattr(it, "gems", None) or ())],
        "type": item_type(it.identifier),
        "price": item_price(it.identifier),
        "sell": int(sell_price_of(it.identifier)),
    }


def _cells(occ: Any) -> list[list[int]]:
    return [[int(x), int(y)]
            for x, y in sorted(occ, key=lambda c: (c[1], c[0]))]


def row_view(row: dict[str, Any], *, prefix: str = "") -> dict[str, Any]:
    """对手 RoundData 行（gid/x/y/rot）→ 视图（cells/stars 同棋盘口径）。

    行不可解析（gid 未知/rot 非法/无 item_master 几何）→ ValueError 硬报错
    （旧实现静默回退 [[x, y]] 1 格——禁止；S5.310）。"""
    x, y = int(row.get("x", 0)), int(row.get("y", 0))
    rot = row.get("rot")
    if rot is None:
        rot = int(row.get("f", 0) or 0) * 90      # f 键仅在 rot 缺失时换算
    rot = int(rot)
    name = str(row.get("identifier") or "")
    if row.get("gid") is None:
        if not name:
            raise ValueError("对手行既无 gid 也无 identifier：%r" % (row,))
        gid = gid_of(name)              # 未知名 → ValueError（不静默取 0）
    else:
        gid = int(row["gid"])
    if not name:
        dr = row_by_id(gid)
        name = str(dr["name"]) if dr is not None else f"gid{gid}"
    pl, problems = parse_layout([[gid, x, y, rot]])
    if not pl:
        raise ValueError("对手行无几何（row=%r problems=%s）"
                         % (row, problems))
    p0 = pl[0]
    return {
        "uid": f"{prefix}{name}@{x},{y}",
        "gid": gid, "name": name,
        "x": x, "y": y, "rot": rot,
        "cells": _cells(p0.occ),
        "stars": _cells(p0.stars),
        "bag": False, "gem": False,
        "gems": [str(g) for g in (row.get("gems") or ())],
        "type": item_type(name), "price": item_price(name),
        "sell": int(sell_price_of(name)),
    }


# ======================================================================
# 状态视图（引擎直读）
# ======================================================================

def class_names(mask: int) -> list[str]:
    """curShopClasses 位 → 职业名列表（127=Neutral 单列）。"""
    if mask == _NEUTRAL_CLASSES:
        return ["Neutral"]
    out = [name for name, bit in _CLASS_BIT.items() if mask & bit]
    return out


def board_view(eng: RunEngine) -> dict[str, Any]:
    items = []
    for it in eng.board.placed_items():
        v = item_view(it)
        v["floating"] = bool(eng.board.is_floating(it))   # v4：悬空目检标志
        items.append(v)
    return {"w": BOARD_COLS, "h": BOARD_ROWS, "items": items}


def storage_view(eng: RunEngine) -> list[dict[str, Any]]:
    out = []
    for idx, it in enumerate(eng.board.storage_items()):
        out.append({
            "idx": idx, "uid": it.uid, "name": it.identifier,
            "gid": gid_of(it.identifier), "type": item_type(it.identifier),
            "price": item_price(it.identifier),
            "sell": int(sell_price_of(it.identifier)),
        })
    return out


def shop_view(eng: RunEngine) -> list[dict[str, Any]]:
    """5 槽三态（正常/空槽/已购残留）——口径与 ``sim.obs.shop_obs`` 一致。"""
    assert eng.shop is not None
    out = []
    for offer in eng.shop.offers:
        entry: dict[str, Any] = {
            "slot": int(offer.slot_index), "name": "", "gid": -1,
            "price": 0, "sale_price": 0, "on_sale": False,
            "reserved": bool(offer.reserved), "bought": False,
            "rarity": "", "type": "", "sell": 0,
        }
        it = offer.item
        if it is None:
            if offer.bought and offer.bought_name:
                entry["name"] = str(offer.bought_name)
                entry["bought"] = True
                entry["rarity"] = "?"
        else:
            entry.update({
                "name": it.identifier,
                "gid": gid_of(it.identifier),
                "price": int(it.price),
                "sale_price": int(offer.price),
                "on_sale": bool(offer.on_sale),
                "bought": bool(offer.bought),
                "rarity": str(int(it.rarity)),
                "type": item_type(it.identifier),
                "sell": int(sell_price_of(it.identifier)),
            })
        out.append(entry)
    return out


def gate_view(eng: RunEngine) -> list[dict[str, Any]]:
    """上次 rollItems 的 gate 候选（onGateItemRoll 命中持有物，如宝石盒）。"""
    if eng.shop is None:
        return []
    return [{"name": c.identifier, "shop_chance": float(c.shop_chance)}
            for c in eng.shop.last_gate_candidates]


def trade_view(eng: RunEngine) -> dict[str, Any]:
    if eng.trade is None:
        return {"active": False, "want_item": None, "want_price": 0,
                "give_item": None, "give_price": 0, "live_chance": 0.0}
    return eng.trade.state.as_dict()


def state_view(eng: RunEngine) -> dict[str, Any]:
    """商店/棋盘态视图（决策时点；引擎直读）。"""
    assert eng.shop is not None
    mask = 0
    try:
        from sim.shop import cur_shop_classes
        mask = cur_shop_classes(eng.shop._iter_board_items(),
                                eng.shop.pool.class_bit)
    except Exception:  # noqa: BLE001 纯展示面：任何异常不阻断导出
        mask = 0
    return {
        "phase": "shop",
        "round": int(eng.round),
        "edit_mode": int(eng.edit_mode),   # v4：Game.inventoryEditMode（0/1/2）
        "gold": int(eng.gold),
        "tries": int(eng.tries),
        "wins": int(eng.wins),
        "losses": int(eng.losses),
        "cur_health": int(eng.cur_health),
        "max_health": int(eng.max_health),
        "rerolls_this_round": int(eng.shop.rerolls_this_round),
        "reroll_cost": int(eng.shop.reroll_cost()),
        "survival_mode": bool(eng.survival_mode),
        "classes": class_names(mask),
        "class_mask": int(mask),
        "gate": gate_view(eng),
        "shop": shop_view(eng),
        "board": board_view(eng),
        "storage": storage_view(eng),
        "trade": trade_view(eng),
    }


def battle_view(eng: RunEngine) -> dict[str, Any]:
    """战斗终态视图（对手盘面 + 结果 + 事件聚合）。"""
    out = eng.last_fight_outcome or {}
    rd = getattr(eng, "last_opp_rd", None)
    items = [row_view(dict(r), prefix="o:")
             for r in (getattr(rd, "items", None) or [])]
    return {
        "phase": "combat",
        "round": int(eng.last_fight_round or eng.round),
        "winner": out.get("winner"),
        "player_hp": out.get("player_hp"),
        "opponent_hp": out.get("opponent_hp"),
        "duration": out.get("duration"),
        "n_events": out.get("n_events"),
        "event_type_counts": out.get("event_type_counts") or {},
        "stats": eng.last_fight_stats or {},
        "opponent": {
            "class": str(getattr(rd, "class_name", "") or ""),
            "health": int(getattr(rd, "health", 0) or 0),
            "name": str(getattr(rd, "name", "") or ""),
            "items": items,
        },
        "board": {"w": BOARD_COLS, "h": BOARD_ROWS, "items": items},
    }


def run_over_view(eng: RunEngine) -> dict[str, Any]:
    return {
        "phase": "run_over",
        "round": int(eng.round),
        "wins": int(eng.wins),
        "losses": int(eng.losses),
        "tries": int(eng.tries),
        "survived": bool(eng.has_survived()),
        "round_results": [int(x) for x in eng.round_results],
        "board": board_view(eng),
    }


# ======================================================================
# 记录器（逐步导出）
# ======================================================================

def _ok_of(ev: Any) -> bool:
    if not isinstance(ev, dict):
        return True
    return not str(ev.get("type", "")).endswith("_fail")


class ReplayRecorder:
    """一局逐步记录器：包装 RunEngine 动作面 + 场景布置面。

    事件采集：动作前后读 ``eng._cur_round_events`` 差值（''fight`` 会把
    回合事件表整体交给 round_logs 并换新表——此时取旧表尾部；新表内容
    由随后自动记录的 ``round_start`` 步骤承载）。
    """

    def __init__(self, eng: RunEngine, source: Any, *, scenario: str,
                 policy: str, opponent: str, max_steps: int = 600) -> None:
        self.eng = eng
        self.source = source
        self.scenario = scenario
        self.policy = policy
        self.opponent = opponent
        self.max_steps = int(max_steps)
        self.steps: list[dict[str, Any]] = []
        self._prev_shop: dict[str, Any] | None = None

    # ------------------------------------------------------------ 内部
    def _capture(self, fn: Any) -> tuple[Any, list[dict[str, Any]]]:
        lst0 = self.eng._cur_round_events
        n0 = len(lst0)
        out = fn()
        lst1 = self.eng._cur_round_events
        evs = list(lst1[n0:]) if lst1 is lst0 else list(lst0[n0:])
        return out, evs

    def _push(self, *, kind: str, action: dict[str, Any],
              before: dict[str, Any], after: dict[str, Any],
              events: list[dict[str, Any]],
              result: dict[str, Any] | None = None) -> dict[str, Any]:
        step = {
            "seq": len(self.steps),
            "round": int(self.eng.round),
            "kind": kind,
            "action": action,
            "before": before,
            "after": after,
            "events": events,
            "result": result,
        }
        self.steps.append(step)
        if after.get("phase") == "shop":
            self._prev_shop = after
        return step

    # ------------------------------------------------------------ 开局/动作
    def start(self) -> dict[str, Any]:
        ev = self.eng.start_run(self.source)
        evs = list(self.eng._cur_round_events)
        st = state_view(self.eng)
        if ev not in evs:
            evs = [ev, *evs]
        return self._push(
            kind="round_start",
            action={"name": "start", "label": "开局（进入第 1 轮商店）",
                    "params": {}, "ok": True, "detail": {}},
            before=st, after=st, events=evs)

    def act(self, name: str, params: dict[str, Any], fn: Any, *,
            label: str, kind: str = "shop",
            after_fn: Any = None) -> dict[str, Any]:
        before = state_view(self.eng)
        out, evs = self._capture(fn)
        after = (after_fn or (lambda: state_view(self.eng)))()
        detail = dict(out) if isinstance(out, dict) else {"value": out}
        detail.pop("offers", None)     # 商店态在 after 里，剥离冗余
        return self._push(
            kind=kind,
            action={"name": name, "label": label, "params": params,
                    "ok": _ok_of(out), "detail": detail},
            before=before, after=after, events=evs)

    # ---- 商店动作（与 run_engine 动作面一一对应）----
    def buy(self, slot: int, hold: bool = False, x: int | None = None,
            y: int | None = None, rot: int = 0) -> dict[str, Any]:
        params: dict[str, Any] = {"slot": int(slot),
                                  "hold": bool(hold)}
        if x is not None and y is not None:
            params.update({"x": int(x), "y": int(y), "rot": int(rot)})
        label = f"买槽 {slot}" + ("（先收箱）" if hold else "")
        return self.act("buy", params,
                        lambda: self.eng.buy(slot, x, y, rot, hold=hold),
                        label=label)

    def reroll(self) -> dict[str, Any]:
        cost = self.eng.shop.reroll_cost() if self.eng.shop else 0
        return self.act("reroll", {}, self.eng.reroll,
                        label=f"刷新（reroll 花 {cost} 金）")

    def freeze(self, slot: int) -> dict[str, Any]:
        off = self.eng.shop.offers[slot] if self.eng.shop else None
        frozen = bool(off.reserved) if off is not None else False
        label = ("解冻槽 " if frozen else "冻结槽 ") + str(slot)
        return self.act("freeze", {"slot": int(slot)},
                        lambda: self.eng.freeze(slot), label=label)

    def exchange(self, uid: str) -> dict[str, Any]:
        """接受交易（S5.1181：独立动作名，编译到 `RunEngine.accept_trade`）。"""
        it = next((i for i in self.eng.board.items if i.uid == uid), None)
        name = it.identifier if it is not None else uid
        return self.act("exchange", {"uid": uid},
                        lambda: self.eng.accept_trade(uid),
                        label=f"交易：用 {name} 换物")

    def sell(self, uid: str) -> dict[str, Any]:
        it = next((i for i in self.eng.board.items if i.uid == uid), None)
        name = it.identifier if it is not None else uid
        return self.act("sell", {"uid": uid},
                        lambda: self.eng.sell(uid), label=f"卖出 {name}")

    def place(self, uid: str, x: int, y: int, rot: int = 0
              ) -> dict[str, Any]:
        it = next((i for i in self.eng.board.items if i.uid == uid), None)
        name = it.identifier if it is not None else uid
        return self.act("place", {"uid": uid, "x": int(x), "y": int(y),
                                  "rot": int(rot)},
                        lambda: self.eng.place_item(uid, x, y, rot),
                        label=f"落板：{name} @({x},{y})")

    # ---- 战斗 ----
    def combat(self) -> bool:
        before = state_view(self.eng)
        out, evs = self._capture(self.eng.fight)
        result = {
            "winner": out.get("winner"),
            "round_result": out.get("round_result"),
            "player_hp": out.get("player_hp"),
            "opponent_hp": out.get("opponent_hp"),
        }
        self._push(kind="combat",
                   action={"name": "combat", "label": "开战（战斗同步结算）",
                           "params": {}, "ok": True, "detail": result},
                   before=before, after=battle_view(self.eng),
                   events=evs, result=result)
        if self.eng.finished:
            st = run_over_view(self.eng)
            self._push(kind="run_over",
                       action={"name": "run_over", "label": "对局结束",
                               "params": {}, "ok": True, "detail": {}},
                       before=st, after=st, events=[])
            return True
        self.round_start()
        return False

    def round_start(self) -> dict[str, Any]:
        st = state_view(self.eng)
        evs = list(self.eng._cur_round_events)
        before = self._prev_shop or st
        return self._push(
            kind="round_start",
            action={"name": "round_start",
                    "label": f"回合开始（第 {self.eng.round} 轮商店）",
                    "params": {}, "ok": True, "detail": {}},
            before=before, after=st, events=evs)

    # ---- 场景布置面（只读工具侧改写，不属于 sim 动作 API）----
    def add_item(self, name: str, x: int, y: int, rot: int = 0,
                 *, label: str = "") -> dict[str, Any]:
        def fn() -> dict[str, Any]:
            ok, why = self.eng.board.can_place(name, x, y, rot)
            if not ok:
                return {"type": "setup_fail", "why": why}
            it = self.eng.board.add_item(name, x, y, rot)
            if self.eng.crafting is not None:
                self.eng.crafting.item_added(it.uid)
            return {"type": "setup_add", "item": name, "uid": it.uid,
                    "x": x, "y": y, "rot": rot}
        return self.act("setup_add", {"item": name, "x": int(x),
                                      "y": int(y), "rot": int(rot)}, fn,
                        label=label or f"场景布置：放置 {name} @({x},{y})")

    def unplace(self, uid: str) -> dict[str, Any]:
        """板件 → 收箱（v4 对偶 place 反向；模式=引擎态，Default 连带背包类物品内容）。"""
        def fn() -> dict[str, Any]:
            ok, why = self.eng.unplace_item(uid)
            return {"type": "unplace" if ok else "unplace_fail",
                    "uid": uid, "why": why or ""}
        it = next((i for i in self.eng.board.items if i.uid == uid), None)
        name = it.identifier if it is not None else uid
        extra = ""
        if (it is not None and it.is_bag and it.placed
                and self.eng.edit_mode == EditMode.Default):
            n = len(self.eng.board.bag_contents(it))
            extra = f"（Default 连带背包类物品内容 {n} 件）"
        return self.act("unplace", {"uid": uid}, fn,
                        label=f"选中板件→收箱：{name}{extra}")

    def set_mode(self, mode: int) -> dict[str, Any]:
        """模式切换（Game.inventoryEditMode；v4 A_SET_MODE 动作）。"""
        names = {0: "Default（全可拾取）", 1: "BagLayer（仅背包类物品）",
                 2: "ItemLayer（仅非背包类物品）"}

        def fn() -> dict[str, Any]:
            ev = self.eng.set_edit_mode(int(mode))
            if ev is None:            # 同模式短路（Game.gd:3275-3277）
                return {"type": "edit_mode_noop", "mode": int(mode)}
            return ev

        return self.act("set_mode", {"mode": int(mode)}, fn,
                        label="模式切换 → " + names.get(int(mode), str(mode)))

    def add_gold(self, n: int) -> dict[str, Any]:
        """场景面加金（演示用；label 明示，不改 sim 语义）。"""
        def fn() -> dict[str, Any]:
            self.eng.gold += int(n)
            return {"type": "setup_gold", "added": int(n),
                    "gold": int(self.eng.gold)}
        return self.act("setup_gold", {"n": int(n)}, fn,
                        label=f"场景布置：+{n} 金（便于反复刷新演示）")

    def note(self, text: str, data: dict[str, Any] | None = None
             ) -> dict[str, Any]:
        st = state_view(self.eng)
        return self._push(kind="note",
                          action={"name": "note", "label": text,
                                  "params": data or {}, "ok": True,
                                  "detail": {}},
                          before=st, after=st, events=[])

    def apply(self, action: dict[str, Any]) -> bool:
        """策略动作 dict → 记录步；返回 True=对局已结束。"""
        name = str(action.get("name", ""))
        if name == "buy":
            self.buy(int(action["slot"]), bool(action.get("hold", False)))
            return False
        if name == "reroll":
            self.reroll()
            return False
        if name == "freeze":
            self.freeze(int(action["slot"]))
            return False
        if name == "sell":
            self.sell(str(action["uid"]))
            return False
        if name == "place":
            self.place(str(action["uid"]), int(action["x"]),
                       int(action["y"]), int(action.get("rot", 0)))
            return False
        if name == "combat":
            return self.combat()
        raise ValueError(f"未知动作: {action!r}")


# ======================================================================
# 演示策略（目检用：确定性；买/收箱/落板/卖/冻结/刷新/战斗混合）
# ======================================================================

class DemoPolicy:
    """确定性混合策略（seed 化 random.Random；逐轮动作额上限）。"""

    def __init__(self, rng: random.Random, *, buys_per_round: int = 3,
                 rerolls_per_round: int = 2, hold_prob: float = 0.25) -> None:
        self.rng = rng
        self.buys_per_round = int(buys_per_round)
        self.rerolls_per_round = int(rerolls_per_round)
        self.hold_prob = float(hold_prob)
        self._round = -1
        self._buys = 0
        self._rerolls = 0
        self._acts = 0

    def _begin(self, eng: RunEngine) -> None:
        if int(eng.round) != self._round:
            self._round = int(eng.round)
            self._buys = 0
            self._rerolls = 0
            self._acts = 0

    def choose(self, eng: RunEngine) -> dict[str, Any]:
        self._begin(eng)
        self._acts += 1
        rng = self.rng
        # ① 交易激活且持有 want → 接受交易
        if eng.trade is not None and eng.trade.state.active:
            want = eng.trade.state.want
            cands = [it for it in eng.board.items
                     if it.identifier == want]
            if cands and rng.random() < 0.5:
                return {"name": "sell", "uid": cands[0].uid}
        # ② 储物箱有物：落板 / 卖出
        storage = eng.board.storage_items()
        if storage:
            it0 = storage[0]
            pos = eng.board.find_place(it0.identifier)
            if pos is not None and (len(storage) > 2 or rng.random() < 0.75):
                return {"name": "place", "uid": it0.uid, "x": pos[0],
                        "y": pos[1], "rot": pos[2]}
            if rng.random() < 0.25:
                return {"name": "sell", "uid": it0.uid}
        # ③ 买（限额内，偏低价）
        if self._buys < self.buys_per_round:
            cands = [o for o in eng.shop.offers
                     if o.item is not None and not o.bought
                     and int(o.price) <= eng.gold]
            if cands:
                cands.sort(key=lambda o: (int(o.price), o.slot_index))
                pick = cands[rng.randrange(min(2, len(cands)))]
                self._buys += 1
                return {"name": "buy", "slot": pick.slot_index,
                        "hold": rng.random() < self.hold_prob}
        # ④ 刷新（限额内）
        if (self._rerolls < self.rerolls_per_round
                and eng.gold >= eng.shop.reroll_cost()):
            self._rerolls += 1
            return {"name": "reroll"}
        # ⑤ 偶发冻结
        unbought = [o for o in eng.shop.offers
                    if o.item is not None and not o.bought]
        if unbought and rng.random() < 0.10:
            pick = unbought[rng.randrange(len(unbought))]
            return {"name": "freeze", "slot": pick.slot_index}
        return {"name": "combat"}


# ======================================================================
# 场景（P3：机制示例；每个场景 = 一个可读的示例对局）
# ======================================================================

def _first_offer_slot(eng: RunEngine, *, affordable: bool = True,
                      unbought: bool = True) -> int | None:
    for o in eng.shop.offers:
        if o.item is None or o.bought:
            continue
        if affordable and int(o.price) > eng.gold:
            continue
        if unbought and o.bought:
            continue
        return int(o.slot_index)
    return None


def scenario_mixed(rec: ReplayRecorder, rng: random.Random,
                   round_limit: int = 0) -> None:
    """演示策略随机（seed 化）一局：商店全动作面混合。"""
    policy = DemoPolicy(rng)
    rec.policy = "demo"
    rec.start()
    for _ in range(rec.max_steps):
        if rec.eng.finished:
            break
        if round_limit and rec.eng.round > round_limit:
            break
        if rec.apply(policy.choose(rec.eng)):
            break


def scenario_trade(rec: ReplayRecorder, rng: random.Random,
                   round_limit: int = 0) -> None:
    """交易出现（会员卡在场影响）→ 接受换物。

    机制：Sellbox.getTradeChance 从 0 起，逐张持有（棋盘）Customer Card
    累加 shopChance/100（0.1/张）；无卡时交易概率恒 0。本场景放 3 张卡
    （0.3/次刷新）→ 反复 reroll 直到 active → 用 want 物换 give 入箱。
    """
    rec.start()
    rec.note("无会员卡：trade live_chance=0.0（交易概率=0，恒不出现）")
    for i, (x, y) in enumerate([(3, 2), (4, 2), (3, 3)]):   # Coffin 容器格
        rec.add_item("Customer Card", x, y, 0,
                     label=f"场景布置：放置 Customer Card #{i + 1} "
                           f"@({x},{y})（+0.1 交易概率）")
    rec.add_gold(30)
    rec.note("会员卡在场：每张 +0.1 → live_chance=0.3/次刷新")
    for _ in range(40):
        if rec.eng.trade.state.active:
            break
        if rec.eng.gold < 1:
            rec.combat()               # 金尽 → 开战进下一轮
            continue
        rec.reroll()
    if not rec.eng.trade.state.active:
        rec.note("本 seed 未在预算内掷出交易（可换 seed 复现）")
        return
    st = rec.eng.trade.state
    want = str(st.want)
    give = str(st.give)
    rec.note(f"交易出现：用 {want}（{st.want_price}g）换 {give}"
             f"（{st.give_price}g）——不结算金币，give 入储物箱")
    it = next((i for i in rec.eng.board.items if i.identifier == want), None)
    if it is not None:
        rec.exchange(it.uid)
        rec.note(f"换物完成：{give} 已入储物箱（见 storage 面板）")
    rec.combat()


def scenario_box(rec: ReplayRecorder, rng: random.Random,
                 round_limit: int = 0) -> None:
    """Box of Riches（宝石盒）：gate 候选 + 收箱后池变化 + 进店产宝石。

    机制：宝石盒在棋盘 → rollItems 的 gate_item_roll 令某槽可能出宝石
    （getGatedDescriptor，概率=shopChance 50）；收箱（placed=False）后
    gate 候选为空；重新上场后下一轮进店 onShopEntered 产 1 颗宝石落邻格。
    """
    rec.start()
    rec.add_item("Box of Riches", 5, 4, 0,
                 label="场景布置：放置 Box of Riches @(5,4)"
                       "（Leather Bag 容器格；gate 候选）")
    rec.add_gold(25)
    for _ in range(12):
        rec.reroll()
        cands = [g["name"] for g in gate_view(rec.eng)]
        if cands:
            gems = [s["name"] for s in shop_view(rec.eng)
                    if s["type"] == "Gem"]
            rec.note(f"gate 命中：候选={cands}（shopChance 50%/刷）；"
                     f"本刷宝石槽={gems or '无'}")
            break
    else:
        rec.note("12 次刷新未见 gate 命中（50%/刷；可换 seed）")
    it = next((i for i in rec.eng.board.items
               if i.identifier == "Box of Riches"), None)
    if it is not None:
        rec.unplace(it.uid)
        rec.note("宝石盒收箱（unplace）：棋盘无 gate 持有物 → 商店池不再出宝石")
        empties = []
        for _ in range(3):
            rec.reroll()
            empties.append([g["name"] for g in gate_view(rec.eng)])
        rec.note(f"收箱后逐刷 gate 候选={empties}（全空=池已变化）")
        # 重新上场：下轮进店 onShopEntered 产宝石（邻格）
        pos = rec.eng.board.find_place("Box of Riches")
        if pos is not None:
            rec.place(it.uid, pos[0], pos[1], pos[2])
            rec.note("宝石盒重新上场：下一轮进店（startRound）产 1 颗 "
                     "Common 宝石到邻格")
            rec.combat()
            rec.note("进店后棋盘出现新宝石（对比上一步 before/after）")


def scenario_leaf(rec: ReplayRecorder, rng: random.Random,
                  round_limit: int = 0) -> None:
    """Leaf Badge：职业位并入 Ranger → 收箱后商店池移除（curShopClasses）。"""
    rec.start()
    rec.note(f"Reaper 基准：curShopClasses={state_view(rec.eng)['classes']}"
             "（仅本职业）")
    step = rec.add_item("Leaf Badge", 3, 2, 0,
                        label="场景布置：放置 Leaf Badge @(3,2)"
                              "（Ranger 职业徽章）")
    uid = step["action"]["detail"].get("uid")
    for _ in range(2):
        if rec.eng.gold < 1:
            break
        rec.reroll()
    rec.note(f"徽章在场：curShopClasses={class_names(_mask(rec.eng))}"
             "（Ranger 物品并入商店池）")
    if uid:
        rec.unplace(uid)
        rec.note("徽章收箱（unplace；placed=False 不计职业徽章）："
                 f"curShopClasses={class_names(_mask(rec.eng))}")
        if rec.eng.gold >= 1:
            rec.reroll()
    rec.combat()


def _mask(eng: RunEngine) -> int:
    try:
        from sim.shop import cur_shop_classes
        return int(cur_shop_classes(eng.shop._iter_board_items(),
                                    eng.shop.pool.class_bit))
    except Exception:  # noqa: BLE001
        return 0


def scenario_cog(rec: ReplayRecorder, rng: random.Random,
                 round_limit: int = 0) -> None:
    """Cog 主动熔炼（卖 Cog→fuseAll）vs 无 Cog 进店自动熔炼 + 门控演示。

    机制（vanilla）：``Cog.gd:15-20`` onSold → ``Game.fuseAll``
    （Game.gd:5101-5115，立即结算全棋盘 ready 配方）；进店自动熔炼由
    ``Game.gd:3622-3649`` 门控——``hasCogBoxOrBadge``（棋盘持 Engineer
    Bag 2（boxofCogsDescriptor）或 Cog Badge（Engineer 职业徽章），
    Game.gd:3625-3628）为真时 ``craftOnShopEntered=false``：进店**不**自动
    熔炼，须卖 Cog 主动触发。
    """
    rec.start()
    rec.note("进店熔炼门控：棋盘无 Engineer Bag 2 / Cog Badge → "
             "craftOnShopEntered=true（进店自动熔炼）；持有该类物品 → false"
             "（改为卖 Cog 触发 fuseAll）")
    rec.add_item("Wooden Sword", 3, 2, 0,
                 label="场景布置：放置 Wooden Sword @(3,2)（rot0 纵向占 "
                       "(3,2)+(3,3)；在 Storage Coffin 容器格内）")
    rec.add_item("Whetstone", 4, 2, 0,
                 label="场景布置：放置 Whetstone @(4,2)（与剑 4-邻成配方）")
    rec.note("配方已就绪：Wooden Sword + Whetstone → Hero Sword"
             "（等待熔炼时机）")
    step = rec.add_item("Cog", 3, 4, 0,
                        label="场景布置：放置 Cog @(3,4)")
    uid = step["action"]["detail"].get("uid")
    if uid:
        rec.sell(uid)
        rec.note("卖 Cog → onSold（Cog.gd:15-20）→ Game.fuseAll：立即熔炼"
                 "（见 events/fuses）")
    rec.add_item("Dagger", 3, 4, 0,
                 label="场景布置：放置 Dagger @(3,4)（rot0 纵向占 (3,4)+(3,5)）")
    rec.add_item("Blood Amulet", 4, 5, 0,
                 label="场景布置：放置 Blood Amulet @(4,5)"
                       "（与匕首 4-邻，第二条配方）")
    rec.note("第二条配方就绪：Dagger + Blood Amulet → Bloody Dagger"
             "（无 Cog Box/Badge：等下一轮进店自动熔炼）")
    rec.combat()
    rec.note("回合开始（第 2 轮进店）：startRound 自动熔炼 legacy 配方"
             "（对比 before/after 与 events）")
    # ---- 门控演示：Cog Badge 在场 → 进店不自动熔炼 ----
    rec.add_item("Cog Badge", 4, 2, 0,
                 label="场景布置：放置 Cog Badge @(4,2)（Engineer 职业徽章；"
                       "hasCogBoxOrBadge=true；进店另产 1 Cog）")
    rec.add_item("Wooden Sword", 5, 4, 0,
                 label="场景布置：放置 Wooden Sword @(5,4)（Leather Bag 容器格内）")
    rec.add_item("Whetstone", 6, 4, 0,
                 label="场景布置：放置 Whetstone @(6,4)（第三条配方就绪）")
    rec.note("Cog Badge 在场：craftOnShopEntered=false → 本配方不再自动熔炼")
    rec.combat()
    rec.note("第 3 轮进店：**不**自动熔炼（对比 events 无 fuses；"
             "Cog Badge 同轮产 1 Cog——见棋盘/储物箱）")
    cog = next((it for it in rec.eng.board.items
                if it.identifier == "Cog"), None)
    if cog is not None:
        rec.sell(cog.uid)
        rec.note("卖 Cog → fuseAll：第三条配方此刻才熔炼（Hero Sword）")


def scenario_storage(rec: ReplayRecorder, rng: random.Random,
                     round_limit: int = 0) -> None:
    """储物箱对偶操作流（v4 A_PLACE=翻转）：买（收箱）→ 箱件上场 → 板件收箱。"""
    rec.start()
    bought = 0
    for _ in range(10):
        if rec.eng.finished or bought >= 2:
            break
        slot = _first_offer_slot(rec.eng)
        if slot is None:
            if rec.eng.gold < 1:
                break
            rec.reroll()
            continue
        rec.buy(slot, hold=True)
        bought += 1
    rec.note("买入先收箱（hold）：物品先入储物箱（buy——→storage，未落板）")
    storage = rec.eng.board.storage_items()
    if storage:
        it0 = storage[0]
        pos = rec.eng.board.find_place(it0.identifier)
        if pos is not None:
            rec.place(it0.uid, pos[0], pos[1], pos[2])
            rec.note("选中箱件 → 上场（v4 place 正向：求解器落位 + 支撑校验）")
            rec.unplace(it0.uid)
            rec.note("选中板件 → 收箱（v4 place 反向：同一动作翻转）")
    storage = rec.eng.board.storage_items()
    if storage:
        it0 = storage[0]
        pos = rec.eng.board.find_place(it0.identifier)
        if pos is not None:
            rec.place(it0.uid, pos[0], pos[1], pos[2])
        rec.sell(it0.uid)
        rec.note("卖出（棋盘/储物箱均可卖）：金=ceil(price*0.5)（见 events.sell）")
    rec.combat()


def scenario_editmode(rec: ReplayRecorder, rng: random.Random,
                      round_limit: int = 0) -> None:
    """编辑模式三值（Game.inventoryEditMode）× v4 背包类物品连带/悬空/门控/开战归位。

    机制：``Game.gd:3274-3315`` setItemEditMode（Default=全可拾取 /
    BagLayer=仅背包类物品 / ItemLayer=仅非背包类物品 + 放置域 63 格免支撑）；
    ``Item.gd:2555-2576`` pickup（Default 拖背包类物品连带内容；BagLayer/ItemLayer
    不连带 → 内容留原格悬空）；开战入口强制归 Default（``Game.gd:2571``
    setInventoryEditMode(Default)）——v4 训练面在非 Default 期掩码 A_COMBAT
    （`env.mask_a`：mode==EDIT_MODE_DEFAULT 才可开战，训练设计）。
    """
    rec.start()
    coffin = next(it for it in rec.eng.board.placed_items()
                  if it.identifier == "Storage Coffin")
    agaric = next(it for it in rec.eng.board.placed_items()
                  if it.identifier == "Fly Agaric")
    inside = [it.identifier for it in rec.eng.board.bag_contents(coffin)]
    rec.note(f"起始盘：Storage Coffin（背包类物品，容器格 2×4）内含 {inside}；"
             "Leather Bag 为独立背包类物品")
    # ① Default：收背包类物品连带内容
    rec.unplace(coffin.uid)
    rec.note("Default 收背包类物品：背包类物品 + 背包类物品内容一起入箱（bag_carry 登记；"
             "重新上场时训练执行链按记录带回）")
    rec.place(coffin.uid, 3, 2, 0)
    rec.place(agaric.uid, 4, 3, 0)
    rec.note("Default 上板：背包类物品回位 + 内容落回容器格（(4,3)∈容器格）")
    # ② BagLayer：收背包类物品留内容 → 悬空
    rec.set_mode(1)
    rec.note("BagLayer：拾取域=仅背包类物品（非背包类物品禁拖拽）")
    rec.unplace(coffin.uid)
    rec.note("BagLayer 收背包类物品：内容留原格 → 悬空（floating）；"
             "切回 Default 时 pushFloatingItemsToStorage 掉箱")
    rec.set_mode(0)
    rec.note("切回 Default：悬空件自动掉箱（见 events.floating_to_storage）")
    # ③ ItemLayer 门控（背包类物品禁；非背包类物品放行 + 免支撑域）
    rec.set_mode(2)
    rec.note("ItemLayer：拾取域=仅非背包类物品（背包类物品禁放置/拾取）")
    rec.place(coffin.uid, 3, 2, 0)
    rec.note("试放箱内背包类物品：拒（place_fail edit_mode 门控）")
    rec.place(agaric.uid, 0, 0, 0)
    rec.note("箱内非背包类物品上场：放行（ItemLayer 域=63 格全域，免容器支撑→悬空）")
    rec.unplace(agaric.uid)
    rec.note("收非背包类物品：放行（ItemLayer）→ 回箱")
    # ④ 非 Default 开战：引擎归位 vs 训练掩码
    rec.set_mode(1)
    rec.note("BagLayer 下开战：引擎允许（fight 入口强制归 Default，"
             "Game.gd:2571）；v4 训练面掩码 A_COMBAT 于非 Default 期"
             "（训练设计：策略须先 set_mode(0)）")
    rec.combat()
    rec.note("开战步 events 含 edit_mode 归位事件（mode=0，见本步事件）")


SCENARIOS = {
    "mixed": scenario_mixed,
    "trade": scenario_trade,
    "box": scenario_box,
    "leaf": scenario_leaf,
    "cog": scenario_cog,
    "storage": scenario_storage,
    "editmode": scenario_editmode,
}


# ======================================================================
# 一局导出
# ======================================================================

def _make_source(opponent: str, pool_path: str | None, pool_seed: int,
                 seed: int) -> tuple[Any, str]:
    if opponent == "pool":
        if not pool_path:
            raise SystemExit("--opponent pool 需要 --pool <runlog 目录/文件>")
        from sim.l3_selfplay import (EmpiricalOppSource, load_dir,
                                     load_jsonl)
        rows = (load_dir(pool_path, "_fights.jsonl")
                if os.path.isdir(pool_path) else load_jsonl(pool_path))
        src = EmpiricalOppSource(rows, seed=int(pool_seed) + int(seed))
        return src, f"pool:{os.path.basename(str(pool_path).rstrip('/\\\\'))}"
    if opponent == "fixed":
        rows = [[gid_of("Wooden Sword"), 5, 3, 0],
                [gid_of("Leather Armor"), 7, 4, 0]]
        return FixedLayoutSource(rows, health=25, stamina=5,
                                 class_name="Reaper"), "fixed"
    return FixedLayoutSource([], health=25, stamina=5), "weak"


def build_episode(*, seed: int = 1, scenario: str = "mixed",
                  class_name: str = "Reaper", loadout: int = 0,
                  opponent: str = "weak", pool_path: str | None = None,
                  pool_seed: int = 9100, max_steps: int = 600,
                  round_limit: int = 0,
                  rng_seed: int | None = None) -> dict[str, Any]:
    """跑一局 → ``m6.replay.v1`` dict（确定性：同 seed 同 scenario 逐字节同）。"""
    if scenario not in SCENARIOS:
        raise SystemExit(f"未知场景 {scenario!r}；可选 {sorted(SCENARIOS)}")
    cfg = RunConfig(class_name=class_name, loadout=int(loadout),
                    seed=int(seed), auto_place=True)
    eng = RunEngine(cfg)
    source, opp_label = _make_source(opponent, pool_path, pool_seed, seed)
    rec = ReplayRecorder(eng, source, scenario=scenario, policy=scenario,
                         opponent=opp_label, max_steps=max_steps)
    if rng_seed is None:
        rng_seed = (0x5EED0000 ^ int(seed)
                    ^ zlib.crc32(scenario.encode("utf-8")))
    rng = random.Random(int(rng_seed))
    SCENARIOS[scenario](rec, rng, round_limit)
    run = {
        "round": int(eng.round),
        "wins": int(eng.wins),
        "losses": int(eng.losses),
        "tries": int(eng.tries),
        "terminated": bool(eng.finished),
        "survival_mode": bool(eng.survival_mode),
        "round_results": [int(x) for x in eng.round_results],
        "n_fights": len(eng.fight_log),
        "truncated": bool(round_limit and not eng.finished
                          and eng.round > round_limit),
    }
    return {
        "schema": SCHEMA_REPLAY,
        "meta": {
            "seed": int(seed),
            "class": str(eng.class_name),
            "loadout": int(loadout),
            "scenario": scenario,
            "policy": rec.policy,
            "opponent": opp_label,
            "max_steps": int(max_steps),
            "round_limit": int(round_limit),
            "n_steps": len(rec.steps),
        },
        "grid": dict(GRID),
        "run": run,
        "steps": rec.steps,
    }


# ======================================================================
# HTML 渲染（自包含单文件）
# ======================================================================

def _template_path() -> Path:
    return Path(__file__).with_name(_TEMPLATE_NAME)


def render_html(replay: dict[str, Any]) -> str:
    """replay dict → 自包含 HTML（内嵌 JSON；无外部资源）。"""
    template = _template_path().read_text(encoding="utf-8")
    payload = json.dumps(replay, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")      # 防 </script> 提前闭合
    title = (f"回放 {replay['meta']['scenario']} seed={replay['meta']['seed']}"
             f" {replay['meta']['class']}")
    return (template.replace("__TITLE__", title)
            .replace("__REPLAY_DATA__", payload))


_INDEX_TEMPLATE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><title>对局回放索引</title>
<style>
body{{font-family:system-ui,"Microsoft YaHei",sans-serif;background:#14171c;
color:#e8e8e8;margin:24px}}
table{{border-collapse:collapse;margin-top:12px}}
th,td{{border:1px solid #333;padding:6px 10px;font-size:13px;text-align:left}}
th{{background:#1e2530}} a{{color:#7fc4ff}} code{{color:#9ad}}
h1{{font-size:18px}} .note{{color:#999;font-size:13px}}
</style></head><body>
<h1>S5.236 对局回放（sim 机制目检）</h1>
<p class="note">点集数进单局：棋盘/商店/储物箱/交易/动作时间线逐步导航
（←/→ 或按钮）。生成：python -m sim.replay_viz</p>
<table><thead><tr><th>#</th><th>场景</th><th>种子</th><th>职业</th>
<th>对手</th><th>轮</th><th>胜负</th><th>步数</th><th>链路</th></tr></thead>
<tbody>{rows}</tbody></table>
</body></html>
"""


def render_index(entries: list[dict[str, Any]]) -> str:
    rows = []
    for e in entries:
        run = e["run"]
        rows.append(
            "<tr>"
            f"<td>{e['meta']['seed']}</td>"
            f"<td>{e['meta']['scenario']}</td>"
            f"<td>{e['meta']['seed']}</td>"
            f"<td>{e['meta']['class']}</td>"
            f"<td>{e['meta']['opponent']}</td>"
            f"<td>{run['round']}</td>"
            f"<td>W{run['wins']}/L{run['losses']}</td>"
            f"<td>{e['meta']['n_steps']}</td>"
            f"<td><a href=\"{e['html_name']}\">{e['html_name']}</a></td>"
            "</tr>")
    return _INDEX_TEMPLATE.format(rows="\n".join(rows))


def export_episodes(out_dir: Path, *, episodes: int, seed0: int,
                    scenario: str, **kw: Any) -> list[Path]:
    """导出 N 局（JSON + HTML）→ 目录 + index.html；返回 HTML 路径表。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    written: list[Path] = []
    for k in range(int(episodes)):
        seed = int(seed0) + k
        replay = build_episode(seed=seed, scenario=scenario, **kw)
        stem = f"{scenario}_seed{seed}"
        stem += f"_ep{k}" if episodes > 1 else ""
        json_path = out_dir / f"{stem}.json"
        html_path = out_dir / f"{stem}.html"
        json_path.write_text(json.dumps(replay, ensure_ascii=False),
                             encoding="utf-8")
        html_path.write_text(render_html(replay), encoding="utf-8")
        e = dict(replay)
        e["html_name"] = html_path.name
        entries.append(e)
        written.append(html_path)
    (out_dir / "index.html").write_text(render_index(entries),
                                        encoding="utf-8")
    return written


def render_from_json(in_path: Path, out_dir: Path | None = None) -> Path:
    replay = json.loads(in_path.read_text(encoding="utf-8"))
    out = (out_dir or in_path.parent) / (in_path.stem + ".html")
    out.write_text(render_html(replay), encoding="utf-8")
    return out


# ======================================================================
# CLI
# ======================================================================

def _default_out() -> Path:
    work = os.environ.get("BPB_WORK_DIR")
    if work:
        return Path(work) / "replay_viz"
    return Path(_PY).parents[1] / "work" / "replay_viz"


def render_index_dir(out_dir: Path) -> int:
    """扫描目录内 *.json 重建 index.html（分批导出时收尾用）。"""
    entries: list[dict[str, Any]] = []
    for p in sorted(out_dir.glob("*.json")):
        try:
            e = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        e["html_name"] = p.stem + ".html"
        entries.append(e)
    entries.sort(key=lambda e: (str(e["meta"]["scenario"]),
                                int(e["meta"]["seed"])))
    (out_dir / "index.html").write_text(render_index(entries),
                                        encoding="utf-8")
    return len(entries)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="S5.236 对局回放可视化（sim → JSON + 自包含 HTML）")
    ap.add_argument("--episodes", type=int, default=1,
                    help="导出局数（seed0..seed0+N-1）")
    ap.add_argument("--seed", type=int, default=1, help="首个种子")
    ap.add_argument("--scenario", default="mixed",
                    choices=sorted(SCENARIOS), help="场景")
    ap.add_argument("--class", dest="class_name", default="Reaper")
    ap.add_argument("--loadout", type=int, default=0)
    ap.add_argument("--opponent", default="weak",
                    choices=("weak", "fixed", "pool"))
    ap.add_argument("--pool", default=None, help="经验对手池目录/文件")
    ap.add_argument("--pool-seed", type=int, default=9100)
    ap.add_argument("--max-steps", type=int, default=600)
    ap.add_argument("--round-limit", type=int, default=0,
                    help="0=整局（不截断）")
    ap.add_argument("--out", default=None, help="产物目录（缺省 BPB_WORK_DIR/replay_viz）")
    ap.add_argument("--from-json", default=None,
                    help="仅重渲染已有 JSON 的 HTML")
    ap.add_argument("--index-only", action="store_true",
                    help="扫描 --out 目录 *.json 重建 index.html")
    args = ap.parse_args(argv)
    out_dir = Path(args.out) if args.out else _default_out()
    if args.index_only:
        n = render_index_dir(out_dir)
        print(f"index: {n} episodes -> {out_dir / 'index.html'}")
        return 0
    if args.from_json:
        src = Path(args.from_json)
        html = render_from_json(src, out_dir)
        print(f"rendered {html}")
        return 0
    written = export_episodes(
        out_dir, episodes=args.episodes, seed0=args.seed,
        scenario=args.scenario, class_name=args.class_name,
        loadout=args.loadout, opponent=args.opponent,
        pool_path=args.pool, pool_seed=args.pool_seed,
        max_steps=args.max_steps, round_limit=args.round_limit)
    print(f"episodes: {len(written)}  out: {out_dir}")
    for p in written:
        print(f"  {p.name}")
    print(f"index: {(out_dir / 'index.html').name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
