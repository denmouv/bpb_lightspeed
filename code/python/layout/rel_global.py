# -*- coding: utf-8 -*-
"""layout.rel_global —— 全盘作用 `canAffect_global` 的实例级关系（S5.1180）。

单源：vanilla 明文源的 `canAffect_global` 覆写体（18 件，`Items/Exclusive/*.gd`），
由既有谓词转译器 `layout/predicates.py`（`PredicateEvaluator`）解析并求值；本模块
只做三件装配：

  1. owner 登记面：`data/catalogs/star_truth_table.json::global_predicates`（生成器
     `layout/star_truth_table.py` 的同一次源码扫描，逐条带 rel／表达式／gid）。
  2. owner 侧运行态注入：三条谓词读 `_ready` 期构造的表或摆放期算出的星格命中集——
     Acorn Ace 读 `affectedDescriptors`、Bagtacular 读 `affectedBagDescriptors`、
     Eat-o-matic 读 `currentAffectedItems[Affected.Primary]`。前两条的表由源码
     `onready var NAME=…ItemBook.getDescriptor("…")…` 与 `_ready` 内的装配逐条读出
     （`_descr_var_table`），第三条由星格主通道（`layout/rel_star.py`，同源）给出。
  3. 目标侧实例绑定：判据读实例属性（如 `hasCooldown`）时由调用方传入 attrs。

求值语义严格按 `layout/predicates.py` 的 Kleene 三值：T 才成关系记录；U 记为未决
（`diag["global_undecided"]` ＋ 原因串），F 不成记录。U 不猜——调用方把未决计数与
首因写进观测账本。

判据：`canAffect_global` 无几何（`825/权威/盘面解析面.md §三` 末行），故关系只由
（源件, 目标件）的类型与实例属性决定，与格位无关。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: 关系通道名（源码方法名，`825/权威/盘面解析面.md §三` 全盘作用行）
GLOBAL_CHANNEL = "canAffect_global"
GLOBAL_SCHEMA = "bpb.layout.rel_global.v1"


class RelGlobalError(ValueError):
    """全盘作用关系面硬错（源缺失、谓词体缺失、描述符名不在数据面）。"""


# ---------------------------------------------------------------------------
# 设施（谓词引擎 + owner 登记面；按需懒加载并缓存）
# ---------------------------------------------------------------------------
_FACILITY: dict[str, Any] | None = None

_ONREADY_RE = re.compile(r"^\s*onready\s+var\s+(\w+)\s*=\s*(.+)$", re.M)
_PLAIN_VAR_RE = re.compile(r"^\s*var\s+(\w+)\s*$", re.M)
_GETDESCR_RE = re.compile(r'ItemBook\.getDescriptor\(\s*"([^"]+)"\s*\)')
_READY_CALL_RE = re.compile(r"^\s*(\w+)\s*=\s*Util\.arrayAsIndexDict\((\w+)\)", re.M)
_READY_SET_RE = re.compile(r"^\s*(\w+)\s*\[\s*(\w+)\s*\]\s*=", re.M)
_READY_BLOCK_RE = re.compile(r"^func _ready\(\):", re.M)


def _block_after(text: str, idx: int) -> str:
    """取 `idx` 处的表达式文本（到括号栈归零为止；无括号则取到行尾）。"""
    depth = 0
    started = False
    out: list[str] = []
    for ch in text[idx:]:
        out.append(ch)
        if ch in "[{(":
            depth += 1
            started = True
        elif ch in "]})":
            depth -= 1
            if started and depth <= 0:
                break
        elif ch == "\n" and not started:
            break
    return "".join(out)


def _descr_var_table(text: str) -> dict[str, frozenset[str]]:
    """源码文本 → `var 名 → 描述符名集合`（onready 字面量 ＋ `_ready` 内装配）。"""
    table: dict[str, set[str]] = {}
    for m in _ONREADY_RE.finditer(text):
        name = m.group(1)
        names = _GETDESCR_RE.findall(_block_after(text, m.start(2)))
        if names:
            table.setdefault(name, set()).update(names)
    plain = {m.group(1) for m in _PLAIN_VAR_RE.finditer(text)}
    ready = _READY_BLOCK_RE.search(text)
    if ready and plain:
        body = text[ready.end() :]
        stop = re.search(r"^func |^class |^extends ", body, re.M)
        if stop:
            body = body[: stop.start()]
        for m in _READY_CALL_RE.finditer(body):
            target, src = m.group(1), m.group(2)
            if target in plain and src in table:
                table.setdefault(target, set()).update(table[src])
        for m in _READY_SET_RE.finditer(body):
            target, src = m.group(1), m.group(2)
            if target in plain and src in table:
                table.setdefault(target, set()).update(table[src])
    return {k: frozenset(v) for k, v in table.items()}


def _owner_state_names() -> dict[int, tuple[str, ...]]:
    """owner gid → 该件 `canAffect_global` 读到的 owner 侧表名（逐条按源码表达式判定）。

    表达式里出现 `NAME`（且 NAME 不是 self/item 属性）即登记为需要注入的 owner 侧表；
    当前只有三件：`affectedDescriptors`（Acorn Ace）、`affectedBagDescriptors`
    （Bagtacular）、`currentAffectedItems`（Eat-o-matic）。
    """
    fac = _facility()
    out: dict[int, tuple[str, ...]] = {}
    for gp in fac["registry"]:
        gid = gp["gid"]
        if gid is None:
            continue
        expr = str(gp["expr"])
        names = tuple(
            n
            for n in ("affectedDescriptors", "affectedBagDescriptors", "currentAffectedItems")
            if n in expr
        )
        out[int(gid)] = names
    return out


def _facility() -> dict[str, Any]:
    global _FACILITY
    if _FACILITY is not None:
        return _FACILITY
    import star_truth as st
    import star_truth_table as stt
    from predicates import FactsTable, PredicateEvaluator, SceneMap, VanillaIndex

    index = VanillaIndex(stt.default_source())
    master = json.loads(stt.default_master().read_text(encoding="utf-8"))
    gids = {int(k) for k in master["items"]}
    facts = FactsTable(stt.default_csv(), gids)
    scenes = SceneMap(stt.default_extracted(), index)
    evaluator = PredicateEvaluator(index, facts, scenes)
    doc = json.loads(st.truth_table_path().read_text(encoding="utf-8"))
    registry = tuple(doc.get("global_predicates") or ())
    if not registry:
        raise RelGlobalError(
            "真值表缺 global_predicates 登记面（生成器 layout/star_truth_table.py）"
        )
    bodies: dict[int, Any] = {}
    rels: dict[int, str] = {}
    for gp in registry:
        gid = gp.get("gid")
        if gid is None:
            raise RelGlobalError(
                "全盘作用谓词未能对上 gid（rel=%s）——登记面与数据面不再同源" % (gp.get("rel"),)
            )
        node, err = evaluator.parse_body(str(gp["rel"]), GLOBAL_CHANNEL)
        if node is None:
            raise RelGlobalError("谓词体解析失败：%s（%s）——不猜，硬报错" % (gp["rel"], err))
        bodies[int(gid)] = node
        rels[int(gid)] = str(gp["rel"])
    _FACILITY = {
        "index": index,
        "facts": facts,
        "evaluator": evaluator,
        "registry": registry,
        "bodies": bodies,
        "rels": rels,
        "state_names": None,
        "descr_tables": {},
    }
    _FACILITY["state_names"] = _owner_state_names()
    return _FACILITY


def owner_gids() -> tuple[int, ...]:
    """定义 `canAffect_global` 的 owner gid（18 件，升序）。"""
    return tuple(sorted(_facility()["bodies"]))


def has_global(gid: int) -> bool:
    return int(gid) in _facility()["bodies"]


def descr_state(owner_gid: int) -> dict[str, dict[int, bool]]:
    """owner 侧 `_ready` 期描述符表 → `{表名: {目标 gid: True}}`（按需构造并缓存）。

    表名只在 `_owner_state_names` 登记的三个名字内；源码里读不到该表 ⇒ 硬报错。
    """
    fac = _facility()
    gid = int(owner_gid)
    cache: dict[int, dict[str, dict[int, bool]]] = fac["descr_tables"]
    if gid in cache:
        return cache[gid]
    names = fac["state_names"].get(gid, ())
    if not names:
        cache[gid] = {}
        return cache[gid]
    rel = fac["rels"][gid]
    text = (_facility_source_root(fac) / rel).read_text(encoding="utf-8")
    table = _descr_var_table(text)
    facts = fac["facts"]
    out: dict[str, dict[int, bool]] = {}
    for name in names:
        if name == "currentAffectedItems":
            continue  # 星格命中集，按盘面现算
        got = table.get(name)
        if not got:
            raise RelGlobalError(
                "owner gid=%d（%s）的 %s 在源码里读不出描述符集合——不造表，硬报错"
                % (gid, rel, name)
            )
        by_gid: dict[int, bool] = {}
        for ident in sorted(got):
            tg = facts.by_name.get(ident)
            if tg is None:
                raise RelGlobalError(
                    "描述符名 %r（owner gid=%d）不在数据面 ItemData_e.csv——登记面失配"
                    % (ident, gid)
                )
            by_gid[int(tg)] = True
        out[name] = by_gid
    cache[gid] = out
    return out


def _facility_source_root(fac: Mapping[str, Any]) -> Path:
    """vanilla 明文源根（`VanillaIndex` 的扫描根）。"""
    return Path(fac["index"].root)


# ---------------------------------------------------------------------------
# 求值
# ---------------------------------------------------------------------------
_STATIC: dict[tuple[int, int], tuple[Any, tuple[str, ...]]] = {}


def _eval(
    owner_gid: int,
    target_gid: int,
    *,
    owner_attrs: Mapping[str, Any] | None = None,
    target_attrs: Mapping[str, Any] | None = None,
) -> tuple[Any, tuple[str, ...]]:
    fac = _facility()
    from predicates import _Inst

    node = fac["bodies"][int(owner_gid)]
    own = None if owner_attrs is None else _Inst("own", int(owner_gid), dict(owner_attrs))
    tgt = None if target_attrs is None else _Inst("tgt", int(target_gid), dict(target_attrs))
    tri = fac["evaluator"].is_affected(
        int(owner_gid), int(target_gid), node, owner_inst=own, target_inst=tgt
    )
    return tri.value, tuple(tri.reasons or ())


def judge(
    owner_gid: int,
    target_gid: int,
    *,
    owner_state: Mapping[str, Any] | None = None,
    target_attrs: Mapping[str, Any] | None = None,
) -> tuple[Any, tuple[str, ...]]:
    """一位 owner × 一位目标 → `(True/False/None, 未决原因串)`。

    无注入的静态对按 `(owner, target)` 缓存；需要 owner 侧表或目标侧实例属性的对
    逐次求值（只落在 4 件 owner 上）。
    """
    key = (int(owner_gid), int(target_gid))
    if not owner_state and target_attrs is None:
        got = _STATIC.get(key)
        if got is None:
            got = _eval(key[0], key[1])
            if got[0] is not None:
                _STATIC[key] = got
        return got
    return _eval(key[0], key[1], owner_attrs=owner_state, target_attrs=target_attrs)


def primary_hits(
    board: Any, src: Any, truth: Any, *, diag: Mapping[str, Any] | None = None
) -> frozenset:
    """源件的星格主通道命中件集合（同源 `layout/rel_star.star_edges_of`）。"""
    from . import rel_star as RS

    out = set()
    for dst, ch_i, _hits in RS.star_edges_of(board, src, truth, diag=diag):
        if RS.CHANNELS[int(ch_i)] == "primary":
            out.add(dst)
    return frozenset(out)


def global_edges_of(
    board: Any,
    src: Any,
    truth: Any,
    *,
    attrs_of: Any = None,
    diag: Mapping[str, Any] | None = None,
    why: Mapping[str, Any] | None = None,
) -> list[Any]:
    """源件的全盘作用出边：`[目标位次, …]`（目标序＝规范序秩升序）。

    `attrs_of(key)` 给目标件的实例属性（判据读实例态时用；缺省 None = 静态面）。
    `why` 记未决首因（`{原因串: 条数}`）。
    """
    from predicates import TARGET

    from . import rel_star as RS

    owner_gid = int(board.gid_of(src))
    if not has_global(owner_gid):
        return []
    names = _facility()["state_names"].get(owner_gid, ())
    state_descr = descr_state(owner_gid) if names else {}
    hits = None
    if "currentAffectedItems" in names:
        hits = primary_hits(board, src, truth, diag=diag)
    out: list[Any] = []
    for dst in RS.positions(board):
        if dst == src:
            continue
        target_gid = int(board.gid_of(dst))
        state: dict[str, Any] = dict(state_descr)
        if hits is not None:
            # `Affected.Primary` = 0（`Items/Item.gd:189`）；item 身份由求值器的
            # TARGET 哨兵表达（同一遍求值只服务一位目标）。
            state["currentAffectedItems"] = {0: {TARGET: True} if dst in hits else {}}
        tattrs = None if attrs_of is None else attrs_of(dst)
        value, reasons = judge(
            owner_gid, target_gid, owner_state=state or None, target_attrs=tattrs
        )
        if value is True:
            out.append(dst)
            continue
        if value is None:
            if diag is not None:
                diag["global_undecided"] = int(diag.get("global_undecided", 0)) + 1
            if why is not None:
                head = (reasons or ("unknown",))[0]
                key = "g%d>g%d:%s" % (owner_gid, target_gid, head)
                why[key] = int(why.get(key, 0)) + 1
    out.sort(key=board.order_rank_of)
    return out


def undecided_pairs() -> tuple[tuple[int, int, str], ...]:
    """静态面缺 owner 侧运行态的（owner, target, 原因）清单（自检与报告用）。"""
    fac = _facility()
    facts = fac["facts"]
    out: list[tuple[int, int, str]] = []
    for owner_gid in owner_gids():
        state = descr_state(owner_gid)
        for target_gid in facts.gids:
            value, reasons = judge(owner_gid, int(target_gid), owner_state=state or None)
            if value is None:
                out.append((int(owner_gid), int(target_gid), (reasons or ("unknown",))[0]))
    return tuple(out)


__all__ = [
    "GLOBAL_CHANNEL",
    "GLOBAL_SCHEMA",
    "RelGlobalError",
    "descr_state",
    "global_edges_of",
    "has_global",
    "judge",
    "owner_gids",
    "primary_hits",
    "undecided_pairs",
]
