"""sim.event_recon —— S5.171 轨 B-T1：战斗事件级对账（机制面判据）。

目的（S5.163 L3 fight 面 fail 的机制面归因）：
  真机内建 CombatLog 事件流（AIBridge v2.55 `BPB_EVENT_DIR` 导出，
  schema bpb.combat_events.v1）vs sim 同初始棋盘重放的事件流
  （sim.events.EventType 43 型 / sim.combat_log.CombatLogSim 直译）。
  两侧事件语义同构（Game.gd:413-462 enum + CombatLog.gd createEvent_*），
  但 RNG 流不对齐（真机 Util.rng/引擎流 vs sim GameContext rng）→ **不做
  逐事件序列比对**；对账口径 = 分布级：

    1. 事件类型直方图（层内均值 share 向量 TV）；
    2. 物品激活强度（type=0 按施放物品名聚合，逐物品均值比）；
    3. 伤害构成（type 1/2 按施放物品名聚合 share 向量 TV）；
    4. 战斗时长（末事件 timestamp 中位）与胜负一致率（诊断面）。

  偏差最大的事件类型/物品 = 机制面偏差定位；层内类型 TV ≤ threshold
  （默认 0.10，与项目 |Δ|≤0.10 口径一致）= 机制面无偏判据（spec §21.7）。

重放口径（真机观测 → sim 同初始状态）：
  - 双方棋盘 = 事件行 player_items/opp_items（战斗期 obs 树遍历面，
    含宝石双态，S5.163 items_from_obs 口径）；
  - 双方 HP = max_health_at(25, r)（轮 r 开场同式；vanilla Game.gd:929-935
    getMaxHealthInRound + :3605/:3702-3703 startRound giveMaxHealth 仅轮≥2；
    traj 实证 r1 hp=25=max(1)、商店 r2=35=max(2)）；
    stamina = 5 + Stamina Sack 件数；
  - 重放 seed = 行身份稳定哈希（确定性；与真机 RNG 无关，分布面可比）。

schema 冻结：REPORT_SCHEMA="m6.event_recon.v1"（键序 FROZEN_REPORT_KEYS，
test 锁漂移即红）。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
from collections import Counter
from typing import Any, Sequence

from .board_parse import assemble, parse_layout
from .combat import SimEngine, SimSetup
from .duel_stats import band_of, layer_bands, layer_value
from .l3_selfplay import (InputError, STAMINA_SACK_GID, items_from_obs,
                          load_name_index, require_dir_rows, socket_counts)
from .combat_prepare import _attach_socket_specs
from .run_rules import max_health_at

REPORT_SCHEMA = "m6.event_recon.v1"
PAIR_SCHEMA = "m6.event_pair.v1"
MODE = "l3_event_dist"
PAIR_MODE = "l3_event_pair"

FROZEN_REPORT_KEYS: tuple[str, ...] = (
    "schema", "mode", "threshold", "accounting", "layers", "deviations",
    "summary")

BASE_HEALTH = 25
BASE_STAMINA = 5
# 事件类型（Game.gd:413-462 数值面；与 sim.events.EventType 同源）
TYPE_NAMES = {
    0: "Activation", 1: "DealDamage", 2: "CriticalDamage", 3: "MissedAttack",
    4: "TakeDamage", 5: "LoseHealth", 6: "AttackSpeed",
    7: "InvulnerableStart", 8: "InvulnerableEnd", 9: "Stun",
    10: "StunResisted", 11: "CriticalResisted", 12: "Health",
    13: "Stamina", 14: "DrainStamina", 15: "OutofStamina",
    16: "DamageBuff", 17: "DamReduction", 18: "DamIncrease",
    19: "TemporaryMaxHealth", 20: "TemporaryMaxStamina",
    21: "BattleRageStart", 22: "BattleRageEnd", 23: "Reincarnate",
    24: "CooldownAdvance", 98: "Unhealing", 99: "Fatigue", 100: "Block",
    101: "Lucky", 102: "Regeneration", 103: "Vampirism", 104: "Spikes",
    105: "Mana", 106: "Empower", 107: "Heat", 108: "Poison",
    109: "Blind", 110: "Cold", 111: "Win", 112: "Loss",
}
DAMAGE_TYPES = (1, 2, 3)     # DealDamage / CriticalDamage / MissedAttack
HIT_TYPES = (1, 2)           # 有 params.damage 的命中类


def type_name(t: int) -> str:
    return TYPE_NAMES.get(int(t), "T%d" % int(t))


# ======================================================================
# 事件归一化（真机 compact 行 / sim to_record → 同构四元组）
# ======================================================================

def norm_real_event(ev: Any) -> dict[str, Any] | None:
    """真机 compact 事件 [id,t,type,os,onm,ts,tnm,params] → 归一 dict。

    兼容完整 dict 形式（{"t"/"type"/"origin_side"/"origin_name"/...}）。
    """
    if isinstance(ev, dict):
        t = float(ev.get("t", ev.get("timestamp", 0.0)) or 0.0)
        typ = int(ev.get("type", -1))
        actor = int(ev.get("origin_side", ev.get("side", -1)) or -1)
        aname = str(ev.get("origin_name", ev.get("origin", "") or ""))
        tside = int(ev.get("target_side", -1) or -1)
        tname = str(ev.get("target_name", "") or "")
        params = ev.get("params") or {}
    elif isinstance(ev, (list, tuple)):
        if len(ev) < 8:
            return None
        t = float(ev[1] or 0.0)
        typ = int(ev[2])
        actor = int(ev[3])
        aname = str(ev[4] or "")
        tside = int(ev[5])
        tname = str(ev[6] or "")
        params = ev[7] or {}
    else:
        return None
    if typ in DAMAGE_TYPES and tside < 0 and actor in (0, 1):
        tside = 1 - actor
    return {"t": t, "type": typ, "actor_side": actor, "actor_name": aname,
            "target_side": tside, "target_name": tname, "params": params}


def norm_sim_event(rec: dict[str, Any]) -> dict[str, Any] | None:
    """sim.events.to_record → 归一 dict（origin str / side / target 面）。"""
    if not isinstance(rec, dict):
        return None
    t = rec.get("t")
    t = float(t) if isinstance(t, (int, float)) else 0.0
    typ = int(rec.get("type", -1))
    origin = rec.get("origin")
    aname = str(origin) if isinstance(origin, str) else ""
    side = rec.get("side")
    actor = int(side) if isinstance(side, int) and not isinstance(side, bool) \
        else -1
    tgt = rec.get("target")
    tside = int(tgt) if isinstance(tgt, int) and not isinstance(tgt, bool) \
        else -1
    if typ in DAMAGE_TYPES and tside < 0 and actor in (0, 1):
        tside = 1 - actor
    params = rec.get("params") or {}
    return {"t": t, "type": typ, "actor_side": actor, "actor_name": aname,
            "target_side": tside, "target_name": "", "params": params}


def norm_events(events: Sequence[Any], *, sim: bool) -> list[dict[str, Any]]:
    out = []
    for ev in events:
        n = norm_sim_event(ev) if sim else norm_real_event(ev)
        if n is not None:
            out.append(n)
    return out


# ======================================================================
# 分布度量
# ======================================================================

def type_hist(events: Sequence[dict[str, Any]]) -> Counter:
    return Counter(int(e["type"]) for e in events)


def share_vector(hist: Counter, *, total: float | None = None
                 ) -> dict[str, float]:
    tot = float(total if total is not None else sum(hist.values()))
    if tot <= 0:
        return {}
    return {str(k): v / tot for k, v in hist.items()}


def tv(p: dict[str, float], q: dict[str, float]) -> float:
    keys = set(p) | set(q)
    return 0.5 * sum(abs(p.get(k, 0.0) - q.get(k, 0.0)) for k in keys)


def activation_hist(events: Sequence[dict[str, Any]]) -> Counter:
    """type=0（Activation）按施放物品名聚合（side 前缀区分双方同名物）。"""
    c: Counter = Counter()
    for e in events:
        if int(e["type"]) == 0:
            c["%d|%s" % (int(e["actor_side"]), e["actor_name"])] += 1
    return c


def damage_hist(events: Sequence[dict[str, Any]]) -> Counter:
    """type 1/2 按施放物品名聚合伤害总量（params.damage）。"""
    c: Counter = Counter()
    for e in events:
        if int(e["type"]) in HIT_TYPES:
            dmg = e["params"].get("damage") if isinstance(e["params"], dict) else 0
            try:
                d = float(dmg or 0.0)
            except (TypeError, ValueError):
                d = 0.0
            if d > 0:
                c["%d|%s" % (int(e["actor_side"]), e["actor_name"])] += d
    return c


def last_t(events: Sequence[dict[str, Any]]) -> float:
    return max((float(e["t"]) for e in events), default=0.0)


def fight_metrics(real_events: Sequence[dict[str, Any]],
                  sim_events: Sequence[dict[str, Any]],
                  *, unreg_names: set[str] | None = None) -> dict[str, Any]:
    """单场对账度量（同初始棋盘重放；事件流分布级）。

    unreg_names：该场未登记（sim 零效果回退）物品名集 → 额外输出
    「未登记施放事件占比」与「仅登记物品事件」的类型 TV（机制面归因分解）。
    """
    rh, sh = type_hist(real_events), type_hist(sim_events)
    rp, sp = share_vector(rh), share_vector(sh)
    ra, sa = activation_hist(real_events), activation_hist(sim_events)
    rd, sd = damage_hist(real_events), damage_hist(sim_events)
    out: dict[str, Any] = {
        "n_real": sum(rh.values()), "n_sim": sum(sh.values()),
        "tv_types": tv(rp, sp),
        "tv_act": tv(share_vector(ra), share_vector(sa)),
        "tv_dmg": tv(share_vector(rd), share_vector(sd)),
        "dur_real": last_t(real_events), "dur_sim": last_t(sim_events),
        "types_real": dict(rh), "types_sim": dict(sh),
        "act_real": dict(ra), "act_sim": dict(sa),
        "dmg_real": dict(rd), "dmg_sim": dict(sd),
    }
    if unreg_names is not None:
        named = [e for e in real_events if e["actor_name"]]
        n_unreg = sum(1 for e in named if e["actor_name"] in unreg_names)
        out["unreg_actor_share"] = (n_unreg / len(named)) if named else 0.0
        r_keep = [e for e in real_events
                  if e["actor_name"] not in unreg_names]
        s_keep = [e for e in sim_events
                  if e["actor_name"] not in unreg_names]
        out["tv_types_registered"] = tv(
            share_vector(type_hist(r_keep)),
            share_vector(type_hist(s_keep)))
        out["n_real_registered"] = len(r_keep)
        out["n_sim_registered"] = len(s_keep)
    return out


# ======================================================================
# 重放（真机初始棋盘 → sim 事件流）
# ======================================================================

def setup_from_obs(obs_items: Sequence[dict[str, Any]], *, health: float,
                   stamina: float, name_to_gid: dict[str, int],
                   gems: set[int], sockets: dict[int, int] | None = None,
                   problems: list[str] | None = None
                   ) -> tuple[SimSetup | None, dict[str, Any]]:
    """真机 obs 物品清单 → SimSetup（items_from_obs 口径 + M4 装配 + socket）。"""
    prob: list[str] = problems if problems is not None else []
    rows = items_from_obs(obs_items, name_to_gid=name_to_gid, gems=gems,
                          problems=prob, sockets=sockets)
    layout_rows = [[int(it["gid"]), int(it["x"]), int(it["y"]), int(it["rot"])]
                   for it in rows]
    if not layout_rows:
        return None, {"n_items": 0, "unregistered": [], "problems": list(prob)}
    try:
        placements, pl_probs = parse_layout(layout_rows)
        build = assemble(placements)
    except Exception as e:  # noqa: BLE001 —— 重放面记账，不静默
        prob.append("装配失败: %r" % (e,))
        return None, {"n_items": 0, "unregistered": [], "problems": list(prob)}
    prob.extend(pl_probs)
    socket_map = [list(it.get("gems") or []) for it in rows]
    items = _attach_socket_specs(build.items, socket_map)
    setup = SimSetup(items=items, health=float(health), stamina=float(stamina),
                     placements=placements)
    meta = {"n_items": len(layout_rows),
            "n_registered": build.meta["n_registered"],
            "unregistered": list(build.meta["unregistered"]),
            "n_gem": sum(1 for it in rows if it.get("gems")),
            "problems": list(prob)}
    return setup, meta


def _seed_for(row: dict[str, Any], idx: int) -> int:
    key = "%s:%s:%s:%s" % (row.get("iid", ""), row.get("round", ""),
                           row.get("fight_no", idx), idx)
    h = hashlib.md5(key.encode("utf-8")).hexdigest()
    return int(h[:8], 16)


def replay_row(row: dict[str, Any], *, name_to_gid: dict[str, int],
               gems: set[int], sockets: dict[int, int] | None = None,
               seed: int | None = None, idx: int = 0
               ) -> dict[str, Any]:
    """真机事件行 → sim 重放（返回 {"events": [...归一...], "meta": ...}）。"""
    problems: list[str] = []
    rnd = max(1, int(row.get("round", 1) or 1))
    sock = sockets if sockets is not None else socket_counts()
    player_items = row.get("player_items") or []
    opp_items = row.get("opp_items") or []
    n_sack_p = sum(1 for it in player_items
                   if name_to_gid.get(str(it.get("name"))) == STAMINA_SACK_GID)
    n_sack = sum(1 for it in opp_items
                 if name_to_gid.get(str(it.get("name"))) == STAMINA_SACK_GID)
    # S5.184 B2：两侧初始耐力均 = 5 + 各侧 Stamina Sack 数
    # （玩家 Character.gd:972-979；对手 roundData.stamina RunDatabase.gd:575）。
    p_setup, p_meta = setup_from_obs(player_items,
                                     health=max_health_at(BASE_HEALTH, rnd),
                                     stamina=BASE_STAMINA + n_sack_p,
                                     name_to_gid=name_to_gid,
                                     gems=gems, sockets=sock, problems=problems)
    o_setup, o_meta = setup_from_obs(opp_items,
                                     health=max_health_at(BASE_HEALTH, rnd),
                                     stamina=BASE_STAMINA + n_sack,
                                     name_to_gid=name_to_gid, gems=gems,
                                     sockets=sock, problems=problems)
    if p_setup is None or o_setup is None:
        # 空清单路径不产生其他 problem（setup_from_obs ∅→None 无记账）
        # → 侧缺观测显式补记（S5.379 批 2：真机 32% 事件行缺玩家侧 obs）
        if not player_items:
            problems.append("玩家侧 obs 缺（player_items 空）——重放需双方棋盘")
        if not opp_items:
            problems.append("对手侧 obs 缺（opp_items 空）——重放需双方棋盘")
        return {"ok": False, "events": [], "winner": None,
                "problems": problems, "p_meta": p_meta, "o_meta": o_meta,
                "unreg_names": set()}
    eng = SimEngine(seed=_seed_for(row, idx) if seed is None else int(seed))
    try:
        res = eng.run(p_setup, o_setup)
    except Exception as e:  # noqa: BLE001 —— 重放面记账
        problems.append("sim 运行异常: %r" % (e,))
        return {"ok": False, "events": [], "winner": None,
                "problems": problems, "p_meta": p_meta, "o_meta": o_meta,
                "unreg_names": set()}
    unreg = set(p_meta["unregistered"]) | set(o_meta["unregistered"])
    return {"ok": True, "events": norm_events(res.records, sim=True),
            "winner": int(res.winner), "duration": float(res.duration),
            "problems": problems, "p_meta": p_meta, "o_meta": o_meta,
            "unreg_names": unreg}


# ======================================================================
# 层内聚合 + 判定
# ======================================================================

def _mean_share(vectors: Sequence[dict[str, float]]) -> dict[str, float]:
    acc: Counter = Counter()
    for v in vectors:
        for k, x in v.items():
            acc[k] += x
    n = float(len(vectors))
    if n <= 0:
        return {}
    return {k: v / n for k, v in acc.items()}


def _mean(items: Sequence[float]) -> float | None:
    return (sum(items) / len(items)) if items else None


def _median(items: Sequence[float]) -> float | None:
    if not items:
        return None
    xs = sorted(items)
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else 0.5 * (xs[m - 1] + xs[m])


def compare_rows(rows: Sequence[dict[str, Any]], *,
                 name_to_gid: dict[str, int] | None = None,
                 gems: set[int] | None = None,
                 sockets: dict[int, int] | None = None,
                 bands=None, layer_key: str = "round",
                 threshold: float = 0.10,
                 min_layer: int = 20, min_item_fights: int = 20
                 ) -> dict[str, Any]:
    """真机事件行 → 重放 + 层内对账报告。

    layer_key="round"（默认，L1 权威）：单轮回合分层（r1..r18，取行
    ``round``）；"items"：旧口径（对手物品数带内分层，已废止，仅历史
    对照）。带外行计入 accounting.n_unbanded（不静默折叠）。
    """
    if name_to_gid is None or gems is None:
        name_to_gid, _master, gems = load_name_index()
    sock = sockets if sockets is not None else socket_counts()
    bands_ = bands if bands is not None else layer_bands(layer_key)
    if layer_key == "items":
        key_of = lambda row: len(row.get("opp_items") or [])  # noqa: E731
    else:
        key_of = lambda row: layer_value(row, "round")  # noqa: E731
    per: list[dict[str, Any]] = []
    replay_err = 0
    n_real_events = 0
    for idx, row in enumerate(rows):
        revents = norm_events(row.get("events") or [], sim=False)
        if not revents:
            continue
        rep = replay_row(row, name_to_gid=name_to_gid, gems=gems, sockets=sock,
                         idx=idx)
        if not rep["ok"]:
            replay_err += 1
            per.append({"row": row, "events": revents, "sim": None,
                        "err": rep["problems"]})
            continue
        m = fight_metrics(revents, rep["events"],
                          unreg_names=rep["unreg_names"])
        band = band_of(key_of(row), bands_) or "other"
        outcome = str(row.get("outcome") or "?")
        real_win = 0 if outcome == "W" else (1 if outcome == "L" else None)
        m.update({
            "band": band, "iid": row.get("iid"), "round": row.get("round"),
            "outcome": outcome, "real_win": real_win,
            "sim_win": rep["winner"],
            "winner_match": (None if real_win is None
                             else int(real_win == rep["winner"])),
            "unreg_p": rep["p_meta"]["n_items"] - rep["p_meta"]["n_registered"],
            "unreg_o": rep["o_meta"]["n_items"] - rep["o_meta"]["n_registered"],
            "n_items_p": rep["p_meta"]["n_items"],
            "n_items_o": rep["o_meta"]["n_items"],
        })
        per.append({"row": row, "events": revents, "sim": rep["events"],
                    "metrics": m})
        n_real_events += len(revents)
    # ---- 层内聚合
    layers: list[dict[str, Any]] = []
    for _lo, _hi, label in bands_:
        fs = [p for p in per if p.get("metrics", {}).get("band") == label]
        if len(fs) < min_layer:
            layers.append({"band": label, "n_fights": len(fs),
                           "verdict": "na",
                           "reason": "样本不足（n=%d<%d）" % (len(fs), min_layer)})
            continue
        rshare = _mean_share([share_vector(type_hist(p["events"])) for p in fs])
        sshare = _mean_share([share_vector(type_hist(p["sim"])) for p in fs])
        dshare_r = _mean_share([share_vector(damage_hist(p["events"]))
                                for p in fs])
        dshare_s = _mean_share([share_vector(damage_hist(p["sim"]))
                                for p in fs])
        type_tv = tv(rshare, sshare)
        dmg_tv = tv(dshare_r, dshare_s)
        act_r = _mean_share([share_vector(activation_hist(p["events"]))
                             for p in fs])
        act_s = _mean_share([share_vector(activation_hist(p["sim"]))
                             for p in fs])
        act_tv = tv(act_r, act_s)
        # 逐类型偏差（share 差绝对值 top）
        keys = sorted(set(rshare) | set(sshare),
                      key=lambda k: -abs(rshare.get(k, 0.0)
                                         - sshare.get(k, 0.0)))
        type_dev = [{"type": int(k), "name": type_name(int(k)),
                     "real": rshare.get(k, 0.0), "sim": sshare.get(k, 0.0),
                     "diff": sshare.get(k, 0.0) - rshare.get(k, 0.0)}
                    for k in keys[:8]]
        match = [p["metrics"]["winner_match"] for p in fs
                 if p["metrics"]["winner_match"] is not None]
        dur_r = [p["metrics"]["dur_real"] for p in fs]
        dur_s = [p["metrics"]["dur_sim"] for p in fs]
        n_real = [p["metrics"]["n_real"] for p in fs]
        n_sim = [p["metrics"]["n_sim"] for p in fs]
        unreg = [p["metrics"]["unreg_p"] + p["metrics"]["unreg_o"] for p in fs]
        unreg_share = [p["metrics"].get("unreg_actor_share", 0.0) for p in fs]
        tv_reg = [p["metrics"]["tv_types_registered"] for p in fs
                  if p["metrics"].get("tv_types_registered") is not None]
        reasons = []
        if type_tv > threshold:
            reasons.append("type_tv=%.3f>%.2f" % (type_tv, threshold))
        verdict = "pass" if not reasons else "fail"
        layers.append({
            "band": label, "n_fights": len(fs), "verdict": verdict,
            "reasons": reasons,
            "type_tv": type_tv, "dmg_tv": dmg_tv, "act_tv": act_tv,
            "mean_events_real": _mean(n_real), "mean_events_sim": _mean(n_sim),
            "median_dur_real": _median(dur_r), "median_dur_sim": _median(dur_s),
            "winner_agreement": (_mean(match) if match else None),
            "mean_unregistered": _mean(unreg),
            "mean_unreg_actor_share": _mean(unreg_share),
            "mean_tv_registered": _mean(tv_reg),
            "type_dev": type_dev,
        })
    # ---- 逐物品激活偏差（跨层 pooled，按施放方侧）
    dev_items: list[dict[str, Any]] = []
    names: Counter = Counter()
    for p in per:
        if p.get("sim") is None:
            continue
        for k in activation_hist(p["events"]):
            names[k] += 1
    for key, nf in names.items():
        if nf < min_item_fights:
            continue
        ra = sum(activation_hist(p["events"]).get(key, 0)
                 for p in per if p.get("sim") is not None)
        sa = sum(activation_hist(p["sim"]).get(key, 0)
                 for p in per if p.get("sim") is not None)
        mean_r = ra / nf
        mean_s = sa / nf
        # 平滑 log2 比（+0.5 计数防 0）
        lr = math.log2((mean_s + 0.5) / (mean_r + 0.5))
        dev_items.append({"key": key, "n_fights": nf,
                          "mean_real": mean_r, "mean_sim": mean_s,
                          "log2_ratio": lr, "abs_log2": abs(lr)})
    dev_items.sort(key=lambda d: -d["abs_log2"])
    # ---- 判定
    fails = [lyr for lyr in layers if lyr.get("verdict") == "fail"]
    nas = [lyr for lyr in layers if lyr.get("verdict") == "na"]
    verdict = "fail" if fails else ("na" if len(nas) == len(layers) else "pass")
    summary = {
        "verdict": verdict,
        "note": ("机制面判据（S5.171 双判据）：层内事件类型 share TV≤%.2f"
                 "（同初始棋盘重放；RNG 不对齐 → 分布级，非逐事件）；"
                 "分层=%s" % (threshold,
                              "单轮回合 r1..r18（L1 权威）"
                              if layer_key == "round" else
                              "物品数段（旧口径，已废止，仅历史对照）")),
        "fails": [lyr["band"] for lyr in fails],
        "layer_key": layer_key,
    }
    return {
        "schema": REPORT_SCHEMA,
        "mode": MODE,
        "threshold": threshold,
        "accounting": {
            "real_rows": len(rows), "replayed": sum(
                1 for p in per if p.get("sim") is not None),
            "replay_errors": replay_err,
            "real_events": n_real_events,
            "sim_events": sum(len(p["sim"]) for p in per
                              if p.get("sim") is not None),
            "layer_key": layer_key,
            "n_unbanded": sum(1 for p in per
                              if p.get("metrics", {}).get("band") == "other"),
        },
        "layers": layers,
        "deviations": {"items": dev_items[:20]},
        "summary": summary,
    }


# ======================================================================
# 配对回放（H1 战斗解算 vs H2 生成/供给：同建置逐场多 seed 重打）
# ======================================================================

def _pair_seed(seed_base: int, idx: int, k: int) -> int:
    """配对面逐行 seed（行间/seed 间互异；确定性可复现）。"""
    return (int(seed_base) + int(idx) * 7919 + int(k)) & 0x7FFFFFFF


def replay_win_prob(row: dict[str, Any], *, name_to_gid: dict[str, int],
                    gems: set[int], sockets: dict[int, int] | None = None,
                    seeds: int = 8, seed_base: int = 20260910,
                    idx: int = 0) -> dict[str, Any] | None:
    """同建置真机棋盘 → sim 多 seed 重放 → 玩家胜率估计。

    口径：每行用 seeds 条独立 RNG 流（`_pair_seed`）重放同一初始棋盘，
    p = P(sim 玩家胜)；返回值含首次成功 seed 胜负与建置面计数（未登记/
    物品数），供「登记缺口」与「干净子集」分解。全部重放失败 → None。
    """
    probs: list[float] = []
    errs: list[str] = []
    meta: dict[str, Any] = {}
    first_win: int | None = None
    for k in range(int(seeds)):
        rep = replay_row(row, name_to_gid=name_to_gid, gems=gems,
                         sockets=sockets, seed=_pair_seed(seed_base, idx, k),
                         idx=idx)
        if rep["ok"]:
            w = 1 if int(rep["winner"]) == 0 else 0
            probs.append(float(w))
            if first_win is None:
                first_win = w
            if not meta:
                meta = {
                    "n_p": int(rep["p_meta"]["n_items"]),
                    "n_o": int(rep["o_meta"]["n_items"]),
                    "unreg_p": int(rep["p_meta"]["n_items"]
                                    - rep["p_meta"]["n_registered"]),
                    "unreg_o": int(rep["o_meta"]["n_items"]
                                    - rep["o_meta"]["n_registered"]),
                }
        else:
            errs.extend(str(e) for e in rep["problems"][:2])
    if not probs:
        return None
    out: dict[str, Any] = {
        "p": sum(probs) / len(probs), "n_seed_ok": len(probs),
        "win_first": int(first_win if first_win is not None else 0),
        "errors": errs[:4],
    }
    out.update(meta)
    return out


def _bootstrap_delta(recs: Sequence[dict[str, Any]], *, iters: int = 1000,
                     seed: int = 20260910, alpha: float = 0.05
                     ) -> dict[str, Any] | None:
    """Δ = mean(sim_p) − mean(real_wr) 的 bootstrap 95% CI（行级重采样）。"""
    n = len(recs)
    if n == 0:
        return None
    ps = [float(r["p"]) for r in recs]
    ys = [float(r["y"]) for r in recs]
    delta = sum(ps) / n - sum(ys) / n
    rng = random.Random(int(seed))
    boots: list[float] = []
    for _ in range(int(iters)):
        sp = 0.0
        sy = 0.0
        for _ in range(n):
            j = rng.randrange(n)
            sp += ps[j]
            sy += ys[j]
        boots.append(sp / n - sy / n)
    boots.sort()
    lo = boots[int(alpha / 2 * len(boots))]
    hi = boots[min(len(boots) - 1, int((1 - alpha / 2) * len(boots)) - 1)]
    return {"delta": delta, "ci95": [lo, hi]}


def _pair_agg(recs: Sequence[dict[str, Any]], *, boot: int, seed: int
              ) -> dict[str, Any]:
    n = len(recs)
    if n == 0:
        return {"n": 0}
    b = _bootstrap_delta(recs, iters=boot, seed=seed)
    clean = [r for r in recs if r["unreg_p"] == 0 and r["unreg_o"] == 0]
    out: dict[str, Any] = {
        "n": n, "n_clean": len(clean),
        "real_wr": sum(r["y"] for r in recs) / n,
        "sim_p": sum(r["p"] for r in recs) / n,
        "delta": b["delta"] if b else None,
        "delta_ci95": b["ci95"] if b else None,
        "sim_wr_first": sum(r["win_first"] for r in recs) / n,
        "mean_items_p": sum(r["n_p"] for r in recs) / n,
        "mean_items_o": sum(r["n_o"] for r in recs) / n,
        "unreg_rate_p": sum(1 for r in recs if r["unreg_p"] > 0) / n,
        "unreg_rate_o": sum(1 for r in recs if r["unreg_o"] > 0) / n,
        "mean_unreg_p": sum(r["unreg_p"] for r in recs) / n,
        "mean_unreg_o": sum(r["unreg_o"] for r in recs) / n,
    }
    if clean:
        out["clean_real_wr"] = sum(r["y"] for r in clean) / len(clean)
        out["clean_sim_p"] = sum(r["p"] for r in clean) / len(clean)
        out["clean_delta"] = out["clean_sim_p"] - out["clean_real_wr"]
    return out


def pair_report(rows: Sequence[dict[str, Any]], *,
                name_to_gid: dict[str, int] | None = None,
                gems: set[int] | None = None,
                sockets: dict[int, int] | None = None,
                seeds: int = 8, seed_base: int = 20260910,
                boot: int = 1000, min_cell: int = 5) -> dict[str, Any]:
    """真机事件行 → 同建置多 seed 配对回放（H1/H2 归因面）。

    分组：groups=[r1-3, r4+, ...]；rounds=逐轮；round_wins=r≤3 逐
    (round,wins) 单元（n≥min_cell）。y=1=真机玩家胜（outcome W）；
    p=P(sim 玩家胜|同一初始棋盘)；Δ=p−y 显著负 = 同建置下 sim 玩家偏弱
    （H1 战斗解算）；Δ≈0 但总胜率差存在 → 指向 H2 生成/供给面。
    """
    if name_to_gid is None or gems is None:
        name_to_gid, _master, gems = load_name_index()
    sock = sockets if sockets is not None else socket_counts()
    recs: list[dict[str, Any]] = []
    skipped = 0
    errors = 0
    for idx, row in enumerate(rows):
        outcome = str(row.get("outcome") or "?")
        if outcome not in ("W", "L"):
            skipped += 1
            continue
        rep = replay_win_prob(row, name_to_gid=name_to_gid, gems=gems,
                              sockets=sock, seeds=seeds,
                              seed_base=seed_base, idx=idx)
        if rep is None:
            errors += 1
            continue
        recs.append({
            "iid": row.get("iid"), "round": int(row.get("round", 1) or 1),
            "wins": int(row.get("wins", 0) or 0),
            "y": 1.0 if outcome == "W" else 0.0,
            "p": rep["p"], "win_first": rep["win_first"],
            "n_p": rep["n_p"], "n_o": rep["n_o"],
            "unreg_p": rep["unreg_p"], "unreg_o": rep["unreg_o"],
        })
    rounds = sorted({r["round"] for r in recs})
    groups: list[dict[str, Any]] = []
    early = [r for r in recs if r["round"] <= 3]
    late = [r for r in recs if r["round"] > 3]
    for label, rs in (("r1-3", early), ("r4+", late)):
        agg = _pair_agg(rs, boot=boot, seed=seed_base)
        agg["band"] = label
        groups.append(agg)
    per_round = []
    for rd in rounds:
        agg = _pair_agg([r for r in recs if r["round"] == rd],
                        boot=boot, seed=seed_base + rd)
        agg["band"] = "r%d" % rd
        per_round.append(agg)
    cells = []
    for rd in sorted({r["round"] for r in early}):
        for w in sorted({r["wins"] for r in early if r["round"] == rd}):
            rs = [r for r in early if r["round"] == rd and r["wins"] == w]
            if len(rs) < min_cell:
                continue
            agg = _pair_agg(rs, boot=boot, seed=seed_base + rd * 100 + w)
            agg["band"] = "r%dw%d" % (rd, w)
            agg["round"] = rd
            agg["wins"] = w
            cells.append(agg)
    summary = {
        "verdict": "info",
        "note": ("配对面（H1）：同建置真机棋盘 × %d seed 重放，Δ=sim_p−real_wr"
                 "（负=同建置下 sim 玩家偏弱）；Δ≈0 而总胜率差存→非战斗解算面"
                 % seeds),
    }
    return {
        "schema": PAIR_SCHEMA, "mode": PAIR_MODE,
        "seeds": int(seeds), "seed_base": int(seed_base),
        "accounting": {
            "rows": len(rows), "replayed": len(recs),
            "skipped_non_wl": skipped, "replay_errors": errors,
        },
        "groups": groups, "rounds": per_round, "round_wins": cells,
        "per_row": recs, "summary": summary,
    }


def render_pair(rep: dict[str, Any]) -> str:
    lines: list[str] = []
    acc = rep["accounting"]
    lines.append("event-pair schema=%s seeds=%d base=%d rows=%d replayed=%d "
                 "skip(non-W/L)=%d err=%d"
                 % (rep["schema"], rep["seeds"], rep["seed_base"],
                    acc["rows"], acc["replayed"], acc["skipped_non_wl"],
                    acc["replay_errors"]))
    lines.append("band   n     real_wr  sim_p   delta   d_ci95           "
                 "clean_n  clean_d   first   items_p/o      unreg_p/o")
    for g in rep["groups"]:
        if not g.get("n"):
            lines.append("%-6s 0" % g.get("band", "?"))
            continue
        ci = g["delta_ci95"] or [0.0, 0.0]
        lines.append("%-6s %-5d %.3f    %.3f   %+.3f  [%+.3f,%+.3f]  "
                     "%-7d %s  %.3f   %.1f/%.1f     %.2f/%.2f"
                     % (g["band"], g["n"], g["real_wr"], g["sim_p"],
                        g["delta"], ci[0], ci[1], g["n_clean"],
                        ("%+.3f" % g["clean_delta"] if "clean_delta" in g
                         else "-"),
                        g["sim_wr_first"], g["mean_items_p"],
                        g["mean_items_o"], g["unreg_rate_p"],
                        g["unreg_rate_o"]))
    lines.append("-- per round --")
    for g in rep["rounds"]:
        if not g.get("n"):
            continue
        ci = g["delta_ci95"] or [0.0, 0.0]
        lines.append("%-6s n=%-4d real=%.3f sim_p=%.3f d=%+.3f [%+.3f,%+.3f]"
                     % (g["band"], g["n"], g["real_wr"], g["sim_p"],
                        g["delta"], ci[0], ci[1]))
    lines.append("-- r1-3 (round,wins) cells --")
    for g in rep["round_wins"]:
        ci = g["delta_ci95"] or [0.0, 0.0]
        lines.append("%-7s n=%-4d real=%.3f sim_p=%.3f d=%+.3f [%+.3f,%+.3f]"
                     % (g["band"], g["n"], g["real_wr"], g["sim_p"],
                        g["delta"], ci[0], ci[1]))
    lines.append("summary: %s" % rep["summary"]["note"])
    return "\n".join(lines)


def render_text(rep: dict[str, Any]) -> str:
    lines: list[str] = []
    acc = rep["accounting"]
    lines.append("event-recon schema=%s mode=%s rows=%d replayed=%d err=%d "
                 "events r/s=%d/%d"
                 % (rep["schema"], rep["mode"], acc["real_rows"],
                    acc["replayed"], acc["replay_errors"],
                    acc["real_events"], acc["sim_events"]))
    lines.append("band  n   type_tv  tv_reg  dmg_tv  act_tv  ev_r/ev_s  "
                 "dur_r/dur_s  win_agr  unreg_shr  verdict")
    for lyr in rep["layers"]:
        def _f(v, fmt="%.3f"):
            return fmt % v if isinstance(v, (int, float)) else "-"
        lines.append("%-5s %3d  %7s  %6s  %6s  %6s  %4s/%-4s  %4s/%-4s  "
                     "%7s  %9s  %s"
                     % (lyr["band"], lyr["n_fights"], _f(lyr.get("type_tv")),
                        _f(lyr.get("mean_tv_registered")),
                        _f(lyr.get("dmg_tv")), _f(lyr.get("act_tv")),
                        _f(lyr.get("mean_events_real"), "%.0f"),
                        _f(lyr.get("mean_events_sim"), "%.0f"),
                        _f(lyr.get("median_dur_real"), "%.1f"),
                        _f(lyr.get("median_dur_sim"), "%.1f"),
                        _f(lyr.get("winner_agreement")),
                        _f(lyr.get("mean_unreg_actor_share")),
                        lyr.get("verdict")))
    for lyr in rep["layers"]:
        if not lyr.get("type_dev"):
            continue
        lines.append("  [%s] type_dev: %s" % (
            lyr["band"],
            ", ".join("%s %+.3f" % (d["name"], d["diff"])
                      for d in lyr["type_dev"][:5])))
    items = rep["deviations"]["items"][:10]
    if items:
        lines.append("  top item activation deviations (log2 sim/real):")
        for d in items:
            lines.append("    %-28s n=%-4d real=%.2f sim=%.2f log2=%+.2f"
                         % (d["key"], d["n_fights"], d["mean_real"],
                            d["mean_sim"], d["log2_ratio"]))
    lines.append("summary: verdict=%s fails=%s"
                 % (rep["summary"]["verdict"], rep["summary"]["fails"]))
    return "\n".join(lines)


def load_event_rows(dir_path: str) -> list[dict[str, Any]]:
    """目录内 *_events.jsonl（bpb.combat_events.v1）→ 行列表（过滤空事件行）。"""
    out: list[dict[str, Any]] = []
    if not os.path.isdir(dir_path):
        return out
    for fn in sorted(os.listdir(dir_path)):
        if not fn.endswith("_events.jsonl"):
            continue
        with open(os.path.join(dir_path, fn), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if int(row.get("n_events", len(row.get("events") or [])) or 0) <= 0:
                    continue    # 空事件行（prep 相位残影；S5.171 探针实证）
                out.append(row)
    return out


def _load_validated(dir_path: str, *, round_min: int | None = None,
                    round_max: int | None = None) -> list[dict[str, Any]]:
    """事件目录校验（存在性 + 有效行 + 轮次过滤后非空）；失败抛 InputError。"""
    require_dir_rows(dir_path, kind="真机事件", suffix="_events.jsonl")
    rows = load_event_rows(dir_path)
    if round_min is not None:
        rows = [r for r in rows if int(r.get("round", 0) or 0) >= round_min]
    if round_max is not None:
        rows = [r for r in rows if int(r.get("round", 0) or 0) <= round_max]
    if not rows:
        raise InputError(
            "真机事件目录无有效样本（*_events.jsonl n_events>0%s）：%s"
            % (" round %s..%s" % (round_min, round_max)
               if (round_min is not None or round_max is not None) else "",
               dir_path))
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：
      python -m sim.event_recon report --real-dir <dir> [--out <prefix>]
        [--threshold 0.10] [--min-layer 20] [--min-item-fights 20]
        [--round-min N] [--round-max N]
      python -m sim.event_recon pair --real-dir <dir> [--out <prefix>]
        [--seeds 8] [--seed-base N] [--boot 1000] [--min-cell 5]
        [--round-min N] [--round-max N]
    """
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m sim.event_recon")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report", help="真机事件目录 → 机制面分布对账报告")
    p.add_argument("--real-dir", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--threshold", type=float, default=0.10)
    p.add_argument("--min-layer", type=int, default=20)
    p.add_argument("--min-item-fights", type=int, default=20)
    p.add_argument("--layer-key", choices=("round", "items"),
                   default="round",
                   help="分层键：round=单轮回合（默认，L1 权威）|"
                        "items=旧物品数段（已废止，仅历史对照）")
    p.add_argument("--round-min", type=int, default=None)
    p.add_argument("--round-max", type=int, default=None)
    q = sub.add_parser("pair", help="同建置多 seed 配对回放（H1 战斗解算面）")
    q.add_argument("--real-dir", required=True)
    q.add_argument("--out", default=None)
    q.add_argument("--seeds", type=int, default=8)
    q.add_argument("--seed-base", type=int, default=20260910)
    q.add_argument("--boot", type=int, default=1000)
    q.add_argument("--min-cell", type=int, default=5)
    q.add_argument("--round-min", type=int, default=None)
    q.add_argument("--round-max", type=int, default=None)
    args = ap.parse_args(list(argv) if argv is not None else None)

    try:
        rows = _load_validated(args.real_dir, round_min=args.round_min,
                               round_max=args.round_max)
    except InputError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    if args.cmd == "pair":
        rep = pair_report(rows, seeds=args.seeds, seed_base=args.seed_base,
                          boot=args.boot, min_cell=args.min_cell)
        body = render_pair(rep)
        suffix = ".pair"
    else:
        rep = compare_rows(rows, threshold=args.threshold,
                           min_layer=args.min_layer,
                           min_item_fights=args.min_item_fights,
                           layer_key=args.layer_key)
        body = render_text(rep)
        suffix = ".event"
    if args.out:
        with open(args.out + suffix + ".json", "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
        with open(args.out + suffix + ".txt", "w", encoding="utf-8") as f:
            f.write(body + "\n")
    else:
        print(body)
    return 0 if rep["summary"]["verdict"] in ("pass", "info") else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
