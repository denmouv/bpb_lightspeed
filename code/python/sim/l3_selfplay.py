"""sim.l3_selfplay —— S5.163 L3 真机整局自对弈对账面（判据数据面 + 经验对手源）。

判据（spec.md §21.1 L3 行，S5.377 修订）：真机同策略整局自对弈 vs sim
直出，按**单轮回合**分层（r1..r18 各一层；L1 权威
`825/权威/评价与互斗口径.md`——禁止跨回合合并成宽带，旧物品数段口径
已废止）比层内胜率 |Δ|≤0.10 + wilson95 CI 重叠；层内样本不足
（n<min_n）标记 na（不合并）。本模块负责：

  1. **真机战报 → sim 经验对手源**（`EmpiricalOppSource`）：真机整局
     自对弈逐场落盘的 {iid}_fights.jsonl 含对手
     物品清单（name/x/y/cells，AIBridge obs.opponent 树遍历面）→ 按
     (round, 玩家 wins) 分层建池 → sim 侧同分布采样（同策略可比性前提：
     对手分布对齐，见 spec §21.2 策略混淆注记）。
  2. **战报 → 判据行**：fight 行（schema m6.fight_result.v1，层内=该场
     回合 round）+ run 行（schema m6.run_result.v1，键序沿用
     whole_recon.FROZEN_RUN_KEYS，层内=终局轮 n_rounds）。
  3. **判定**：whole_recon.run_dist_report 复用（layer_key 默认 round=
     单轮回合；items=旧物品数口径，仅历史对照；层内 |Δ|≤0.10 + CI
     重叠，任一侧 n<min_n 标 na）。

对手重建口径（真机观测 → sim OpponentRoundData）：
  - name → gid：data/catalogs/item_master.json（name/names.catalog）+ 
    item_name_map.json（csv_name）联合索引（AIBridge getName()=csv_name）；
  - rot：真机 obs 只给 x/y/cells（occupiedCells 绝对格集）→ 以
    run_engine.occ_of 逐 rot 比对还原（0/90/180/270 首个全等者；形状
    对称时任一 rot 等价）；
  - 宝石（type=Gemstone）剔除：socket 宝石真机以独立节点出现在
    obs.opponent 树，占格与宿主重叠 → 重建面按 M4 rows 语义（不表达
    socket）剔除记账（M5 对账面同口径）；
  - health/stamina：对手 roundData 序列化 health=getBaseMaxHealth
    （S5.159 锚点）→ run_rules.max_health_at(25, round)；stamina =
    职业基础 5 + Stamina Sack 件数（Game.gd:2739）。

同策略口径（L3 可比性前提，S5.163 定死）：
  - 策略 = 掩码均匀随机（A 段合法动作集采样 + B 段 SEG_TABLE 目标采样）
    + 同一 _auto_layout_full 摆放求解器；
    真机/sim 两侧同一份代码路径（real backend / SimBackend）；
  - 无 RL/θ（无权重面）；rng 仅实例级种子不同（统计比较，非逐位配对）。
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any, Iterable, Sequence

from .board_state import occ_of
from .run_engine import (OpponentRoundData, OpponentSource)
from .run_rules import max_health_at
from .versioning import sim_version
from .whole_recon import (FROZEN_RUN_KEYS, RUN_RESULT_SCHEMA,
                          run_dist_report)

class InputError(ValueError):
    """判据输入面错误（目录缺失/无样本）——CLI fail-fast
    （825/报告/S5.180-5.189/S5.180-L3重跑护栏.md §4.8 隐患）。"""


FIGHT_SCHEMA = "m6.fight_result.v1"
# fight 行键序冻结（本模块自持 schema；test 锁漂移即红）
FROZEN_FIGHT_KEYS: tuple[str, ...] = (
    "schema", "side", "iid", "run_no", "fight_no", "round", "wins_before",
    "opp_n_items", "winner", "result_source", "hp_p", "hp_o")

STAMINA_SACK_GID = 42          # ItemBook.staminaSackDescriptor（ItemBook.gd:1003）
BASE_STAMINA = 5               # 7 职业一致（classes_data._BASE 25/5/13）
BASE_HEALTH = 25

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__),
                                          "..", "..", "..", ".."))


def _catalog_paths() -> tuple[str, str]:
    cat = os.path.join(_REPO_ROOT, "data", "catalogs")
    return (os.path.join(cat, "item_master.json"),
            os.path.join(cat, "item_name_map.json"))


def load_name_index(*, master_path: str | None = None,
                    name_map_path: str | None = None,
                    include_display: bool = False,
                    audit: list[str] | None = None
                    ) -> tuple[dict[str, int], dict[int, dict[str, Any]],
                               set[int]]:
    """(name→gid, gid→master 条目, 宝石 gid 集)。

    name 索引 = **identifier 面**（item_name_map.by_identifier，S5.316 命名两层：
    AIBridge getName()=identifier=CSV name 列）。display 名默认**不入索引**
    （避免「把 display 名当键」的默认途径）；显式 ``include_display=True`` 才追加
    （identifier 优先，不覆盖），供混合名源的历史数据显式启用。
    冲突（display 名 == 其它 gid 的 identifier）→ 显式审计输出：传入 ``audit``
    列表则追加记录（同时记录 display 排除条数）；未传 audit 且存在冲突 → 硬报错
    （数据歧义不得静默）。宝石集 = item_name_map type_csv=="Gem"。
    """
    mp, nmp = _catalog_paths()
    master_path = master_path or mp
    name_map_path = name_map_path or nmp
    master = json.load(open(master_path, encoding="utf-8"))["items"]
    gid_of: dict[int, dict[str, Any]] = {int(k): v for k, v in master.items()}
    nmap = json.load(open(name_map_path, encoding="utf-8"))
    if nmap.get("schema") != "item-name-map-v2":
        raise ValueError("item_name_map.json 必须为 item-name-map-v2（S5.316；"
                         "重跑 gen_item_name_map.py）：%s" % name_map_path)
    items = nmap.get("items") or {}
    by_identifier = nmap.get("by_identifier") or {}
    if not items or len(by_identifier) != len(items):
        raise ValueError("item_name_map.json by_identifier 不完整：%d/%d"
                         % (len(by_identifier), len(items)))
    name_to_gid: dict[str, int] = {}
    for nm, g in by_identifier.items():
        gid = int(g)
        prev = name_to_gid.get(str(nm))
        if prev is not None and prev != gid:
            raise ValueError("identifier 索引冲突：%r → gid %d / %d"
                             % (nm, prev, gid))
        name_to_gid[str(nm)] = gid
    gems: set[int] = {int(k) for k, ent in items.items()
                      if str(ent.get("type_csv") or "") == "Gem"}
    display: dict[str, int] = {}
    for k, ent in items.items():
        nm = ent.get("display_name")
        if isinstance(nm, str) and nm:
            prev = display.get(nm)
            if prev is not None and prev != int(k):
                raise ValueError("display 名跨 gid 重复：%r（gid %d / %d）"
                                 % (nm, prev, int(k)))
            display[nm] = int(k)
    conflicts = {nm: gid for nm, gid in display.items()
                 if nm in name_to_gid and name_to_gid[nm] != gid}
    if conflicts:
        msg = ("display 名与其它 gid 的 identifier 冲突（S5.316）：" + ", ".join(
            "%r(display gid %d vs identifier gid %d)"
            % (nm, gid, name_to_gid[nm]) for nm, gid in sorted(conflicts.items())))
        if audit is None:
            raise ValueError(msg)
        audit.append(msg)
    if include_display:
        added = 0
        for nm, gid in display.items():
            if nm not in name_to_gid:
                name_to_gid[nm] = gid
                added += 1
        if audit is not None:
            audit.append("include_display=True：display 名追加 %d 条"
                         "（identifier 优先，冲突不覆盖）" % added)
    elif audit is not None:
        audit.append("display 名不入索引：%d 条（include_display=False；S5.316）"
                     % len(display))
    return name_to_gid, gid_of, gems


def infer_rot(name: str, item: dict[str, Any]) -> int:
    """真机 obs 条目（x/y/cells）→ sim rot（0/90/180/270）。

    以 occ_of(name, x, y, rot) 与 cells 集比对；无 cells → 0（近似）。
    形状对称时首个全等 rot 返回（footprint 等价，判据面无差）。
    """
    cells = item.get("cells")
    if not cells:
        return 0
    want = {(int(c[0]), int(c[1])) for c in cells if isinstance(c, (list, tuple))
            and len(c) >= 2}
    if not want:
        return 0
    x = int(item.get("x", 0) or 0)
    y = int(item.get("y", 0) or 0)
    for rot in (0, 90, 180, 270):
        try:
            occ = occ_of(name, x, y, rot)
        except ValueError:
            return 0
        if occ and set(occ) == want:
            return rot
    return 0


def _extracted_items_dir() -> str | None:
    """定位 extracted/Items（socket 数来源；env BPB_EXTRACTED_ITEMS 可覆盖）。

    搜索：从本文件向上逐级找 `825/work/extracted_pure_1.1.9b/Items`（主仓布局）与
    `work/extracted_pure_1.1.9b/Items`（备选）；找不到 → None（调用方降级）。
    """
    import os as _os
    env = _os.environ.get("BPB_EXTRACTED_ITEMS")
    if env and _os.path.isdir(env):
        return env
    p = _os.path.dirname(_os.path.abspath(__file__))
    for _ in range(12):
        for rel in (("825", "work", "extracted_pure_1.1.9b", "Items"),
                    ("work", "extracted_pure_1.1.9b", "Items")):
            cand = _os.path.join(p, *rel)
            if _os.path.isdir(cand):
                return cand
        nxt = _os.path.dirname(p)
        if nxt == p:
            break
        p = nxt
    return None


_SOCKET_COUNTS: dict[int, int] | None = None


def socket_counts() -> dict[int, int]:
    """{gid: numSockets}（缓存；extracted 缺失 → 空表，调用方降级）。"""
    global _SOCKET_COUNTS
    if _SOCKET_COUNTS is None:
        out: dict[int, int] = {}
        try:
            from .cache_runs import load_num_sockets
            ext = _extracted_items_dir()
            if ext:
                csv_path = os.path.join(_REPO_ROOT, "data", "catalogs",
                                        "ItemData_e.csv")
                if os.path.exists(csv_path):
                    out = dict(load_num_sockets(csv_path, ext))
        except (OSError, ValueError, KeyError, ImportError):
            out = {}
        _SOCKET_COUNTS = out
    return _SOCKET_COUNTS


def items_from_obs(obs_items: Sequence[dict[str, Any]], *,
                   name_to_gid: dict[str, int], gems: set[int],
                   problems: list[str] | None = None,
                   sockets: dict[int, int] | None = None
                   ) -> list[dict[str, Any]]:
    """真机 obs.opponent.items → OpponentRoundData items（gid/x/y/rot[/gems]）。

    宝石双态（S5.163 用户裁决 2026-09-09，**禁止剔除**）：宝石既是可放背包
    网格的普通物品（item_master shape=[[1]]，Items/Gems/Gem.gd:20-26
    GemMode{Weapon,Armor,Inventory,Inactive}），也可镶嵌进带孔宿主
    （Items/Item.gd:1558 `not item.isGem() or item.socket==null`）。

    判定序（S5.171 修正：镶嵌态真机 obs 实测恒无位置）：
      ①cells 非空且与**恰好一个带孔非宝石宿主**（numSockets>0）占格重叠
        → 挂宿主 `gems`（镶嵌态）；**宿主无孔（如 Bag）→ 不挂，转②**
        （实测 428/428 有位置宝石均落在 Bag 内网格 = 背包网格态）；
      ②cells 非空且不重叠任何带孔宿主 → 独立物品行（背包网格态，
        含 Bag 内放置，照常计数/放置）；
      ③cells 非空且重叠多宿主 → 挂首个 + problems 记账；
      ④cells 空/坐标无效（obs 无位置的镶嵌态，宿主不在 obs 面）→ 按宿主
        socket 容量轮转挂载（sockets 表；缺失则全宿主轮转）+ problems 记
        "宿主推断"；
      ⑤未知名/无 gid → problems 记账（不静默）。

    返回行仅含可放置条目（镶嵌态宝石不是棋盘行——由宿主携带）；层内
    计数用 OpponentRoundData.n_obs（真机原始节点数）。
    """
    prob = problems if problems is not None else []
    sock = socket_counts() if sockets is None else sockets
    norm: list[dict[str, Any]] = []
    for it in obs_items or []:
        name = str(it.get("name") or "")
        gid = name_to_gid.get(name)
        if gid is None:
            prob.append("未知对手物品名 %r" % name)
            continue
        cells_raw = it.get("cells") or []
        cells = {(int(c[0]), int(c[1])) for c in cells_raw
                 if isinstance(c, (list, tuple)) and len(c) >= 2}
        norm.append({"name": name, "gid": int(gid),
                     "x": int(it.get("x", 0) or 0),
                     "y": int(it.get("y", 0) or 0),
                     "rot": infer_rot(name, it),
                     "cells": cells, "is_gem": gid in gems})
    hosts: list[dict[str, Any]] = []
    for r in norm:
        if not r["is_gem"]:
            hosts.append({"gid": r["gid"], "x": r["x"], "y": r["y"],
                          "rot": r["rot"], "cells": r["cells"],
                          "gems": []})
    pending: list[dict[str, Any]] = []
    for r in norm:
        if not r["is_gem"]:
            continue
        if not r["cells"]:
            pending.append(r)                       # ④ 镶嵌态（无位置）
            continue
        # ① 仅带孔宿主可挂（Bag 无孔 → 网格态②；实测镶嵌态恒无位置）
        owners = [h for h in hosts
                  if (h["cells"] & r["cells"])
                  and int(sock.get(h["gid"], 0)) > 0]
        if len(owners) == 1:
            owners[0]["gems"].append(r["name"])    # ① 镶嵌态（位置可判）
        elif not owners:
            hosts.append({"gid": r["gid"], "x": r["x"], "y": r["y"],
                          "rot": r["rot"], "cells": r["cells"],
                          "gems": []})              # ② 背包网格态
        else:
            prob.append("宝石 %r 与 %d 个带孔宿主重叠 → 挂首个"
                        % (r["name"], len(owners)))
            owners[0]["gems"].append(r["name"])     # ③ 多宿主
    if pending:
        slots: list[dict[str, Any]] = []
        for h in hosts:
            cap = int(sock.get(h["gid"], 0))
            if cap > len(h["gems"]):
                slots.append({"host": h, "left": cap - len(h["gems"])})
        if not slots:                               # 无 socket 信息 → 全宿主轮转
            slots = [{"host": h, "left": 10 ** 9} for h in hosts]
            if hosts:
                prob.append("%d 个无位置宝石：socket 表缺失 → 全宿主轮转挂载"
                            % len(pending))
        for i, g in enumerate(pending):
            if not slots:
                prob.append("宝石 %r 无可用宿主（socket 满/无物品）→ 记账跳过"
                            % g["name"])
                continue
            s = slots[i % len(slots)]
            s["host"]["gems"].append(g["name"])
            s["left"] -= 1
            if s["left"] <= 0:
                slots = [x for x in slots if x is not s]
        prob.append("%d 个无位置宝石按 socket 容量轮转挂载（宿主推断，obs 无宿主面）"
                    % len(pending))
    out: list[dict[str, Any]] = []
    for h in hosts:
        row: dict[str, Any] = {"gid": h["gid"], "x": h["x"], "y": h["y"],
                               "rot": h["rot"]}
        if h["gems"]:
            row["gems"] = list(h["gems"])
        out.append(row)
    return out


def round_data_from_fight(row: dict[str, Any], *,
                          name_to_gid: dict[str, int], gems: set[int],
                          problems: list[str] | None = None
                          ) -> OpponentRoundData:
    """真机战报行 → sim 对手 roundData（health/stamina 公式面）。"""
    items = items_from_obs(row.get("opp_items") or [], name_to_gid=name_to_gid,
                           gems=gems, problems=problems)
    rnd = max(1, int(row.get("round", 1) or 1))
    n_sack = sum(1 for it in items if it["gid"] == STAMINA_SACK_GID)
    return OpponentRoundData(health=max_health_at(BASE_HEALTH, rnd),
                             stamina=BASE_STAMINA + n_sack,
                             class_name="Reaper", items=items,
                             n_obs=len(row.get("opp_items") or []))


class EmpiricalOppSource(OpponentSource):
    """真机战报经验对手源（(round, wins) 分层池 → 均匀采样）。

    分层键 = 真机对局该轮开始时的玩家 wins（matchmaking 相关性保留，
    RunDatabase.sortOpponents wins 项主导）；缺层回退 (round) 池，再回退
    全池；空池 → 空对手（同 FixedLayoutSource([]) 语义，调用方审计）。
    """

    def __init__(self, fight_rows: Iterable[dict[str, Any]], *,
                 seed: int = 0, name_to_gid: dict[str, int] | None = None,
                 gems: set[int] | None = None) -> None:
        if name_to_gid is None or gems is None:
            name_to_gid, _master, gems = load_name_index()
        self.name_to_gid = name_to_gid
        self.gems = gems
        self.problems: list[str] = []
        self._rng = _Lcg(seed)
        self.pools: dict[tuple[int, int], list[OpponentRoundData]] = {}
        self.round_pools: dict[int, list[OpponentRoundData]] = {}
        self.all_pool: list[OpponentRoundData] = []
        for row in fight_rows:
            if not row.get("opp_items"):
                self.problems.append("战报缺 opp_items（round=%s iid=%s）"
                                     % (row.get("round"), row.get("iid")))
                continue
            rd = round_data_from_fight(row, name_to_gid=self.name_to_gid,
                                       gems=self.gems, problems=self.problems)
            if not rd.items:
                continue
            # S5.241：源职业标注（战报行 class/src_class —— 采集批次玩家职业，
            # 非对手职业；ClassMixOppSource 按此配比采样）。
            _cls = ""
            for _k in ("class", "src_class"):
                _v = row.get(_k)
                if isinstance(_v, str) and _v.strip():
                    _cls = _v.strip()
                    break
            rd.pool_class = _cls
            rd.src_row = row   # S5.249：原行引用（rating 注入/审计消费；不参与机制）
            rnd = max(1, int(row.get("round", 1) or 1))
            wins = row.get("wins_before")
            if isinstance(wins, int) and wins >= 0:
                self.pools.setdefault((rnd, wins), []).append(rd)
            self.round_pools.setdefault(rnd, []).append(rd)
            self.all_pool.append(rd)

    def round_data(self, round_num: int, wins: int | None = None,
                   ) -> OpponentRoundData:
        pool = None
        if wins is not None:
            pool = self.pools.get((int(round_num), int(wins)))
        if pool is None:
            pool = self.round_pools.get(int(round_num))
        if pool is None:
            pool = self.all_pool
        if not pool:
            return OpponentRoundData(items=[])
        return pool[self._rng.next(len(pool))]

    # ------------------------------------------------------------ 快照协议
    def _state_view(self) -> dict[str, Any]:
        """活引用视图 = 采样 rng 流（``_Lcg``；pools/round_pools/all_pool
        构建后只读共享，不进状态）。"""
        return {"rng": self._rng}

    def restore_state(self, state: Any) -> None:
        if state is None:
            return
        self._rng = state["rng"]

    def stats(self) -> dict[str, Any]:
        return {"pools": len(self.pools), "round_pools": len(self.round_pools),
                "builds": len(self.all_pool),
                "problems": len(self.problems),
                "problem_samples": self.problems[:5]}


class _Lcg:
    """确定性 64bit LCG（无外部依赖；同 seed 同序列）。"""

    def __init__(self, seed: int) -> None:
        self.state = (int(seed) * 6364136223846793005 + 1442695040888963407) \
            & 0xFFFFFFFFFFFFFFFF

    def next(self, n: int) -> int:
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) \
            & 0xFFFFFFFFFFFFFFFF
        return (self.state >> 33) % max(1, int(n))


# ======================================================================
# 判据行
# ======================================================================

def fight_rows(rows: Sequence[dict[str, Any]], *, side: str
               ) -> list[dict[str, Any]]:
    """真机/sim 战报行 → m6.fight_result.v1 判据行（层内=该场回合 round）。

    winner：1=玩家胜（层内胜率口径与 run_dist_report 一致：winner==1 计胜）；
    仅 result=="win" 记 1，loss/draw/unknown 记 0（draw 单独在
    result_source 面可审计）。

    fast 场（无对手物品捕获——快战斗无 in_combat obs）与 0 物品行剔除：
    对手盘面缺失（旧物品数口径下层键不可定；回合口径下=盘面数据缺失，
    两侧同口径剔除）；result 未定（段末行且无 run 行兜底）同样剔除
    ——判据胜率不被 unknown 计入分母/分子；剔除数由 audit_logs 记账。
    """
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        if r.get("fast"):
            continue
        if str(r.get("result") or "") not in ("win", "loss"):
            continue
        items = r.get("opp_items") or []
        n_items = r.get("opp_count")
        if not isinstance(n_items, int):
            n_items = len(items)
        if n_items <= 0:
            continue
        res = str(r.get("result") or "")
        out.append({
            "schema": FIGHT_SCHEMA,
            "side": side,
            "iid": str(r.get("iid", "")),
            "run_no": int(r.get("episode", 0) or 0),
            "fight_no": int(r.get("fight_no", i) or 0),
            "round": int(r.get("round", 0) or 0),
            "wins_before": int(r.get("wins_before", -1)
                               if isinstance(r.get("wins_before"), int) else -1),
            "opp_n_items": int(n_items),
            "winner": 1 if res == "win" else 0,
            "result_source": str(r.get("result_source", "")),
            "hp_p": r.get("hp_p"),
            "hp_o": r.get("hp_o"),
        })
    return out


def audit_logs(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """战报审计：总场次/剔除面（fast/0 物品/未定结果）/结果分布/来源分布。"""
    acc: dict[str, Any] = {"fights": len(rows), "fast": 0, "empty_opp": 0,
                           "unknown": 0}
    for r in rows:
        if r.get("fast"):
            acc["fast"] += 1
        n = r.get("opp_count")
        if not isinstance(n, int):
            n = len(r.get("opp_items") or [])
        if n <= 0:
            acc["empty_opp"] += 1
        res = str(r.get("result") or "")
        acc[res or "none"] = acc.get(res or "none", 0) + 1
        if res not in ("win", "loss"):
            acc["unknown"] += 1
        src = str(r.get("result_source") or "")
        acc["src_" + (src or "none")] = acc.get("src_" + (src or "none"), 0) + 1
    return acc


def segment_fights(rows: Sequence[dict[str, Any]]
                   ) -> list[list[dict[str, Any]]]:
    """战报行 → 段列表（一回合一场战斗，段内 round 严格递增）。

    段边界 = round 不增（换局/进程重启后 round 回落 1；S5.163 真机日志
    实证：0xC0000005 重启后同一 iid 的 episode 编号重复，必须按 round
    分段才能对齐 run 行）。
    """
    segs: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for r in rows:
        rnd = int(r.get("round", 0) or 0)
        if cur and rnd <= int(cur[-1].get("round", 0) or 0):
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    return segs


def match_segments_runs(segs: Sequence[Sequence[dict[str, Any]]],
                        run_rows: Sequence[dict[str, Any]]
                        ) -> list[tuple[list[dict[str, Any]], dict[str, Any] | None]]:
    """段 ↔ run 行顺序贪心匹配（len(seg)==n_rounds）。

    孤儿段（进程重启打断的局，无 run 行）跳过；末尾未完成局无 run 行。
    """
    pairs: list[tuple[list[dict[str, Any]], dict[str, Any] | None]] = []
    si = 0
    for rr in run_rows:
        n = int(rr.get("n_rounds", 0) or 0)
        while si < len(segs) and len(segs[si]) != n:
            pairs.append((list(segs[si]), None))
            si += 1
        if si >= len(segs):
            break
        pairs.append((list(segs[si]), rr))
        si += 1
    while si < len(segs):
        pairs.append((list(segs[si]), None))
        si += 1
    return pairs


def canonicalize(fight_log_rows: Sequence[dict[str, Any]],
                 run_log_rows: Sequence[dict[str, Any]]
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]],
                            dict[str, Any]]:
    """战报规范化（真机/sim 共用；幂等）。

    S5.163 运行期日志 bug 兼容：`meta.wins=0` 被 `or -1` 吞 → wins_before=-1；
    wins 增量是战斗结果的权威判据（S5.163 真机实证：wins 增量与 hp/tries
    判据 595/595 一致），故：
      - wins_before ← 段内累计（0 起）；
      - 段内非末行 result = wins 增量（增 → win，否则 loss）；
      - 段末行：原记录值优先，否则 run 行 wins 兜底，否则 unknown（判据丢弃）；
      - run 行补 run_no/opp_n_items（段末场对手物品数）。
    返回 (fights, runs, audit)。
    """
    by_iid: dict[str, list[dict[str, Any]]] = {}
    for r in fight_log_rows:
        by_iid.setdefault(str(r.get("iid", "")), []).append(r)
    runs_by_iid: dict[str, list[dict[str, Any]]] = {}
    for r in run_log_rows:
        runs_by_iid.setdefault(str(r.get("iid", "")), []).append(r)
    audit = {"segments": 0, "orphan_segments": 0, "repaired_wins": 0,
             "repaired_result": 0, "unknown_left": 0}
    out_f: list[dict[str, Any]] = []
    out_r: list[dict[str, Any]] = []
    run_no = 0
    for iid in sorted(by_iid):
        segs = segment_fights(by_iid[iid])
        pairs = match_segments_runs(segs, runs_by_iid.get(iid, []))
        for seg, rr in pairs:
            audit["segments"] += 1
            if rr is None:
                audit["orphan_segments"] += 1
            run_no += 1
            cum: list[int] = []
            for r in seg:
                v = r.get("wins_before")
                v = int(v) if isinstance(v, int) and not isinstance(v, bool) else -1
                if v < 0:
                    audit["repaired_wins"] += 1
                    v = 0
                cum.append(v if not cum else max(v, cum[-1]))
            for k, r in enumerate(seg):
                row = dict(r)
                row["wins_before"] = cum[k]
                row["run_no"] = run_no
                if k + 1 < len(seg):
                    res = "win" if cum[k + 1] > cum[k] else "loss"
                    if row.get("result") != res:
                        audit["repaired_result"] += 1
                    row["result"] = res
                    row["result_source"] = "wins_delta"
                else:
                    if row.get("result") not in ("win", "loss"):
                        if rr is not None:
                            wins_fin = int(rr.get("wins", 0) or 0)
                            res = "win" if wins_fin > cum[k] else "loss"
                            if row.get("result") != res:
                                audit["repaired_result"] += 1
                            row["result"] = res
                            row["result_source"] = "run_wins"
                    if row.get("result") not in ("win", "loss"):
                        audit["unknown_left"] += 1
                out_f.append(row)
            if rr is not None:
                rrow = dict(rr)
                rrow["run_no"] = run_no
                rrow["opp_n_items"] = len(seg[-1].get("opp_items") or []) or None
                out_r.append(rrow)
    return out_f, out_r, audit


def run_stats(run_rows_canon: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """整局分布次级面（winner=胜满 退化时的补充）：轮数均值/中位 + wins 直方图。

    S5.163：随机策略下胜满（wins≥10）几乎不发生 → run 面 winner 层内胜率恒 0
    （两层 trivially 相等）；轮数/wins 直方图是有效区分面。"""
    rounds = [int(r.get("n_rounds", 0) or 0) for r in run_rows_canon]
    wins = [int(r.get("wins", 0) or 0) for r in run_rows_canon]
    hist: dict[str, int] = {}
    for w in wins:
        hist[str(w)] = hist.get(str(w), 0) + 1
    n = len(rounds)
    return {
        "runs": n,
        "mean_rounds": round(sum(rounds) / n, 3) if n else 0.0,
        "median_rounds": sorted(rounds)[n // 2] if n else 0,
        "wins_hist": hist,
        "mean_wins": round(sum(wins) / n, 3) if n else 0.0,
    }


def run_rows(run_rows_canon: Sequence[dict[str, Any]], *, side: str
             ) -> list[dict[str, Any]]:
    """规范化 run 行 → m6.run_result.v1 判据行（层内=终局轮 n_rounds；
    回合口径由 whole_recon.layer_value(row, "round") 取用）。

    winner=1 仅当整局终局且 wins>=10（胜满）；截断/未完成局 winner=0
    且 terminated=False（层内胜率口径含未完成局——同 side 同口径）。
    """
    out: list[dict[str, Any]] = []
    for i, r in enumerate(run_rows_canon):
        wins = int(r.get("wins", 0) or 0)
        n_items = r.get("opp_n_items")
        terminated = bool(r.get("terminated", False))
        row = {
            "schema": RUN_RESULT_SCHEMA,
            "side": side,
            "run_no": int(r.get("run_no", i) or 0),
            "opp_n_items": n_items if isinstance(n_items, int) else None,
            "winner": 1 if (terminated and wins >= 10) else 0,
            "terminated": terminated,
            "n_rounds": int(r.get("n_rounds", 0) or 0),
            "wins": wins,
            "losses": int(r.get("losses", 0) or 0),
            "tries_left": int(r.get("tries", -1)
                              if isinstance(r.get("tries"), int) else -1),
        }
        assert tuple(row.keys()) == FROZEN_RUN_KEYS
        out.append(row)
    return out


def load_jsonl(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
    return out


def load_dir(dir_path: str | os.PathLike[str], suffix: str
             ) -> list[dict[str, Any]]:
    """目录内 *{suffix} 全量行（按文件名排序，确定性）。"""
    out: list[dict[str, Any]] = []
    if not os.path.isdir(dir_path):
        return out
    for fn in sorted(os.listdir(dir_path)):
        if fn.endswith(suffix):
            out.extend(load_jsonl(os.path.join(dir_path, fn)))
    return out


def require_dir_rows(dir_path: str | os.PathLike[str], *, kind: str,
                     suffix: str = "_fights.jsonl", min_rows: int = 1
                     ) -> list[dict[str, Any]]:
    """目录存在性 + 样本量校验（fail-fast，
    825/报告/S5.180-5.189/S5.180-L3重跑护栏.md §4.8 隐患修复）。

    目录不存在或无 *{suffix} 有效行（< min_rows）→ 抛 InputError。
    禁止静默按空集判定（空集会把 4 层判成 na/verdict=pass/exit=0）。
    """
    if not os.path.isdir(dir_path):
        raise InputError("%s 目录不存在：%s" % (kind, dir_path))
    rows = load_dir(dir_path, suffix)
    if len(rows) < min_rows:
        raise InputError("%s 目录无有效样本（*%s 行数 %d < %d）：%s"
                         % (kind, suffix, len(rows), min_rows, dir_path))
    return rows


# ======================================================================
# 判定
# ======================================================================

def judge(real_rows: Sequence[dict[str, Any]], sim_rows: Sequence[dict[str, Any]],
          *, threshold: float = 0.10, bands=None, label: str = "fight",
          layer_key: str = "round", min_n: int = 20
          ) -> dict[str, Any]:
    """层内判定（whole_recon.run_dist_report 复用）+ 面标签。

    layer_key="round"（默认）：单轮回合分层（r1..r18；L1 权威口径，
    禁止跨回合合并）；"items"：旧物品数段（已废止，仅历史对照）。
    min_n：层内任一侧样本 < min_n → na（不合并/不静默）。
    """
    rep = run_dist_report(real_rows, sim_rows, threshold=threshold,
                          bands=bands, layer_key=layer_key, min_n=min_n)
    rep["mode"] = "l3_%s_dist" % label
    if layer_key == "round":
        note = ("L3 %s 面：单轮回合分层 r1..r18（L1 权威口径）层内胜率 "
                "|Δ|≤%.2f + wilson95 CI 重叠（任一侧 n<%d 标 na）"
                % (label, threshold, min_n))
    else:
        note = ("L3 %s 面：层内胜率 |Δ|≤%.2f + wilson95 CI 重叠（分层="
                "M5 default_bands 物品数段——旧口径，已废止，仅历史对照）"
                % (label, threshold))
    rep["summary"]["note"] = note
    return rep


def render(report: dict[str, Any]) -> str:
    from .whole_recon import render_text
    return render_text(report)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：
      python -m sim.l3_selfplay report --real-dir <dir> --sim-dir <dir>
        [--out <prefix>] [--threshold 0.10] [--layer-key round|items]
        [--min-n 20]

    目录内约定文件：*_fights.jsonl（战报）/ *_runs.jsonl（整局）。
    --layer-key 默认 round=单轮回合分层（r1..r18，L1 权威）；items=旧
    物品数段（已废止，仅历史对照）。--min-n=层内任一侧最小样本（不足
    标 na，绝不合并）。产出 {prefix}.l3.json + {prefix}.txt。
    """
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m sim.l3_selfplay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report", help="真机/sim 战报目录 → L3 判定")
    p.add_argument("--real-dir", required=True)
    p.add_argument("--sim-dir", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--threshold", type=float, default=0.10)
    p.add_argument("--layer-key", choices=("round", "items"),
                   default="round",
                   help="分层键：round=单轮回合（默认，L1 权威）| items="
                        "旧物品数段（已废止，仅历史对照）")
    p.add_argument("--min-n", type=int, default=20,
                   help="层内任一侧 n<min-n → na（默认 20）")
    args = ap.parse_args(list(argv) if argv is not None else None)

    try:
        real_f_raw = require_dir_rows(args.real_dir, kind="真机战报")
        real_r_raw = require_dir_rows(args.real_dir, kind="真机 runs",
                                      suffix="_runs.jsonl")
        sim_f_raw = require_dir_rows(args.sim_dir, kind="sim 战报")
        sim_r_raw = require_dir_rows(args.sim_dir, kind="sim runs",
                                     suffix="_runs.jsonl")
    except InputError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    real_f, real_r, audit_real = canonicalize(real_f_raw, real_r_raw)
    sim_f, sim_r, audit_sim = canonicalize(sim_f_raw, sim_r_raw)
    rf = fight_rows(real_f, side="real")
    sf = fight_rows(sim_f, side="sim")
    rr = run_rows(real_r, side="real")
    sr = run_rows(sim_r, side="sim")
    if not rf or not sf or not rr or not sr:
        print("error: canonicalize 后无有效判据行（fight real/sim=%d/%d, "
              "run real/sim=%d/%d）" % (len(rf), len(sf), len(rr), len(sr)),
              file=sys.stderr)
        return 1
    fight_rep = judge(rf, sf, threshold=args.threshold, label="fight",
                      layer_key=args.layer_key, min_n=args.min_n)
    run_rep = judge(rr, sr, threshold=args.threshold, label="run",
                    layer_key=args.layer_key, min_n=args.min_n)
    out = {
        "schema": "m6.l3_selfplay.v1",
        "sim_version": sim_version(),   # S5.432 批次版本戳（评估读数）
        "fight": fight_rep,
        "run": run_rep,
        "config": {"layer_key": args.layer_key, "min_n": int(args.min_n)},
        "accounting": {
            "real_fights": len(rf), "sim_fights": len(sf),
            "real_runs": len(rr), "sim_runs": len(sr),
        },
        "audit": {"real": audit_logs(real_f), "sim": audit_logs(sim_f),
                  "real_run_log": len(real_r), "sim_run_log": len(sim_r),
                  "canon_real": audit_real, "canon_sim": audit_sim,
                  "run_stats_real": run_stats(real_r),
                  "run_stats_sim": run_stats(sim_r)},
    }
    txt = []
    layer_desc = ("单轮回合 r1..r18（L1 权威口径）"
                  if args.layer_key == "round"
                  else "物品数段（旧口径，已废止，仅历史对照）")
    txt.append("=== L3 fight 面（层内=%s；winner=玩家胜）===" % layer_desc)
    txt.append(render(fight_rep))
    txt.append("=== L3 run 面（层内=%s；winner=胜满）==="
               % ("终局轮" if args.layer_key == "round" else layer_desc))
    txt.append(render(run_rep))
    txt.append("run_stats real=%s" % json.dumps(out["audit"]["run_stats_real"],
                                               ensure_ascii=False, sort_keys=True))
    txt.append("run_stats sim =%s" % json.dumps(out["audit"]["run_stats_sim"],
                                               ensure_ascii=False, sort_keys=True))
    body = "\n".join(txt)
    if args.out:
        with open(args.out + ".l3.json", "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        with open(args.out + ".txt", "w", encoding="utf-8") as f:
            f.write(body + "\n")
    else:
        print(body)
    ok = (fight_rep["summary"]["verdict"] == "pass"
          and run_rep["summary"]["verdict"] == "pass")
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
