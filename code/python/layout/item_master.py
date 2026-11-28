#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""item_master.py — 权威物品信息库加载器 + 查询 API（S5.133 M1，方案 §三）

数据：data/catalogs/item_master.json（git 跟踪；build_item_master.py 生成）
语义（权威口径，L1）：
  - shape(gid)：rot0 实体矩阵 0/1（override 优先；无 override → catalog/audit
    实体 bbox 归一），bbox 左上=(0,0)，与游戏 _item_collision_cells min-归一化一致
  - stars(gid)：星格坐标（相对 shape bbox 左上平移，可越界=悬空合法；
    消费方定语义——星在实体矩阵外/实体格上均保留坐标）
  - stars_secondary(gid)/stars_tertiary(gid)：次级/三级受影响星格
    （tscn CollisionMap tile6=AffectedSecondary / tile10=AffectedTertiary，
    相对 shape bbox 左上同口径；S5.207）
  - stars_extension(gid)：受影扩展格（tscn CollisionMap tile8=
    AffectedExtension，同口径；S5.222）——默认休眠，Acorn Ace 在场时由
    board_parse 并入主星区
  - shape_with_stars(gid)：shape + 星合并视图（星落在 shape 内非实体格 → 标 2；
    override 合并语义，M2 切换保形状值字节不变）
  - name(gid)：权威名（默认 audit；不一致案例记 name_notes 不替换权威名）
  - coverage()：生成器断言落盘（覆盖/缺口一表可视）

形状值字节不变=只搬不换：本模块不接线业务代码（M2 由下游任务切换调用方）。
"""
from __future__ import annotations

import json
from pathlib import Path

SCHEMA = "item-master-v1"
STAR_VALUES = (2,)            # 主星（Primary/affected）通道编码（f9 值 2 ↔ tscn
                              # CollisionMap tile4=Affected）；值 3/4/5 是另三条星格通道，
                              # 各走 stars_secondary/stars_tertiary/LIGHTNING_CELLS——
                              # 禁并成一个星集合（L1 坐标与形状口径 §六 第 1 条，S5.724）
_ENTITY_VALUES = (1,)          # 实体格（shape 矩阵权威口径；星格通道 2/3/4/5 皆非实体）


def _repo_root(start: Path | None = None) -> Path:
    d = (start or Path(__file__).resolve().parent)
    while d and not (d / ".git").exists():
        nxt = d.parent
        if nxt == d:
            # 无 .git（源码包解压）时按本树层级回退：layout/ → python/ → code/ → 仓库根
            return Path(__file__).resolve().parents[3]
        d = nxt
    return d


MASTER_PATH = _repo_root() / "data" / "catalogs" / "item_master.json"

_MASTER: dict | None = None
# S5.263：按 gid 缓存静态几何查询（纯函数；消费方只读）。shape 12 局 14.5 万次
# 调用（run_engine.occ_of/board_parse 逐摆放），原实现每次从 JSON 重建嵌套元组。
_SHAPE_CACHE: dict[int, tuple[tuple[int, ...], ...]] = {}
_STARS_CACHE: dict[int, tuple[tuple[int, int], ...]] = {}


def _load() -> dict:
    """懒加载权威库（进程内单例）。"""
    global _MASTER
    if _MASTER is None:
        with open(MASTER_PATH, encoding="utf-8") as f:
            _MASTER = json.load(f)
    return _MASTER


def _item(gid: int) -> dict:
    it = _load()["items"].get(str(gid))
    if it is None:
        raise KeyError(f"item_master: gid {gid} 不存在（有效 0..518，0=Stone 视觉条目）")
    return it


# ---------------------------------------------------------------------------
# 查询 API（返回权威值；坐标语义见模块 docstring）
# ---------------------------------------------------------------------------
def shape(gid: int) -> tuple[tuple[int, ...], ...]:
    """rot0 实体矩阵 0/1（bbox 归一，左上=(0,0)）。

    S5.263：按 gid 缓存（纯函数，返回不可变嵌套元组；缓存值不得就地改写——
    消费方（score_v1/board_parse/run_engine.occ_of）只读）。"""
    got = _SHAPE_CACHE.get(gid)
    if got is None:
        got = tuple(tuple(int(v) for v in row) for row in _item(gid)["shape"])
        _SHAPE_CACHE[gid] = got
    return got


def stars(gid: int) -> tuple[tuple[int, int], ...]:
    """主星格坐标列表（相对 shape bbox 左上平移，可含越界悬空坐标）。

    S5.263：按 gid 缓存（同 shape）。"""
    got = _STARS_CACHE.get(gid)
    if got is None:
        got = tuple((int(r), int(c)) for r, c in _item(gid)["stars"])
        _STARS_CACHE[gid] = got
    return got


def stars_secondary(gid: int) -> tuple[tuple[int, int], ...]:
    """次级星格（Affected.Secondary，tscn tile6）坐标，同 stars 口径。

    无该字段的旧库文件 → 空（向后兼容）；缺数据不等于无星，但本库自
    S5.207 起由 build_item_master.py 恒写入该字段。
    """
    return tuple((int(r), int(c))
                 for r, c in _item(gid).get("stars_secondary") or ())


def stars_tertiary(gid: int) -> tuple[tuple[int, int], ...]:
    """三级星格（Affected.Tertiary，tscn tile10）坐标，同 stars 口径。"""
    return tuple((int(r), int(c))
                 for r, c in _item(gid).get("stars_tertiary") or ())


def stars_extension(gid: int) -> tuple[tuple[int, int], ...]:
    """受影扩展格（AffectedExtension，tscn tile8）坐标，同 stars 口径。

    默认休眠（Item.gd:590-592 从 collisionMap 移除）；物品钩子
    activateExtendedAffectedCells（Item.gd:1285-1288）激活后并入主星区
    （Acorn/Magic/Holy/Vampiric Collar × Acorn Ace 在场；board_parse 注入）。
    无该字段的旧库文件/无扩展物品 → 空。
    """
    return tuple((int(r), int(c))
                 for r, c in _item(gid).get("stars_extension") or ())


def shape_with_stars(gid: int) -> tuple[tuple[int, ...], ...]:
    """shape + 星合并视图：星落在 shape 界内且非实体格 → 标 2（实体格/界外不标）。
    override 合并语义（S5.87 修复口径）；权威值仍以
    shape()/stars() 分离存储为准。"""
    it = _item(gid)
    g = [[int(v) for v in row] for row in it["shape"]]
    h = len(g)
    w = len(g[0]) if g else 0
    for r, c in it["stars"]:
        if 0 <= r < h and 0 <= c < w and g[r][c] == 0:
            g[r][c] = 2
    return tuple(tuple(row) for row in g)


def name(gid: int) -> str:
    """权威名（audit 具名；mapping 缺失名已容忍为 null，不影响权威名）。"""
    return _item(gid)["name"]


def entry(gid: int) -> dict:
    """原始条目（完整信息面：names/name_notes/shape_src/shape_evidence/type/rarity）。"""
    return _item(gid)


def coverage() -> dict:
    """覆盖断言落盘（catalog_rows/game_items/with_override/.../gap_gids）。"""
    return _load()["coverage"]


def schema_version() -> str:
    return _load()["schema"]
