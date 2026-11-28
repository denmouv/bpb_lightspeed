"""sim.league —— S5.271 联赛自博弈成员层（训练对手匹配层）。

定位（见 `825/设计-联赛自博弈-v1.md`）：把 `sim.room_league`（pickOpponent 语义复刻，
评测工具）升级为**训练对手匹配层**——训练实例每轮从联赛成员池匹配对手；成员含
策略世代快照（θ npz + 逐轮 build 表）→ 自博弈闭环。

组成：
  * `LeagueBuild`：成员单轮 build（items[{gid,x,y,rot,gems,pd}] + health/stamina；
    `OpponentRoundData` 的 superset，可直接转对手数据）。
  * `LeagueMember`：成员记录（元数据 + build 表 + 联赛评分/战绩/校准读数/recipe），
    序列化 schema `bpb.league_member.v1`。
  * `LeagueStore`：目录布局（members/*.json + *.theta.npz + log/）读写、进程内共享
    （同目录多实例单例）、热加载（mtime 节流）、容量淘汰、Elo 更新、逐场记账。
  * `LeagueOppSource(OpponentSource)`：每轮匹配——强度带过滤 + `LobbyMatchmaker`
    （pickOpponent 五模式/四罚表/防背靠背）选择 + 锚池混合/回退；快照协议与
    现有对手源一致（S5.229）。

匹配语义映射（原生 → 联赛训练，差异全部登记）：
  玩家 = chooser 0；候选 = 当轮有 build 覆盖的 active 成员（kind != pool）；
  `opponentHistory` = 玩家本局已选成员（run 起点清空）；
  成员 `wins/lossesAtRound` = 联赛累计战绩（成员视角：成员胜/负；原生为前 r 轮区间计数——近似）；
  每次 pick 独立 seed（成员池热加载时仍可复现；原生为每成员一条连续流）。
  成员 Elo = 标准 Elo（成员赢则涨分；与 rating_sim 同轴，高=强）；`notify_result(win)` 的
  `win` 为玩家视角，转换在 `LeagueStore.update_result` 内部。

协议：`round_data(round_num, wins)` 返回 `OpponentRoundData`；`notify_result(win)`
在战斗结算后由训练环回写（Elo + 记账）；`set_player_rating`/`set_progress`/
`on_run_start` 为训练环钩子（无钩子调用时全部默认安全）。
"""

from __future__ import annotations

import json
import os
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .room_league import LobbyMatchmaker, MatchMode
from .run_engine import OpponentRoundData, OpponentSource
from .rng import RngApi, Xoshiro256StarStar

LEAGUE_SCHEMA = "bpb.league.v1"
MEMBER_SCHEMA = "bpb.league_member.v1"
# 锚池代理成员（真人池 runlog 全体；build 表为空——采样走 anchor 源自身）
POOL_MEMBER_ID = "m-pool"
PLAYER_STEAM = -1          # chooser 哨兵（原版历史只存被选对手，玩家自身不入历史）

MODE_BY_NAME: dict[str, MatchMode] = {
    "random": MatchMode.RANDOM,
    "elimination": MatchMode.ELIMINATION,
    "round_robin": MatchMode.ROUND_ROBIN,
    "even_stats": MatchMode.EVEN_STATS,
    "strongest": MatchMode.STRONGEST,
}
MODE_CHOICES = tuple(MODE_BY_NAME)

_MASK64 = (1 << 64) - 1


# ---------------------------------------------------------------------------
# build 表
# ---------------------------------------------------------------------------

@dataclass
class LeagueBuild:
    """成员单轮 build（开战时刻；items 条目 = OpponentRoundData.items 的 superset）。

    items 条目：{"gid","x","y","rot"[,"gems"[,"pd"]]}——gems=socket 宝石名列表
    （S5.160 数据面），pd=Magic Ring 随机效果串（S5.178 持久位）；缺省=无。
    """

    round: int = 1
    items: list[dict[str, Any]] = field(default_factory=list)
    health: float = 25.0
    stamina: float = 5.0
    wins_before: int = -1

    def to_json(self) -> dict[str, Any]:
        return {"round": int(self.round),
                "health": float(self.health),
                "stamina": float(self.stamina),
                "wins_before": int(self.wins_before),
                "items": [dict(it) for it in self.items]}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "LeagueBuild":
        return cls(round=int(d.get("round", 1) or 1),
                   items=[dict(it) for it in (d.get("items") or [])],
                   health=float(d.get("health", 25) or 25),
                   stamina=float(d.get("stamina", 5) or 5),
                   wins_before=int(d.get("wins_before", -1)
                                   if d.get("wins_before") is not None else -1))

    def to_member_round(self) -> Any:
        """→ room_league.MemberRound（行表；gems/pd 不入——校准/房间读数为行表口径）。"""
        from .room_league import MemberRound
        rows = [[int(it["gid"]), int(it.get("x", 0) or 0),
                 int(it.get("y", 0) or 0), int(it.get("rot", 0) or 0)]
                for it in self.items if "gid" in it]
        return MemberRound(rows=rows, health=float(self.health),
                           stamina=float(self.stamina))

    def to_round_data(self, name: str = "",
                      class_name: str = "Reaper") -> OpponentRoundData:
        """→ OpponentRoundData（RunEngine.fight 消费面；gems/pd 保留）。"""
        items: list[dict[str, Any]] = []
        for it in self.items:
            if "gid" not in it:
                continue
            row: dict[str, Any] = {"gid": int(it["gid"]),
                                   "x": int(it.get("x", 0) or 0),
                                   "y": int(it.get("y", 0) or 0),
                                   "rot": int(it.get("rot", 0) or 0)}
            gems = it.get("gems")
            if gems:
                row["gems"] = [str(g) for g in gems]
            pd = it.get("pd")
            if isinstance(pd, str) and pd:
                row["pd"] = pd
            items.append(row)
        return OpponentRoundData(health=int(self.health),
                                 stamina=float(self.stamina),
                                 class_name=str(class_name or "Reaper"),
                                 name=str(name), items=items,
                                 n_obs=len(items))


# ---------------------------------------------------------------------------
# 成员
# ---------------------------------------------------------------------------

@dataclass
class LeagueMember:
    """联赛成员记录（schema `bpb.league_member.v1`）。"""

    member_id: str
    kind: str = "policy"                 # policy / pool / heuristic
    generation: int = 0                  # θ 世代（trainer.rounds；pool/heuristic=0）
    rating: float = 0.0                  # 联赛 Elo（入池初值=玩家当时 rating_sim 分）
    rating_games: int = 0
    wins: int = 0
    losses: int = 0
    draws: int = 0
    created_ep: int = 0
    created_at: float = 0.0
    iid: str = ""
    class_name: str = "Reaper"
    theta_path: str | None = None        # 相对 league 根；policy 有
    builds: dict[int, LeagueBuild] = field(default_factory=dict)
    status: str = "active"               # active / retired
    calib: dict[str, Any] | None = None  # 固定池校准读数（825/历史-设计/设计-联赛自博弈-v1.md §五·3 第 2 条）
    recipe: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------ 查询
    def max_round(self) -> int:
        return max(self.builds) if self.builds else 0

    def has_build(self, round_num: int) -> bool:
        return int(round_num) in self.builds

    def build_at(self, round_num: int) -> LeagueBuild | None:
        return self.builds.get(int(round_num))

    @property
    def steam_id(self) -> int:
        """稳定 id（历史/罚表比较用；跨进程一致，非负）。"""
        return zlib.crc32(self.member_id.encode("utf-8")) & 0x7FFFFFFF

    def wins_at_round(self, round_num: int) -> int:      # noqa: ARG002
        """联赛累计胜场（原生=前 r 轮区间计数；近似，见模块 docstring）。"""
        return int(self.wins)

    def losses_at_round(self, round_num: int) -> int:    # noqa: ARG002
        return int(self.losses)

    # ------------------------------------------------------------ 序列化
    def to_json(self) -> dict[str, Any]:
        return {
            "schema": MEMBER_SCHEMA,
            "member_id": self.member_id,
            "kind": self.kind,
            "generation": int(self.generation),
            "rating": float(self.rating),
            "rating_games": int(self.rating_games),
            "wins": int(self.wins),
            "losses": int(self.losses),
            "draws": int(self.draws),
            "created_ep": int(self.created_ep),
            "created_at": float(self.created_at),
            "iid": self.iid,
            "class_name": self.class_name,
            "theta": self.theta_path,
            "status": self.status,
            "calib": (dict(self.calib) if self.calib else None),
            "recipe": dict(self.recipe),
            "builds": [self.builds[r].to_json() for r in sorted(self.builds)],
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "LeagueMember":
        builds: dict[int, LeagueBuild] = {}
        for b in d.get("builds") or []:
            lb = LeagueBuild.from_json(b)
            builds[int(lb.round)] = lb
        return cls(member_id=str(d["member_id"]),
                   kind=str(d.get("kind", "policy")),
                   generation=int(d.get("generation", 0) or 0),
                   rating=float(d.get("rating", 0.0) or 0.0),
                   rating_games=int(d.get("rating_games", 0) or 0),
                   wins=int(d.get("wins", 0) or 0),
                   losses=int(d.get("losses", 0) or 0),
                   draws=int(d.get("draws", 0) or 0),
                   created_ep=int(d.get("created_ep", 0) or 0),
                   created_at=float(d.get("created_at", 0.0) or 0.0),
                   iid=str(d.get("iid", "")),
                   class_name=str(d.get("class_name", "Reaper")),
                   theta_path=(str(d["theta"]) if d.get("theta") else None),
                   builds=builds,
                   status=str(d.get("status", "active")),
                   calib=(dict(d["calib"]) if isinstance(d.get("calib"), dict)
                          else None),
                   recipe=dict(d.get("recipe") or {}))


def member_from_builds(member_id: str, builds: Iterable[dict[str, Any]], *,
                       kind: str = "policy", generation: int = 0,
                       rating: float = 0.0, iid: str = "",
                       class_name: str = "Reaper", created_ep: int = 0,
                       created_at: float | None = None,
                       recipe: dict[str, Any] | None = None,
                       theta_path: str | None = None) -> LeagueMember:
    """捕获行（[{round, items, health, stamina, wins_before}, ...]）→ 成员。"""
    table: dict[int, LeagueBuild] = {}
    for b in builds or []:
        lb = LeagueBuild.from_json(dict(b))
        table[int(lb.round)] = lb
    return LeagueMember(member_id=str(member_id), kind=str(kind),
                        generation=int(generation), rating=float(rating),
                        created_ep=int(created_ep),
                        created_at=(time.time() if created_at is None
                                    else float(created_at)),
                        iid=str(iid), class_name=str(class_name),
                        theta_path=theta_path, builds=table,
                        recipe=dict(recipe or {}))


# ---------------------------------------------------------------------------
# 存储（进程内同目录共享）
# ---------------------------------------------------------------------------

def _atomic_write_json(path: str, obj: Any) -> None:
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _atomic_copy(src: str, dst: str) -> None:
    tmp = dst + ".tmp.%d" % os.getpid()
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while True:
            chunk = fi.read(1 << 20)
            if not chunk:
                break
            fo.write(chunk)
    os.replace(tmp, dst)


class LeagueStore:
    """联赛目录存储（成员读写 / 热加载 / 容量淘汰 / Elo / 记账）。

    进程内按目录单例（多实例训练共享同一对象，避免评分互相覆盖）；
    跨进程只读扫描安全（成员文件原子写），跨进程并发写不支持（v1，见设计 §2.4）。
    """

    _SHARED: dict[str, "LeagueStore"] = {}
    _SHARED_LOCK = threading.Lock()

    @classmethod
    def get(cls, root: str, **kw: Any) -> "LeagueStore":
        key = os.path.abspath(str(root))
        with cls._SHARED_LOCK:
            st = cls._SHARED.get(key)
            if st is None:
                st = cls(key, **kw)
                cls._SHARED[key] = st
        return st

    def __init__(self, root: str, *, max_members: int = 32,
                 elo_k: float = 16.0, reload_sec: float = 2.0,
                 flush_sec: float = 2.0, retire_min_games: int = 10) -> None:
        self.root = os.path.abspath(str(root))
        self.members_dir = os.path.join(self.root, "members")
        self.log_dir = os.path.join(self.root, "log")
        self.max_members = max(1, int(max_members))
        self.elo_k = float(elo_k)
        self.reload_sec = max(0.0, float(reload_sec))
        self.flush_sec = max(0.0, float(flush_sec))
        self.retire_min_games = max(0, int(retire_min_games))
        self._lock = threading.RLock()
        self._members: dict[str, LeagueMember] = {}
        self._file_sig: dict[str, tuple[float, int]] = {}
        self._dirty: set[str] = set()
        self._last_scan = 0.0
        self._last_flush = 0.0
        self._log_handles: dict[str, Any] = {}
        self._n_result_lines = 0
        os.makedirs(self.members_dir, exist_ok=True)
        os.makedirs(self.log_dir, exist_ok=True)
        self.scan(force=True)

    # ------------------------------------------------------------ 扫描/热加载
    def scan(self, force: bool = False) -> bool:
        """增量扫描 members/*.json（mtime+size 变化才重读；≤reload_sec 节流）。"""
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last_scan < self.reload_sec:
                return False
            self._last_scan = now
            changed = False
            try:
                names = sorted(os.listdir(self.members_dir))
            except OSError:
                return False
            seen: set[str] = set()
            for fn in names:
                if not fn.endswith(".json"):
                    continue
                path = os.path.join(self.members_dir, fn)
                try:
                    stt = os.stat(path)
                except OSError:
                    continue
                sig = (stt.st_mtime, stt.st_size)
                key = fn[:-len(".json")]
                seen.add(key)
                if self._file_sig.get(fn) == sig:
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        obj = json.load(f)
                    m = LeagueMember.from_json(obj)
                except (OSError, ValueError, KeyError, TypeError):
                    continue            # 部分写/坏文件 → 保留现状（下次再读）
                self._file_sig[fn] = sig
                prev = self._members.get(key)
                # 本地未落盘的评分更新优先（避免重读旧文件回退）
                if prev is not None and key in self._dirty:
                    m.rating = prev.rating
                    m.rating_games = prev.rating_games
                    m.wins, m.losses, m.draws = prev.wins, prev.losses, prev.draws
                    m.status = prev.status
                self._members[key] = m
                changed = True
            for key in list(self._members):
                if key not in seen:
                    del self._members[key]
                    self._file_sig.pop(key + ".json", None)
                    self._dirty.discard(key)
                    changed = True
            return changed

    # ------------------------------------------------------------ 读取
    def members(self, *, active_only: bool = False) -> list[LeagueMember]:
        with self._lock:
            out = list(self._members.values())
        if active_only:
            out = [m for m in out if m.status == "active"]
        out.sort(key=lambda m: (m.created_at, m.member_id))
        return out

    def member(self, member_id: str) -> LeagueMember | None:
        with self._lock:
            return self._members.get(str(member_id))

    def active_policy_members(self) -> list[LeagueMember]:
        return [m for m in self.members(active_only=True)
                if m.kind != "pool" and m.builds]

    # ------------------------------------------------------------ 写入
    def member_path(self, member_id: str) -> str:
        return os.path.join(self.members_dir, "%s.json" % member_id)

    def add_member(self, member: LeagueMember, *,
                   theta_src: str | None = None) -> str:
        """成员入池（可选复制 θ 文件）；超容量 → 淘汰（§五.2）。"""
        mid = str(member.member_id)
        with self._lock:
            if theta_src and os.path.exists(theta_src):
                dst = os.path.join(self.members_dir, "%s.theta.npz" % mid)
                try:
                    _atomic_copy(theta_src, dst)
                    member.theta_path = "members/%s.theta.npz" % mid
                except OSError:
                    member.theta_path = None
            if member.theta_path and not os.path.exists(
                    os.path.join(self.root, member.theta_path)):
                member.theta_path = None
            self._members[mid] = member
            self._file_sig["%s.json" % mid] = (-1.0, -1)   # 强制下次重读自身
            self._write_member(member)
            self._enforce_capacity()
            self._dirty.discard(mid)
            return mid

    def _write_member(self, member: LeagueMember) -> None:
        _atomic_write_json(self.member_path(member.member_id), member.to_json())

    def retire(self, member_id: str) -> bool:
        with self._lock:
            m = self._members.get(str(member_id))
            if m is None:
                return False
            m.status = "retired"
            self._write_member(m)
            self._dirty.discard(m.member_id)
            return True

    def _enforce_capacity(self) -> list[str]:
        """容量淘汰：优先 rating 最低（有战绩者），否则最旧；pool/非 active 不淘汰。"""
        retired: list[str] = []
        while True:
            actives = [m for m in self._members.values()
                       if m.status == "active" and m.kind != "pool"]
            if len(actives) <= self.max_members:
                break
            scored = [m for m in actives
                      if m.rating_games >= self.retire_min_games]
            if scored:
                cand = min(scored, key=lambda m: (m.rating, m.created_at,
                                                  m.member_id))
            else:
                cand = min(actives, key=lambda m: (m.created_at, m.member_id))
            cand.status = "retired"
            self._write_member(cand)
            retired.append(cand.member_id)
        return retired

    # ------------------------------------------------------------ Elo / 记账
    def update_result(self, member_id: str, *, win: bool | None,
                      player_rating: float, draw: bool = False,
                      iid: str = "", ep: int = 0, round_num: int = 0) -> float:
        """一场战斗（玩家 vs 成员）→ 成员 Elo 更新 + 逐场记账。

        `win` = **玩家视角**胜负（True=玩家赢）；成员 Elo/`wins`/`losses` 一律转成员视角
        （成员赢=玩家输；标准 Elo S_member——玩家赢 → 成员掉分，驱动强度轴）。

        返回成员新 rating；成员不存在 → 原样返回 player_rating（不建记录）。
        """
        with self._lock:
            m = self._members.get(str(member_id))
            if m is None:
                return float(player_rating)
            before = float(m.rating)
            if draw:
                score = 0.5
                m.draws += 1
            elif win:
                score = 0.0          # 玩家赢 → 成员负
                m.losses += 1
            else:
                score = 1.0          # 玩家输 → 成员胜
                m.wins += 1
            exp = 1.0 / (1.0 + 10.0 ** ((float(player_rating) - before) / 400.0))
            after = before + self.elo_k * (score - exp)
            m.rating = min(max(after, 0.0), 849.5)
            m.rating_games += 1
            self._dirty.add(m.member_id)
            line = {"schema": LEAGUE_SCHEMA, "ts": round(time.time(), 3),
                    "iid": str(iid), "ep": int(ep), "round": int(round_num),
                    "member_id": m.member_id, "win": (None if draw else bool(win)),
                    "member_win": (None if draw else (not bool(win))),
                    "draw": bool(draw),
                    "rating_before": round(before, 4),
                    "rating_after": round(m.rating, 4),
                    "player_rating": round(float(player_rating), 4)}
            self._append_log(iid, line)
            self._n_result_lines += 1
            self.flush()
            return m.rating

    # ------------------------------------------------------------ 校准确认
    def apply_calib(self, member_id: str, calib: dict[str, Any]) -> bool:
        """写回固定池校准读数（成员 calib + calib.jsonl）；成员不存在 → False。"""
        with self._lock:
            m = self._members.get(str(member_id))
            if m is None:
                return False
            m.calib = dict(calib)
            self._dirty.add(m.member_id)
            self._append_log("calib", {"schema": "bpb.league_calib.v1",
                                        "member_id": m.member_id, **calib})
            return True

    def _append_log(self, iid: str, obj: Any) -> None:
        name = "%s_league.jsonl" % (iid or "shared")
        fh = self._log_handles.get(name)
        if fh is None:
            try:
                fh = open(os.path.join(self.log_dir, name), "a",
                          encoding="utf-8")
            except OSError:
                return
            self._log_handles[name] = fh
        try:
            fh.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
        except OSError:
            pass

    def append_calib(self, obj: Any) -> None:
        with self._lock:
            self._append_log("calib", obj)

    # ------------------------------------------------------------ 落盘
    def flush(self, force: bool = False) -> int:
        """脏成员重写 + index.json 汇总（≤flush_sec 节流；force=收尾）。"""
        now = time.monotonic()
        with self._lock:
            if not force and (not self._dirty
                              or now - self._last_flush < self.flush_sec):
                return 0
            self._last_flush = now
            n = 0
            for mid in sorted(self._dirty):
                m = self._members.get(mid)
                if m is None:
                    continue
                try:
                    self._write_member(m)
                    self._file_sig["%s.json" % mid] = (
                        os.stat(self.member_path(mid)).st_mtime,
                        os.stat(self.member_path(mid)).st_size)
                    n += 1
                except OSError:
                    pass
            self._dirty.clear()
            try:
                _atomic_write_json(os.path.join(self.root, "index.json"), {
                    "schema": LEAGUE_SCHEMA,
                    "updated": round(time.time(), 3),
                    "n_members": len(self._members),
                    "n_active": sum(1 for m in self._members.values()
                                    if m.status == "active"),
                    "members": [{"member_id": m.member_id, "kind": m.kind,
                                 "generation": m.generation,
                                 "rating": round(m.rating, 2),
                                 "rating_games": m.rating_games,
                                 "status": m.status,
                                 "max_round": m.max_round()}
                                for m in self.members()],
                })
            except OSError:
                pass
            return n

    def close(self) -> None:
        self.flush(force=True)
        with self._lock:
            for fh in self._log_handles.values():
                try:
                    fh.close()
                except OSError:
                    pass
            self._log_handles.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            active = [m for m in self._members.values()
                      if m.status == "active"]
            return {"schema": LEAGUE_SCHEMA, "root": self.root,
                    "members": len(self._members),
                    "active": len(active),
                    "retired": len(self._members) - len(active),
                    "policy": sum(1 for m in active if m.kind == "policy"),
                    "result_lines": self._n_result_lines,
                    "max_members": self.max_members}


# ---------------------------------------------------------------------------
# 匹配视图（LobbyMatchmaker 适配）
# ---------------------------------------------------------------------------

class _MemberView:
    """成员 → LobbyMatchmaker 评分视图（steam_id/has_round/wins/losses）。"""

    __slots__ = ("m",)

    def __init__(self, m: LeagueMember) -> None:
        self.m = m

    @property
    def steam_id(self) -> int:
        return self.m.steam_id

    def has_round(self, round_num: int) -> bool:
        return self.m.has_build(round_num)

    def wins_at_round(self, round_num: int) -> int:
        return self.m.wins_at_round(round_num)

    def losses_at_round(self, round_num: int) -> int:
        return self.m.losses_at_round(round_num)

    def result_at(self, round_num: int) -> int:      # 交叉模式兼容（未用）
        return 3

    def current_wins(self) -> int:
        return self.m.wins

    def current_losses(self) -> int:
        return self.m.losses


class _PlayerView:
    """玩家 → 评分视图（本局累计战绩；steam_id=PLAYER_STEAM）。"""

    __slots__ = ("src",)

    def __init__(self, src: "LeagueOppSource") -> None:
        self.src = src

    @property
    def steam_id(self) -> int:
        return PLAYER_STEAM

    def has_round(self, round_num: int) -> bool:     # chooser 自身不参与候选
        return True

    def wins_at_round(self, round_num: int) -> int:
        return int(self.src._run_wins)

    def losses_at_round(self, round_num: int) -> int:
        return int(self.src._run_losses)


# ---------------------------------------------------------------------------
# 对手源
# ---------------------------------------------------------------------------

class LeagueOppSource(OpponentSource):
    """联赛对手源：强度带过滤 + pickOpponent 模式选择 + 锚池混合/回退。

    anchor：现状 `--sim-opp-pool` 源（EmpiricalOppSource 家族；None=无锚）。
    mix：联赛采样占比（warmup 内从 0 线性升到 mix）；mix=0/pool 空/无覆盖 → 锚池。
    band：|成员 rating − 玩家 rating| ≤ band 优先（带内空 → 放宽全体候选）。
    """

    def __init__(self, anchor: OpponentSource | None, store: LeagueStore, *,
                 mode: MatchMode | str = MatchMode.RANDOM, mix: float = 0.5,
                 warmup: float = 0.3, band: float = 100.0,
                 seed: int = 0, progress: float = 0.0,
                 player_rating: float = 0.0, use_calib: bool = True,
                 pool_member_id: str = POOL_MEMBER_ID,
                 iid: str = "") -> None:
        if store is None:
            raise ValueError("LeagueOppSource 需要 LeagueStore")
        self.anchor = anchor
        self.store = store
        self.mode = (mode if isinstance(mode, MatchMode)
                     else MODE_BY_NAME[str(mode).lower()])
        self.mix = min(1.0, max(0.0, float(mix)))
        self.warmup = max(0.0, float(warmup))
        self.band = float(band)
        self.progress = min(1.0, max(0.0, float(progress)))
        self.player_rating = float(player_rating)
        self.use_calib = bool(use_calib)
        self.pool_member_id = str(pool_member_id)
        self.iid = str(iid or "")           # 训练实例 id（逐场记账文件名/行审计）
        self._rng = RngApi(Xoshiro256StarStar(int(seed) & _MASK64))
        self._hist: list[int] = []
        self._run_wins = 0
        self._run_losses = 0
        self._pick_n = 0
        self._last_member_id: str | None = None
        # 审计计数
        self.league_picks = 0
        self.anchor_picks = 0
        self.fallback_picks = 0        # 联赛不可用 → 锚池（无覆盖/无成员）
        self.band_fallbacks = 0        # 带内空 → 放宽全体
        self.member_picks: dict[str, int] = {}
        self.pick_rounds: dict[str, int] = {}        # 联赛选中轮次分布（审计）
        self.fallback_rounds: dict[str, int] = {}    # 无覆盖回退轮次分布（审计）
        self._ensure_pool_member()

    # ------------------------------------------------------------ 钩子
    def _ensure_pool_member(self) -> None:
        """锚池注册为 pool 成员（build 表为空；仅报告/评分用）。"""
        if self.anchor is None:
            return
        if self.store.member(self.pool_member_id) is None:
            try:
                self.store.add_member(LeagueMember(
                    member_id=self.pool_member_id, kind="pool",
                    generation=0, rating=self.player_rating,
                    created_at=time.time(), iid="anchor",
                    recipe={"anchor": "sim-opp-pool"}))
            except OSError:
                pass

    def set_progress(self, p: float) -> None:
        self.progress = min(1.0, max(0.0, float(p)))
        src = self.anchor
        if src is not None and hasattr(src, "set_progress"):
            try:
                src.set_progress(self.progress)
            except Exception:       # 锚源审计面不得影响训练主链
                pass

    def set_player_rating(self, rating: float) -> None:
        self.player_rating = float(rating)
        src = self.anchor
        if src is not None and hasattr(src, "set_player_rating"):
            try:
                src.set_player_rating(self.player_rating)
            except Exception:
                pass

    def on_run_start(self) -> None:
        """新局：清空玩家本局匹配历史（原生=新 lobby session）。"""
        self._hist = []
        self._run_wins = 0
        self._run_losses = 0

    # ------------------------------------------------------------ 采样
    def mix_now(self) -> float:
        if self.warmup <= 0.0:
            return self.mix
        return self.mix * min(1.0, self.progress / self.warmup)

    def _rating_of(self, m: LeagueMember) -> float:
        if self.use_calib and isinstance(m.calib, dict):
            r = m.calib.get("rating")
            if isinstance(r, (int, float)):
                return float(r)
        return float(m.rating)

    def _band_filter(self, cands: list[LeagueMember]) -> list[LeagueMember]:
        if self.band <= 0:
            return cands
        pr = float(self.player_rating)
        inside = [m for m in cands if abs(self._rating_of(m) - pr) <= self.band]
        if inside:
            return inside
        self.band_fallbacks += 1
        return cands

    def _pick_league_member(self, round_num: int) -> LeagueMember | None:
        """pickOpponent（五模式/罚表/防背靠背）在候选成员上的选择。"""
        cands = [m for m in self.store.active_policy_members()
                 if m.has_build(round_num)]
        if not cands:
            self.fallback_rounds[str(int(round_num))] = \
                self.fallback_rounds.get(str(int(round_num)), 0) + 1
            return None              # 回退计数由 round_data 单点计（S5.271 修正：原双计）
        cands = self._band_filter(cands)
        views = [_MemberView(m) for m in cands]
        mm = LobbyMatchmaker([_PlayerView(self)] + views, mode=self.mode,
                             seed=int(self._rng.gen.next_u64()))
        mm.histories[0] = list(self._hist)
        idx = mm.pick_opponent(int(round_num), 0)
        if idx is None or not (1 <= idx <= len(views)):
            return None
        view = views[idx - 1]
        member = view.m
        self._hist.append(view.steam_id)
        self._pick_n += 1
        self.league_picks += 1
        self.pick_rounds[str(int(round_num))] = \
            self.pick_rounds.get(str(int(round_num)), 0) + 1
        self.member_picks[member.member_id] = \
            self.member_picks.get(member.member_id, 0) + 1
        # 越界防御：候选索引 → 成员
        return member

    def round_data(self, round_num: int, wins: int | None = None
                   ) -> OpponentRoundData:
        self.store.scan()
        mn = int(round_num)
        use_league = False
        m_now = self.mix_now()
        if m_now > 0.0 and self.store.active_policy_members():
            if self._rng.randf() < m_now:
                use_league = True
        if use_league:
            member = self._pick_league_member(mn)
            if member is not None:
                build = member.build_at(mn)
                if build is not None:
                    self._last_member_id = member.member_id
                    return build.to_round_data(member.member_id,
                                               member.class_name)
            # 理论上不可达（候选已按 has_build 过滤）→ 计数并回退
            self.fallback_picks += 1
        self.anchor_picks += 1
        self._last_member_id = (self.pool_member_id
                                if self.anchor is not None else None)
        if self.anchor is not None:
            return self.anchor.round_data(round_num, wins)
        return OpponentRoundData(items=[])

    # ------------------------------------------------------------ 结果回写
    def notify_result(self, win: bool | None, *, draw: bool = False,
                      ep: int = 0, round_num: int = 0) -> None:
        """一场战斗（玩家视角）→ 本局战绩 + 成员 Elo/记账（单次消费）。

        ep/round_num = 审计面（写入逐场行；默认 0 = 未提供）；记账文件 =
        ``log/{iid}_league.jsonl``（iid 构造时注入，缺省 "shared"）。
        """
        if draw:
            pass
        elif win:
            self._run_wins += 1
        else:
            self._run_losses += 1
        mid = self._last_member_id
        self._last_member_id = None
        if not mid:
            return
        try:
            self.store.update_result(mid, win=win, draw=draw,
                                     player_rating=self.player_rating,
                                     iid=self.iid, ep=int(ep),
                                     round_num=int(round_num))
        except Exception:       # 记账面不得影响训练主链
            pass

    # ------------------------------------------------------------ 快照协议
    def _state_view(self) -> dict[str, Any]:
        return {"rng": self._rng, "hist": list(self._hist),
                "run_wins": self._run_wins, "run_losses": self._run_losses,
                "pick_n": self._pick_n, "progress": self.progress,
                "player_rating": self.player_rating,
                "last_member_id": self._last_member_id}

    def restore_state(self, state: Any) -> None:
        if state is None:
            return
        self._rng = state["rng"]
        self._hist = list(state.get("hist", []))
        self._run_wins = int(state.get("run_wins", 0))
        self._run_losses = int(state.get("run_losses", 0))
        self._pick_n = int(state.get("pick_n", 0))
        self.progress = float(state.get("progress", self.progress))
        self.player_rating = float(state.get("player_rating",
                                             self.player_rating))
        self._last_member_id = state.get("last_member_id")

    def stats(self) -> dict[str, Any]:
        anchor_stats: dict[str, Any] = {}
        if self.anchor is not None and hasattr(self.anchor, "stats"):
            try:
                anchor_stats = self.anchor.stats()
            except Exception:
                anchor_stats = {}
        return {"curriculum": "league", "mode": self.mode.name,
                "mix": self.mix, "mix_now": round(self.mix_now(), 4),
                "warmup": self.warmup, "band": self.band,
                "progress": round(self.progress, 4),
                "player_rating": round(self.player_rating, 3),
                "league_picks": self.league_picks,
                "anchor_picks": self.anchor_picks,
                "fallback_picks": self.fallback_picks,
                "band_fallbacks": self.band_fallbacks,
                "pick_rounds": dict(sorted(self.pick_rounds.items())),
                "fallback_rounds": dict(sorted(
                    self.fallback_rounds.items())),
                "member_picks": dict(sorted(self.member_picks.items())),
                "members": self.store.stats(),
                "anchor": anchor_stats}
