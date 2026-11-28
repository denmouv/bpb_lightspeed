#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""socket_cells.py — GemSocket 插槽静态面加载器（S5.547 L3/L4）。

数据：`layout/socket_cells.json`（extract_socket_cells.py 生成；git 跟踪）。
语义（坐标与形状口径 §二/§六 同系）：
  - `cells(gid)`：宿主 gid → 插槽格 rot0 相对坐标列表（(r,c)，相对宿主
    shape bbox 左上；插槽序 = tscn GemSocket* 节点序 = 镶嵌 socket_index）；
  - `count(gid)`：插槽数（`Items/Item.gd:309` sockets.size() 同源；vanilla
    `Sheets/ItemBook.gd:965-977` numSockets）；
  - 未登记 gid → 空表（无插槽物品不入库；非「未记录」——数据面覆盖由
    `coverage()` 报告，词表外物品天然 0 插槽）；
  - 插槽格允许重合（插槽不占棋盘格；宝石为宿主子级，`Items/Item.gd:3045`
    落格 = 含 socket 点的格）。

依赖：无（纯 JSON 加载；不引 sim/layout 其它模块）。
"""
from __future__ import annotations

import json
from pathlib import Path

SCHEMA = "socket-cells-v1"
PATH = Path(__file__).resolve().parent / "socket_cells.json"
_BUILT_BY = "extract_socket_cells.py"

_DOC: dict | None = None
_CELLS: dict[int, tuple[tuple[int, int], ...]] = {}


def _load() -> dict:
    global _DOC
    if _DOC is None:
        with open(PATH, encoding="utf-8") as f:
            doc = json.load(f)
        if doc.get("schema") != SCHEMA:
            raise ValueError(
                "socket_cells: schema %r ≠ %r（不静默）"
                % (doc.get("schema"), SCHEMA))
        _DOC = doc
    return _DOC


def has_entry(gid: int) -> bool:
    """gid 是否在静态面登记（有插槽的物品才入库）。"""
    return str(int(gid)) in _load()["items"]


def cells(gid: int) -> tuple[tuple[int, int], ...]:
    """插槽格列表（(r,c)，rot0 相对 shape bbox 左上；无插槽 → ()）。"""
    key = int(gid)
    got = _CELLS.get(key)
    if got is None:
        entry = _load()["items"].get(str(key))
        got = (tuple((int(r), int(c)) for r, c in entry["socket_cells"])
               if entry is not None else ())
        _CELLS[key] = got
    return got


def count(gid: int) -> int:
    """插槽数（= len(cells(gid))；无插槽 → 0）。"""
    return len(cells(gid))


def source_of(gid: int) -> str | None:
    """静态来源 tscn 相对路径（未登记 → None）。"""
    entry = _load()["items"].get(str(int(gid)))
    return None if entry is None else str(entry["src"])


def coverage() -> dict:
    """数据面覆盖摘要（counts + built_by/source 指针）。"""
    doc = _load()
    return {"counts": dict(doc["counts"]), "built_by": doc["built_by"],
            "source": doc["source"], "cell_px": doc["cell_px"],
            "fallback_body": list(doc.get("fallback_body") or ()),
            "missing_scenes": list(doc.get("missing_scenes") or ())}


__all__ = ["SCHEMA", "PATH", "has_entry", "cells", "count", "source_of",
           "coverage"]
