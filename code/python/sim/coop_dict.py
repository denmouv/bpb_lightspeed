# -*- coding: utf-8 -*-
"""sim.coop_dict —— S5.384 配合词典（设计侧枚举：假设源 / 方向指引 / 验证环）。

定位（用户 2026-09-17）：**设计侧枚举只作假设源与方向指引；结论一律以实测
（φ_e）为准**。本模块不改运行语义，只产出「预期配合关系清单」与四象限对账。

数据源（全部为只读输入）
------------------------
1. `data/catalogs/ItemData_e.csv`（46 列；**id 列键控**，行序非 id 序）——
   recipes / type+extraTypes / tags / gain·use·remove / p1..p10 参数名。
2. `data/catalogs/star_truth_table.json`（S5.318 转译）——受影响真值表：
   295 owner × 4 通道 × 519 target 三值 T/F/U；每通道带 canAffect 定义
   （`def.rel`+`def.line`）与谓词源码 `expr`。
3. vanilla 源树（`BPB_VANILLA_SRC`；worktree 内必须显式给）——物品脚本扫描
   （`getAffectedItems()` / `getNumAffectedItems()` 使用痕迹；供「受影响强度」
   注解与涌现候选的间接链分析）。

关系类型（relation_type）
-------------------------
craft_ingredient / craft_base / craft_cauldron / craft_type_ingredient
    合成配方（材料→产物）。CSV recipes 列 `A+B*+C>Fused`（A=料、base=行物品、
    `*`=催化剂）→ 逐料展开 + 行物品自身作料展开（base 角色）；Potion+Cauldron
    动态配方（addCauldronRecipes 语义）单列。类型成分（Item.Type 键，全表仅
    Fire×3）src_gid=-1 + src_type 字段。
affect_<channel>（primary/secondary/tertiary/lightning）
    受影响真值表 T 位（可影响 + 会命中）。`kind` 字段＝真值表分类：
    selective（谓词显式枚举/条件明确）/ partial_runtime（谓词依赖运行态，
    该 T 集为默认面求值）/ always_true（基类无覆写，纯几何）。U 位单列为
    confidence_label="unresolved"（不得当作「无配合」，S5.378 口径）。
resource_gain_use / resource_gain_threshold
    同资源链假设：src `gain` 含资源 R，dst `use` 含 R（消费）或 dst 参数
    名 = R+"t"（阈值，如 heatt/manat）。**方向未证**（gain 的受益方可能为
    自身）——纯假设，须实测。
theme_pair
    机械主题同族（symmetric=true，只存 i<j 一条）：火/冰/吸血/近战/远程/
    效果/乐器/宠物/食物/毒/武器/神圣/黑暗。类别主题（魔法/自然/饰品…）只入
    themes.jsonl 注解，不展开成对（非机制面）。

物品级注解（themes.jsonl）
--------------------------
gid → themes / category_types / resources{gains,uses,thresholds} / keywords
（crit / resistance / cooldown_speed / buff_word 等，来源=CSV 列 token）/
source{file, uses_affected_items, scales_with_affected} / stars{cells_n 各通道}。

输出
----
  design_pairs.jsonl   关系行（src_gid, dst_gid, relation_type, evidence,
                       confidence, synergy, …——见模块尾 `_row_*` 构造）
  themes.jsonl         物品级注解（含来源出处）
  summary.json         计数/覆盖率统计

复现
----
  cd <worktree>/825/code/python
  set BPB_VANILLA_SRC=D:/denmouv/backpack/825/work/decrypted_src_vanilla_1.1.9b
  python -m sim.coop_dict build --out <runtime>/coop_dict
  python -m sim.coop_dict quadrant --dir <runtime>/coop_dict \
      --measured <s5378>/runtime/p1/p1_summary_fix.json --out <runtime>/coop_dict
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

_PY = Path(__file__).resolve().parent          # sim/
_CODE = _PY.parent                             # code/python
for _p in (str(_CODE), str(_CODE / "layout")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from layout.item_data_csv import (  # noqa: E402
    identifier_of, parse_params, parse_recipes, row_by_id, rows as csv_rows,
)

GID_MAX = 518
CHANNELS = ("primary", "secondary", "tertiary", "lightning")
TRUTH_SCHEMA = "s5384.coop-dict.v1"

# Item.Type 枚举键（Recipe 类型成分；与 sim/crafting.py 同源）
TYPE_KEYS = frozenset((
    "Bag", "Consumable", "Food", "Pet", "Weapon", "Shield", "Armor", "Gloves",
    "Shoes", "Helmet", "Accessory", "Potion", "Card", "Gem", "Scroll", "Book",
    "Skill", "ChessPiece", "Spell", "Melee", "Ranged", "Effect", "Holy",
    "Magic", "Vampiric", "Dark", "Nature", "Fire", "Ice", "Musical",
))

# 资源（Item.Stack 词面；gain/use/remove 列 + 阈值参数名）
RESOURCES: dict[str, dict] = {
    "Heat": {"param": ("heatt",), "texteffect": ()},
    "Cold": {"param": ("coldt",), "texteffect": ()},
    "Poison": {"param": ("poisont",), "texteffect": ("Poison",)},
    "Mana": {"param": ("manat",), "texteffect": ()},
    "Lucky": {"param": ("luckt",), "texteffect": ()},
    "Regeneration": {"param": ("regent",), "texteffect": ()},
    "Empower": {"param": ("empowert",), "texteffect": ()},
    "Spikes": {"param": (), "texteffect": ()},
    "Vampirism": {"param": (), "texteffect": ()},
    "Blind": {"param": (), "texteffect": ()},
    "Block": {"param": ("blockt",), "texteffect": ()},
    "Buff": {"param": ("buffs",), "texteffect": ()},
}

# 机械主题（展开为 theme_pair）；rationale = 为什么算机械主题（写入 evidence）
MECH_THEMES: dict[str, dict] = {
    "fire": {"match": {"type": ["Fire"]}, "rationale": "火/Heat 面（type 词）"},
    "ice": {"match": {"type": ["Ice"]}, "rationale": "冰/Cold 面（type 词）"},
    "vampiric": {"match": {"type": ["Vampiric"], "tag": ["Lifesteal"]},
                 "rationale": "吸血/生命偷取（type 词 + Lifesteal tag）"},
    "melee": {"match": {"type": ["Melee Weapon"]},
              "rationale": "近战武器（type 词）"},
    "ranged": {"match": {"type": ["Ranged Weapon"]},
               "rationale": "远程武器（type 词）"},
    "effect": {"match": {"type": ["Effect"]}, "rationale": "效果（type 词）"},
    "musical": {"match": {"type": ["Musical"]}, "rationale": "乐器（type 词）"},
    "pet": {"match": {"type": ["Pet"]}, "rationale": "宠物（type 词）"},
    "food": {"match": {"type": ["Food"]}, "rationale": "食物（type 词）"},
    "poison": {"match": {"gain": ["Poison"], "texteffect": ["Poison"]},
               "rationale": "毒（gain/textEffect 词）"},
    "holy": {"match": {"type": ["Holy"]}, "rationale": "神圣（type 词）"},
    "dark": {"match": {"type": ["Dark"]}, "rationale": "黑暗（type 词）"},
    "weapon": {"match": {"type": ["Melee Weapon", "Ranged Weapon", "Weapon"]},
               "rationale": "武器（type 词）"},
}

# 类别主题（只注解、不展开成对）
CATEGORY_TYPES = (
    "Accessory", "Magic", "Nature", "Skill", "Gem", "Potion", "Spell",
    "Book", "Chess Piece", "Card", "Bag", "Shield", "Armor", "Helmet",
    "Gloves", "Shoes", "Scroll", "Consumable",
)


# =========================================================================
# 路径
# =========================================================================
def repo_root() -> Path:
    d = _PY
    while True:
        if (d / ".git").exists():
            return d
        if d.parent == d:
            raise RuntimeError(f"无法从 {_PY} 向上定位仓库根（.git）")
        d = d.parent


def default_source_root() -> Path:
    env = os.environ.get("BPB_VANILLA_SRC")
    p = (Path(env) if env else
         repo_root() / "825" / "work" / "decrypted_src_vanilla_1.1.9b")
    if not p.is_dir():
        raise FileNotFoundError(
            "vanilla 源树不存在：%s（worktree 内必须显式设 BPB_VANILLA_SRC；"
            "禁止静默回落到他处）" % p)
    return p


# =========================================================================
# 物品数据面
# =========================================================================
@dataclass(frozen=True)
class Item:
    gid: int
    name: str
    rarity: str
    types: tuple[str, ...]          # type + extraTypes 词
    tags: tuple[str, ...]
    gain: tuple[str, ...]
    use: tuple[str, ...]
    remove: tuple[str, ...]
    param_names: tuple[str, ...]    # 命名参数（去重保序）
    texteffect: str
    chance_tags: tuple[str, ...]


def _chance_tags(row: dict) -> tuple[str, ...]:
    """chance/chance2 列的 `值:tag` 词（如 crit / critresist）。"""
    out: list[str] = []
    for col in ("chance", "chance2"):
        cell = (row.get(col) or "").strip()
        if ":" in cell:
            for sub in cell.split(","):
                if ":" in sub:
                    out.append(sub.split(":", 1)[1].strip())
    return tuple(out)


def load_items() -> dict[int, Item]:
    items: dict[int, Item] = {}
    for row in csv_rows():
        gid = int(row["id"])
        ext = [t.strip() for t in (row.get("extraTypes") or "").split(",")
               if t.strip()]
        names: list[str] = []
        for _v, nm in parse_params(row):
            if nm is not None and nm not in names:
                names.append(nm)
        items[gid] = Item(
            gid=gid,
            name=row["name"],
            rarity=(row.get("rarity") or "").strip(),
            types=(row["type"],) + tuple(ext),
            tags=tuple(t.strip() for t in (row.get("tags") or "").split(",")
                       if t.strip()),
            gain=tuple(t.strip() for t in (row.get("gain") or "").split(",")
                       if t.strip()),
            use=tuple(t.strip() for t in (row.get("use") or "").split(",")
                      if t.strip()),
            remove=tuple(t.strip() for t in (row.get("remove") or "").split(",")
                         if t.strip()),
            param_names=tuple(names),
            texteffect=(row.get("textEffect") or "").strip(),
            chance_tags=_chance_tags(row),
        )
    if len(items) != GID_MAX + 1:
        raise ValueError("ItemData 行数异常: %d" % len(items))
    return items


# =========================================================================
# 受影响真值表
# =========================================================================
@dataclass
class TruthTable:
    doc: dict
    targets: list[int]
    owners: dict[int, dict]
    by_pair: dict[tuple[int, int, str], str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "TruthTable":
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        targets = [int(g) for g in doc["targets"]]
        owners = {int(o["gid"]): o for o in doc["owners"]}
        self = cls(doc=doc, targets=targets, owners=owners)
        for gid, o in owners.items():
            for ch, c in o["channels"].items():
                for i, v in enumerate(c.get("values") or ""):
                    if v in ("T", "U"):
                        self.by_pair[(gid, targets[i], ch)] = v
        return self

    def kind(self, gid: int, channel: str) -> str:
        return self.owners[gid]["channels"][channel]["kind"]

    def expr(self, gid: int, channel: str) -> str:
        return self.owners[gid]["channels"][channel].get("expr") or ""

    def def_ref(self, gid: int, channel: str) -> str:
        d = self.owners[gid]["channels"][channel]["def"]
        return "%s:%s" % (d.get("rel"), d.get("line"))

    def cells_n(self, gid: int, channel: str) -> int:
        return int(self.owners[gid]["channels"][channel].get("cells_n") or 0)

    def unknown_reason(self, gid: int, dst: int) -> str:
        o = self.owners[gid]
        for c in o["channels"].values():
            ur = c.get("unknown_reasons") or {}
            for t, reasons in ur.items():
                if t.isdigit() and int(t) == dst:
                    return ",".join(reasons)
        return ""


TKIND_CONF = {"selective": 1.0, "partial_runtime": 0.8, "always_true": 0.3}


def affect_syn(n_targets: int, kind: str) -> float:
    """受影响关系的设计侧「配合先验」（0..1；非判据）。

    特异度按**真值集大小**分档（谓词点名 vs 类面 vs 超类）：
      ≤8 → 0.65（点名目标，如 Spicy Banana→Banana/Mananana）
      ≤30 → 0.45（窄类面，如任意 Food 19 项）
      ≤150 → 0.30（宽类面，如 Fire/Holy 85 项）
      >150 → 0.15（超类面）
    always_true（基类无覆写，纯几何）→ 0.05；真值 U → 0.0。
    """
    if kind == "always_true":
        return 0.05
    if n_targets <= 8:
        return 0.65
    if n_targets <= 30:
        return 0.45
    if n_targets <= 150:
        return 0.30
    return 0.15


# =========================================================================
# 关系行构造（统一 schema）
# =========================================================================
def _row(src: int, dst: int, rtype: str, evidence: str, confidence: float,
         synergy: float, **extra) -> dict:
    row = {"src_gid": int(src), "dst_gid": int(dst),
           "relation_type": rtype, "evidence": evidence,
           "confidence": round(float(confidence), 3),
           "synergy": round(float(synergy), 3)}
    row.update(extra)
    return row


def craft_rows(items: dict[int, Item]) -> list[dict]:
    """合成配方 → 材料→产物（base/ingredient/类型料/Cauldron）。"""
    by_name = {it.name: gid for gid, it in items.items()}
    out: list[dict] = []
    for gid, it in items.items():
        row = row_by_id(gid)
        for rc in parse_recipes(row):
            fused_name = rc["fused"]
            fused = by_name.get(fused_name)
            if fused is None:
                continue
            formula = "+".join(
                n + ("*" if c else "")
                for n, c in zip(rc["ingredients"], rc["catalyst"])) \
                + ">" + fused_name
            for i, ing in enumerate(rc["ingredients"]):
                cat = bool(rc["catalyst"][i])
                tag = "catalyst" if cat else "ingredient"
                if ing in TYPE_KEYS:
                    out.append(_row(
                        -1, fused, "craft_type_ingredient",
                        "ItemData_e.csv recipes[%s]=\"%s\"" % (it.name, formula),
                        1.0, 0.5, src_name="<type:%s>" % ing,
                        src_type=ing, dst_name=fused_name, role="type_%s" % tag,
                        catalyst=cat))
                    continue
                sgid = by_name.get(ing)
                if sgid is None:
                    continue
                out.append(_row(
                    sgid, fused, "craft_ingredient",
                    "ItemData_e.csv recipes[%s]=\"%s\"" % (it.name, formula),
                    1.0, 0.9, src_name=ing, dst_name=fused_name,
                    role="ingredient", catalyst=cat,
                    owner_gid=gid, owner_name=it.name))
            out.append(_row(
                gid, fused, "craft_base",
                "ItemData_e.csv recipes[%s]=\"%s\"" % (it.name, formula),
                1.0, 0.9, src_name=it.name, dst_name=fused_name,
                role="base", catalyst=False))
        # Cauldron 强化药水（crafting._load_cauldron_recipes 同源动态配方；
        # 本表只收 CSV+Cauldron 静态面，Toolbox 替代/护符交叉未入）
        if row.get("type") == "Potion":
            strong = "Strong " + it.name
            s_gid = by_name.get(strong)
            if s_gid is not None:
                out.append(_row(
                    gid, s_gid, "craft_cauldron",
                    "ItemData_e.csv type=Potion + addCauldronRecipes"
                    "（Potion+Cauldron*→\"Strong %s\"）" % it.name,
                    1.0, 0.9, src_name=it.name, dst_name=strong,
                    role="ingredient", catalyst=True))
    return out


def affect_rows(items: dict[int, Item], tt: TruthTable) -> list[dict]:
    """受影响真值表 T/U 位 → owner→target 关系行。"""
    out: list[dict] = []
    for gid in sorted(tt.owners):
        if gid not in items:
            continue
        owner = tt.owners[gid]
        for ch in CHANNELS:
            c = owner["channels"][ch]
            kind = c["kind"]
            if kind == "always_false":
                continue
            if int(c.get("cells_n") or 0) <= 0:
                continue
            base_ev = "%s canAffect(%s)=%s" % (
                tt.def_ref(gid, ch), ch, (c.get("expr") or "").replace("\n", " "))
            base_ev = "%s | 真值表 %s" % (base_ev[:220], kind)
            for target in sorted(owner_targets(c)):
                dst = int(target)
                if dst not in items:
                    continue
                v = c["values"][tt.targets.index(dst)]
                n_true = int(c.get("counts", {}).get("true") or 0)
                if v == "T":
                    out.append(_row(
                        gid, dst, "affect_%s" % ch, base_ev,
                        TKIND_CONF.get(kind, 0.5), affect_syn(n_true, kind),
                        src_name=items[gid].name, dst_name=items[dst].name,
                        channel=ch, kind=kind, src_targets_n=n_true,
                        confidence_label=("explicit" if kind == "selective"
                                          else kind),
                        src_cells_n=tt.cells_n(gid, ch)))
                elif v == "U":
                    reason = tt.unknown_reason(gid, dst)
                    out.append(_row(
                        gid, dst, "affect_%s" % ch, base_ev,
                        0.0, 0.0, src_name=items[gid].name,
                        dst_name=items[dst].name, channel=ch, kind=kind,
                        confidence_label="unresolved", unknown_reason=reason,
                        src_cells_n=tt.cells_n(gid, ch)))
    return out


def owner_targets(c: dict) -> list[str]:
    vals = c.get("values") or ""
    return [str(i) for i, v in enumerate(vals) if v in ("T", "U")]


def resource_rows(items: dict[int, Item]) -> list[dict]:
    """同资源链假设：src gain R ↔ dst use R / dst 阈值 R+t。"""
    out: list[dict] = []
    for res, conf in sorted(RESOURCES.items()):
        suppliers = [g for g, it in items.items()
                     if res in it.gain or (conf["texteffect"]
                                           and it.texteffect in conf["texteffect"])]
        users = [g for g, it in items.items() if res in it.use]
        threshers = [g for g, it in items.items()
                     if any(nm in conf["param"] for nm in it.param_names)]
        for s in suppliers:
            for d in users:
                if s == d:
                    continue
                out.append(_row(
                    s, d, "resource_gain_use",
                    "src gain=%s；dst use=%s（CSV gain/use 列）" % (res, res),
                    0.9, 0.4, src_name=items[s].name, dst_name=items[d].name,
                    resource=res))
            for d in threshers:
                if s == d:
                    continue
                out.append(_row(
                    s, d, "resource_gain_threshold",
                    "src gain=%s；dst 阈值参数 %s（CSV p1..p10 命名参数）"
                    % (res, "/".join(conf["param"])),
                    0.9, 0.45, src_name=items[s].name, dst_name=items[d].name,
                    resource=res))
    return out


def theme_members(items: dict[int, Item], theme: str) -> list[int]:
    spec = MECH_THEMES[theme]["match"]
    out: list[int] = []
    for gid, it in items.items():
        if spec.get("type") and any(t in spec["type"] for t in it.types):
            out.append(gid)
            continue
        if spec.get("tag") and any(t in spec["tag"] for t in it.tags):
            out.append(gid)
            continue
        if spec.get("gain") and any(w in spec["gain"] for w in it.gain):
            out.append(gid)
            continue
        if spec.get("texteffect") and it.texteffect in spec["texteffect"]:
            out.append(gid)
    return sorted(out)


def _theme_conf(n: int) -> tuple[float, float]:
    """(confidence, synergy) —— 主题越大先验越弱（≤12 员为小主题）。"""
    if n <= 12:
        return 1.0, 0.4
    if n <= 30:
        return 1.0, 0.28
    return 1.0, 0.12


def theme_rows(items: dict[int, Item]) -> list[dict]:
    out: list[dict] = []
    for theme in sorted(MECH_THEMES):
        mem = theme_members(items, theme)
        conf, syn = _theme_conf(len(mem))
        for i in range(len(mem)):
            for j in range(i + 1, len(mem)):
                a, b = mem[i], mem[j]
                out.append(_row(
                    a, b, "theme_pair",
                    "同机械主题 %s（%s）：%s × %s"
                    % (theme, MECH_THEMES[theme]["rationale"],
                       items[a].name, items[b].name),
                    conf, syn, src_name=items[a].name, dst_name=items[b].name,
                    theme=theme, symmetric=True, theme_size=len(mem)))
    return out


# =========================================================================
# 物品级注解（themes.jsonl）
# =========================================================================
def _stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", name)


def source_index(src_root: Path) -> dict[str, str]:
    idx: dict[str, str] = {}
    base = src_root / "Items"
    for p in sorted(base.rglob("*.gd")):
        idx.setdefault(p.stem, str(p.relative_to(src_root)).replace("\\", "/"))
    return idx


def item_annotations(items: dict[int, Item], tt: TruthTable,
                     src_root: Path) -> list[dict]:
    idx = source_index(src_root)
    out: list[dict] = []
    for gid in sorted(items):
        it = items[gid]
        themes = [t for t in sorted(MECH_THEMES)
                  if gid in set(theme_members(items, t))]
        cats = [t for t in it.types if t in CATEGORY_TYPES]
        gains = [r for r, c in sorted(RESOURCES.items()) if r in it.gain]
        uses = [r for r, c in sorted(RESOURCES.items()) if r in it.use]
        thres = [r for r, c in sorted(RESOURCES.items())
                 if any(nm in c["param"] for nm in it.param_names)]
        keywords: list[str] = []
        if it.chance_tags or any("crit" in nm for nm in it.param_names):
            keywords.append("crit")
        if any(re.search(r"resist|reduction", nm) for nm in it.param_names):
            keywords.append("resistance")
        if any(nm in ("speed", "speed2", "cd", "cdadvance") for nm in it.param_names):
            keywords.append("cooldown_speed")
        if "Buff" in it.gain or "Buff" in it.use or "buffs" in it.param_names:
            keywords.append("buff_word")
        rel = idx.get(_stem(it.name))
        uses_aff = scales_aff = False
        if rel:
            try:
                text = (src_root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            uses_aff = "getAffectedItems()" in text
            scales_aff = "getNumAffectedItems()" in text
        stars = {ch: tt.cells_n(gid, ch) for ch in CHANNELS
                 if gid in tt.owners and tt.cells_n(gid, ch) > 0}
        out.append({
            "gid": gid, "name": it.name, "rarity": it.rarity,
            "types": list(it.types), "tags": list(it.tags),
            "themes": themes, "category_types": cats,
            "resources": {"gains": gains, "uses": uses, "thresholds": thres},
            "keywords": keywords,
            "source": {"file": rel, "uses_affected_items": uses_aff,
                       "scales_with_affected": scales_aff},
            "stars": stars,
        })
    return out


# =========================================================================
# build
# =========================================================================
def build(out_dir: Path, src_root: Path | None = None,
          truth_path: Path | None = None) -> dict:
    src_root = src_root or default_source_root()
    truth_path = truth_path or (
        repo_root() / "data" / "catalogs" / "star_truth_table.json")
    items = load_items()
    tt = TruthTable.load(truth_path)
    rows_all: list[dict] = []
    rows_all += craft_rows(items)
    rows_all += affect_rows(items, tt)
    rows_all += resource_rows(items)
    rows_all += theme_rows(items)
    # 去重（同 (src,dst,type,证据) 重复行无信息：多料配方同名料；
    # 证据入键——同 base→产物 的**不同配方变体**（如 Hammer*/Thors Hammer*→Coins）保留）
    seen: set[tuple] = set()
    dedup: list[dict] = []
    for r in rows_all:
        key = (r["src_gid"], r["dst_gid"], r["relation_type"], r["evidence"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(r)
    rows_all = dedup
    rows_all.sort(key=lambda r: (r["relation_type"], r["src_gid"],
                                 r["dst_gid"]))
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out_dir / "design_pairs.jsonl", rows_all)
    ann = item_annotations(items, tt, src_root)
    _write_jsonl(out_dir / "themes.jsonl", ann)
    counts: dict[str, int] = {}
    for r in rows_all:
        counts[r["relation_type"]] = counts.get(r["relation_type"], 0) + 1
    measured_cov = {k: v for k, v in counts.items()}
    uniq_pairs = len({(r["src_gid"], r["dst_gid"]) for r in rows_all})
    summary = {
        "schema": TRUTH_SCHEMA,
        "n_items": len(items),
        "n_rows": len(rows_all),
        "n_unique_pairs": uniq_pairs,
        "counts": measured_cov,
        "themes": {t: len(theme_members(items, t)) for t in sorted(MECH_THEMES)},
        "resources": {r: {
            "suppliers": sum(1 for it in items.values() if r in it.gain),
            "users": sum(1 for it in items.values() if r in it.use),
            "thresholds": sum(
                1 for it in items.values()
                if any(nm in RESOURCES[r]["param"] for nm in it.param_names)),
        } for r in sorted(RESOURCES)},
        "source_scan": {
            "items_with_file": sum(1 for a in ann if a["source"]["file"]),
            "uses_affected_items": sum(
                1 for a in ann if a["source"]["uses_affected_items"]),
            "scales_with_affected": sum(
                1 for a in ann if a["source"]["scales_with_affected"]),
        },
        "inputs": {
            "truth": str(truth_path),
            "truth_csv_sha256": tt.doc.get("meta", {}).get("csv_sha256"),
            "source_root": str(src_root),
        },
    }
    with open(out_dir / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1)
    return summary


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


# =========================================================================
# quadrant（设计枚举 × 实测 φ_e）
# =========================================================================
REACH_TYPES = frozenset("affect_%s" % c for c in CHANNELS)
CRAFT_TYPES = frozenset(("craft_ingredient", "craft_base", "craft_cauldron",
                         "craft_type_ingredient"))
RESOURCE_TYPES = frozenset(("resource_gain_use", "resource_gain_threshold"))
SYNERGY_TYPES = CRAFT_TYPES | RESOURCE_TYPES | frozenset(("theme_pair",))
# 设计分层口径（固定写进报告）：
#   specific = 配方 / 资源链 / 点名目标受影响（n_targets≤8）/ 小主题（≤12 员）
#   class    = 窄-宽类面受影响（n_targets≤150）/ 中主题（≤30 员）
#   generic  = 其它已有关系（基类 always_true / 超类面 / 大主题）
#   none     = 无设计关系
SPECIFIC_SYN = 0.4
CLASS_SYN = 0.25


def design_level(rels: list[dict]) -> tuple[str, float]:
    """关系集 → (specific | class | generic | none, 最强先验值)。"""
    best = 0.0
    for r in rels:
        best = max(best, float(r["synergy"]))
    if best >= SPECIFIC_SYN:
        return "specific", best
    if best >= CLASS_SYN:
        return "class", best
    if best > 0.0:
        return "generic", best
    return "none", 0.0


def _is_sig(row: dict, q_cut: float) -> str:
    """实测状态：sig / ns / untested。"""
    q = row.get("q")
    if q is None:
        return "untested"
    return "sig" if float(q) <= q_cut else "ns"


def _load_edge_counts(path: Path | None) -> dict[tuple[int, int, str], dict]:
    if path is None:
        return {}
    out: dict[tuple[int, int, str], dict] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            out[(int(d["src_gid"]), int(d["dst_gid"]), str(d["kind"]))] = d
    return out


def _affect_graph(pairs: list[dict]) -> tuple[dict, dict]:
    """受影响 T 位图（排除 unresolved）：fwd[src]={dst} / rev[dst]={src}。"""
    fwd: dict[int, set] = {}
    rev: dict[int, set] = {}
    for r in pairs:
        if not r["relation_type"].startswith("affect"):
            continue
        if r.get("confidence_label") == "unresolved":
            continue
        s, d = r["src_gid"], r["dst_gid"]
        fwd.setdefault(s, set()).add(d)
        rev.setdefault(d, set()).add(s)
    return fwd, rev


def indirect_chains(a: int, b: int, fwd: dict, rev: dict,
                    limit: int = 12) -> list[int]:
    """2 跳间接链：X 使 (a→X) ∧ (X→b)（均在设计侧受影响 T 位图上）。"""
    mids = (fwd.get(a, set())) & (rev.get(b, set()))
    mids.discard(a)
    mids.discard(b)
    return sorted(mids)[:limit]


def quadrant(day_dir: Path, measured_path: Path, out_dir: Path,
             q_cut: float = 0.1,
             edge_counts_path: Path | None = None) -> dict:
    pairs = _read_jsonl(day_dir / "design_pairs.jsonl")
    ecounts = _load_edge_counts(edge_counts_path)
    themes = {a["gid"]: a for a in _read_jsonl(day_dir / "themes.jsonl")}
    idx: dict[tuple[int, int], list[dict]] = {}
    for r in pairs:
        idx.setdefault((r["src_gid"], r["dst_gid"]), []).append(r)
        if r.get("symmetric"):
            idx.setdefault((r["dst_gid"], r["src_gid"]), []).append(r)
    with open(measured_path, encoding="utf-8") as fh:
        meas = json.load(fh)
    mrows = [dict(r, null=False) for r in meas.get("per_edge", [])]
    mrows += [dict(r, null=True) for r in meas.get("null_edges", [])]
    table = []
    for m in sorted(mrows, key=lambda r: (r["edge"][0], r["edge"][1])):
        src, dst = int(m["edge"][0]), int(m["edge"][1])
        rels = idx.get((src, dst), [])
        reach = [r for r in rels if r["relation_type"] in REACH_TYPES]
        syn = [r for r in rels if (r["relation_type"] in SYNERGY_TYPES
                                   or (r["relation_type"] in REACH_TYPES
                                       and r.get("kind") == "selective"))]
        level, best_syn = design_level(rels)
        best = max(syn, key=lambda r: r["synergy"]) if syn else None
        phi = m.get("phi_e")
        status = _is_sig(m, q_cut)
        table.append({
            "src_gid": src, "dst_gid": dst, "phi_e": phi,
            "q": m.get("q"), "p": m.get("p"), "mde": m.get("mde"),
            "split_half": m.get("split_half_same_sign_rate"),
            "trigger_rate": m.get("trigger_rate"), "null_control": m["null"],
            "measured": status,
            "reach": bool(reach), "reach_kind": sorted({r["kind"] for r in reach}),
            "synergy": bool(syn), "design_level": level,
            "design_prior": round(best_syn, 3),
            "synergy_types": sorted({r["relation_type"] for r in syn}),
            "synergy_best": (best["relation_type"] if best else None),
            "synergy_note": (best.get("resource") or best.get("theme")
                             if best else None),
            "relations_top": [{"type": r["relation_type"],
                               "confidence": r["confidence"],
                               "synergy": r["synergy"],
                               "evidence": r["evidence"][:200]}
                              for r in sorted(
                                  rels, key=lambda r: -r["synergy"])[:3]],
            "src_scales": themes.get(src, {}).get("source", {})
                                  .get("scales_with_affected"),
        })
    # 分层计数（specific / generic / none × sig / ns）
    quad: dict[str, dict[str, int]] = {lv: {"sig": 0, "ns": 0}
                                       for lv in ("specific", "class",
                                                  "generic", "none")}
    n_null = 0
    for t in table:
        if t["null_control"]:
            n_null += 1
            continue
        quad[t["design_level"]][t["measured"]] += 1
    emergent = [t for t in table
                if not t["null_control"] and t["measured"] == "sig"
                and t["design_level"] == "none"]
    gap_generic = [t for t in table
                   if not t["null_control"] and t["measured"] == "sig"
                   and t["design_level"] in ("generic", "class")]
    for t in table:
        ec = ecounts.get((t["src_gid"], t["dst_gid"], "primary")) or {}
        t["corpus_r12"] = ec.get("count_r12")
        t["corpus_total"] = ec.get("count")
    pending = _pending_tests(pairs, idx, table, ecounts, themes)
    # 间接机制链（涌现/设计缺口边的 2 跳链；供 §四 分析）
    fwd, rev = _affect_graph(pairs)
    for bucket in (emergent, gap_generic):
        for t in bucket:
            mids = indirect_chains(t["src_gid"], t["dst_gid"], fwd, rev)
            t["indirect_2hop"] = mids
            t["indirect_2hop_n"] = len(mids)
    out = {"schema": TRUTH_SCHEMA + ".quadrant",
           "measured_source": str(measured_path),
           "edge_counts_source": str(edge_counts_path) if edge_counts_path else None,
           "n_measured": len(mrows), "q_cut": q_cut,
           "specific_syn_threshold": SPECIFIC_SYN,
           "counts": quad, "n_null_control": n_null, "table": table,
           "emergent_candidates": emergent,
           "design_gap_generic": gap_generic,
           "pending_top": pending,
           "measured_meta": {k: meas.get(k) for k in
                             ("n_fixtures", "n_edges", "n_edges_real",
                              "median_phi_e", "median_abs_phi_e",
                              "median_mde", "n_sig_q", "n_sig_p",
                              "gate_median_lt_mde") if k in meas}}
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "quadrant.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    return out


def _pending_tests(pairs: list[dict], idx: dict, table: list[dict],
                   ecounts: dict, themes: dict, top_n_edge: int = 300,
                   top_n_hyp: int = 200) -> dict:
    """设计有、实测无的候选（排序启发式=非判据；供下一轮选边排队）。

    分两桶（装置面不同）：
      pending_edges        受影响类（edge_lab 可直接断量）——排序 = 设计先验 +
                           盘面 r12 频次（对数归一）
      pending_hypotheses   资源链/主题对（尚无对应受控装置）——同排序
    排除 gid 0（非 runtime 实装条目；盘面 r12 频次均 0）与已测对。
    """
    import math
    measured = {(t["src_gid"], t["dst_gid"]) for t in table}
    edge_cand: dict[tuple[int, int], dict] = {}
    hyp_cand: dict[tuple[int, int], dict] = {}
    craft_n = 0
    for r in pairs:
        key = (r["src_gid"], r["dst_gid"])
        if key[0] in (-1, 0) or key[1] == 0:
            continue
        rtype = r["relation_type"]
        if rtype in CRAFT_TYPES:
            craft_n += 1
            continue
        if key in measured:
            continue
        if rtype in REACH_TYPES:
            bucket = edge_cand
        elif rtype in RESOURCE_TYPES or rtype == "theme_pair":
            bucket = hyp_cand
        else:
            continue
        cur = bucket.get(key)
        if cur is None:
            bucket[key] = {"src_gid": key[0], "dst_gid": key[1],
                           "relation_type": rtype, "relation_types": [rtype],
                           "synergy": r["synergy"],
                           "confidence": r["confidence"],
                           "evidence": r["evidence"][:160]}
            continue
        if rtype not in cur["relation_types"]:
            cur["relation_types"].append(rtype)
        if r["synergy"] > cur["synergy"]:
            cur.update({"relation_type": rtype, "synergy": r["synergy"],
                        "confidence": r["confidence"],
                        "evidence": r["evidence"][:160]})
    mx = max((int(v.get("count_r12") or 0) for v in ecounts.values()),
             default=1) or 1
    log_max = math.log1p(mx)
    for bucket in (edge_cand, hyp_cand):
        for c in bucket.values():
            ec = ecounts.get((c["src_gid"], c["dst_gid"], "primary")) or {}
            n12 = int(ec.get("count_r12") or 0)
            c["corpus_r12"] = n12
            c["corpus_total"] = int(ec.get("count") or 0)
            scaling = bool(themes.get(c["src_gid"], {}).get("source", {})
                           .get("scales_with_affected"))
            c["src_scales_with_affected"] = scaling
            c["rank_score"] = round(
                c["synergy"] + 0.35 * math.log1p(n12) / log_max
                + 0.1 * (1.0 if scaling else 0.0), 4)
    def _rank(bucket: dict) -> list[dict]:
        return sorted(bucket.values(),
                      key=lambda c: (-c["rank_score"], c["src_gid"],
                                     c["dst_gid"]))
    edges, hyps = _rank(edge_cand), _rank(hyp_cand)
    return {
        "n_edge_candidates": len(edges),
        "n_hypothesis_candidates": len(hyps),
        "n_craft_rows": craft_n,
        "pending_edges": edges[:top_n_edge],
        "pending_hypotheses": hyps[:top_n_hyp],
    }


# =========================================================================
# CLI
# =========================================================================
def cmd_build(args: argparse.Namespace) -> int:
    summ = build(Path(args.out), Path(args.source) if args.source else None,
                 Path(args.truth) if args.truth else None)
    print("== coop_dict build")
    print("n_items=%d n_rows=%d unique_pairs=%d"
          % (summ["n_items"], summ["n_rows"], summ["n_unique_pairs"]))
    for k, v in sorted(summ["counts"].items()):
        print("  %-24s %d" % (k, v))
    print("themes:", ", ".join("%s=%d" % (k, v)
                               for k, v in sorted(summ["themes"].items())))
    print("source_scan:", summ["source_scan"])
    print("-> %s" % (Path(args.out) / "design_pairs.jsonl"))
    return 0


def cmd_quadrant(args: argparse.Namespace) -> int:
    out = quadrant(Path(args.dir), Path(args.measured), Path(args.out),
                   q_cut=args.q_cut,
                   edge_counts_path=(Path(args.edge_counts)
                                     if args.edge_counts else None))
    print("== quadrant（设计枚举 × 实测 φ_e）")
    print("n_measured=%d  q_cut=%.2f" % (out["n_measured"], out["q_cut"]))
    print("counts:", json.dumps(out["counts"], ensure_ascii=False))
    print("%-14s %-14s %8s %6s %-9s %5s %-22s" %
          ("src", "dst", "phi_e", "q", "design", "reach", "best_synergy"))
    for t in out["table"]:
        print("%-14d %-14d %8s %6s %-9s %5s %-22s" % (
            t["src_gid"], t["dst_gid"],
            "na" if t["phi_e"] is None else "%.4f" % t["phi_e"],
            "na" if t["q"] is None else "%.3f" % t["q"],
            t["design_level"],
            "Y" if t["reach"] else "-",
            ("%s" % (t["synergy_best"] or "")) +
            ("(%s)" % t["synergy_note"] if t["synergy_note"] else "")))
    print("emergent（实测显著 ∧ 设计 none）:", len(out["emergent_candidates"]))
    for e in out["emergent_candidates"]:
        print("  %d→%d phi=%s q=%s 2hop=%d" % (
            e["src_gid"], e["dst_gid"], e["phi_e"], e["q"],
            e.get("indirect_2hop_n", 0)))
    print("design_gap_generic（实测显著 ∧ 仅通用设计）:",
          len(out["design_gap_generic"]))
    for e in out["design_gap_generic"]:
        print("  %d→%d phi=%s q=%s types=%s" % (
            e["src_gid"], e["dst_gid"], e["phi_e"], e["q"],
            ",".join(e["synergy_types"])))
    print("pending edges: %d candidates | hypotheses: %d | craft rows: %d"
          % (out["pending_top"]["n_edge_candidates"],
             out["pending_top"]["n_hypothesis_candidates"],
             out["pending_top"]["n_craft_rows"]))
    for c in out["pending_top"]["pending_edges"][:5]:
        print("  edge %d→%d prior=%.2f r12=%s %s" % (
            c["src_gid"], c["dst_gid"], c["synergy"], c["corpus_r12"],
            c["relation_type"]))
    _write_quadrant_md(out, Path(args.out))
    print("-> %s" % (Path(args.out) / "quadrant.json"))
    print("-> %s" % (Path(args.out) / "quadrant.md"))
    return 0


def _write_quadrant_md(out: dict, out_dir: Path) -> None:
    """可读摘要（四象限表 + 涌现/缺口 + 待测清单 top）。"""
    lines: list[str] = []
    mm = out.get("measured_meta") or {}
    lines.append("# 四象限（设计枚举 × 实测 φ_e）")
    lines.append("")
    lines.append("实测源：`%s`（q_cut=%.2f；设计分层阈值 specific≥%.2f）"
                 % (out["measured_source"], out["q_cut"],
                    out["specific_syn_threshold"]))
    lines.append("")
    lines.append("| 设计层 | 实测显著 | 实测不显著 |")
    lines.append("|---|---|---|")
    for lv in ("specific", "class", "generic", "none"):
        c = out["counts"][lv]
        lines.append("| %s | %d | %d |" % (lv, c["sig"], c["ns"]))
    lines.append("| （null 对照） | — | %d 条不可达 |" % out["n_null_control"])
    lines.append("")
    lines.append("## 逐边表（%d 条）" % len(out["table"]))
    lines.append("")
    lines.append("| src→dst | φ_e | q | 设计层 | 命中关系（最强 3） |")
    lines.append("|---|---|---|---|---|")
    for t in out["table"]:
        phi = "na" if t["phi_e"] is None else "%.4f" % t["phi_e"]
        q = "na" if t["q"] is None else "%.3f" % t["q"]
        rels = "; ".join("%s%s" % (r["type"],
                                     ("(%s)" % r["kind"] if r.get("kind") else ""))
                          for r in t["relations_top"])
        lines.append("| %d→%d | %s | %s | %s | %s |"
                     % (t["src_gid"], t["dst_gid"], phi, q,
                        t["design_level"], rels))
    lines.append("")
    lines.append("## 涌现候选（实测显著 ∧ 设计 none）")
    lines.append("")
    if not out["emergent_candidates"]:
        lines.append("（无）")
    for e in out["emergent_candidates"]:
        lines.append("- %d→%d φ=%.4f q=%.3f" % (e["src_gid"], e["dst_gid"],
                                                e["phi_e"], e["q"]))
    lines.append("")
    lines.append("## 设计缺口（实测显著 ∧ 仅 class/generic 设计）")
    lines.append("")
    if not out["design_gap_generic"]:
        lines.append("（无）")
    for e in out["design_gap_generic"]:
        lines.append("- %d→%d φ=%.4f q=%.3f 命中=%s 2跳链=%s"
                     % (e["src_gid"], e["dst_gid"], e["phi_e"], e["q"],
                        ",".join(e["synergy_types"]),
                        e.get("indirect_2hop") or "（无）"))
    lines.append("")
    pt = out["pending_top"]
    lines.append("## 待测清单（设计有、实测无）")
    lines.append("")
    lines.append("受影响类候选 %d 条（下轮 edge_lab 选边池）；资源/主题假设 %d 条；"
                 "未展开 craft 行 %d" % (pt["n_edge_candidates"],
                                          pt["n_hypothesis_candidates"],
                                          pt["n_craft_rows"]))
    lines.append("")
    lines.append("| src→dst | 先验 | r12 | 类型 | 证据 |")
    lines.append("|---|---|---|---|---|")
    for c in pt["pending_edges"][:30]:
        lines.append("| %d→%d | %.2f | %s | %s | %s |"
                     % (c["src_gid"], c["dst_gid"], c["synergy"],
                        c["corpus_r12"], c["relation_type"],
                        c["evidence"][:70].replace("|", "/")))
    lines.append("")
    with open(out_dir / "quadrant.md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sim.coop_dict", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="设计侧枚举 → design_pairs.jsonl")
    b.add_argument("--out", required=True)
    b.add_argument("--source", default=None, help="vanilla 源树（默认 BPB_VANILLA_SRC）")
    b.add_argument("--truth", default=None, help="star_truth_table.json 覆盖")
    b.set_defaults(func=cmd_build)
    q = sub.add_parser("quadrant", help="设计枚举 × 实测 φ_e 四象限")
    q.add_argument("--dir", required=True, help="build 输出目录")
    q.add_argument("--measured", required=True, help="p1_summary(_fix).json")
    q.add_argument("--out", required=True)
    q.add_argument("--q-cut", type=float, default=0.1)
    q.add_argument("--edge-counts", default=None,
                   help="s5378 P0 edge_counts.jsonl（盘面频次；仅排序用）")
    q.set_defaults(func=cmd_quadrant)
    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
