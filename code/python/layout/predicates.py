#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""layout.predicates — vanilla canAffect* 谓词转译器（S5.318 P0①）。

权威源：`825/work/decrypted_src_vanilla_1.1.9b/`（816 .gd，vanilla 口径）。
数据面：`data/catalogs/ItemData_e.csv`（按 id 列键控，行序≠gid 序）。

背景（S5.317 §B3）：星位配对的真值在 per-item `canAffect*` 谓词（源码），
不在一句话描述里。本模块把覆写文件 / 276 个 canAffect* 函数体转译为可求值
IR，并用数据面 + 逐件 helper 覆写派发求值：

  真值 = 目标物品放在星主某颜色受影响格时，是否被该星主影响。
  通道：primary=`canAffect` / secondary=`canAffect_secondary` /
        tertiary=`canAffect_tertiary` / lightning=`canAffect_lightning`
        （Item.gd:3528-3548 canAffect_color 派发；Core/Inventory.gd:311-345
         getAffectedCells 逐格判定）。
  空格判定：`affectsEmpty(color)`（Item.gd:3524-3525；覆写见 spears/ChessPiece/ExtraBags）。

三值语义（关键设计）：目标物品的 helper 调用可能落到**运行态覆写**
（如 MagicRing.hasCooldown 读 effectDict）或谓词引用运行态变量
（pieceColor/deck/chainPosition…）。此类项不求值成 True/False，而返回 UNKNOWN
并附原因串（Kleene 三值逻辑：and/or/not 组合单调），保证「恒真/恒假/选择性」
分类只建立在确定结论上，且未覆盖项全部显式登记（禁止静默跳过）。

静态面边界（显式登记，非静默）：求值不含运行态注入——dynamicTypes（Item.gd:3579
的运行时扩展类型）、动态星级、bond 状态、卡组牌序等；这些以 UNKNOWN/原因串记录。

实例绑定（S5.324 批 2）：`is_affected(..., owner_inst=, target_inst=)` 可携带
实例绑定（`_Inst`：uid+gid+attrs）。绑定查找位于 `_RT` 兜底之前——self 侧读
`ctx.self_inst.attrs`、`item.` 侧读 `ctx.target_inst.attrs`；身份比较
（`item==self` / `bondedBaseItem==self`）在双侧实例齐备时按 uid 判定。
未提供绑定时行为与静态面逐字节一致（真值表 sha 锚不因本扩展变化）。

机制事实出处（行号均为 vanilla 源）：
  - 基类谓词/派发：Items/Item.gd:3524-3548
  - helper 语义：见 HELPER_TABLE（各条附 src 行号）
  - 数据面装载：Sheets/ItemBook.gd:713-960（CSV 列→descriptor 字段）
  - 枚举：Item.gd:34-81 Type / 83-94 Tag / 96-112 Stack / 148-155 Rarity
  - descriptor 级：ItemDescriptor.gd:144-145 / 160-161 / 257-258 / 296-311
  - class_name 方法存在性：Item.gd:500-503（onready has_method 缓存）
  - 局部 descriptor 变量：`onready var x=ItemBook.getDescriptor("Y")`
  - ItemBook 级 descriptor：Sheets/ItemBook.gd:1000-1088（getDescriptor 赋值）

用法：
  from layout.predicates import VanillaIndex, FactsTable, SceneMap, PredicateEvaluator
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# 枚举镜像（vanilla Item.gd）
# ---------------------------------------------------------------------------
TYPE_NAMES: tuple[str, ...] = (
    "Bag", "Consumable", "Food", "Pet", "Weapon", "Shield", "Armor", "Gloves",
    "Shoes", "Helmet", "Accessory", "Potion", "Card", "Gem", "Scroll", "Book",
    "Skill", "ChessPiece", "Spell", "Melee", "Ranged", "Effect", "Holy", "Magic",
    "Vampiric", "Dark", "Nature", "Fire", "Ice", "Musical",
)
# 实例级枚举表（S5.324 批 2；值=vanilla 枚举序号；供实例绑定求值）。
# 出处：FaceDirection=Item.gd:157-162 / GemMode=Items/Gems/Gem.gd:16-21 /
#       TriggerType=Items/Exclusive/MagicRing.gd:9-14 /
#       PieceColor=Items/Exclusive/Chess/ChessPiece.gd:12-15
ENUM_TABLES: dict[str, dict[str, int]] = {
    "FaceDirection": {"UP": 0, "RIGHT": 1, "DOWN": 2, "LEFT": 3},
    "GemMode": {"Weapon": 0, "Armor": 1, "Inventory": 2, "Inactive": 3},
    "TriggerType": {"StartOfBattle": 0, "Every": 1, "PlayerLow": 2,
                    "OppoLow": 3},
    "PieceColor": {"Black": 0, "White": 1},
}

TAG_BITS: dict[str, int] = {
    "None": 0, "Lifesteal": 1, "Stone": 2, "Scroll": 8, "Dragon": 16,
    "Staff": 32, "BattleRage": 64, "Singular": 128, "Transient": 256, "Bow": 512,
}
STACK_BITS: dict[str, int] = {
    "None": 0, "Block": 1, "Lucky": 2, "Regeneration": 4, "Vampirism": 8,
    "Spikes": 16, "Mana": 32, "Empower": 64, "Heat": 128, "Poison": 256,
    "Blind": 512, "Cold": 1024, "Buff": 254, "Debuff": 1792, "BuffNoLuck": 252,
}
BUFF_WORDS: frozenset[str] = frozenset(
    {"Block", "Lucky", "Regeneration", "Vampirism", "Spikes", "Mana", "Empower", "Heat"})
DEBUFF_WORDS: frozenset[str] = frozenset({"Poison", "Blind", "Cold"})
RARITY_VALUES: dict[str, int] = {
    "Common": 0, "Rare": 1, "Epic": 2, "Legendary": 3, "Godly": 4, "Unique": 5,
}
RARITY_BY_VALUE: dict[int, str] = {v: k for k, v in RARITY_VALUES.items()}
CLASS_NAMES: tuple[str, ...] = (
    "Ranger", "Reaper", "Berserker", "Pyromancer", "Mage", "Adventurer", "Engineer")
CLASS_BITS: dict[str, int] = {n: 1 << i for i, n in enumerate(CLASS_NAMES)}
STUFFED_NEUTRAL = 127
STUFFED_NONE = 0

AFFECTED_COLORS: dict[str, int] = {
    "Primary": 0, "Secondary": 2, "Tertiary": 4, "Lightning": 7}
CHANNEL_FUNCS: dict[str, str] = {
    "primary": "canAffect",
    "secondary": "canAffect_secondary",
    "tertiary": "canAffect_tertiary",
    "lightning": "canAffect_lightning",
}
# onready has_method 缓存（Item.gd:500-503）→ 运行态变量名 → 方法名（code 面）
PRESET_METHOD_VARS: dict[str, tuple[str, ...]] = {
    "hasPreDealDamageEarlyEffect": ("onPreDealDamage_early",),
    "hasPreDealDamageLateEffect": ("onPreDealDamage_late",),
    "hasDealtDamageEffect": ("onDealtDamage",),
    "hasOnChargeReceivedEffect": ("onChargeReceived",),
    "hasOnChargeLeftEffect": ("onChargeLeft",),
}

# helper 语义表（基类语义；dispatch 时若目标脚本链覆写则改走覆写体求值）。
# kind: data=CSV 数据面直读 / derived=基类表达式推导 / code=源码方法存在性 / runtime=运行态
HELPER_TABLE: dict[str, dict[str, str]] = {
    "hasType": {"kind": "data", "src": "Item.gd:3578-3579",
                "doc": "type in descriptor.types or dynamicTypes（dynamicTypes=运行态注入）"},
    "hasTag": {"kind": "data", "src": "Item.gd:5354-5355 / ItemDescriptor.gd:302-303",
               "doc": "descriptor.tags & tag"},
    "gainsStack": {"kind": "data", "src": "Item.gd:5366-5367",
                   "doc": "descriptor.gainedStacks & stackType"},
    "removesStack": {"kind": "data", "src": "Item.gd:5369-5370",
                     "doc": "descriptor.removedStacks & stackType"},
    "usesStack": {"kind": "data", "src": "Item.gd:5372-5373",
                  "doc": "descriptor.usedStacks & stackType"},
    "gainsBuffs": {"kind": "data", "src": "Item.gd:5376-5377",
                   "doc": "gainedStacks & Stack.Buff"},
    "usesBuffs": {"kind": "data", "src": "Item.gd:5379-5380",
                  "doc": "usedStacks & Stack.Buff"},
    "inflictsDebuffs": {"kind": "data", "src": "Item.gd:5382-5383",
                        "doc": "gainedStacks & Stack.Debuff"},
    "canActivate": {"kind": "data", "src": "Item.gd:3643-3644",
                    "doc": "descriptor.canActivate（CSV canActivate != no）"},
    "hasCooldown": {"kind": "data", "src": "Item.gd:3746-3747",
                    "doc": "descriptor.cd != 0"},
    "canBlock": {"kind": "derived", "src": "Item.gd:3646-3647",
                 "doc": "getBlock() > 0"},
    "canDamage": {"kind": "derived", "src": "Item.gd:5357-5358",
                  "doc": "getBaseMinDamage() > 0 or hasTag(Lifesteal)"},
    "canBeEmpowered": {"kind": "derived", "src": "Item.gd:3640-3641",
                       "doc": "isWeapon() and canDamage()"},
    "isWeapon": {"kind": "data", "src": "Item.gd:955-956 / ItemDescriptor.gd:308-309",
                 "doc": "Type.Weapon in descriptor.types"},
    "isBag": {"kind": "data", "src": "Item.gd:952-953（基类 false）；Bag.gd:29-30（背包类物品 true）",
              "doc": "基类 false，背包类物品覆写"},
    "isNeutral": {"kind": "data", "src": "Item.gd:978-979 / ItemDescriptor.gd:160-161",
                  "doc": "classes == StuffedClasses.Neutral(127)"},
    "isClassItem": {"kind": "data", "src": "Item.gd:973-976 / ItemDescriptor.gd:296-297",
                    "doc": "classes 非 Neutral/None；带参 classes & (1<<idx)"},
    "isCrafted": {"kind": "data", "src": "Item.gd:5720-5721 / ItemDescriptor.gd:257-258",
                  "doc": "originatingRecipes 非空（CSV recipes 产物 + Cauldron 强化）"},
    "isTreasure": {"kind": "data", "src": "Item.gd:5723-5724 / ItemDescriptor.gd:263-264",
                   "doc": "randomUniquePool（CSV shop=unique）"},
    "canModifyChance": {"kind": "data", "src": "Item.gd:3866-3867",
                        "doc": "getBaseChance() > 0（descriptor.chance）"},
    "canUseStamina": {"kind": "data", "src": "Item.gd:5360-5361",
                      "doc": "getBaseStaminaCost() > 0"},
    "canHealOrLifesteal": {"kind": "data", "src": "Item.gd:5363-5364",
                           "doc": "descriptor.hasParam(heal/lifesteal)"},
    "hasInventoryDuration": {"kind": "data", "src": "Item.gd:5675-5676",
                             "doc": "descriptor.hasParam(dur)"},
    "hasStartofBattle": {"kind": "code", "src": "Item.gd:3374-3375",
                         "doc": "has_method(onCombatStart)"},
    "reactsToCharges": {"kind": "code", "src": "Item.gd:5149-5150 + 500-503",
                        "doc": "has_method(onChargeReceived/onChargeLeft)"},
    "hasAttackEffect": {"kind": "code", "src": "Item.gd:4127-4130 + 500-503",
                        "doc": "has_method(onPreDealDamage_early/late/onDealtDamage)"},
    "canStartNewRecipe": {"kind": "runtime", "src": "Item.gd:5841-5842",
                          "doc": "not isBaseItem() and isAvailableForCrafting()（运行态）"},
}

SRC_ITEM_GD = "Items/Item.gd"

# 显式 unsupported 登记（解析面不支持的 canAffect* 函数体；禁止静默跳过）：
#   canAffectDraggedItem = UI 拖拽预览面（含 var 赋值语句），非星位真值面。
UNSUPPORTED_CAN_AFFECT: dict[tuple[str, str], str] = {
    ("Items/Item.gd", "canAffectDraggedItem"):
        "UI 拖拽预览（var 赋值语句），非星位真值面",
}


class SourceError(RuntimeError):
    """源码/数据面缺失或口径不符（硬报错，禁止静默回落）。"""


# ---------------------------------------------------------------------------
# .gd 源索引
# ---------------------------------------------------------------------------
_FUNC_RE = re.compile(
    r"^func ([A-Za-z_]\w*)\(([^)]*)\)(?:\s*->\s*[\w\[\]\.]+)?\s*:", re.M)
_EXTENDS_RE = re.compile(r"^extends\s*(.+)$", re.M)
_CLASS_RE = re.compile(r"^class_name\s+(\w+)", re.M)
_DESCR_VAR_RE = re.compile(
    r"^[ \t]*(?:onready\s+)?(?:var|const)\s+(\w+)\s*:?[=]?\s*"
    r"ItemBook\.getDescriptor\(\"([^\"]+)\"\)", re.M)


@dataclass(frozen=True)
class GdFunc:
    name: str
    params: tuple[str, ...]
    defaults: tuple[str | None, ...]
    body: str
    line: int


@dataclass
class GdFile:
    rel: str
    extends_raw: str | None
    class_name: str | None
    funcs: dict[str, GdFunc]
    desp_vars: dict[str, str]   # 局部变量名 → identifier（ItemBook.getDescriptor）
    text: str


def _split_params(raw: str) -> tuple[tuple[str, ...], tuple[str | None, ...]]:
    names: list[str] = []
    defaults: list[str | None] = []
    for p in raw.split(","):
        p = p.strip()
        if not p:
            continue
        default = None
        if "=" in p:
            p, default = p.split("=", 1)
            default = default.strip()
        name = p.split(":", 1)[0].strip()
        names.append(name)
        defaults.append(default)
    return tuple(names), tuple(defaults)


class VanillaIndex:
    """.gd 源索引：函数/继承链/class_name/局部 descriptor 变量。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        if not self.root.is_dir():
            raise SourceError(
                f"vanilla 源目录不存在：{self.root}（硬报错，禁止静默回落；"
                "任务 worktree 内请传 --source 或设 BPB_VANILLA_SRC）")
        self.files: dict[str, GdFile] = {}
        self._scan()
        self.by_stem: dict[str, str] = {}
        self.by_class: dict[str, str] = {}
        for rel, gd in self.files.items():
            stem = Path(rel).stem
            self.by_stem.setdefault(stem, rel)
            if gd.class_name:
                self.by_class.setdefault(gd.class_name, rel)

    def _scan(self) -> None:
        for gd in sorted(self.root.rglob("*.gd")):
            text = (gd.read_text(encoding="utf-8", errors="replace")
                    .replace("\r\n", "\n").replace("\r", "\n"))
            rel = str(gd.relative_to(self.root)).replace("\\", "/")
            ext = _EXTENDS_RE.search(text)
            cls = _CLASS_RE.search(text)
            funcs: dict[str, GdFunc] = {}
            ms = list(_FUNC_RE.finditer(text))
            for m in ms:
                start = m.end()
                nxt = re.search(r"^func ", text[start:], re.M)
                end = start + nxt.start() if nxt else len(text)
                line = text[: m.start()].count("\n") + 1
                names, defaults = _split_params(m.group(2))
                funcs.setdefault(m.group(1), GdFunc(
                    name=m.group(1), params=names, defaults=defaults,
                    body=text[start:end], line=line))
            self.files[rel] = GdFile(
                rel=rel, extends_raw=ext.group(1).strip() if ext else None,
                class_name=cls.group(1) if cls else None, funcs=funcs,
                desp_vars={m.group(1): m.group(2)
                           for m in _DESCR_VAR_RE.finditer(text)},
                text=text)

    def parent_rel(self, rel: str) -> str | None:
        gd = self.files.get(rel)
        if gd is None:
            return None
        if not gd.extends_raw:
            # 无 extends 的物品脚本（解包面缺失/隐式继承）→ 基类 Item
            if rel.startswith("Items/") and "/Animations/" not in rel:
                return SRC_ITEM_GD
            return None
        raw = gd.extends_raw.strip()
        if raw.startswith('"') and raw.rstrip().endswith('"'):
            rel2 = raw.strip().strip('"').replace("res://", "")
            return rel2 if rel2 in self.files else None
        first = raw.split()[0].rstrip(":")
        if first in self.by_class:
            return self.by_class[first]
        if first in self.by_stem:
            return self.by_stem[first]
        return None

    def chain(self, rel: str | None) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        cur = rel
        while cur and cur not in seen:
            seen.add(cur)
            out.append(cur)
            cur = self.parent_rel(cur)
        return out

    def find_method(self, rel: str | None, name: str) -> tuple[str, GdFunc] | None:
        for r in self.chain(rel):
            f = self.files[r].funcs.get(name)
            if f is not None:
                return r, f
        return None

    def method_present(self, rel: str | None, name: str) -> bool:
        return self.find_method(rel, name) is not None


# ---------------------------------------------------------------------------
# 场景 → 脚本（gid 级：ItemBook.gd:762-800 场景路径规则）
# ---------------------------------------------------------------------------
_TS_EXT_RE = re.compile(
    r'\[ext_resource path="res://([^"]+)" type="([^"]+)" id=(\d+)\]')
_TS_NODE_RE = re.compile(r"\[node ([^\]]*)\]")
_TS_SCRIPT_RE = re.compile(r"script = ExtResource\(\s*(\d+)\s*\)")
_TS_INSTANCE_RE = re.compile(r"instance=ExtResource\(\s*(\d+)\s*\)")


class SceneMap:
    """gid → 脚本 rel（.tscn 根节点 script / 沿 instance 基场景回退）。"""

    def __init__(self, extracted_dir: Path, index: VanillaIndex,
                 scene_paths: dict[int, str] | None = None):
        self.extracted = Path(extracted_dir)
        if not self.extracted.is_dir():
            raise SourceError(f"extracted 目录不存在：{self.extracted}（硬报错）")
        self.index = index
        self.scene_paths = scene_paths or {}
        self._cache: dict[str, str | None] = {}
        self.unresolved: list[int] = []

    def scene_rel(self, identifier: str, main_type: str) -> str | None:
        """ItemBook.gd:762-800 场景定位规则；不存在 → None（未发布/非实装件）。"""
        base = identifier.replace(" ", "")
        mtype = main_type.replace(" ", "")
        if mtype == "Gem":
            cand = f"Items/Gems/{base}.tscn"
        else:
            cand = f"Items/{base}.tscn"
        if (self.extracted / cand).exists():
            return cand
        if mtype == "ChessPiece":
            cand = f"Items/Exclusive/Chess/{base}.tscn"
        else:
            cand = f"Items/Exclusive/{base}.tscn"
        if (self.extracted / cand).exists():
            return cand
        cand = f"Items/Exclusive/Unreleased/{base}.tscn"
        if (self.extracted / cand).exists():
            return cand
        return None

    def script_rel_for_scene(self, scene_rel: str, _depth: int = 0) -> str | None:
        if scene_rel in self._cache:
            return self._cache[scene_rel]
        path = self.extracted / scene_rel
        if not path.exists() or _depth > 8:
            self._cache[scene_rel] = None
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
        ext: dict[str, tuple[str, str]] = {}
        for m in _TS_EXT_RE.finditer(text):
            ext[m.group(3)] = (m.group(1), m.group(2))
        node = _TS_NODE_RE.search(text)
        result: str | None = None
        if node is not None:
            seg = text[node.start():]
            nxt = re.search(r"\n\[node ", seg)
            block = seg[: nxt.start()] if nxt else seg
            sm = _TS_SCRIPT_RE.search(block)
            if sm is not None:
                rp = ext.get(sm.group(1))
                if rp and rp[1] == "Script":
                    rel = rp[0]
                    result = rel if rel in self.index.files else None
            else:
                im = _TS_INSTANCE_RE.search(block)
                if im is not None:
                    rp = ext.get(im.group(1))
                    if rp and rp[1] == "PackedScene":
                        result = self.script_rel_for_scene(rp[0], _depth + 1)
        self._cache[scene_rel] = result
        return result

    def script_rel(self, gid: int, identifier: str, main_type: str) -> str | None:
        scene = self.scene_paths.get(gid) or self.scene_rel(identifier, main_type)
        if scene is None:
            return None
        rel = self.script_rel_for_scene(scene)
        if rel is None and gid not in self.unresolved:
            self.unresolved.append(gid)
        return rel


# ---------------------------------------------------------------------------
# 表达式解析（GDScript 子集 → IR）
# ---------------------------------------------------------------------------
class ParseError(Exception):
    pass


@dataclass(frozen=True)
class Lit:
    value: bool


@dataclass(frozen=True)
class Num:
    value: float


@dataclass(frozen=True)
class Str:
    value: str


@dataclass(frozen=True)
class Ref:
    """点分路径：('Type','Holy')、('Rarity','Epic')、('ItemBook','flameDescriptor')、
    ('descriptor',)、('item',)、('self',)、('pieceColor',)…"""
    path: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    fn: tuple[str, ...]
    args: tuple[object, ...]


@dataclass(frozen=True)
class Attr:
    obj: object
    name: str


@dataclass(frozen=True)
class Index:
    obj: object
    key: object


@dataclass(frozen=True)
class Unary:
    op: str
    expr: object


@dataclass(frozen=True)
class Binary:
    op: str
    left: object
    right: object


@dataclass(frozen=True)
class Ite:
    cond: object
    then: object
    other: object


@dataclass(frozen=True)
class Let:
    """`var name=expr` 局部声明（S5.324 批 2；Gem.hasCooldown 等）。"""
    name: str
    value: object | None
    body: object


@dataclass(frozen=True)
class Match:
    """`match subject:` 语句（S5.324 批 2；SpintoWin.gainsStack 等）。

    cases: ((patterns, body), …)；patterns 为空元组 = 通配 `_`。
    default: subject 无命中时继续执行的语句（match 块之后）。
    """
    subject: object
    cases: tuple
    default: object


@dataclass(frozen=True)
class Method:
    """链式调用 `obj.name(args)`（S5.324 批 2；socket.getItem().isWeapon()）。"""
    obj: object
    name: str
    args: tuple[object, ...]


_TOK_RE = re.compile(r"""
    (?P<space>\s+)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<name>[A-Za-z_]\w*)
  | (?P<op>\|\||&&|==|!=|>=|<=|[&|^~]|[-+*/%<>=!\[\](),.:])
""", re.X)
_KEYWORDS = {"and", "or", "not", "in", "is", "true", "false", "self", "null"}


def _strip_comment(line: str) -> str:
    out = []
    quote = None
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out)


def _tokenize(text: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = _TOK_RE.match(text, pos)
        if m is None:
            raise ParseError(f"无法识别字符 {text[pos]!r} @ {text[pos:pos + 20]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "space":
            continue
        val = m.group()
        if kind == "name" and val in _KEYWORDS:
            kind = "kw"
        toks.append((kind, val))
    return toks


class _P:
    """递归下降解析（布尔/比较/位/算术/成员/调用/索引子集）。"""

    def __init__(self, toks: list[tuple[str, str]]):
        self.toks = toks
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self) -> tuple[str, str]:
        t = self.peek()
        if t is None:
            raise ParseError("表达式意外结束")
        self.i += 1
        return t

    def accept(self, kind: str, val: str | None = None) -> bool:
        t = self.peek()
        if t and t[0] == kind and (val is None or t[1] == val):
            self.i += 1
            return True
        return False

    def expect(self, kind: str, val: str | None = None) -> tuple[str, str]:
        t = self.next()
        if t[0] != kind or (val is not None and t[1] != val):
            raise ParseError(f"期望 {kind} {val!r}，得到 {t!r}")
        return t

    def parse(self) -> object:
        e = self.parse_or()
        if self.peek() is not None:
            raise ParseError(f"表达式尾部残留 {self.toks[self.i:]!r}")
        return e

    def parse_or(self) -> object:
        left = self.parse_and()
        while True:
            t = self.peek()
            if t and ((t[0] == "kw" and t[1] == "or") or (t[0] == "op" and t[1] == "||")):
                self.i += 1
                left = Binary("or", left, self.parse_and())
            else:
                return left

    def parse_and(self) -> object:
        left = self.parse_not()
        while True:
            t = self.peek()
            if t and ((t[0] == "kw" and t[1] == "and") or (t[0] == "op" and t[1] == "&&")):
                self.i += 1
                left = Binary("and", left, self.parse_not())
            else:
                return left

    def parse_not(self) -> object:
        t = self.peek()
        if t and ((t[0] == "kw" and t[1] == "not") or (t[0] == "op" and t[1] == "!")):
            self.i += 1
            return Unary("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self) -> object:
        left = self.parse_bitor()
        while True:
            t = self.peek()
            if t is None:
                return left
            if t[0] == "kw" and t[1] in ("in", "is"):
                self.i += 1
                left = Binary(t[1], left, self.parse_bitor())
            elif t[0] == "op" and t[1] in ("==", "!=", ">", "<", ">=", "<="):
                self.i += 1
                left = Binary(t[1], left, self.parse_bitor())
            else:
                return left

    def parse_bitor(self) -> object:
        left = self.parse_bitand()
        while self.accept("op", "|"):
            left = Binary("|", left, self.parse_bitand())
        return left

    def parse_bitand(self) -> object:
        left = self.parse_add()
        while self.accept("op", "&"):
            left = Binary("&", left, self.parse_add())
        return left

    def parse_add(self) -> object:
        left = self.parse_unary()
        while True:
            t = self.peek()
            if t and t[0] == "op" and t[1] in ("+", "-"):
                self.i += 1
                left = Binary(t[1], left, self.parse_unary())
            else:
                return left

    def parse_unary(self) -> object:
        t = self.peek()
        if t and t[0] == "op" and t[1] == "-":
            self.i += 1
            return Unary("-", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self) -> object:
        t = self.peek()
        if t is None:
            raise ParseError("表达式意外结束")
        kind, val = t
        if kind == "number":
            self.i += 1
            return Num(float(val))
        if kind == "string":
            self.i += 1
            return Str(val[1:-1])
        if kind == "op" and val == "(":
            self.i += 1
            e = self.parse_or()
            self.expect("op", ")")
            return self._postfix(e)
        if kind == "kw" and val in ("true", "false"):
            self.i += 1
            return Lit(val == "true")
        if kind == "kw" and val == "self":
            self.i += 1
            return Ref(("self",))
        if kind == "kw" and val == "null":
            self.i += 1
            return Ref(("null",))
        if kind == "op" and val == ".":
            # 前导点 = 父类方法/属性（Whetstone3.gd:6 `.canAffect(item)`）
            self.i += 1
            name = self.expect("name")[1]
            if self.accept("op", "("):
                return self._postfix(Call(("super", name), self._args()))
            return self._postfix(Attr(Ref(("self",)), name))
        if kind == "name":
            self.i += 1
            path = [val]
            while self.peek() == ("op", "."):
                save = self.i
                self.i += 1
                nxt = self.peek()
                if nxt and nxt[0] == "name":
                    path.append(nxt[1])
                    self.i += 1
                else:
                    self.i = save
                    break
            base: object
            if self.accept("op", "("):
                base = Call(tuple(path), self._args())
            else:
                base = Ref(tuple(path))
            return self._postfix(base)
        raise ParseError(f"无法解析主表达式 {t!r}")

    def _args(self) -> tuple[object, ...]:
        args: list[object] = []
        if self.accept("op", ")"):
            return ()
        while True:
            args.append(self.parse_or())
            if self.accept("op", ","):
                continue
            self.expect("op", ")")
            return tuple(args)

    def _postfix(self, base: object) -> object:
        while True:
            t = self.peek()
            if t == ("op", "["):
                self.i += 1
                key = self.parse_or()
                self.expect("op", "]")
                base = Index(base, key)
            elif t == ("op", "."):
                # 链式成员（S5.324 批 2）：`call().name` / `call().name(args)`
                # （名字路径链已由 parse_primary 消费；此处只管调用/括号后的成员）
                save = self.i
                self.i += 1
                nxt = self.peek()
                if nxt and nxt[0] == "name":
                    name = nxt[1]
                    self.i += 1
                    if self.accept("op", "("):
                        base = Method(base, name, self._args())
                    else:
                        base = Attr(base, name)
                else:
                    self.i = save
                    return base
            else:
                return base


def parse_expr(text: str) -> object:
    toks = _tokenize(_strip_comment(text))
    if not toks:
        raise ParseError("空表达式")
    return _P(toks).parse()


# ---- 语句块 → 值表达式（if/else/return/pass 子集）----
# 续行判定：末字符是运算符（`and`/`or` 需词边界——否则 "Armor"/"Band" 
# 等标识符尾会被误判为续行，S5.324 批 2 修：Gem.getGemMode 曾被并成
# "return GemMode.Armor else:"）。
_OP_TAIL = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:and|or)|[+\-*/%&|,<>=!]|==|!=|>=|<=)\s*$")


def _logical_lines(body: str) -> list[tuple[int, str]]:
    raw_lines = body.split("\n")
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i].expandtabs(1)
        if not line.strip():
            i += 1
            continue
        indent = len(line) - len(line.lstrip())
        text = _strip_comment(line.strip()).strip()
        depth = 0
        while i + 1 < len(raw_lines):
            depth = text.count("(") - text.count(")")
            if depth > 0 or _OP_TAIL.search(text):
                i += 1
                nxt = _strip_comment(raw_lines[i].expandtabs(1).strip()).strip()
                text = text + " " + nxt
                continue
            break
        out.append((indent, text))
        i += 1
    return out


def _split_top_commas(text: str) -> list[str]:
    """顶层逗号分割（括号/引号内不分割；match 多模式行用）。"""
    out: list[str] = []
    depth = 0
    quote = None
    cur = []
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        out.append(tail)
    return [p for p in out if p]


_VAR_RE = re.compile(r"var\s+([A-Za-z_]\w*)\s*(?::\s*([^=]+?))?\s*(?:=\s*(.+))?$")


def _parse_var_decl(text: str) -> tuple[str, str | None]:
    """`var name[: type][= expr]` → (name, expr_text|None)（S5.324 批 2）。"""
    m = _VAR_RE.match(text)
    if m is None:
        raise ParseError(f"无法解析 var 声明：{text!r}")
    return m.group(1), (m.group(3).strip() if m.group(3) else None)


def _parse_stmt_value(text: str) -> object:
    if text == "pass":
        return Lit(True)
    if text.startswith("return"):
        rest = text[len("return"):].strip()
        if not rest:
            return Lit(True)
        return parse_expr(rest)
    raise ParseError(f"不支持的语句：{text!r}")


def parse_block(body: str) -> object:
    stmts = _logical_lines(body)
    if not stmts:
        raise ParseError("空函数体")
    node, idx = _seq(stmts, 0, stmts[0][0])
    if idx != len(stmts):
        raise ParseError(f"块解析残留：{stmts[idx:]!r}")
    return node


def _seq(stmts: list[tuple[int, str]], i: int, indent: int) -> tuple[object, int]:
    if i >= len(stmts) or stmts[i][0] < indent:
        return Lit(True), i
    ind, text = stmts[i]
    if ind > indent:
        raise ParseError(f"意外缩进 {stmts[i]!r}")
    if text.startswith("if "):
        cond_text, inline, _tail = _split_if(text)
        if inline is not None:
            then_node = _parse_stmt_value(inline)
            other, j = _seq(stmts, i + 1, indent)
            return Ite(parse_expr(cond_text), then_node, other), j
        child_indent = stmts[i + 1][0] if i + 1 < len(stmts) else indent + 1
        then_node, j = _seq(stmts, i + 1, child_indent)
        other: object = Lit(True)
        if j < len(stmts) and stmts[j][0] == indent:
            nxt_text = stmts[j][1]
            if nxt_text.startswith("else:"):
                following = stmts[j + 1:]
                child2 = following[0][0] if following else indent + 1
                other, j = _seq(stmts, j + 1, child2)
            elif nxt_text.startswith("elif "):
                other, jj = _seq([(indent, "if " + nxt_text[5:])] + stmts[j + 1:],
                                 0, indent)
                j = j + jj
            else:
                other, j = _seq(stmts, j, indent)
        return Ite(parse_expr(cond_text), then_node, other), j
    if text.startswith("var "):
        name, expr_text = _parse_var_decl(text)
        value = parse_expr(expr_text) if expr_text else None
        rest, j = _seq(stmts, i + 1, indent)
        return Let(name, value, rest), j
    if text.startswith("match ") and text.rstrip().endswith(":"):
        subject_text = text[len("match "):].rstrip()[:-1].strip()
        k = i + 1
        cases: list[tuple[tuple[object, ...], object]] = []
        while k < len(stmts) and stmts[k][0] > indent:
            c_ind, c_text = stmts[k]
            if not c_text.rstrip().endswith(":"):
                raise ParseError(f"match 分支行缺少冒号：{c_text!r}")
            pat_part = c_text.rstrip()[:-1].strip()
            k += 1
            body_indent = (stmts[k][0] if k < len(stmts) and stmts[k][0] > c_ind
                           else c_ind + 1)
            body, k = _seq(stmts, k, body_indent)
            if pat_part == "_":
                cases.append(((), body))
            else:
                pats = tuple(parse_expr(p) for p in _split_top_commas(pat_part))
                cases.append((pats, body))
        default, j = _seq(stmts, k, indent)
        return Match(parse_expr(subject_text), tuple(cases), default), j
    if text.startswith("return"):
        return _parse_stmt_value(text), i + 1
    if text == "pass":
        return _seq(stmts, i + 1, indent)
    raise ParseError(f"不支持的语句：{text!r}")


def _split_if(text: str) -> tuple[str, str | None, str]:
    depth = 0
    for k, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == ":" and depth == 0:
            cond = text[3:k].strip()
            rest = text[k + 1:].strip()
            return cond, (rest or None), text[k + 1:]
    raise ParseError(f"if 语句缺冒号：{text!r}")


# ---------------------------------------------------------------------------
# 数据面（CSV → ItemFacts）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ItemFacts:
    gid: int
    identifier: str
    types: frozenset[str]
    tag_bits: int
    gain_bits: int
    use_bits: int
    remove_bits: int
    cd: float
    block: float
    min_dam: float
    max_dam: float
    stamina_cost: float
    chance: float
    chance2: float
    rarity: str
    classes: int
    random_unique: bool
    param_names: frozenset[str]
    param_bases: frozenset[str]
    crafted: bool
    can_activate: bool
    main_type: str
    demo: str
    in_master: bool

    def has_type(self, name: str) -> bool:
        return name in self.types

    def has_tag(self, name: str) -> bool:
        return bool(self.tag_bits & TAG_BITS.get(name, 0))


def main_type_mapping(raw: str) -> tuple[str, ...]:
    """CSV type 列 → descriptor.types（ItemBook.gd:738-751）。"""
    if raw == "Melee Weapon":
        return ("Weapon", "Melee")
    if raw == "Ranged Weapon":
        return ("Weapon", "Ranged")
    key = raw.replace(" ", "")
    if key not in TYPE_NAMES:
        raise SourceError(f"CSV type 列未知取值 {raw!r}（ItemBook getEnu 口径）")
    return (key,)


def _flags(words: str, table: dict[str, int]) -> int:
    bits = 0
    for w in (words or "").replace(" ", "").split(","):
        if w:
            if w not in table:
                raise SourceError(f"CSV 词面未知：{w!r}（枚举表 {sorted(table)}）")
            bits += table[w]
    return bits


def _num(raw: str | None, default: float = 0.0) -> float:
    """Godot String.float() 口径：取前导数值（如 '25:cleanse' → 25.0）。"""
    raw = (raw or "").strip()
    if not raw:
        return default
    m = re.match(r"[-+]?\d+(?:\.\d+)?", raw)
    return float(m.group()) if m else default


def _param_names(row: dict) -> frozenset[str]:
    """p1-p10 命名参数（ItemBook.gd:855-874 + Table.gd:81-89 getParamName）。"""
    out: set[str] = set()
    for i in range(1, 11):
        cell = (row.get(f"p{i}") or "").strip()
        if not cell:
            continue
        if "," in cell:
            for part in cell.split(","):
                if ":" in part:
                    name = part.split(":", 1)[1].strip()
                    if name:
                        out.add(name)
        elif ":" in cell:
            out.add(cell.split(":", 1)[1].strip())
    return frozenset(out)


def _classes_of(row: dict, types: frozenset[str]) -> int:
    """ItemBook.gd:884-930 shop 列 → classes（StuffedClasses 位）。"""
    shop = (row.get("shop") or "").strip()
    if shop == "":
        return STUFFED_NEUTRAL
    if shop == "no":
        return STUFFED_NONE
    if shop in ("unique", "special"):
        return STUFFED_NEUTRAL
    if ">" in shop:
        return CLASS_BITS[shop.split(">")[0]]
    if "Skill" in types:
        bits = STUFFED_NONE
        for part in shop.split(" ")[0].split(","):
            if part in CLASS_BITS:
                bits += CLASS_BITS[part]
            elif part == "Neutral":
                bits += STUFFED_NEUTRAL
        return bits
    if shop in CLASS_BITS:
        return CLASS_BITS[shop]
    raise SourceError(f"CSV shop 列未知取值 {shop!r}")


def _crafted_names(rows: list[dict]) -> frozenset[str]:
    """isCraftedItem（ItemDescriptor.gd:257-258）：CSV recipes 产物 + Cauldron 强化药水。"""
    out: set[str] = set()
    for r in rows:
        for cell in (r.get("recipes") or "").split(","):
            cell = cell.strip()
            if ">" in cell:
                out.add(cell.split(">", 1)[1].strip().rstrip("*"))
    potions = {r["name"] for r in rows if r.get("type") == "Potion"}
    names = {r["name"] for r in rows}
    for p in potions:
        if "Strong " + p in names:
            out.add("Strong " + p)
    return frozenset(out)


class FactsTable:
    """CSV → gid 级 ItemFacts（数据面口径同 sim/catalog.py）。"""

    def __init__(self, csv_path: Path, master_gids: set[int] | None = None):
        self.csv_path = Path(csv_path)
        if not self.csv_path.is_file():
            raise SourceError(f"CSV 不存在：{self.csv_path}（硬报错）")
        with self.csv_path.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        if not rows:
            raise SourceError(f"CSV 空表：{self.csv_path}")
        crafted = _crafted_names(rows)
        master = master_gids or set()
        self.by_gid: dict[int, ItemFacts] = {}
        self.by_name: dict[str, int] = {}
        for r in rows:
            gid = int(r["id"])
            ident = r["name"]
            types = main_type_mapping(r["type"])
            extra = tuple(t.strip().replace(" ", "")
                          for t in (r.get("extraTypes") or "").split(",") if t.strip())
            for t in extra:
                if t not in TYPE_NAMES:
                    raise SourceError(f"CSV extraTypes 未知取值 {t!r}（{ident}）")
            all_types = frozenset(types + extra)
            pnames = _param_names(r)
            facts = ItemFacts(
                gid=gid, identifier=ident, types=all_types,
                tag_bits=_flags(r.get("tags", ""), TAG_BITS),
                gain_bits=_flags(r.get("gain", ""), STACK_BITS),
                use_bits=_flags(r.get("use", ""), STACK_BITS),
                remove_bits=_flags(r.get("remove", ""), STACK_BITS),
                cd=_num((r.get("cd") or "").split(",")[0]),
                block=_num(r.get("block")),
                min_dam=_num(r.get("minDam")),
                max_dam=_num(r.get("maxDam")),
                stamina_cost=_num(r.get("staminaCost")),
                chance=_num(r.get("chance")),
                chance2=_num(r.get("chance2")),
                rarity=(r.get("rarity") or "").strip(),
                classes=_classes_of(r, all_types),
                random_unique=(r.get("shop") or "").strip() == "unique",
                param_names=pnames,
                param_bases=frozenset(n.split("_", 1)[0] for n in pnames),
                crafted=ident in crafted,
                can_activate=(r.get("canActivate") or "").strip() != "no",
                main_type=r["type"],
                demo=(r.get("demo") or "").strip(),
                in_master=gid in master,
            )
            self.by_gid[gid] = facts
            self.by_name[ident] = gid
        self.gids: tuple[int, ...] = tuple(sorted(self.by_gid))


def item_book_descriptors(index: VanillaIndex) -> dict[str, str]:
    """Sheets/ItemBook.gd 中 `<name>Descriptor=getDescriptor("X")` → 变量名→identifier。"""
    rel = "Sheets/ItemBook.gd"
    gd = index.files.get(rel)
    if gd is None:
        raise SourceError(f"缺少 {rel}（descriptor 引用面无法解析）")
    pat = re.compile(r"\b(\w+)\s*=\s*getDescriptor\(\"([^\"]+)\"\)")
    return {m.group(1): m.group(2) for m in pat.finditer(gd.text)}


# ---------------------------------------------------------------------------
# 三值求值
# ---------------------------------------------------------------------------
UNKNOWN = "\x00unknown"
UNSUPPORTED = "\x00unsupported"


@dataclass(frozen=True)
class Tri:
    value: bool | None
    reasons: tuple[str, ...] = ()

    def __and__(self, other: "Tri") -> "Tri":
        if self.value is False or other.value is False:
            rs = (self.reasons if self.value is False else ()) + \
                 (other.reasons if other.value is False else ())
            return Tri(False, _uniq(rs))
        if self.value is True and other.value is True:
            return Tri(True, _uniq(self.reasons + other.reasons))
        return Tri(None, _uniq(self.reasons + other.reasons))

    def __or__(self, other: "Tri") -> "Tri":
        if self.value is True or other.value is True:
            rs = (self.reasons if self.value is True else ()) + \
                 (other.reasons if other.value is True else ())
            return Tri(True, _uniq(rs))
        if self.value is False and other.value is False:
            return Tri(False, _uniq(self.reasons + other.reasons))
        return Tri(None, _uniq(self.reasons + other.reasons))

    def negate(self) -> "Tri":
        return Tri(None if self.value is None else (not self.value), self.reasons)


def _uniq(items) -> tuple[str, ...]:
    return tuple(sorted(set(items)))


def tri(value: bool | None, *reasons: str) -> Tri:
    return Tri(value, _uniq(reasons))


class _RT:
    """运行态未知标记（带原因串）。"""

    __slots__ = ("why",)

    def __init__(self, why: str):
        self.why = why

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"RT({self.why})"


class _T:
    pass


TARGET = _T()   # `item` 标记
SELF = _T()     # `self` 标记


class _Inst:
    """实例绑定代理（S5.324 批 2）：uid + gid + attrs。

    attrs = 实例属性/方法值表（由调用方按单一来源装配提供；值可为 bool/int/
    str/None/容器/`_Inst`/可调用）。方法调用优先查 attrs 值；未提供 → _RT。
    """

    __slots__ = ("uid", "gid", "attrs")

    def __init__(self, uid: str, gid: int, attrs: dict | None = None):
        self.uid = str(uid)
        self.gid = int(gid)
        self.attrs = dict(attrs or {})

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Inst({self.uid} gid={self.gid})"


@dataclass
class EvalCtx:
    """求值上下文：item=target；self=当前方法体主体；owner=星主（谓词所有者）。

    owner_inst/target_inst（S5.324 批 2）：实例绑定；为 None 时行为与静态面一致。
    """
    owner_gid: int
    target_gid: int
    self_gid: int
    self_rel: str | None
    target_rel: str | None = None
    params: dict[str, object] = field(default_factory=dict)
    owner_inst: "_Inst | None" = None
    target_inst: "_Inst | None" = None
    self_inst: "_Inst | None" = None

    def derive(self, **kw) -> "EvalCtx":
        """复制上下文（继承实例绑定；S5.324）。"""
        out = EvalCtx(owner_gid=self.owner_gid, target_gid=self.target_gid,
                      self_gid=self.self_gid, self_rel=self.self_rel,
                      target_rel=self.target_rel, params=dict(self.params),
                      owner_inst=self.owner_inst, target_inst=self.target_inst,
                      self_inst=self.self_inst)
        for k, v in kw.items():
            setattr(out, k, v)
        return out


class PredicateEvaluator:
    """IR 求值 + 目标脚本链 helper 覆写派发（base 体也按源码解析求值）。"""

    def __init__(self, index: VanillaIndex, facts: FactsTable, scenes: SceneMap,
                 book_desc: dict[str, str] | None = None):
        self.index = index
        self.facts = facts
        self.scenes = scenes
        self.book_desc = book_desc if book_desc is not None else item_book_descriptors(index)
        self._parse_cache: dict[tuple[str, str], tuple[object | None, str | None]] = {}
        self._stack: list[tuple[str, str, int]] = []
        self._rel_cache: dict[int, str | None] = {}

    # ---- 目标/源脚本链 ----
    def rel_of(self, gid: int) -> str | None:
        if gid in self._rel_cache:
            return self._rel_cache[gid]
        f = self.facts.by_gid.get(gid)
        rel = None
        if f is not None:
            rel = self.scenes.script_rel(gid, f.identifier, f.main_type)
        self._rel_cache[gid] = rel
        return rel

    def parse_body(self, rel: str, name: str) -> tuple[object | None, str | None]:
        key = (rel, name)
        if key in self._parse_cache:
            return self._parse_cache[key]
        gd = self.index.files.get(rel)
        fn = gd.funcs.get(name) if gd else None
        if fn is None:
            self._parse_cache[key] = (None, f"missing:{rel}:{name}")
            return self._parse_cache[key]
        try:
            self._parse_cache[key] = (parse_block(fn.body), None)
        except ParseError as exc:
            self._parse_cache[key] = (None, f"parse:{rel}:{name}:{exc}")
        return self._parse_cache[key]

    # ---- 顶层：谓词体 → Tri ----
    def is_affected(self, owner_gid: int, target_gid: int, body_node: object,
                    owner_inst: "_Inst | None" = None,
                    target_inst: "_Inst | None" = None) -> Tri:
        """谓词体求值（S5.324：可带实例绑定，无绑定 = 静态面语义）。"""
        ctx = self._top_ctx(owner_gid, target_gid, owner_inst, target_inst)
        return self.evaluate(body_node, ctx)

    def channel_body(self, gid: int, channel: str) -> tuple[object | None, str | None]:
        """owner × 通道 → 解析后的谓词体（实例级 resolve 用；硬错无回落）。"""
        fn = CHANNEL_FUNCS.get(channel)
        if fn is None:
            return None, f"channel:{channel}"
        rel = self.rel_of(gid)
        found = self.index.find_method(rel or SRC_ITEM_GD, fn)
        if found is None:
            return None, f"missing:{fn}"
        return self.parse_body(found[0], fn)

    def eval_body_owner(self, owner_gid: int, body_node: object,
                        params: dict[str, object] | None = None) -> Tri:
        """星主级函数体（affectsEmpty / isAffectingDistinct）求值。"""
        ctx = self._top_ctx(owner_gid, owner_gid)
        if params:
            ctx.params.update(params)
        return self.evaluate(body_node, ctx)

    def _top_ctx(self, owner_gid: int, target_gid: int,
                 owner_inst: "_Inst | None" = None,
                 target_inst: "_Inst | None" = None) -> EvalCtx:
        return EvalCtx(owner_gid=owner_gid, target_gid=target_gid,
                       target_rel=self.rel_of(target_gid),
                       self_gid=owner_gid, self_rel=self.rel_of(owner_gid),
                       owner_inst=owner_inst, target_inst=target_inst,
                       self_inst=owner_inst)

    # ---- 布尔求值 ----
    def evaluate(self, node: object, ctx: EvalCtx) -> Tri:
        if isinstance(node, Lit):
            return Tri(node.value)
        if isinstance(node, Ite):
            v = self._value_ite(node, ctx)
            return v if isinstance(v, Tri) else self._truthy(v, node)
        if isinstance(node, Let):
            v = self._value_let(node, ctx)
            return v if isinstance(v, Tri) else self._truthy(v, node)
        if isinstance(node, Match):
            v = self._value_match(node, ctx)
            return v if isinstance(v, Tri) else self._truthy(v, node)
        if isinstance(node, Binary) and node.op in ("and", "or"):
            left = self.evaluate(node.left, ctx)
            right = self.evaluate(node.right, ctx)
            return left & right if node.op == "and" else left | right
        if isinstance(node, Unary) and node.op == "not":
            return self.evaluate(node.expr, ctx).negate()
        v = self._resolve_value(node, ctx)
        return self._truthy(v, node)

    def _value_let(self, node: Let, ctx: EvalCtx) -> object:
        value = None if node.value is None else self._resolve_value(node.value, ctx)
        params = dict(ctx.params)
        params[node.name] = value
        return self._resolve_value(node.body, ctx.derive(params=params))

    def _value_ite(self, node: Ite, ctx: EvalCtx) -> object:
        """if/else 值语义（S5.324）：分支返回非布尔值（枚举/字符串）时不被转真值。"""
        cond = self.evaluate(node.cond, ctx)
        if cond.value is True:
            return self._resolve_value(node.then, ctx)
        if cond.value is False:
            return self._resolve_value(node.other, ctx)
        tv = self._resolve_value(node.then, ctx)
        ov = self._resolve_value(node.other, ctx)
        tt = tv if isinstance(tv, Tri) else self._truthy(tv, node.then)
        ot = ov if isinstance(ov, Tri) else self._truthy(ov, node.other)
        reasons = _uniq(cond.reasons + tt.reasons + ot.reasons)
        if tt.value is not None and tt.value == ot.value:
            if (tt.value is True and not isinstance(tv, Tri)
                    and not isinstance(ov, Tri) and tv == ov):
                return tv
            return Tri(tt.value, reasons)
        return Tri(None, reasons)

    def _value_match(self, node: Match, ctx: EvalCtx) -> object:
        subj = self._resolve_value(node.subject, ctx)
        if isinstance(subj, _RT):
            # 主题未决：分支选择不可判（实例级绑定后自会解开）
            return Tri(None, (subj.why or "match:subject",))
        for patterns, body in node.cases:
            if not patterns:                      # `_` 通配
                return self._resolve_value(body, ctx)
            for pat in patterns:
                pv = self._resolve_value(pat, ctx)
                eq = self._eq_value(subj, pv, ctx)
                if eq is True:
                    return self._resolve_value(body, ctx)
                if isinstance(eq, _RT):
                    return Tri(None, (str(eq.why),))
        return self._resolve_value(node.default, ctx)

    def _eval_ite(self, node: Ite, ctx: EvalCtx) -> Tri:
        cond = self.evaluate(node.cond, ctx)
        if cond.value is True:
            return self.evaluate(node.then, ctx)
        if cond.value is False:
            return self.evaluate(node.other, ctx)
        th = self.evaluate(node.then, ctx)
        el = self.evaluate(node.other, ctx)
        if th.value is not None and th.value == el.value:
            return Tri(th.value, _uniq(cond.reasons + th.reasons + el.reasons))
        return Tri(None, _uniq(cond.reasons + th.reasons + el.reasons))

    def _truthy(self, v: object, node: object) -> Tri:
        if isinstance(v, Tri):
            return v
        if isinstance(v, bool):
            return Tri(v)
        if isinstance(v, (int, float)):
            return Tri(bool(v))
        if v is None:
            return Tri(False)
        if isinstance(v, _Inst):
            return Tri(True)          # 绑定的对象引用（非空）→ 真
        if isinstance(v, _RT):
            return Tri(None, (v.why,))
        if isinstance(v, (set, frozenset, tuple, list, dict)):
            return Tri(None, (f"truthy:{type(v).__name__}",))
        return Tri(None, (f"truthy:{type(v).__name__}",))

    # ---- 值面 ----
    def _resolve_value(self, node: object, ctx: EvalCtx) -> object:
        if isinstance(node, Num):
            return node.value
        if isinstance(node, Str):
            return node.value
        if isinstance(node, Lit):
            return node.value
        if isinstance(node, Ref):
            return self._ref_value(node, ctx)
        if isinstance(node, Attr):
            return self._attr_value(node, ctx)
        if isinstance(node, Index):
            return self._index_value(node, ctx)
        if isinstance(node, Call):
            return self._call_value(node, ctx)
        if isinstance(node, Method):
            return self._method_value(node, ctx)
        if isinstance(node, Match):
            return self._value_match(node, ctx)
        if isinstance(node, Let):
            return self._value_let(node, ctx)
        if isinstance(node, Unary):
            if node.op == "not":
                return self.evaluate(node, ctx)
            inner = self._resolve_value(node.expr, ctx)
            if isinstance(inner, bool) or isinstance(inner, Tri) or isinstance(inner, _RT):
                return Tri(None, (f"neg:{type(inner).__name__}",))
            return -inner if isinstance(inner, (int, float)) else Tri(None, ("neg",))
        if isinstance(node, Binary):
            return self._binary_value(node, ctx)
        if isinstance(node, Ite):
            return self._value_ite(node, ctx)
        return Tri(None, (f"node:{type(node).__name__}",))

    def _ref_value(self, node: Ref, ctx: EvalCtx) -> object:
        path = node.path
        head = path[0]
        if path == ("item",):
            return TARGET
        if path == ("self",):
            return SELF
        if path == ("null",):
            return None
        if path == ("descriptor",):
            return ("descr", ctx.self_gid)
        if head == "descriptor":
            if len(path) == 2:
                return self._descr_field(ctx.self_gid, path[1])
            return _RT("ref:" + ".".join(path))
        if head == "item":
            if len(path) == 2 and path[1] == "descriptor":
                return ("descr", ctx.target_gid)
            if len(path) == 2 and ctx.target_inst is not None \
                    and path[1] in ctx.target_inst.attrs:
                return ctx.target_inst.attrs[path[1]]
            return _RT("item." + ".".join(path[1:]))
        if head == "Rarity" and len(path) == 2:
            return RARITY_VALUES[path[1]]
        if head == "Affected" and len(path) == 2:
            return AFFECTED_COLORS[path[1]]
        if head == "Type" and len(path) == 2:
            return ("enum", "Type", path[1])
        if head == "Tag" and len(path) == 2:
            return ("enum", "Tag", path[1])
        if head == "Stack" and len(path) == 2:
            return ("enum", "Stack", path[1])
        if head in ENUM_TABLES and len(path) == 2 \
                and path[1] in ENUM_TABLES[head]:
            return ("enum", head, path[1])
        if head == "Game":
            if len(path) >= 3 and path[1] in ("Classes_Full", "Classes"):
                # 枚举值 = 类索引（Game.gd:123-137 Classes_Full.Engineer=6）；
                # 位映射在 ItemDescriptor.stuffClassIndex（1<<idx，
                # Items/ItemDescriptor.gd:86-87/153-158）内做，调用点不得预移位。
                if path[2] in CLASS_NAMES:
                    return CLASS_NAMES.index(path[2])
                return _RT("Game." + ".".join(path[1:]))
            return _RT("Game." + ".".join(path[1:]))
        if head == "ItemBook":
            if len(path) == 1:
                return _RT("ItemBook")
            ident = self.book_desc.get(path[1])
            if ident is None:
                return _RT(f"ItemBook.{path[1]}")
            gid = self.facts.by_name.get(ident)
            return ("descr", gid) if gid is not None else _RT(f"ItemBook.{path[1]}")
        if len(path) == 1:
            if head == "dynamicTypes":
                return frozenset()   # 静态面：运行态注入类型不在数据面（meta 登记）
            if head in ctx.params:
                return ctx.params[head]
            if ctx.self_inst is not None and head in ctx.self_inst.attrs:
                # 实例绑定（S5.324 批 2）：self 侧属性/方法值（优先于静态默认值，
                # 如 placed / ringTypes / faceDirection / deck …）
                return ctx.self_inst.attrs[head]
            if ctx.self_rel:
                ident = self.index.files[ctx.self_rel].desp_vars.get(head)
                if ident is not None:
                    gid = self.facts.by_name.get(ident)
                    return ("descr", gid) if gid is not None else _RT(f"local:{head}")
            if head in PRESET_METHOD_VARS:
                # onready 缓存语义（Item.gd:500-503）= 实例 has_method →
                # 走实例脚本链（rel_of(self_gid)），不是定义文件 rel。
                rel = self.rel_of(ctx.self_gid) or ctx.self_rel
                return any(self.index.method_present(rel, m)
                           for m in PRESET_METHOD_VARS[head])
            if head in ("placed",):
                return True
            if head[:1].isupper():
                return ("class", head)
            return _RT(f"owner:{head}")
        if path[0] == "item":
            return _RT("item." + ".".join(path[1:]))
        return _RT("ref:" + ".".join(path))

    def _attr_value(self, node: Attr, ctx: EvalCtx) -> object:
        head = node.obj
        if isinstance(head, Ref) and head.path == ("item",):
            if node.name == "descriptor":
                return ("descr", ctx.target_gid)
            if ctx.target_inst is not None and node.name in ctx.target_inst.attrs:
                return ctx.target_inst.attrs[node.name]
            return _RT(f"item.{node.name}")
        if isinstance(head, Ref) and head.path == ("self",):
            if node.name == "descriptor":
                return ("descr", ctx.self_gid)
            if ctx.self_inst is not None and node.name in ctx.self_inst.attrs:
                return ctx.self_inst.attrs[node.name]
            return _RT(f"self.{node.name}")
        obj = self._resolve_value(node.obj, ctx)
        if isinstance(obj, tuple) and len(obj) == 2 and obj[0] == "descr":
            return self._descr_field(obj[1], node.name)
        if isinstance(obj, _Inst):
            if node.name in obj.attrs:
                return obj.attrs[node.name]
            return _RT(f"inst.{node.name}")
        if isinstance(obj, dict):
            return obj.get(node.name, _RT(f"dict.{node.name}"))
        if obj is TARGET:
            return _RT(f"item.{node.name}")
        if obj is SELF:
            return _RT(f"self.{node.name}")
        if isinstance(obj, _RT):
            return obj
        return _RT(f"attr:{node.name}")

    def _index_value(self, node: Index, ctx: EvalCtx) -> object:
        base = self._resolve_value(node.obj, ctx)
        key = self._resolve_value(node.key, ctx)
        if isinstance(base, dict):
            return base.get(key, _RT("index"))
        if isinstance(base, (list, tuple)) and isinstance(key, (int, float)):
            idx = int(key)
            return base[idx] if 0 <= idx < len(base) else _RT("index")
        if isinstance(base, (set, frozenset)):
            return key in base
        return _RT("index")

    def _descr_field(self, gid: int | None, name: str) -> object:
        if gid is None:
            return _RT(f"descr:none.{name}")
        f = self.facts.by_gid.get(gid)
        if f is None:
            return _RT(f"descr:{gid}.{name}")
        fields: dict[str, object] = {
            "types": f.types, "tags": f.tag_bits, "gainedStacks": f.gain_bits,
            "removedStacks": f.remove_bits, "usedStacks": f.use_bits,
            "cd": f.cd, "block": f.block, "minDam": f.min_dam, "maxDam": f.max_dam,
            "staminaCost": f.stamina_cost, "chance": f.chance, "chance2": f.chance2,
            "rarity": RARITY_VALUES.get(f.rarity, -1), "randomUniquePool": f.random_unique,
            "canActivate": f.can_activate, "classes": f.classes,
            "identifier": f.identifier, "name": f.identifier,
        }
        if name in fields:
            return fields[name]
        if name == "params":
            return _RT("descr.params")
        if name == "namedParams":
            return f.param_names
        return _RT(f"descr.{name}")

    # ---- 调用 ----
    def _inst_call(self, inst: _Inst, name: str, args: tuple[object, ...],
                   ctx: EvalCtx) -> object:
        """实例绑定方法调用（S5.324 批 2）：attrs 值/可调用；缺失 → _RT。"""
        if name in inst.attrs:
            v = inst.attrs[name]
            if callable(v):
                vals = [self._resolve_value(a, ctx) for a in args]
                return v(*vals)
            return v
        return _RT(f"inst.{name}")

    def _collection_call(self, obj: object, name: str,
                         args: tuple[object, ...], ctx: EvalCtx) -> object:
        """容器内建方法子集（Array/Dictionary；canAffect 链实际用点：empty）。"""
        vals = [self._resolve_value(a, ctx) for a in args]
        if name in ("empty", "is_empty"):
            return len(obj) == 0
        if name == "size":
            return len(obj)
        key = None
        if vals:
            key = _as_num(vals[0])
            if key is None:
                key = vals[0]
        if isinstance(obj, dict):
            if name in ("has", "has_all"):
                return key in obj
            if name == "get":
                return obj.get(key, vals[1] if len(vals) > 1 else None)
            return _RT(f"dict.{name}")
        if name == "has":
            return key in obj
        if name == "front":
            return obj[0] if obj else None
        if name == "back":
            return obj[-1] if obj else None
        if name == "find":
            try:
                return list(obj).index(key)
            except ValueError:
                return -1
        return _RT(f"arr.{name}")

    def _method_value(self, node: Method, ctx: EvalCtx) -> object:
        """链式方法调用 `obj.name(args)`（S5.324 批 2）。"""
        obj = self._resolve_value(node.obj, ctx)
        if obj is TARGET:
            return self._call_method(ctx.target_gid, ctx.target_rel, node.name,
                                     node.args, ctx, inst=ctx.target_inst)
        if obj is SELF:
            return self._call_method(ctx.self_gid, ctx.self_rel, node.name,
                                     node.args, ctx, inst=ctx.self_inst)
        if isinstance(obj, _Inst):
            return self._inst_call(obj, node.name, node.args, ctx)
        if isinstance(obj, tuple) and obj and obj[0] == "descr":
            return self._descr_call(obj[1], node.name, node.args, ctx)
        if isinstance(obj, _RT):
            return obj
        if isinstance(obj, (list, tuple, set, frozenset, dict)):
            return self._collection_call(obj, node.name, node.args, ctx)
        return _RT(f"call:{node.name}")

    def _call_value(self, node: Call, ctx: EvalCtx) -> object:
        fn = node.fn
        if fn[0] == "super":
            return self._call_method(ctx.self_gid, self._super_rel(ctx), fn[1],
                                     node.args, ctx, inst=ctx.self_inst)
        if len(fn) == 1:
            return self._call_method(ctx.self_gid, ctx.self_rel, fn[0], node.args,
                                     ctx, inst=ctx.self_inst)
        path, name = fn[:-1], fn[-1]
        obj = self._resolve_value(Ref(path), ctx)
        if obj is TARGET:
            return self._call_method(ctx.target_gid, ctx.target_rel, name,
                                     node.args, ctx, inst=ctx.target_inst)
        if obj is SELF:
            return self._call_method(ctx.self_gid, ctx.self_rel, name,
                                     node.args, ctx, inst=ctx.self_inst)
        if isinstance(obj, _Inst):
            return self._inst_call(obj, name, node.args, ctx)
        if isinstance(obj, tuple) and obj and obj[0] == "descr":
            return self._descr_call(obj[1], name, node.args, ctx)
        if isinstance(obj, _RT):
            return obj
        if isinstance(obj, (list, tuple, set, frozenset, dict)):
            return self._collection_call(obj, name, node.args, ctx)
        return _RT(f"call:{'.'.join(fn)}")

    def _super_rel(self, ctx: EvalCtx) -> str | None:
        if ctx.self_rel is None:
            return None
        return self.index.parent_rel(ctx.self_rel)

    def _inst_for(self, gid: int, ctx: EvalCtx, inst: "_Inst | None" = None) -> "_Inst | None":
        """方法派发目标 gid → 实例绑定（显式 inst 优先；S5.324）。"""
        if inst is not None:
            return inst
        if gid == ctx.self_gid:
            return ctx.self_inst
        if gid == ctx.target_gid:
            return ctx.target_inst
        if gid == ctx.owner_gid:
            return ctx.owner_inst
        return None

    def _call_method(self, gid: int, rel: str | None, name: str,
                     args: tuple[object, ...], ctx: EvalCtx,
                     inst: "_Inst | None" = None) -> object:
        inst = self._inst_for(gid, ctx, inst)
        found = self.index.find_method(rel or SRC_ITEM_GD, name)
        if found is not None:
            def_rel, fn = found
            node, why = self.parse_body(def_rel, name)
            if node is not None:
                key = (def_rel, name, gid)
                if key in self._stack:
                    return _RT(f"recursion:{def_rel}:{name}")
                params = self._bind_params(fn, args, ctx)
                if params is None:
                    return _RT(f"arity:{def_rel}:{name}")
                sub = ctx.derive(target_rel=ctx.target_rel, self_gid=gid,
                                 self_rel=def_rel, params=params,
                                 self_inst=inst)
                self._stack.append(key)
                try:
                    return self._resolve_value(node, sub)
                finally:
                    self._stack.pop()
            builtin = self._builtin(gid, rel, name, args, ctx)
            if isinstance(builtin, _RT) and builtin.why.startswith("helper:"):
                return _RT(str(why))
            return builtin
        if inst is not None and name in inst.attrs:
            return self._inst_call(inst, name, args, ctx)
        return self._builtin(gid, rel, name, args, ctx)

    def _bind_params(self, fn: GdFunc, args: tuple[object, ...],
                     ctx: EvalCtx) -> dict[str, object] | None:
        if len(args) > len(fn.params):
            return None
        out: dict[str, object] = {}
        for i, pname in enumerate(fn.params):
            if i < len(args):
                out[pname] = self._arg_value(args[i], ctx)
            else:
                default = fn.defaults[i] if i < len(fn.defaults) else None
                if default is None:
                    return None
                out[pname] = self._arg_value(parse_expr(default), ctx)
        return out

    def _arg_value(self, node: object, ctx: EvalCtx) -> object:
        return self._resolve_value(node, ctx)

    def _descr_call(self, gid: int | None, name: str, args: tuple[object, ...],
                    ctx: EvalCtx) -> object:
        f = self.facts.by_gid.get(gid) if gid is not None else None
        if f is None:
            return _RT(f"descr:none.{name}")
        vals = [self._resolve_value(a, ctx) for a in args]
        if name == "hasParam":
            # ItemDescriptor.hasParam = paramName in paramBases_inverted
            # （Items/ItemDescriptor.gd:100-108/144-145）：键 = 基名
            # paramName.get_slice("_", 0)，完整名不在键空间。
            if vals and isinstance(vals[0], str):
                return vals[0] in f.param_bases
            return _RT("hasParam:arg")
        if name == "isMeleeWeapon":
            return "Melee" in f.types and "Weapon" in f.types
        if name == "isRangedWeapon":
            return "Ranged" in f.types and "Weapon" in f.types
        if name == "isWeapon":
            return "Weapon" in f.types
        if name == "isBag":
            return "Bag" in f.types
        if name == "hasType":
            v = vals[0] if vals else None
            if isinstance(v, tuple) and v[0] == "enum":
                return f.has_type(v[2])
            return _RT("hasType:arg")
        if name == "hasTag":
            v = vals[0] if vals else None
            if isinstance(v, tuple) and v[0] == "enum":
                return bool(f.tag_bits & TAG_BITS.get(v[2], 0))
            return _RT("hasTag:arg")
        if name == "isClassItem":
            return f.classes not in (STUFFED_NEUTRAL, STUFFED_NONE)
        if name == "isAvailableFor":
            bits = vals[0] if vals else None
            if isinstance(bits, (int, float)):
                return bool(f.classes & (1 << int(bits)))
            return _RT("isAvailableFor:arg")
        if name == "isAvailableForStuffed":
            return _RT("isAvailableForStuffed")
        if name == "isCraftedItem":
            return f.crafted
        if name == "isNeutral":
            return f.classes == STUFFED_NEUTRAL
        if name == "getP":
            return _RT("descr.getP")
        if name == "hasParam":  # pragma: no cover - 防御
            return _RT("descr.hasParam")
        return _RT(f"descr.{name}")

    # ---- 基类内建（脚本无定义时；base 体已解析则不走这里）----
    def _builtin(self, gid: int, rel: str | None, name: str,
                 args: tuple[object, ...], ctx: EvalCtx) -> object:
        f = self.facts.by_gid.get(gid)
        if name == "has_method":
            vals = [self._resolve_value(a, ctx) for a in args]
            if vals and isinstance(vals[0], str):
                # GDScript has_method 作用于**实例**（脚本链），不是调用点所在
                # 定义文件的链；实例脚本缺失（未实装件）→ rel_fallback。
                rel = self.rel_of(gid) or rel
                return self.index.method_present(rel, vals[0])
            return _RT("has_method:arg")
        if name == "getP" or name.startswith("getP") and name[4:].isdigit():
            return _RT("params")
        if name == "canStartNewRecipe":
            return _RT("rt:canStartNewRecipe")
        if name == "getTypes":
            if f is None:
                return _RT(f"nofacts:{gid}")
            return f.types
        if name == "isAffectingDistinct":
            return _RT("rt:isAffectingDistinct")
        if name == "affectsEmpty":
            return _RT("rt:affectsEmpty")
        if name == "isA":
            want = args[0] if args else None
            if isinstance(want, tuple) and want and want[0] == "descr":
                return gid == want[1]
            return _RT("isA:arg")
        return _RT(f"helper:{name}")

    # ---- 二元/比较 ----
    def _binary_value(self, node: Binary, ctx: EvalCtx) -> object:
        op = node.op
        if op in ("and", "or") or op == "not":
            return self.evaluate(node, ctx)
        if op in ("==", "!="):
            return self._eval_eq(node, ctx, op)
        if op in (">", "<", ">=", "<="):
            return self._eval_cmp(node, ctx, op)
        if op == "in":
            return self._eval_in(node, ctx)
        if op == "is":
            return self._eval_is(node, ctx)
        if op == "&":
            lv = _as_num(self._resolve_value(node.left, ctx))
            rv = _as_num(self._resolve_value(node.right, ctx))
            if lv is not None and rv is not None:
                return int(lv) & int(rv)
            return _RT("bitand")
        if op == "|":
            lv = _as_num(self._resolve_value(node.left, ctx))
            rv = _as_num(self._resolve_value(node.right, ctx))
            if lv is not None and rv is not None:
                return int(lv) | int(rv)
            return _RT("bitor")
        if op in ("+", "-", "*", "/"):
            lv = self._resolve_value(node.left, ctx)
            rv = self._resolve_value(node.right, ctx)
            if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                if op == "+":
                    return lv + rv
                if op == "-":
                    return lv - rv
                if op == "*":
                    return lv * rv
                return lv / rv if rv else _RT("div0")
            return _RT(f"op:{op}")
        return _RT(f"op:{op}")

    def _eval_eq(self, node: Binary, ctx: EvalCtx, op: str) -> object:
        lv = self._resolve_value(node.left, ctx)
        rv = self._resolve_value(node.right, ctx)
        eq = self._eq_value(lv, rv, ctx)
        if isinstance(eq, _RT):
            return eq
        return bool(eq) if op == "==" else not bool(eq)

    def _entity_id(self, v: object, ctx: EvalCtx) -> str | None:
        """身份值 → uid（S5.324 批 2）：_Inst 直读；TARGET/SELF 标记 → 绑定实例。"""
        if isinstance(v, _Inst):
            return v.uid
        if v is TARGET and ctx.target_inst is not None:
            return ctx.target_inst.uid
        if v is SELF and ctx.self_inst is not None:
            return ctx.self_inst.uid
        return None

    def _eq_value(self, lv: object, rv: object, ctx: EvalCtx) -> object:
        ids_l, ids_r = self._entity_id(lv, ctx), self._entity_id(rv, ctx)
        if ids_l is not None and ids_r is not None:
            # 实例级身份（同 gid 多实例可判；静态面无绑定时不至此分支）
            return ids_l == ids_r
        if ids_l is not None or ids_r is not None:
            # 一侧身份已知、另一侧非身份 → 命题可判
            if lv is None or rv is None:
                return False
            if isinstance(lv, _Inst) or isinstance(rv, _Inst):
                return False
            if lv is TARGET or rv is TARGET or lv is SELF or rv is SELF:
                return _RT("rt:self_identity")
            return False
        if (lv is TARGET and rv is SELF) or (lv is SELF and rv is TARGET):
            if ctx.target_gid != ctx.self_gid:
                return False
            # 同 gid：可能是同一实例或另一份副本，gid 级不可判
            return _RT("rt:self_identity")
        if lv is TARGET or rv is TARGET or lv is SELF or rv is SELF:
            return _RT("eq:entity")
        if isinstance(lv, _Inst) or isinstance(rv, _Inst):
            return _RT("eq:entity")
        # 枚举值归一（FaceDirection/GemMode/…；整数比较）
        if isinstance(lv, tuple) and lv and lv[0] == "enum":
            num = _as_num(lv)
            if num is not None:
                lv = num
        if isinstance(rv, tuple) and rv and rv[0] == "enum":
            num = _as_num(rv)
            if num is not None:
                rv = num
        if isinstance(lv, _RT):
            return lv
        if isinstance(rv, _RT):
            return rv
        if isinstance(lv, Tri) or isinstance(rv, Tri):
            lb = self._truthy(lv, None)
            rb = self._truthy(rv, None)
            if lb.value is None or rb.value is None:
                return _RT("eq:bool")
            return lb.value == rb.value
        if isinstance(lv, tuple) and lv and lv[0] == "descr":
            if not (isinstance(rv, tuple) and rv and rv[0] == "descr"):
                return _RT("eq:descr")
            return lv[1] == rv[1]
        if lv is None or rv is None:
            return lv is None and rv is None
        if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
            return lv == rv
        if isinstance(lv, str) and isinstance(rv, str):
            return lv == rv
        if isinstance(lv, bool) or isinstance(rv, bool):
            lb = self._truthy(lv, None)
            rb = self._truthy(rv, None)
            if lb.value is None or rb.value is None:
                return _RT("eq:bool")
            return lb.value == rb.value
        return _RT("eq")

    def _eval_cmp(self, node: Binary, ctx: EvalCtx, op: str) -> object:
        lv = self._resolve_value(node.left, ctx)
        rv = self._resolve_value(node.right, ctx)
        if isinstance(lv, _RT):
            return lv
        if isinstance(rv, _RT):
            return rv
        if isinstance(lv, Tri) or isinstance(rv, Tri):
            lb = self._truthy(lv, None).value
            rb = self._truthy(rv, None).value
            lv = int(lb) if lb is not None else lv
            rv = int(rb) if rb is not None else rv
        lvn = _as_num(lv)
        rvn = _as_num(rv)
        if lvn is not None and rvn is not None:
            return {">": lvn > rvn, "<": lvn < rvn, ">=": lvn >= rvn, "<=": lvn <= rvn}[op]
        return _RT(f"cmp:{op}")

    def _eval_in(self, node: Binary, ctx: EvalCtx) -> object:
        lv = self._resolve_value(node.left, ctx)
        rv = self._resolve_value(node.right, ctx)
        if isinstance(rv, _RT):
            return rv
        if isinstance(lv, _RT):
            return lv
        key: object = lv
        if isinstance(lv, tuple) and lv and lv[0] == "enum":
            key = lv[2]
        if isinstance(lv, tuple) and lv and lv[0] == "descr":
            key = lv[1]
        if isinstance(rv, (set, frozenset, list, tuple)):
            if isinstance(rv, tuple) and rv and rv[0] == "descr":
                return _RT("in:descr")
            return key in rv if not isinstance(key, list) else False
        if isinstance(rv, dict):
            return key in rv
        if isinstance(rv, str):
            return isinstance(key, str) and key in rv
        return _RT("in")

    def _eval_is(self, node: Binary, ctx: EvalCtx) -> object:
        lv = self._resolve_value(node.left, ctx)
        rv = self._resolve_value(node.right, ctx)
        if lv is not TARGET:
            return _RT("is:left")
        if not (isinstance(rv, tuple) and rv and rv[0] == "class"):
            return _RT("is:right")
        cls = rv[1]
        for r in self.index.chain(ctx.target_rel):
            if self.index.files[r].class_name == cls or Path(r).stem == cls:
                return True
        return False


def _as_num(v: object) -> float | None:
    """枚举标记 → 数值（位/序号）；非数值 → None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, tuple) and len(v) == 3 and v[0] == "enum":
        kind, name = v[1], v[2]
        if kind == "Stack":
            return STACK_BITS.get(name)
        if kind == "Tag":
            return TAG_BITS.get(name)
        if kind == "Type":
            return float(TYPE_NAMES.index(name)) if name in TYPE_NAMES else None
        if kind in ENUM_TABLES and name in ENUM_TABLES[kind]:
            return float(ENUM_TABLES[kind][name])
    return None


def _is_same_entity(lv: object, rv: object) -> bool:
    """保留供外部调试用（身份比较语义见 _eq_value）。"""
    return (lv is TARGET and rv is SELF) or (lv is SELF and rv is TARGET)
