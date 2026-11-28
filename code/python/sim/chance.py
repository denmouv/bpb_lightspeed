# -*- coding: utf-8 -*-
"""sim.chance —— 机会节点接口（S5.1167；训练计划 §六）。

模拟器即精确环境：机会节点由真实推进生成。本模块给环境侧四类随机源的枚举／抽样／
后状态接口，供搜索接线，不含树搜索本体与胜负概率（胜负概率属模型批）。

节点结构（`825/端到端训练计划.md §六`）：决策节点与机会节点沿深度交替；机会节点
对应后状态——动作的确定效果已发生、随机结果未定。节点对象：

  ``chance_node(eng, action) -> ChanceNode``   后状态 ＋ 结果集（含链式概率）
  ``chance_children(eng, action) -> tuple[Outcome, ...]``  枚举型源给全结果集
  ``sample_outcome(eng, action, rng, sigma=None) -> Outcome``  按 σ 采样一个结果
  ``settle_branch(eng, winner) -> RunEngine``   开战结算分支（不跑战斗）

四类随机源与推进位置（单源＝`sim/run_engine.py`／`sim/shop.py` 的既有推进链）：

  ============ =========================================================== ==========================
  随机源        推进位置                                                    机会分布
  ============ =========================================================== ==========================
  发牌与刷新    ``ShopEngine.roll_items`` 逐槽抽取链（进店与手动刷新同源）    链式抽取：每步结果集＋
                                                                            概率，路径概率＝乘积
  购买触发      ``ShopEngine.on_item_bought``（生成／槽替换）＋ identify 替换  链式抽取，同上
  熔炼产物      ``RunEngine._fuse_all_ready``（环 pd 继承／Recombobulator／    变体数枚举；池生成含
                Piggybank 砸开熔炼 explode 生成面）                          池序洗牌与售价抽物
                                                                             （``explode.pool_order``
                                                                             ／``explode.item``）→
                                                                             不可解析
  开战结算      ``RunEngine.combat_prepare`` 后分二元                      概率槽留空（模型侧
                                                                            胜负头填），两分支后
                                                                            状态只改胜场／tries
  ============ =========================================================== ==========================

链式抽取的记录方式（`_Probe`）：在抽取链的每个随机判决点调用 ``site_*`` 系列，
引擎从自身流抽出的索引原样返回（无探针时是零开销的恒等函数）；带探针时记录
「该步结果集＋概率＋实际命中」，路径概率＝逐步乘积。**不另建概率表**：每步的
结果集与概率由源码抽取链当场给出（权重、候选集、洗牌点数都是引擎既有对象）。

枚举方式（`enumerate_outcomes`）：以「强制前缀」重放动作——每个判决点的索引由前缀
指定，引擎按强制索引继续推进；遇到第一个未定判决点即展开其结果集（DFS）。落在叶子
上的路径概率＝各强制步概率之积，按后状态摘要去重后合并概率。抽到不可解析的判决点
（洗牌／超宽候选集）时整节点标记 ``exact=False``，只做单结果采样并在 ``wide_sites``
登记该步，不做近似。

流与后状态：``RunEngine`` 的随机流全部状态＝``(seed, consumed)``（``sim/rng.py``）；
后状态＝同一引擎代码路径在同一流位置上的推进结果。``sample_outcome`` 用外部流位置
驱动克隆引擎，与原引擎在同一 ``(seed, consumed)`` 上推进的结果逐字段相等（判据 ②）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Optional, Sequence

from .rng import RngApi, Xoshiro256StarStar

if TYPE_CHECKING:  # 仅类型面；运行期按需局部导入，避免 shop／run_engine 循环导入
    from .run_engine import RunEngine

# ---- 随机源种类 -----------------------------------------------------------
KIND_SHOP = "shop_roll"
KIND_ON_BOUGHT = "on_bought"
KIND_FUSE = "fuse"
KIND_BATTLE = "battle"
KIND_OPEN_ROUND = "open_round"

SOURCE_OF_KIND = {
    KIND_SHOP: "进店发牌与手动刷新（同一随机源）",
    KIND_ON_BOUGHT: "购买触发 onBought",
    KIND_FUSE: "熔炼产物",
    KIND_BATTLE: "开战结算",
    KIND_OPEN_ROUND: "进店发牌（轮开始：进店钩子＋熔炼＋逐槽抽取）",
}

# ---- 动作键（引擎级） -----------------------------------------------------
ACTION_REROLL = "reroll"
ACTION_BUY = "buy"
ACTION_SELL = "sell"
ACTION_COMBAT = "combat"
ACTION_OPEN_ROUND = "open_round"

ACTION_KINDS = (ACTION_REROLL, ACTION_BUY, ACTION_SELL, ACTION_COMBAT, ACTION_OPEN_ROUND)

# 判决点结果集上限：超过即视为不可枚举（登记 wide_sites，节点只做单结果采样）
DEFAULT_MAX_SUPPORT = 256
# 单节点枚举叶子上限（购买触发链：稀有度 5 × 候选数十 × 槽替换分支，实际远低于此）
DEFAULT_MAX_LEAVES = 4096


class ChanceError(RuntimeError):
    """机会节点接口的硬错误（非法动作、分支不可枚举被强求枚举、枚举溢出）。"""


class ChanceEnumOverflow(ChanceError):
    """枚举叶子数超上限（不静默截断）。"""


# ==========================================================================
# 判决点探针（引擎侧调用；无探针时恒等返回）
# ==========================================================================
@dataclass
class SiteStep:
    """一次随机判决（链式抽取的一步）。"""

    site: str
    labels: tuple[str, ...]
    probs: tuple[float, ...]
    chosen: int
    forced: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "site": self.site,
            "labels": list(self.labels),
            "probs": list(self.probs),
            "chosen": int(self.chosen),
            "prob": float(self.probs[self.chosen]),
            "forced": bool(self.forced),
        }


class _Abort(Exception):
    """枚举模式：遇到第一个未定判决点，展开其支持集。"""

    def __init__(self, step: SiteStep) -> None:
        super().__init__(step.site)
        self.step = step


class _NonEnumerable(Exception):
    """枚举模式：遇到不可解析判决点（洗牌／超宽支持集）。"""

    def __init__(self, site: str, detail: str) -> None:
        super().__init__("%s: %s" % (site, detail))
        self.site = site
        self.detail = detail


class Probe:
    """判决点记录器：记录／强制／枚举三种模式共用一个对象。"""

    __slots__ = (
        "forced",
        "enumerate_mode",
        "max_support",
        "steps",
        "wide_sites",
        "exact",
        "note",
    )

    def __init__(
        self,
        forced: Sequence[int] = (),
        *,
        enumerate_mode: bool = False,
        max_support: int = DEFAULT_MAX_SUPPORT,
    ) -> None:
        self.forced = tuple(int(v) for v in forced)
        self.enumerate_mode = bool(enumerate_mode)
        self.max_support = int(max_support)
        self.steps: list[SiteStep] = []
        self.wide_sites: list[dict[str, Any]] = []
        self.exact = True
        self.note = ""

    # -- 判决点 ----------------------------------------------------------
    def settle(
        self,
        site: str,
        labels: Sequence[str],
        probs: Sequence[float],
        chosen: int,
    ) -> int:
        labels = tuple(str(v) for v in labels)
        probs = tuple(float(v) for v in probs)
        if len(labels) != len(probs):
            raise ChanceError("判决点 %s 的结果集与概率长度不等" % site)
        if len(labels) <= 1:
            return int(chosen)  # 单点塌缩：不计步（无随机）
        if len(labels) > self.max_support:
            self.exact = False
            detail = "结果集 %d 项超上限 %d" % (len(labels), self.max_support)
            self.wide_sites.append({"site": site, "detail": detail, "support": len(labels)})
            if self.enumerate_mode:
                raise _NonEnumerable(site, detail)
            self.steps.append(SiteStep(site, labels, probs, int(chosen)))
            return int(chosen)
        index = len(self.steps)
        if index < len(self.forced):
            idx = self.forced[index]
            if not (0 <= idx < len(labels)):
                raise ChanceError(
                    "判决点 %s 的强制索引 %d 越界（支持 %d 项）" % (site, idx, len(labels))
                )
            self.steps.append(SiteStep(site, labels, probs, int(idx), forced=True))
            return int(idx)
        if self.enumerate_mode:
            raise _Abort(SiteStep(site, labels, probs, int(chosen)))
        self.steps.append(SiteStep(site, labels, probs, int(chosen)))
        return int(chosen)

    # -- 汇总面 ----------------------------------------------------------
    def path_prob(self) -> Optional[float]:
        """已实现路径的精确概率（逐步概率乘积；不可解析节点 None）。"""
        if not self.exact:
            return None
        p = 1.0
        for step in self.steps:
            p *= float(step.probs[step.chosen])
        return p

    def steps_view(self) -> tuple[dict[str, Any], ...]:
        return tuple(step.as_dict() for step in self.steps)


_ACTIVE: Optional[Probe] = None


class _probe_scope:
    """进入／退出探针作用域（异常路径保证复位）。"""

    __slots__ = ("prev", "probe")

    def __init__(self, probe: Optional[Probe]) -> None:
        self.prev = _ACTIVE
        self.probe = probe

    def __enter__(self) -> Optional[Probe]:
        global _ACTIVE
        _ACTIVE = self.probe
        return _ACTIVE

    def __exit__(self, *exc: Any) -> None:
        global _ACTIVE
        _ACTIVE = self.prev
        return None


def _enter(probe: Optional[Probe]) -> "_probe_scope":
    return _probe_scope(probe)


def active() -> Optional[Probe]:
    return _ACTIVE


# ---- 引擎侧判决点接口（无探针时零开销恒等） --------------------------------
def site_weights(site: str, weights: Sequence[float], chosen: int) -> int:
    """加权抽取：结果集＝权重非零项，概率＝权重占比。"""
    probe = _ACTIVE
    if probe is None:
        return int(chosen)
    total = 0.0
    for w in weights:
        total += float(w)
    if total <= 0.0:
        raise ChanceError("判决点 %s 的权重和为零（源码不应出现）" % site)
    labels: list[str] = []
    probs: list[float] = []
    for i, w in enumerate(weights):
        w = float(w)
        if w <= 0.0:
            continue
        labels.append(str(i))
        probs.append(w / total)
    if not labels:
        raise ChanceError("判决点 %s 无正权候选" % site)
    # 支持集下标的语义标签由调用方在同一 site 名下给出；此处只保序
    idx = int(chosen)
    pos = labels.index(str(idx)) if str(idx) in labels else -1
    if pos < 0:
        raise ChanceError("判决点 %s 命中零权索引 %d" % (site, idx))
    pos = probe.settle(site, labels, probs, pos)
    return int(labels[pos])


def site_uniform(site: str, n: int, chosen: int) -> int:
    """等概率抽取 n 项。"""
    probe = _ACTIVE
    if probe is None:
        return int(chosen)
    n = int(n)
    if n <= 0:
        raise ChanceError("判决点 %s 的候选数为零" % site)
    labels = tuple(str(i) for i in range(n))
    probs = tuple(1.0 / n for _ in range(n))
    return probe.settle(site, labels, probs, int(chosen))


def site_labeled(site: str, labels: Sequence[str], probs: Sequence[float], chosen: int) -> int:
    """带语义标签的概率抽取（结果集与概率由调用方当场给出）。"""
    probe = _ACTIVE
    if probe is None:
        return int(chosen)
    return probe.settle(site, labels, probs, int(chosen))


def site_bernoulli(site: str, p_true: float, chosen: bool) -> bool:
    """二值判决：True 概率 p_true。"""
    probe = _ACTIVE
    if probe is None:
        return bool(chosen)
    p = float(p_true)
    if not (0.0 <= p <= 1.0):
        raise ChanceError("判决点 %s 的概率越界：%r" % (site, p))
    idx = probe.settle(site, ("False", "True"), (1.0 - p, p), 1 if chosen else 0)
    return idx == 1


def site_int(site: str, lo: int, hi: int, chosen: int) -> int:
    """闭区间整数等概率抽取（randi_range 同语义）。"""
    lo, hi = int(lo), int(hi)
    if hi < lo:
        raise ChanceError("判决点 %s 的区间反向：%d..%d" % (site, lo, hi))
    probe = _ACTIVE
    if probe is None:
        return int(chosen)
    n = hi - lo + 1
    labels = tuple(str(lo + i) for i in range(n))
    probs = tuple(1.0 / n for _ in range(n))
    pos = probe.settle(site, labels, probs, int(chosen) - lo)
    return lo + pos


def site_nonenumerable(site: str, detail: str) -> None:
    """不可解析判决点（洗牌／依赖池序的抽取）登记。"""
    probe = _ACTIVE
    if probe is None:
        return
    probe.exact = False
    probe.wide_sites.append({"site": site, "detail": str(detail), "support": None})
    if probe.enumerate_mode:
        raise _NonEnumerable(site, str(detail))


# ==========================================================================
# 状态面：字段视图、摘要、克隆、流定位
# ==========================================================================
def _bond_view(item: Any) -> dict[str, Any]:
    bond = getattr(item, "bond", None)
    if bond is None:
        return {}
    return {
        "cur_recipe": None if bond.cur_recipe is None else str(bond.cur_recipe),
        "bonded": list(bond.bonded),
        "bound_to": bond.bound_to,
    }


def _item_view(item: Any) -> dict[str, Any]:
    return {
        "uid": item.uid,
        "id": item.identifier,
        "x": int(item.x),
        "y": int(item.y),
        "rot": int(item.rot),
        "placed": bool(item.placed),
        "locked": bool(item.locked),
        "fusing": bool(item.fusing),
        "pd": item.pd,
        "gems": list(item.gems),
        "socket_host": item.socket_host,
        "socket_slot": int(item.socket_slot),
        "state": item.state,
        "bond": _bond_view(item),
        "sold": bool(getattr(item, "sold", False)),
    }


def _offer_view(offer: Any) -> dict[str, Any]:
    item = offer.item
    return {
        "slot": int(offer.slot_index),
        "item": None if item is None else item.identifier,
        "rarity": None if item is None else int(item.rarity),
        "pd": getattr(offer, "pd", ""),
        "sale": bool(getattr(offer, "on_sale", False)),
        "reserved": bool(offer.reserved),
        "bought": bool(offer.bought),
        "bought_name": str(getattr(offer, "bought_name", "") or ""),
    }


def _shop_view(shop: Any) -> dict[str, Any]:
    memory = getattr(shop, "memory", None)
    stashed = []
    for entry in getattr(shop, "_stashed", ()) or ():
        try:
            item, reserved, pd = entry
        except (TypeError, ValueError):
            stashed.append(repr(entry))
            continue
        stashed.append(
            {
                "item": None if item is None else item.identifier,
                "reserved": bool(reserved),
                "pd": str(pd or ""),
            }
        )
    return {
        "round_num": int(shop.round_num),
        "rerolls_this_round": int(shop.rerolls_this_round),
        "rerolls_this_run": int(shop.rerolls_this_run),
        "rolls_this_run": int(shop.rolls_this_run),
        "items_bought_this_round": int(shop.items_bought_this_round),
        "sale_acc": float(shop.sale_acc),
        "unique_acc": float(getattr(shop, "unique_acc", 0.0)),
        "choose_one_shop": bool(shop.choose_one_shop),
        "cur_shop_classes": int(getattr(shop, "cur_shop_classes", 0)),
        "memory_encountered": dict(getattr(memory, "encountered", {}) or {}),
        "memory_rerolled": dict(getattr(memory, "rerolled", {}) or {}),
        "chance_accumulators": {str(k): float(v) for k, v in getattr(shop, "chance_accumulators", {}).items()},
        "sale_slots": list(getattr(shop, "_sale_slots", ()) or ()),
        "sold_before": {str(k): bool(v) for k, v in getattr(shop, "sold_before", {}).items()},
        "stashed": stashed,
        "bag_pity": int(getattr(shop, "_bag_pity_value", getattr(shop, "_bag_pity", 0)) or 0)
        if not callable(getattr(shop, "_bag_pity", None))
        else 0,  # _bag_pity 是方法时由通道计数表达，见下
        "bag_pity_counter": int(getattr(shop, "bag_pity_counter", 0) or 0),
        "offers": [_offer_view(o) for o in shop.offers],
        "rolled_items": [it.identifier for it in getattr(shop, "rolled_items", []) or []],
        "unique_slots": list(getattr(shop, "unique_slots", ()) or ()),
        "unidentified_skill_pool": [
            it.identifier for it in getattr(shop, "unidentified_skill_pool", []) or []
        ],
    }


def _trade_view(trade: Any) -> dict[str, Any]:
    if trade is None:
        return {}
    state = getattr(trade, "state", None)
    if state is None:
        return {}
    out: dict[str, Any] = {}
    for key in ("active", "want", "give", "live_chance"):
        if hasattr(state, key):
            out[key] = getattr(state, key)
    for key, val in vars(state).items():
        out.setdefault(key, val)
    return out


def state_view(eng: "RunEngine") -> dict[str, Any]:
    """机制状态面（字段视图）：机会节点后状态对拍与节点摘要的取数面。

    历史／日志面（``fight_log``／``round_logs``／``last_fight_*``／事件流）不入此视图：
    它们只记录过程，不参与机制推进。
    """
    shop = getattr(eng, "shop", None)
    opp = getattr(eng, "opponent", None)
    opp_state: Any = None
    if opp is not None:
        try:
            opp_state = opp._state_view()  # type: ignore[attr-defined]
        except Exception:  # 自定义对手源无状态面：退化为对象标识（对拍时同源同值）
            opp_state = repr(opp)
    return {
        "config": {
            "seed": int(eng.cfg.seed),
            "class_name": eng.cfg.class_name,
            "loadout": int(eng.cfg.loadout),
            "mode": eng.cfg.mode,
            "survival": bool(eng.cfg.survival),
            "max_wins": int(eng.cfg.max_wins),
            "max_tries": int(eng.cfg.max_tries),
            "max_rounds": int(eng.cfg.max_rounds),
            "r8_settlement_round": int(eng.cfg.r8_settlement_round),
        },
        "round": int(eng.round),
        "gold": int(eng.gold),
        "max_health": int(eng.max_health),
        "cur_health": int(eng.cur_health),
        "stamina": int(eng.stamina),
        "wins": int(eng.wins),
        "losses": int(eng.losses),
        "tries": int(eng.tries),
        "survival_mode": bool(eng.survival_mode),
        "run_started": bool(eng.run_started),
        "finished": bool(eng.finished),
        "round_results": list(eng.round_results),
        "class_name": eng.class_name,
        "random_class_index": eng.random_class_index,
        "edit_mode": int(eng.edit_mode),
        "rng": eng.rng.state(),
        "items": [_item_view(it) for it in eng.board.items],
        "bag_carry": {str(k): list(v) for k, v in eng.bag_carry.items()},
        "hook_counters": {str(k): int(v) for k, v in eng.hook_counters.items()},
        "shop": _shop_view(shop) if shop is not None else {},
        "trade": _trade_view(getattr(eng, "trade", None)),
        "opponent": opp_state,
    }


def state_digest(eng: "RunEngine") -> str:
    """机制状态摘要（后状态去重与结果标识的取数面）。"""
    blob = json.dumps(state_view(eng), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def clone(eng: "RunEngine") -> "RunEngine":
    """独立克隆（走引擎快照面；共享只读池与对手源池数据）。"""
    from .run_engine import RunEngine

    return RunEngine.restore(eng.snapshot())


def stream_of(eng: "RunEngine") -> tuple[int, int]:
    state = eng.rng.state()
    return int(state["seed"]), int(state["consumed"])


def with_stream(eng: "RunEngine", stream: tuple[int, int]) -> "RunEngine":
    """把引擎（或其克隆）的随机流定位到 ``(seed, consumed)``（原地改流，返回自身）。"""
    seed, consumed = int(stream[0]), int(stream[1])
    eng.rng.gen = Xoshiro256StarStar(seed)
    if consumed:
        eng.rng.seek(consumed)
    return eng


# ==========================================================================
# 后状态与结果
# ==========================================================================
@dataclass(frozen=True)
class PostState:
    """后状态：动作的确定效果已发生、随机结果未定。

    ``engine`` 是物化副本（可继续推进）；``recipe`` 是增量配方
    （动作键＋流位置），按它在同一基线状态上重放可复得同一后状态。
    """

    kind: str
    action: str
    recipe: tuple[Any, ...]
    rng_before: tuple[int, int]
    rng_after: tuple[int, int]
    digest: str
    engine: Any = field(default=None, repr=False, compare=False)

    def state(self) -> "RunEngine":
        """物化后状态（克隆可自由推进，不影响节点基线）。"""
        if self.engine is None:
            raise ChanceError("后状态未物化（%s）" % (self.action,))
        return self.engine


@dataclass(frozen=True)
class Outcome:
    """机会节点的一个结果：概率＋后状态＋结果标签。"""

    kind: str
    node_id: str
    outcome_id: str
    label: str
    prob: Optional[float]
    post: PostState
    steps: tuple[dict[str, Any], ...] = ()
    wide_sites: tuple[dict[str, Any], ...] = ()

    @property
    def exact(self) -> bool:
        return self.prob is not None

    def state(self) -> "RunEngine":
        return self.post.state()


@dataclass(frozen=True)
class ChanceNode:
    """机会节点：后状态＋结果集（枚举型给全结果，抽样型给链式结果集）。"""

    kind: str
    node_id: str
    action: str
    post: PostState
    outcomes: tuple[Outcome, ...]
    steps: tuple[dict[str, Any], ...]
    exact: bool
    enumerable: bool
    wide_sites: tuple[dict[str, Any], ...] = ()
    note: str = ""

    def probs(self) -> tuple[Optional[float], ...]:
        return tuple(o.prob for o in self.outcomes)

    def as_dict(self) -> dict[str, Any]:
        """节点面导出（报告／回放用）。"""
        return {
            "kind": self.kind,
            "node_id": self.node_id,
            "action": self.action,
            "post_sha256": self.post.digest,
            "rng_before": list(self.post.rng_before),
            "rng_after": list(self.post.rng_after),
            "exact": bool(self.exact),
            "enumerable": bool(self.enumerable),
            "steps": [dict(step) for step in self.steps],
            "wide_sites": [dict(w) for w in self.wide_sites],
            "outcomes": [
                {
                    "outcome_id": o.outcome_id,
                    "label": o.label,
                    "prob": o.prob,
                    "post_sha256": o.post.digest,
                }
                for o in self.outcomes
            ],
            "note": self.note,
        }


# ==========================================================================
# 动作规范化
# ==========================================================================
def normalize_action(action: Any) -> tuple[str, dict[str, Any]]:
    """动作 → (动作键, 参数)。支持字符串键与 ``{"kind": ...}`` 字典。

    引擎级动作（买槽／卖出／刷新／开战）是本模块的输入面；三段面动作由调用方
    先经 ``sim/backend.py`` 映射到引擎动作。
    """
    if isinstance(action, str):
        if action not in ACTION_KINDS:
            raise ChanceError("未知动作键：%r（可选 %s）" % (action, "／".join(ACTION_KINDS)))
        return action, {}
    if isinstance(action, dict):
        payload = dict(action)
        kind = str(payload.pop("kind", ""))
        if kind not in ACTION_KINDS:
            raise ChanceError("动作字典的 kind 非法：%r" % (kind,))
        return kind, payload
    raise ChanceError("动作面只接受动作键字符串或 {kind: ...} 字典，收到 %r" % (action,))


def action_label(kind: str, payload: dict[str, Any]) -> str:
    """动作键的稳定文本（节点标识与回放用）。"""
    if kind == ACTION_BUY:
        return "buy:%d:%s:%s:%s" % (
            int(payload.get("slot", -1)),
            payload.get("x"),
            payload.get("y"),
            payload.get("rot", 0),
        )
    if kind == ACTION_SELL:
        return "sell:%s" % (payload.get("uid"),)
    return kind


def node_id_of(kind: str, base_digest: str, action: str) -> str:
    """机会节点标识：随机源＋基线状态摘要＋动作键。"""
    blob = "%s|%s|%s" % (kind, base_digest, action)
    return "cn_" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def outcome_id_of(node_id: str, result_digest: str) -> str:
    """结果标识：节点标识＋结果状态摘要。"""
    return (
        "co_"
        + hashlib.sha256(("%s|%s" % (node_id, result_digest)).encode("utf-8")).hexdigest()[:24]
    )


def result_label(kind: str, steps: Sequence[dict[str, Any]], fallback: str = "") -> str:
    """结果标签：链式抽取逐步命中（``site=label``）串接；无步时用回退标签。"""
    parts = ["%s=%s" % (step["site"], step["labels"][step["chosen"]]) for step in steps]
    if not parts:
        return fallback or kind
    return "|".join(parts)


# ==========================================================================
# 动作执行（引擎路径；探针仅在作用域内生效）
# ==========================================================================
def _run_action(eng: "RunEngine", kind: str, payload: dict[str, Any]) -> Any:
    """执行引擎级动作（返回动作事件）；失败即硬错（机会节点不接受失败动作）。"""
    if kind == ACTION_REROLL:
        ev = eng.reroll()
        if ev.get("type") == "reroll_fail":
            raise ChanceError("刷新动作失败：%r" % (ev,))
        return ev
    if kind == ACTION_BUY:
        ev = eng.buy(
            int(payload.get("slot", -1)),
            payload.get("x"),
            payload.get("y"),
            int(payload.get("rot", 0)),
            hold=bool(payload.get("hold", False)),
        )
        if ev.get("type") == "buy_fail":
            raise ChanceError("购买动作失败：%r" % (ev,))
        return ev
    if kind == ACTION_SELL:
        ev = eng.sell(str(payload.get("uid", "")))
        if ev.get("type") == "sell_fail":
            raise ChanceError("卖出动作失败：%r" % (ev,))
        return ev
    raise ChanceError("动作键 %r 走专用分支，不经 _run_action" % (kind,))


def _post_state(
    kind: str,
    action: str,
    eng: "RunEngine",
    rng_before: tuple[int, int],
    recipe: tuple[Any, ...],
) -> PostState:
    return PostState(
        kind=kind,
        action=action,
        recipe=recipe,
        rng_before=rng_before,
        rng_after=stream_of(eng),
        digest=state_digest(eng),
        engine=eng,
    )


# ---- 抽样型源（发牌与刷新／进店） -----------------------------------------
def _chain_node(
    eng: "RunEngine",
    node_kind: str,
    action_kind: str,
    action_key: str,
    payload: dict[str, Any],
    *,
    stream: Optional[tuple[int, int]] = None,
) -> tuple[PostState, dict[str, Any], "RunEngine"]:
    """抽样型源：先物化后状态（抽到第一个判决点即停），再走完整链取样一次。

    返回 (后状态, 记录, 实现结果引擎)。
    """
    rng_before = stream_of(eng)
    post_clone = clone(eng)
    if stream is not None:
        with_stream(post_clone, stream)
    probe_post = Probe(enumerate_mode=True)
    try:
        with _enter(probe_post):
            _run_chain_action(post_clone, action_kind, payload)
    except _Abort:
        pass  # 后状态＝第一个判决点之前的克隆态（动作确定效果已发生）
    except _NonEnumerable as exc:
        # 后状态无法在第一个判决点前截断（首步即不可解析）
        raise ChanceError(
            "抽样型源的第一个判决点不可解析（%s：%s），后状态截断点不成立" % (exc.site, exc.detail)
        ) from exc
    else:
        # 动作无随机（确定性动作）：后状态即完成态
        return (
            _post_state(node_kind, action_key, post_clone, rng_before, ("action", action_key)),
            {"steps": (), "wide_sites": (), "exact": True, "prob": 1.0, "engine": post_clone},
            post_clone,
        )
    post = _post_state(node_kind, action_key, post_clone, rng_before, ("truncate", action_key))
    # 完整链取样：从**动作前置态**重放（同一流位置），与真实推进同一路径
    result = clone(eng)
    if stream is not None:
        with_stream(result, stream)
    probe = Probe()
    with _enter(probe):
        _run_chain_action(result, action_kind, payload)
    return (
        post,
        {
            "steps": probe.steps_view(),
            "wide_sites": tuple(probe.wide_sites),
            "exact": bool(probe.exact),
            "prob": probe.path_prob(),
            "engine": result,
            # 结果实际取自的流起点（外部流采样时＝采样流，否则＝引擎自身流）
            "rng_before": (stream if stream is not None else rng_before),
        },
        result,
    )


def _run_chain_action(eng: "RunEngine", kind: str, payload: dict[str, Any]) -> Any:
    if kind == ACTION_OPEN_ROUND:
        return eng.open_round_roll()
    return _run_action(eng, kind, payload)


# ---- 枚举型源（购买触发／熔炼／开战） -------------------------------------
def _enumerate_action(
    eng: "RunEngine",
    kind: str,
    action: str,
    payload: dict[str, Any],
    *,
    max_leaves: int = DEFAULT_MAX_LEAVES,
    max_support: int = DEFAULT_MAX_SUPPORT,
) -> Optional[list[tuple[tuple[int, ...], Probe, "RunEngine"]]]:
    """DFS 枚举：每个判决点按强制索引重放；返回叶子表，遇到不可解析返回 None。"""
    base = clone(eng)
    rng_before = stream_of(eng)
    leaves: list[tuple[tuple[int, ...], Probe, "RunEngine"]] = []
    frontier: list[tuple[int, ...]] = [()]
    seen = 0
    while frontier:
        forced = frontier.pop()
        probe = Probe(forced, enumerate_mode=True, max_support=max_support)
        leaf = clone(base)
        try:
            with _enter(probe):
                _run_action(leaf, kind, payload)
        except _Abort as abort:
            seen += len(abort.step.probs)
            if seen + len(frontier) + len(leaves) > max_leaves:
                raise ChanceEnumOverflow(
                    "节点 %s/%s 枚举溢出（上限 %d 叶）" % (kind, action, max_leaves)
                )
            for idx in reversed(range(len(abort.step.probs))):
                frontier.append(forced + (idx,))
            continue
        except _NonEnumerable:
            return None
        leaves.append((forced, probe, leaf))
    if not leaves:
        raise ChanceError("节点 %s/%s 无叶子（动作无随机时不应走枚举）" % (kind, action))
    return leaves


def _dedup_outcomes(
    kind: str,
    node_id: str,
    entries: Sequence[
        tuple[
            str, Optional[float], PostState, tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]
        ]
    ],
) -> tuple[Outcome, ...]:
    """按后状态摘要去重并合并概率（同结果合并，结果集无重复）。"""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for label, prob, post, steps, wide in entries:
        digest = post.digest
        slot = merged.get(digest)
        if slot is None:
            merged[digest] = {
                "label": label,
                "prob": prob,
                "post": post,
                "steps": steps,
                "wide": wide,
            }
            order.append(digest)
            continue
        if prob is not None and slot["prob"] is not None:
            slot["prob"] = float(slot["prob"]) + float(prob)
    out: list[Outcome] = []
    for digest in order:
        slot = merged[digest]
        out.append(
            Outcome(
                kind=kind,
                node_id=node_id,
                outcome_id=outcome_id_of(node_id, digest),
                label=str(slot["label"]),
                prob=slot["prob"],
                post=slot["post"],
                steps=slot["steps"],
                wide_sites=slot["wide"],
            )
        )
    return tuple(out)


# ==========================================================================
# 开战节点：结算态两分支（不跑战斗，概率槽留空）
# ==========================================================================
BATTLE_WIN = 0
BATTLE_LOSS = 1
BATTLE_LABELS = {BATTLE_WIN: "win", BATTLE_LOSS: "loss"}


def settle_branch(eng: "RunEngine", winner: int) -> "RunEngine":
    """开战结算分支：在已准备（对手已抽、战斗种子已消费）的引擎上按给定胜负结算。

    胜 → 胜场 +1；负 → tries −1；r8 与 survival 为两条目的派生量。金币／血量／
    掉落／经验按 `825/权威/整局持久与规则机制.md §二` 不随胜负变化。
    """
    branch = clone(eng)
    branch.settle_combat(int(winner))
    return branch


def _battle_node(eng: "RunEngine") -> ChanceNode:
    rng_before = stream_of(eng)
    prepared = clone(eng)
    prepared.combat_prepare()
    post = _post_state(KIND_BATTLE, ACTION_COMBAT, prepared, rng_before, ("combat_prepare",))
    node_id = node_id_of(KIND_BATTLE, post.digest, ACTION_COMBAT)
    entries: list[
        tuple[
            str, Optional[float], PostState, tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]
        ]
    ] = []
    for winner in (BATTLE_WIN, BATTLE_LOSS):
        branch = settle_branch(prepared, winner)
        branch_post = _post_state(
            KIND_BATTLE,
            ACTION_COMBAT,
            branch,
            stream_of(prepared),
            ("settle", BATTLE_LABELS[winner]),
        )
        entries.append(
            (
                "battle:%s" % BATTLE_LABELS[winner],
                None,  # 概率槽留空：由模型侧每回合胜负头填
                branch_post,
                (),
                (),
            )
        )
    outcomes = _dedup_outcomes(KIND_BATTLE, node_id, entries)
    return ChanceNode(
        kind=KIND_BATTLE,
        node_id=node_id,
        action=ACTION_COMBAT,
        post=post,
        outcomes=outcomes,
        steps=(),
        exact=True,
        enumerable=True,
        note=(
            "开战二元分支：后状态＝`combat_prepare` 的输出；概率槽留空（模型侧胜负头）。"
            "结算段末尾的四个共用过渡（回满血／回合号推进／轮结账／终局判定）"
            "是确定性的、两分支共用；两分支差集只有 wins／losses／tries／round_results"
        ),
    )


# ==========================================================================
# 对外接口
# ==========================================================================
def chance_node(
    eng: "RunEngine",
    action: Any,
    *,
    stream: Optional[tuple[int, int]] = None,
    max_leaves: int = DEFAULT_MAX_LEAVES,
    max_support: int = DEFAULT_MAX_SUPPORT,
) -> ChanceNode:
    """机会节点面：后状态＋结果集（链式结果集带概率）。

    ``stream`` 仅对抽样型源生效（发牌刷新／进店）：给定 ``(seed, consumed)`` 时
    从该流位置取样一个结果；缺省＝引擎自身流（真实推进）。
    """
    kind, payload = normalize_action(action)
    action_key = action_label(kind, payload)
    if kind == ACTION_COMBAT:
        return _battle_node(eng)
    if kind == ACTION_OPEN_ROUND:
        if int(eng.edit_mode) != 0:
            raise ChanceError("进店节点要求 Default 编辑模式（当前 %d）" % int(eng.edit_mode))
        # 轮记账（金币／血量轮增）是确定效果：先物化，再截取随机链
        book = clone(eng)
        book.start_round_bookkeeping()
        rng_before = stream_of(book)
        post = _post_state(KIND_OPEN_ROUND, action_key, book, rng_before, ("round_bookkeeping",))
        node_id = node_id_of(KIND_OPEN_ROUND, post.digest, action_key)
        result = clone(book)
        if stream is not None:
            with_stream(result, stream)
        probe = Probe()
        with _enter(probe):
            result.open_round_roll()
        prob = probe.path_prob()
        outcome = Outcome(
            kind=KIND_OPEN_ROUND,
            node_id=node_id,
            outcome_id=outcome_id_of(node_id, state_digest(result)),
            label=result_label(KIND_OPEN_ROUND, probe.steps_view(), fallback="shop_open"),
            prob=prob,
            post=_post_state(
                KIND_OPEN_ROUND,
                action_key,
                result,
                (stream if stream is not None else rng_before),
                ("round_roll",),
            ),
            steps=probe.steps_view(),
            wide_sites=tuple(probe.wide_sites),
        )
        return ChanceNode(
            kind=KIND_OPEN_ROUND,
            node_id=node_id,
            action=action_key,
            post=post,
            outcomes=(outcome,),
            steps=probe.steps_view(),
            exact=bool(probe.exact),
            enumerable=False,
            wide_sites=tuple(probe.wide_sites),
            note="进店发牌：轮记账后一次进店（进店钩子＋熔炼＋逐槽抽取）；抽样型源",
        )
    if kind in (ACTION_REROLL, ACTION_BUY, ACTION_SELL):
        # 先按枚举模式试着截断后状态；购买触发／熔炼走枚举型，发牌／刷新走抽样型
        rng_before = stream_of(eng)
        trunc = clone(eng)
        if stream is not None:
            with_stream(trunc, stream)
        probe_post = Probe(enumerate_mode=True, max_support=max_support)
        try:
            with _enter(probe_post):
                _run_action(trunc, kind, payload)
        except _Abort:
            # 第一个判决点之前即截断 → 判定随机源：刷新／进店＝抽样型
            if kind == ACTION_REROLL:
                post, info, result = _chain_node(
                    eng, KIND_SHOP, ACTION_REROLL, action_key, payload, stream=stream
                )
                return _chain_chance_node(KIND_SHOP, action_key, post, info, result)
            # 购买／卖出：走枚举（后状态取截断点）
            post = _post_state(
                kind if kind == ACTION_SELL else KIND_ON_BOUGHT,
                action_key,
                trunc,
                rng_before,
                ("truncate", action_key),
            )
            leaves = _enumerate_action(
                eng, kind, action_key, payload, max_leaves=max_leaves, max_support=max_support
            )
            if leaves is None:
                # 链上有不可解析步：只做单结果采样（无限宽结果集登记在 wide_sites）
                result = clone(eng)
                if stream is not None:
                    with_stream(result, stream)
                probe = Probe()
                with _enter(probe):
                    _run_action(result, kind, payload)
                node_id = node_id_of(
                    KIND_ON_BOUGHT if kind == ACTION_BUY else KIND_FUSE, post.digest, action_key
                )
                outcome = Outcome(
                    kind=KIND_ON_BOUGHT if kind == ACTION_BUY else KIND_FUSE,
                    node_id=node_id,
                    outcome_id=outcome_id_of(node_id, state_digest(result)),
                    label=result_label(KIND_ON_BOUGHT, probe.steps_view(), fallback=action_key),
                    prob=None,
                    post=_post_state(
                        KIND_ON_BOUGHT, action_key, result, rng_before, ("action", action_key)
                    ),
                    steps=probe.steps_view(),
                    wide_sites=tuple(probe.wide_sites),
                )
                return ChanceNode(
                    kind=outcome.kind,
                    node_id=node_id,
                    action=action_key,
                    post=post,
                    outcomes=(outcome,),
                    steps=probe.steps_view(),
                    exact=False,
                    enumerable=False,
                    wide_sites=tuple(probe.wide_sites),
                    note="链上含不可解析步（池序洗牌等）：只做单结果采样",
                )
            node_kind = KIND_ON_BOUGHT if kind == ACTION_BUY else KIND_FUSE
            node_id = node_id_of(node_kind, post.digest, action_key)
            entries = []
            for _forced, probe, leaf in leaves:
                steps = probe.steps_view()
                entries.append(
                    (
                        result_label(node_kind, steps, fallback=action_key),
                        probe.path_prob(),
                        _post_state(node_kind, action_key, leaf, rng_before, ("forced", _forced)),
                        steps,
                        tuple(probe.wide_sites),
                    )
                )
            outcomes = _dedup_outcomes(node_kind, node_id, entries)
            return ChanceNode(
                kind=node_kind,
                node_id=node_id,
                action=action_key,
                post=post,
                outcomes=outcomes,
                steps=(),
                exact=all(o.prob is not None for o in outcomes),
                enumerable=True,
                wide_sites=(),
                note="枚举型源：结果集＝强制前缀 DFS 叶子，按后状态摘要去重合并概率",
            )
        except _NonEnumerable as exc:
            # 首步即不可解析（如首店 sale 槽洗牌、砸开熔炼炸开的池序洗牌）：
            # 退化为单结果采样；节点种类按动作键分流（卖出链属熔炼节点）
            node_kind = KIND_FUSE if kind == ACTION_SELL else KIND_ON_BOUGHT
            result = clone(eng)
            if stream is not None:
                with_stream(result, stream)
            probe = Probe()
            with _enter(probe):
                _run_action(result, kind, payload)
            post = _post_state(
                node_kind, action_key, result, rng_before, ("action", action_key)
            )
            node_id = node_id_of(node_kind, post.digest, action_key)
            outcome = Outcome(
                kind=node_kind,
                node_id=node_id,
                outcome_id=outcome_id_of(node_id, state_digest(result)),
                label="%s|nonenum=%s" % (action_key, exc.site),
                prob=None,
                post=post,
                steps=probe.steps_view(),
                wide_sites=tuple(probe.wide_sites),
            )
            return ChanceNode(
                kind=node_kind,
                node_id=node_id,
                action=action_key,
                post=post,
                outcomes=(outcome,),
                steps=probe.steps_view(),
                exact=False,
                enumerable=False,
                wide_sites=tuple(probe.wide_sites),
                note="首步不可解析（%s）：只做单结果采样" % exc.site,
            )
        else:
            # 动作无随机（确定性）：单点塌缩
            post = _post_state(
                KIND_ON_BOUGHT,
                action_key,
                trunc,
                rng_before,
                ("action", action_key),
            )
            node_id = node_id_of(KIND_ON_BOUGHT, post.digest, action_key)
            outcome = Outcome(
                kind=KIND_ON_BOUGHT,
                node_id=node_id,
                outcome_id=outcome_id_of(node_id, post.digest),
                label=action_key,
                prob=1.0,
                post=post,
                steps=(),
                wide_sites=(),
            )
            return ChanceNode(
                kind=KIND_ON_BOUGHT,
                node_id=node_id,
                action=action_key,
                post=post,
                outcomes=(outcome,),
                steps=(),
                exact=True,
                enumerable=True,
                note="动作无随机：机会节点塌缩为单点",
            )
    raise ChanceError("动作键 %r 无机会节点实现" % (kind,))


def _chain_chance_node(
    kind: str,
    action_key: str,
    post: PostState,
    info: dict[str, Any],
    result: "RunEngine",
) -> ChanceNode:
    node_id = node_id_of(kind, post.digest, action_key)
    steps = tuple(info["steps"])
    outcome = Outcome(
        kind=kind,
        node_id=node_id,
        outcome_id=outcome_id_of(node_id, state_digest(result)),
        label=result_label(kind, steps, fallback="shop"),
        prob=info["prob"],
        post=_post_state(
            kind,
            action_key,
            result,
            info.get("rng_before", post.rng_before),
            ("action", action_key),
        ),
        steps=steps,
        wide_sites=tuple(info["wide_sites"]),
    )
    return ChanceNode(
        kind=kind,
        node_id=node_id,
        action=action_key,
        post=post,
        outcomes=(outcome,),
        steps=steps,
        exact=bool(info["exact"]),
        enumerable=False,
        wide_sites=tuple(info["wide_sites"]),
        note="抽样型源：结果集＝逐槽抽取链（每步结果集＋概率），路径概率＝乘积",
    )


def chance_children(
    eng: "RunEngine",
    action: Any,
    *,
    stream: Optional[tuple[int, int]] = None,
    max_leaves: int = DEFAULT_MAX_LEAVES,
    max_support: int = DEFAULT_MAX_SUPPORT,
) -> tuple[Outcome, ...]:
    """动作之后的机会节点结果集。

    枚举型源（购买触发／熔炼／开战）返回全部结果（概率和＝1）；抽样型源
    （发牌刷新／进店）返回本流实现的一个结果，结果集与逐槽概率见
    ``Outcome.steps``／``chance_node(...).steps``。
    """
    return chance_node(
        eng, action, stream=stream, max_leaves=max_leaves, max_support=max_support
    ).outcomes


def _draw_index(rng: Any, probs: Sequence[float]) -> int:
    """按概率向量取一个索引（逆 CDF）。"""
    total = 0.0
    for p in probs:
        total += float(p)
    if total <= 0.0:
        raise ChanceError("采样概率和为零")
    u = float(rng.randf()) * total
    acc = 0.0
    for i, p in enumerate(probs):
        acc += float(p)
        if u < acc:
            return i
    return len(probs) - 1


def _rng_or_default(rng: Any) -> Any:
    if rng is None:
        raise ChanceError("抽样式采样需要随机源参数（rng）")
    return rng


def sample_outcome(
    eng: "RunEngine",
    action: Any,
    rng: Any = None,
    *,
    sigma: Optional[Sequence[Optional[float]]] = None,
    max_leaves: int = DEFAULT_MAX_LEAVES,
    max_support: int = DEFAULT_MAX_SUPPORT,
) -> Outcome:
    """按机会分布采样一个结果。

    - 枚举型源：按 ``sigma``（缺省取节点自带概率）逆 CDF 采样；
    - 开战：``sigma`` 为模型侧胜负头给出的二元概率（长度为 2，按胜／负序）；
    - 抽样型源（发牌刷新／进店）：用 ``rng`` 抽一个流位置，在该流上推进克隆引擎
      （源码抽取链即分布本体，不引入独立性假设）；``rng`` 缺省＝引擎自身流。
    """
    kind, _payload = normalize_action(action)
    if kind in (ACTION_COMBAT, ACTION_BUY, ACTION_SELL):
        node = chance_node(eng, action, max_leaves=max_leaves, max_support=max_support)
        if kind == ACTION_COMBAT:
            if sigma is None:
                raise ChanceError("开战节点采样需要 sigma（模型侧胜负头的二元概率）")
            if len(sigma) != len(node.outcomes):
                raise ChanceError("sigma 长度与结果集不符：%r／%d" % (sigma, len(node.outcomes)))
            probs = [float(p) for p in sigma]
        else:
            if not node.enumerable:
                raise ChanceError(
                    "节点 %s 不可枚举（wide_sites=%r），请直接用 sample_chain 取样"
                    % (node.node_id, list(node.wide_sites))
                )
            probs = [1.0 if o.prob is None else float(o.prob) for o in node.outcomes]
        if rng is None:
            raise ChanceError("枚举型源的按分布采样需要 rng")
        if abs(sum(probs) - 1.0) > 1e-9:
            raise ChanceError("采样概率和不为一：%r" % (probs,))
        return node.outcomes[_draw_index(rng, probs)]
    # 抽样型源：抽一个流位置（种子取外部随机源，消费序取引擎当前位）
    seed, consumed = stream_of(eng)
    if rng is not None:
        seed = int(rng.next_u64())
    node = chance_node(
        eng, action, stream=(seed, consumed), max_leaves=max_leaves, max_support=max_support
    )
    return node.outcomes[0]


def enumerate_outcomes(
    eng: "RunEngine",
    action: Any,
    *,
    max_leaves: int = DEFAULT_MAX_LEAVES,
    max_support: int = DEFAULT_MAX_SUPPORT,
) -> tuple[Outcome, ...]:
    """全结果枚举（仅枚举型源；抽样型源硬报错并指向 ``chance_node``）。"""
    node = chance_node(eng, action, max_leaves=max_leaves, max_support=max_support)
    if not node.enumerable:
        raise ChanceError(
            "节点 %s（%s）是抽样型源：结果集见 chance_node(...).steps" % (node.node_id, node.kind)
        )
    return node.outcomes


def advance_to_decision(
    eng: "RunEngine",
    action: Any,
    rng: Any = None,
    *,
    sigma: Optional[Sequence[Optional[float]]] = None,
) -> "RunEngine":
    """按机会节点走到下一个决策态（开战分支后接进店节点；其余直接落地）。

    用于判据 ② 的抽样对拍：所给 ``rng`` 决定抽样，返回的引擎可继续推进。
    """
    kind, payload = normalize_action(action)
    if kind == ACTION_COMBAT:
        branch = sample_outcome(eng, action, rng, sigma=sigma).state()
        node = chance_node(branch, ACTION_OPEN_ROUND)
        if rng is None:
            return node.outcomes[0].state()
        seed, consumed = stream_of(branch)
        return (
            chance_node(branch, ACTION_OPEN_ROUND, stream=(int(rng.next_u64()), consumed))
            .outcomes[0]
            .state()
        )
    return sample_outcome(eng, action, rng, sigma=sigma).state()


__all__ = [
    "KIND_SHOP",
    "KIND_ON_BOUGHT",
    "KIND_FUSE",
    "KIND_BATTLE",
    "KIND_OPEN_ROUND",
    "SOURCE_OF_KIND",
    "ACTION_REROLL",
    "ACTION_BUY",
    "ACTION_SELL",
    "ACTION_COMBAT",
    "ACTION_OPEN_ROUND",
    "ACTION_KINDS",
    "ChanceError",
    "ChanceEnumOverflow",
    "Probe",
    "SiteStep",
    "PostState",
    "Outcome",
    "ChanceNode",
    "active",
    "site_weights",
    "site_uniform",
    "site_labeled",
    "site_bernoulli",
    "site_int",
    "site_nonenumerable",
    "state_view",
    "state_digest",
    "clone",
    "stream_of",
    "with_stream",
    "normalize_action",
    "action_label",
    "node_id_of",
    "outcome_id_of",
    "result_label",
    "chance_node",
    "chance_children",
    "sample_outcome",
    "enumerate_outcomes",
    "advance_to_decision",
    "settle_branch",
    "BATTLE_WIN",
    "BATTLE_LOSS",
]
