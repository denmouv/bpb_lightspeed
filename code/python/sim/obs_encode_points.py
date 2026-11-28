"""sim.obs_encode_points —— 观测编码的点级特征位（S5.1151）。

单源面：每件每效果点一行的点表（`PointRow`／`PointTable`）——`n`（盘面选择器计数，按
星格命中与真值表三值过滤现算）、`threshold`（CSV 阈值常态量）、`n − threshold`、`k`、
`base`，逐列存在位与点 id 序；缺失行按批三分类表标 `runtime`／`gap`／`no_load`／
`unresolved`，禁补零冒充。行按 token 序（已拥有物品获得序）排列，超容量件不进点表。
数据面 `825/设计-观测面-v8.md`。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from .obs_encode_l2 import L2Cache, full_cache
from .obs_encode_rows import _row_is_socketed_gem, board_entries, board_rows, entry_gid, rec_key
from .obs_encode_schema import (
    MISSING_GAP,
    MISSING_NO_LOAD,
    MISSING_NONE,
    MISSING_RUNTIME,
    MISSING_UNRESOLVED,
    OWNED_CAPACITY,
    POINT_CLASS_PATH,
    POINT_FEAT_NAMES,
    POINT_FLAG_NAMES,
    POINT_SCHEMA,
    POINT_TABLE_PATH,
    ObsEncodeError,
)

_POINT_DOC: dict[str, Any] | None = None
_THRESHOLDS: dict[int, float | None] = {}
_MECH: dict[str, Any] = {}


def _mech(name: str) -> Any:
    """`eval.mech` 的按需模块（n 求值与作用域真值表的单源）。"""
    got = _MECH.get(name)
    if got is None:
        import importlib

        got = importlib.import_module("eval.mech." + name)
        _MECH[name] = got
    return got


def point_tables() -> dict[str, Any]:
    """点表与批三分类表（`gid → 点列表`／`pid → 分类终态`／`pid 序`）。"""
    global _POINT_DOC
    if _POINT_DOC is not None:
        return _POINT_DOC
    if not os.path.isfile(POINT_TABLE_PATH):
        raise ObsEncodeError("点表不存在：%s" % POINT_TABLE_PATH)
    with open(POINT_TABLE_PATH, "r", encoding="utf-8") as handle:
        doc = json.load(handle)
    by_gid: dict[int, list] = {}
    order: list[str] = []
    for item in doc.get("items") or []:
        gid = int(item["gid"])
        pts = list(item.get("points") or [])
        by_gid[gid] = pts
        order.extend(str(p["pid"]) for p in pts)
    classes: dict[str, str] = {}
    if os.path.isfile(POINT_CLASS_PATH):
        with open(POINT_CLASS_PATH, "r", encoding="utf-8") as handle:
            cdoc = json.load(handle)
        classes = {str(r["pid"]): str(r["class_final"] or "") for r in cdoc.get("points") or []}
    _POINT_DOC = {
        "gid": {k: tuple(v) for k, v in by_gid.items()},
        "class": classes,
        "order": tuple(order),
        "index": {pid: i for i, pid in enumerate(order)},
    }
    return _POINT_DOC


def threshold_of(gid: int) -> float | None:
    """该件的阈值常态量（CSV `threshold` 列；空 ⇒ None，显式缺失）。"""
    key = int(gid)
    if key not in _THRESHOLDS:
        from layout.item_data_csv import row_by_id

        row = row_by_id(key)
        raw = str((row or {}).get("threshold") or "").strip()
        _THRESHOLDS[key] = float(raw) if raw else None
    return _THRESHOLDS[key]


@dataclass(frozen=True)
class PointRow:
    """一件的一个效果点一行（多点项按 n 项展开，`term` 为项号）。

    行归属取实例键 `key`；行在 token 面上的位置由 `PointTable.tokens` 平行给出。
    """

    key: str
    pid: str
    pid_index: int
    term: int
    face: str
    missing: str
    n: float | None = None
    threshold: float | None = None
    diff: float | None = None
    k: float | None = None
    base: float | None = None
    n_missing: str = ""

    @property
    def present(self) -> bool:
        return self.missing == MISSING_NONE

    def as_tuple(self, token: int) -> tuple:
        return (
            int(token),
            str(self.pid),
            int(self.pid_index),
            int(self.term),
            str(self.face),
            str(self.missing),
            self.n,
            self.threshold,
            self.diff,
            self.k,
            self.base,
            str(self.n_missing),
        )


@dataclass(frozen=True)
class PointTable:
    """点级特征位（逐行数值 + 逐行存在位 + 行所属 token 位次 + 点 id 序）。"""

    rows: tuple[PointRow, ...]
    tokens: tuple[int, ...]
    pid_order: tuple[str, ...]
    values: np.ndarray
    flags: np.ndarray
    ledger: Mapping[str, Any]

    @property
    def n_rows(self) -> int:
        return len(self.rows)


def _n_of_recs(recs: Mapping[str, "_Rec"], key: str, sel: Mapping[str, Any]) -> tuple:
    """该点该项的 `n`：星格命中的其它实例计数（口径同 `board_parse._affected_slots_for_cells`）。

    命中判据＝其它非背包实例的占格与该通道星格集相交；再按真值表三值过滤
    （`T` 收、`F` 丢、其余不可判 ⇒ 返回 `None` 与原因码，禁猜），类型过滤与按名去重
    与 `count_marginal.n_of_graph` 同口径。
    """
    face_name = str(sel.get("face") or "primary")
    if face_name == "board_scalar":
        return None, "board_scalar"
    rec = recs.get(str(key))
    if rec is None:
        return None, "item_absent"
    cells = frozenset()
    for ch, star_cells in rec.stars:
        if str(ch) == face_name:
            cells = frozenset(star_cells)
            break
    if not cells:
        return 0.0, ""
    scopes = _mech("scope_profiles")
    wanted_type = sel.get("type")
    distinct = bool(sel.get("distinct"))
    seen: set = set()
    n = 0
    for other in recs.values():
        if other.key == str(key) or other.is_bag:
            continue
        occ = other.active_cells
        if not occ or not (occ & cells):
            continue
        char = str(scopes.affect_char(int(rec.gid), face_name, int(other.gid)))
        if char == "T":
            pass
        elif char == "F":
            continue
        else:
            return None, "affect_undetermined"
        if wanted_type is not None:
            from layout.item_data_csv import row_by_id

            row = row_by_id(int(other.gid))
            words = [w.strip() for w in str((row or {}).get("type") or "").split(",") if w.strip()]
            words += [
                w.strip()
                for w in str((row or {}).get("extraTypes") or "").split(",")
                if w.strip() and w.strip() not in words
            ]
            if str(wanted_type) not in words:
                continue
        if distinct:
            if other.gid in seen:
                continue
            seen.add(other.gid)
        n += 1
    return float(n), ""


def point_rows_of(
    cache: "L2Cache", key: str, *, gid: int | None = None
) -> tuple[PointRow, ...]:
    """一件的效果点行（增量与全量共用同一实现；`n` 由缓存记录现算）。"""
    tables = point_tables()
    by_gid = tables["gid"]
    classes = tables["class"]
    index = tables["index"]
    rec = cache.rec_of(key)
    if rec is None:
        return ()
    owner_gid = int(rec.gid if gid is None else gid)
    pts = by_gid.get(owner_gid, ())
    if not pts:
        return ()
    thr = threshold_of(owner_gid)
    out: list[PointRow] = []
    for p in pts:
        pid = str(p.get("pid"))
        pay = p.get("payload") or {}
        ar = pay.get("amount_resolution") or {}
        status = str(ar.get("status") or "")
        cls = str(classes.get(pid) or "")
        if status == "resolved":
            missing = MISSING_NONE
        elif cls in (MISSING_RUNTIME, MISSING_GAP):
            missing = cls
        elif status == "no_load":
            missing = MISSING_NO_LOAD
        else:
            missing = MISSING_UNRESOLVED
        if missing:
            out.append(
                PointRow(
                    key=key,
                    pid=pid,
                    pid_index=int(index[pid]),
                    term=-1,
                    face="",
                    missing=missing,
                    threshold=thr,
                    n_missing=missing,
                )
            )
            continue
        decomp = ar.get("decomp") or {}
        terms = list(decomp.get("terms") or ())
        base = decomp.get("base")
        if base is None:
            value = ar.get("value")
            base = None if value is None else float(value)
        if not terms:
            out.append(
                PointRow(
                    key=key,
                    pid=pid,
                    pid_index=int(index[pid]),
                    term=-1,
                    face="",
                    missing=MISSING_NONE,
                    threshold=thr,
                    base=(float(base) if base is not None else None),
                    n_missing="no_scope_term",
                )
            )
            continue
        for t_i, term in enumerate(terms):
            sel = term.get("n") or {}
            n_val, n_missing = _n_of_recs(cache.recs, key, sel)
            k = term.get("k")
            diff = None if (n_val is None or thr is None) else float(n_val - thr)
            out.append(
                PointRow(
                    key=key,
                    pid=pid,
                    pid_index=int(index[pid]),
                    term=int(t_i),
                    face=str(sel.get("face") or ""),
                    missing=MISSING_NONE,
                    n=n_val,
                    threshold=thr,
                    diff=diff,
                    k=(float(k) if k is not None else None),
                    base=(float(base) if base is not None else None),
                    n_missing=n_missing,
                )
            )
    return tuple(out)


def point_arrays(rows: Sequence[PointRow]) -> tuple[np.ndarray, np.ndarray]:
    """点行 → （数值阵, 存在位阵）。"""
    values = np.zeros((len(rows), len(POINT_FEAT_NAMES)), dtype=np.float32)
    flags = np.zeros((len(rows), len(POINT_FLAG_NAMES)), dtype=np.int8)
    for i, r in enumerate(rows):
        pairs = (
            ("n", "n", r.n),
            ("threshold", "threshold", r.threshold),
            ("diff", "n_minus_threshold", r.diff),
            ("k", "k", r.k),
            ("base", "base", r.base),
        )
        flags[i, 0] = 1 if r.present else 0
        for flag_name, col_name, val in pairs:
            if val is not None:
                values[i, POINT_FEAT_NAMES.index(col_name)] = float(val)
                flags[i, POINT_FLAG_NAMES.index(flag_name)] = 1
    return values, flags


def point_table(raw: Mapping[str, Any], *, cache: "L2Cache | None" = None) -> PointTable:
    """raw obs 盘面 → 点级特征位（每件每效果点一行；缺失走显式缺失位）。

    行按 token 序（已拥有物品段的获得序）排列，`tokens` 给行所属 token 位次；超容量件
    既不进 token 也不进点表（与 token 段、位图件轴同一截断口径）。
    """
    from . import lineup_std as LS

    tables = point_tables()
    held = {
        int(e.instance_id): i
        for i, e in enumerate(LS.owned_entries(raw)[: int(OWNED_CAPACITY)])
    }
    entries = board_entries(raw)
    all_rows = board_rows(raw)
    if len(entries) != len(all_rows):
        raise ObsEncodeError(
            "盘面条目 %d 条 ≠ 几何行 %d 行（口径须逐条对齐）" % (len(entries), len(all_rows))
        )
    if cache is None:
        cache = full_cache(raw)
    rows: list[PointRow] = []
    row_tokens: list[int] = []
    by_missing: dict[str, int] = {}
    n_items = 0
    for entry in entries:
        if _row_is_socketed_gem(entry):
            continue
        key = rec_key(entry)
        tok_i = held.get(int(entry.get("instance_id", 0) or 0))
        if tok_i is None:
            continue
        gid = entry_gid(entry)
        if not tables["gid"].get(int(gid)):
            continue
        n_items += 1
        for row in point_rows_of(cache, key, gid=int(gid)):
            rows.append(row)
            row_tokens.append(int(tok_i))
            by_missing[row.missing or MISSING_NONE] = (
                by_missing.get(row.missing or MISSING_NONE, 0) + 1
            )
    values, flags = point_arrays(rows)
    ledger = {
        "schema": POINT_SCHEMA,
        "feat_names": POINT_FEAT_NAMES,
        "flag_names": POINT_FLAG_NAMES,
        "n_rows": len(rows),
        "n_items_with_points": n_items,
        "by_missing": by_missing,
        "n_pids": len(tables["order"]),
        "point_table": POINT_TABLE_PATH,
        "class_table": POINT_CLASS_PATH,
    }
    return PointTable(
        rows=tuple(rows),
        tokens=tuple(row_tokens),
        pid_order=tuple(tables["order"]),
        values=values,
        flags=flags,
        ledger=ledger,
    )
