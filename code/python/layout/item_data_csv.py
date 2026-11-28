#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""item_data_csv.py — 官方 ItemData_e.csv（descriptor 数据面）权威加载器

数据：data/catalogs/ItemData_e.csv（git 跟踪；明文官方 CSV，46 列 × 519 行
id 0..518；由 825/work/decrypt/decrypt_itemdata.py 从游戏 pck 解密而来——
游戏内同名文件为 GDEC 加密容器（sheetKey+混淆还原），本副本为解密明文）。

语义（权威口径，L1；消费链源码 ItemBook.gd _ready 段落 + ItemDescriptor.gd）：
  - 行 = ItemDescriptor 完整字段面：CSV 表头 46 列 = descriptor 属性全集，
    是效果/配方/价格等「descriptor 数据面」的唯一权威源（item_master 只覆盖
    几何面 = 棋盘消费；本文件为数据面主源，几何消费不要用本文件）。
  - name 列 = item.identifier（游戏内部唯一键：items 字典键/场景路径/配方
    引用），518 行全唯一；descriptor.getName() 直接返回它——运行时实测
    （S5.131/134 dev 注入）确认 = 运行时名。audit/item_master 的 name 是
    外显/显示名层（101 处与 identifier 不同），引用游戏内部键必须用本列。
  - 枚举词表：type=Item.Type 键（Melee Weapon/Ranged Weapon 为特判显示词，
    ItemBook 拆成 Weapon+Melee/Weapon+Ranged）；rarity/tags/gain/use/remove/
    material/physics/animation/textEffect/class_override 值 = Item.gd/
    ItemToolTip.gd 枚举键（demo 列特殊：空=Demo、no=Full、nooo=Unreleased）。
  - p1-p10：每格 `数值:效果名` 或纯数值（位置参数）。**空 cell 补 (0.0, None)
    占位**——vanilla ItemBook.gd:855-874 对 NUM_PARAMS=10 列逐列 push_back
    （空列 getFloat(col,line,0)=0），故数组下标 == getP(index)（0-based，
    getP1=getP(0)）；空列不占位会使后续元素前移 → getP(n) 错位（坑 S5177B-1）。
    单元格可含逗号=同一列塞多个命名参数（全表 11 cell，逐项 push → 数组可
    >10 项）。带名参数 → descriptor.namedParams + params 双注册；纯数值只进
    params（位置语义由消费方上下文决定）。
  - recipes：`A>Fused` 单成分 / `A+B>C` 多成分 / 逗号分隔多配方 / 成分尾
    `*` = catalyst（催化剂不消耗）；成分名=identifier 键或 Item.Type 键
    （类型成分全表仅 Fire×3）；挂载行物品 = Recipe.baseItem（配方参与者）。
  - chance/chance2/shopChance：纯数值或 `X:tag` 变体（crit/cleanse/stun…
    全表 48/18/10 cell 带 tag；X 为百分比值）。
  - id 518 Time Pendant：demo=no → ReleaseState.Full（1.1.9 起发布态可获取）；
    item_master 自 S5.344 起含 518 几何（1×1 + 下侧星格）；本文件为
    全集 519 行的权威落点。

本模块不接线业务代码（无消费方——S5.144 sim 包将自读本文件或其直接解析）。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

COLUMNS = (
    "name", "id", "rarity", "type", "extraTypes", "shop", "price", "staminaCost",
    "minDam", "maxDam", "cd", "accuracy", "chance", "chance2", "shopChance",
    "block", "p1", "p2", "p3", "p4", "p5", "material", "canActivate",
    "recipes", "gateItem", "tags", "gain", "use", "remove", "threshold",
    "weight", "p6", "p7", "p8", "p9", "p10", "appropriated", "demo",
    "earliestRound", "latestRound", "requires", "version", "animation",
    "physics", "textEffect", "class_override",
)
EXPECT_ROWS = 519          # id 0..518（含 id 0 Stone + 518 Time Pendant）
PARAM_COLS = tuple("p%d" % i for i in range(1, 11))


def _repo_root(start: Path | None = None) -> Path:
    d = (start or Path(__file__).resolve().parent)
    while d and not (d / ".git").exists():
        nxt = d.parent
        if nxt == d:
            # 无 .git（源码包解压）时按本树层级回退：layout/ → python/ → code/ → 仓库根
            return Path(__file__).resolve().parents[3]
        d = nxt
    return d


CSV_PATH = _repo_root() / "data" / "catalogs" / "ItemData_e.csv"
NAME_MAP_PATH = _repo_root() / "data" / "catalogs" / "item_name_map.json"
NAME_MAP_SCHEMA = "item-name-map-v2"     # gen_item_name_map.py 产物（display 诊断面）

_ROWS: list[dict[str, str]] | None = None
_BY_ID: dict[int, dict[str, str]] | None = None
_BY_NAME: dict[str, dict[str, str]] | None = None   # S5.263：name→row 索引（热查询 O(1)）
_DISPLAY: dict[str, tuple[int, str]] | None = None  # S5.316：display 名→(gid, identifier) 诊断面


class NamingLayerError(ValueError):
    """命名两层误用（S5.316）：把 display 名（外显显示名层）当运行时键使用。
    display 名不可作键——gid→identifier 用 identifier_of(gid)（或
    row_by_id(gid)["name"]），名→行用 row_by_name(identifier)。"""


def _display_index() -> dict[str, tuple[int, str]]:
    """display 名 → (gid, identifier)（惰性单例，诊断专用）。
    item_name_map.json 缺失/旧 schema → 硬报错（不静默回落：无诊断面时
    无法区分「误用 display 名」与「真未知名」，静默返回 None 会掩盖误用）。"""
    global _DISPLAY
    if _DISPLAY is None:
        if not NAME_MAP_PATH.exists():
            raise ValueError(
                "item_name_map.json 缺失（%s）——display 名诊断面不可用；"
                "重跑 layout/gen_item_name_map.py" % NAME_MAP_PATH)
        with open(NAME_MAP_PATH, encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or doc.get("schema") != NAME_MAP_SCHEMA:
            raise ValueError(
                "item_name_map.json 必须为 %s（%s）；旧 schema 已作废——"
                "重跑 layout/gen_item_name_map.py" % (NAME_MAP_SCHEMA, NAME_MAP_PATH))
        items = doc["items"]
        idx: dict[str, tuple[int, str]] = {}
        for disp, gid in doc["by_display"].items():
            idx[disp] = (int(gid), str(items[str(int(gid))]["identifier"]))
        _DISPLAY = idx
    return _DISPLAY


def _load() -> list[dict[str, str]]:
    """懒加载（进程内单例）；结构断言：46 列 / 519 行 / id 集合==0..518 全唯一 /
    name 列 519 全唯一。注意：文件行序 = 游戏 items 字典哈希序（非 id 升序，
    官方导出如此），查询一律走 id/name 索引，禁用行下标。

    S5.263：同时建 id→row / name→row 两个索引（原 row_by_name 每次 519 行
    线性扫描；sim/obs、run_engine.gid_of 等热路径每 obs 逐件调用）。"""
    global _ROWS, _BY_ID, _BY_NAME
    if _ROWS is None:
        with open(CSV_PATH, encoding="utf-8", newline="") as f:
            rows_ = list(csv.DictReader(f))
        if list(rows_[0].keys()) != list(COLUMNS):  # pragma: no cover
            # DictReader 键集=表头；表头顺序/集合变更 → 硬报错（权威文件版本检查）
            raise ValueError("ItemData_e.csv 表头与权威 46 列不符: %r" % (list(rows_[0].keys()),))
        ids = [int(r["id"]) for r in rows_]
        assert len(rows_) == EXPECT_ROWS, f"行数 {len(rows_)} != {EXPECT_ROWS}"
        assert sorted(ids) == list(range(EXPECT_ROWS)), "id 集合必须==0..518（行序非升序）"
        names = [r["name"] for r in rows_]
        assert len(set(names)) == EXPECT_ROWS, "name 列必须全唯一（identifier 键面）"
        _ROWS = rows_
        _BY_ID = {int(r["id"]): r for r in rows_}
        _BY_NAME = {r["name"]: r for r in rows_}
    return _ROWS


def rows() -> list[dict[str, str]]:
    """全部 519 行（dict，列名键）——文件行序（=游戏字典哈希序，非 id 序）。"""
    return _load()


def row_by_id(gid: int) -> dict[str, str] | None:
    """按 id（0..518）取行（主键索引）；不存在 → None。"""
    _load()
    return _BY_ID.get(gid)


def identifier_of(gid: int) -> str:
    """gid → identifier（=CSV name 列，运行时唯一键）；无行（非 0..518）→ ValueError。

    S5.316：这是 gid→identifier 的唯一权威口径（不要用 item_master 的
    name(gid)——那是 display 名层）。"""
    row = row_by_id(gid)
    if row is None:
        raise ValueError(
            "gid %r 无 ItemData_e.csv 行（id 0..518）；gid→identifier 用 "
            "layout.item_data_csv.identifier_of(gid)" % (gid,))
    return row["name"]


def row_by_name(identifier: str) -> dict[str, str] | None:
    """按 name（=identifier 键）取行（主键索引，S5.263 起 O(1)）；不存在 → None。

    S5.316：命中失败时查 display 名诊断面（item_name_map.json by_display）——
    传入 display 名（外显显示名层）→ **NamingLayerError 硬报错**（display 名
    不可作键）；真未知名 → None（调用方语义不变）。"""
    _load()
    row = _BY_NAME.get(identifier)
    if row is not None:
        return row
    hit = _display_index().get(identifier)
    if hit is not None:
        gid, ident = hit
        raise NamingLayerError(
            "display 名不可作键：%r 是 gid %d 的外显显示名，运行时 identifier=%r；"
            "gid→identifier 用 layout.item_data_csv.identifier_of(gid)"
            "（或 row_by_id(gid)[\"name\"]），名→行用 row_by_name(identifier)"
            % (identifier, gid, ident))
    return None


def header() -> tuple[str, ...]:
    return COLUMNS


def count() -> int:
    return EXPECT_ROWS


# ---------------------------------------------------------------------------
# p1-p10 效果参数解析（与 ItemBook.gd 消费链同语义）
# ---------------------------------------------------------------------------
def parse_params(row: dict[str, str]) -> list[tuple[float, str | None]]:
    """p1-p10 全格解析 → [(value, effect_name|None), ...]（按列序 p1→p10；
    vanilla 定长位置语义，ItemBook.gd:855-874）。
    - 每列固定贡献 ≥1 项：**空 cell → (0.0, None) 占位**（vanilla 空列
      getFloat(col,line,0)=0 且必 push_back）→ 无逗号行恒 10 项，下标 ==
      getP(index)（0-based，getP1=getP(0)…getP10=getP(9)）
    - `4:poison,3:cold`（单元格含逗号）→ 拆多参数逐项 push（该列贡献 N 项，
      数组可 >10 项——与 vanilla 同）
    - `50`（纯数值）→ (50.0, None)：位置参数，只进 params 数组
    - `1:cdadvance` → (1.0, "cdadvance")：namedParams + params 双注册
    （带名参数与纯数值按出现顺序都进 params——descriptor.params 数组语义）"""
    out: list[tuple[float, str | None]] = []
    for c in PARAM_COLS:
        cell = row.get(c, "").strip()
        if not cell:
            out.append((0.0, None))
            continue
        for sub in cell.split(","):
            sub = sub.strip()
            if not sub:
                continue
            if ":" in sub:
                val, name = sub.split(":", 1)
                out.append((float(val), name))
            else:
                out.append((float(sub), None))
    return out


def parse_recipes(row: dict[str, str]) -> list[dict]:
    """recipes 列解析 → [{ingredients: [名...], catalyst: [bool...], fused: 名}]
    与 Recipe.gd fromString 同语义：`A>Fused`/`A+B>C`；成分尾 `*` = catalyst；
    成分名可为 identifier 或 Item.Type 键（类型成分——全表仅 Fire）。"""
    out = []
    raw = row.get("recipes", "").strip()
    if not raw:
        return out
    for formula in raw.split(","):
        formula = formula.strip()
        if not formula:
            continue
        lhs, _, rhs = formula.partition(">")
        ings = []
        cats = []
        for ing in lhs.split("+"):
            ing = ing.strip()
            cats.append(ing.endswith("*"))
            ings.append(ing.rstrip("*"))
        out.append({"ingredients": ings, "catalyst": cats, "fused": rhs.strip()})
    return out


def parse_gain_use_remove(row: dict[str, str]) -> dict[str, list[str]]:
    """gain/use/remove 列 → 各列词列表（Item.Stack 枚举键，逗号分隔）。"""
    return {k: [t.strip() for t in row.get(k, "").split(",") if t.strip()]
            for k in ("gain", "use", "remove")}


if __name__ == "__main__":  # 自检（回归门）：结构断言 + 锚点抽查
    rs = rows()
    checks = [
        ("519 行", len(rs) == 519),
        ("id 集合==0..518", sorted(int(r["id"]) for r in rs) == list(range(519))),
        ("name 唯一", len({r["name"] for r in rs}) == 519),
        ("row_by_id(518)=Time Pendant",
         row_by_id(518)["name"] == "Time Pendant" and row_by_id(518)["rarity"] == "Unique"),
        ("row_by_id(0)=Stone", row_by_id(0)["name"] == "Stone"),
        ("recipe 锚点(Pan 4 配方)", len(parse_recipes(row_by_id(2))) == 4),
        ("recipe catalyst(Hammer*>Coins)", parse_recipes(row_by_id(9))[1]["catalyst"] == [True]),
        ("Fire 类型成分", parse_recipes(row_by_id(191))[0]["ingredients"] == ["Fire"]),
        ("param 位置参数(Pan p1=1+9 占位)",
         parse_params(row_by_id(2)) == [(1.0, None)] + [(0.0, None)] * 9),
        ("param 命名(Whetstone p1=1:dam)", parse_params(row_by_id(10))[0][1] == "dam"),
        ("param 空列占位(Wooden Sword 恒 10 项)",
         parse_params(row_by_id(1)) == [(0.0, None)] * 10),
    ]
    for name, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + name)
    # S5.316：两层诊断锚点（identifier_of 往返 / display 名硬报错）
    assert identifier_of(156) == "Skull" and row_by_id(156)["name"] == "Skull"
    try:
        row_by_name("Tim")           # gid 156 的 display 名
        raise AssertionError("display 名未硬报错")
    except NamingLayerError as exc:
        assert "Skull" in str(exc)
    print("anchors: %d/%d PASS" % (sum(ok for _, ok in checks), len(checks)))
    raise SystemExit(0 if all(ok for _, ok in checks) else 1)
