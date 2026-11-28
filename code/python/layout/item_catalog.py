# -*- coding: utf-8 -*-
"""S5.540：物品 catalog 中立装载面（数据加载，非评分）。

`score_v1.load_catalog` 为 S5.531 §三·D 白名单项（机制/数据面，非手写评分）——
本模块把它收拢为 v2 训练栈的唯一数据入口，供 env / eval / layout v2 消费，
避免各调用面直接 import v1 模块（S5.531 §3.5 数据加载残留清理）。

口径：`item_catalog.json`（518 条；几何读 item_master 权威值）→ `{gid: Item}`，
同 path 缓存复用（单例）；schema 不符硬报错（不静默回落）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import score_v1 as sv  # noqa: E402  # S5.531 白名单：数据装载（非评分函数）


def load_catalog(path: Path | None = None) -> dict:
    """{gid: Item}（几何=M3 item_master 权威；同 path 缓存）。"""
    return sv.load_catalog(path)


def item_of(gid: int, path: Path | None = None):
    """单件装载（缺失硬报错——不静默返回 None）。"""
    cat = load_catalog(path)
    it = cat.get(int(gid))
    if it is None:
        raise KeyError("gid=%d 不在 item_catalog（不静默）" % int(gid))
    return it


def items_of(gids, path: Path | None = None) -> list:
    """批量装载（保序；缺失逐条硬报错）。"""
    cat = load_catalog(path)
    out = []
    for g in gids:
        it = cat.get(int(g))
        if it is None:
            raise KeyError("gid=%d 不在 item_catalog（不静默）" % int(g))
        out.append(it)
    return out


__all__ = ["load_catalog", "item_of", "items_of"]
