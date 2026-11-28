"""sim.obs_encode_schema —— 观测编码的字段表与契约（S5.1151）。

单源面：token 段号与容量、几何相对位置码域、全表特征名 `FEAT_NAMES` 与特征面导出 dtype
`FEAT_DTYPE`、逐段切片 `SEGMENT_SLICE`、交易两行字段表（T2／T3）、点级 schema 常量与两张
数据表路径。
本模块只放常量与由常量导出的表；`sim/obs_encode.py` 及其余拆出模块全部从这里取契约，
改字段即改这一处（设计稿 `825/设计-观测面-v8.md`）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from .board_parse import BOARD_COLS, BOARD_ROWS

# ======================================================================
# 常量
# ======================================================================
#: token 段（八段；前四个对象段与三段面对象段同号同序，交易两行与配方段接在其后、
#: 全局 token 恒在表尾）。
K_OWNED, K_SHOP, K_EMPTY, K_BOARD, K_TRADE_A, K_TRADE_B, K_RECIPE, K_GLOBAL = range(8)
TOKEN_KIND_NAMES = (
    "owned",
    "shop",
    "empty",
    "board",
    "trade_a",
    "trade_b",
    "recipe",
    "global",
)
N_OBJECT_TOKEN_KINDS = 4

#: 列区间所属段（交易两行复用已拥有物品段的列区间，靠 `kind` 区分）
COLUMN_SEGMENTS = (K_OWNED, K_SHOP, K_EMPTY, K_BOARD, K_RECIPE, K_GLOBAL)

#: 已拥有物品段容量（设计稿 `825/设计-观测面-v8.md §一·六`：56／64／72 三档实测，按用户裁定取 64，
#: 见报告 S5.1179 §二）。token 段与位图件轴同一容量截断，溢出件数进全局 token `n_folded`。
OWNED_CAPACITY = 64

#: 配方段容量（v12 取 24：300 态随机盘面实测候选峰值 18 条、容量 16 下 1 态溢出；
#: 按峰值留 6 条余量取 24，实测与取值依据见 S5.1363 报告）。
RECIPE_CAPACITY = 24
#: 配方原料槽数上限（配方料位实测：1 料 190 种／2 料 31 种／3 料 8 种／4 料 4 种）
N_RECIPE_SLOTS = 4

#: 段容量（已拥有物品／商店 5／空对象 1／全部盘面物品 1／交易 A 1／交易 B 1／配方 24／全局 1）
SEGMENT_CAPACITY = (OWNED_CAPACITY, 5, 1, 1, 1, 1, RECIPE_CAPACITY, 1)

#: token 行数上限（容量 ＋ 5 商店槽 ＋ 1 空对象 ＋ 1 全部盘面物品 ＋ 2 交易行 ＋ 24 配方 ＋ 1 全局）
MAX_TOKENS = int(OWNED_CAPACITY) + 5 + 1 + 1 + 2 + int(RECIPE_CAPACITY) + 1

N_BOARD_CELLS = BOARD_COLS * BOARD_ROWS  # 63

#: 关系面子通道表（S5.1180；通道表单源 `825/权威/盘面解析面.md §三`，序即通道序）。
#: 取值语义逐列写在 `sim/rel_channels.py::REL_AGG`／`REL_VALUE_KIND`：计数列存格数或
#: 条数、存在位与 one-hot 列存 0/1、归一面按 `REL_SCALE` 定点（模型侧除以 `REL_SCALE`）。
REL_SCHEMA = "bpb.obs.rel.v1"
REL_SCALE = 1000
REL_CHANNELS: tuple[str, ...] = (
    # 1–4 星格四通道（`Affected.Primary/Secondary/Tertiary/Lightning`）
    "star_primary",
    "star_secondary",
    "star_tertiary",
    "star_lightning",
    # 5 空格（值面通道名进结构面）
    "empty_space",
    # 6 背包内容物（`AffectedTile.AffectsInside`）
    "inside",
    # 7–11 镶嵌：存在位 ＋ `GemMode` 四值 one-hot
    "embed_present",
    "embed_weapon",
    "embed_armor",
    "embed_inventory",
    "embed_inactive",
    # 12–13 卡链：存在位 ＋ 链位归一（`rank / max_rank`）
    "card_chain_present",
    "card_chain_rank",
    # 14 全盘作用（`canAffect_global`）
    "global_affect",
    # 15–16 合成绑定：存在位 ＋ 配方进度归一（`Recipe.getProgress` / 配方料数）
    "bond_present",
    "bond_progress",
    # 17–18 充能弹道：路径条数 ＋ 步号归一（`cells` 索引 / 路径长度）
    "charge_path",
    "charge_step",
    # 19 充能接收（`via` 进结构面）
    "charge_recv",
    # 20 交易要约：类匹配的已拥有物品实例 → `trade_b` 行（结构面给 B 的 token 位次）
    "trade_offer",
    # 21–22 配方参与：物品 → 配方 token，带基底／原料角色（v12）
    "craft_base",
    "craft_ingredient",
    # 23 配方激活：基底 → 配方（该件 `curRecipe` 指向此配方）
    "craft_active",
    # 24 配方到位：已绑料件 → 配方（该料件在基底 `bondedIngredients` 列表内）
    "craft_bound",
)
N_REL = len(REL_CHANNELS)
REL_INDEX = {name: i for i, name in enumerate(REL_CHANNELS)}

#: 取值面整型上限（`int16`；超界进 `meta.rel_ledger["overflow"]`）
REL_MAX = 32767

#: 结构面记录的五段名（`825/权威/盘面解析面.md §二`）
REL_RECORD_FIELDS: tuple[str, ...] = (
    "src_instance",
    "channel",
    "dst_instance",
    "count",
    "phase",
)

#: 几何相对位置码（board↔board 才有值；其余取 `GEO_NONE`）。
_GEO_X_OFF = BOARD_COLS - 1
_GEO_Y_OFF = BOARD_ROWS - 1
GEO_NONE = 0
GEO_CODES = 1 + (2 * _GEO_Y_OFF + 1) * (2 * _GEO_X_OFF + 1)  # 222（0 为无位姿）

#: 合成派生四键（`sim/obs.py::_item_attrs_json` 导出；真机面缺 → 本模块硬报错）。
CRAFT_KEYS = ("cur_recipe", "recipe_progress", "ready_to_fuse", "available_for_crafting")


class ObsEncodeError(ValueError):
    """观测编码拒绝：状态不完整或与动作面不同源（不猜、不回落）。"""


def geom_code(dx: int, dy: int) -> int:
    """相对位置 (dx, dy) → 偏置码（1..221）。"""
    return 1 + (int(dy) + _GEO_Y_OFF) * (2 * _GEO_X_OFF + 1) + (int(dx) + _GEO_X_OFF)


# ======================================================================
# 逐件属性面规范化
# ======================================================================
def normalize_attrs(attrs: Any) -> tuple:
    """attrs 映射 → 可比较的规范化形式（键排序、list → tuple）。"""
    if isinstance(attrs, Mapping):
        return tuple((str(k), normalize_attrs(attrs[k])) for k in sorted(attrs))
    if isinstance(attrs, (list, tuple)):
        return tuple(normalize_attrs(v) for v in attrs)
    if isinstance(attrs, (bool, int, float, str)) or attrs is None:
        return attrs
    raise ObsEncodeError("attrs 取值类型不支持规范化：%r" % (type(attrs),))


def attr_get(norm: tuple, key: str, default: Any = None) -> Any:
    """规范化 attrs 取单键（`normalize_attrs` 的逆查，逐键 O(log n) 以上界扫描）。"""
    for k, v in norm:
        if k == key:
            return v
    return default


def attr_list(norm: tuple, key: str) -> tuple:
    """规范化 attrs 的列表型键 → tuple（缺键/空 → 空 tuple）。"""
    v = attr_get(norm, key)
    return () if v is None else tuple(v)


# ======================================================================
# 数值特征面字段表（v8 分段布局；`825/设计-观测面-v8.md §二—§六`）
# ======================================================================
#: 职业位（序同 `sim.obs._CLASS_INDEX`）
N_CLASS = 7
#: 稀有度档数（CSV `rarity` 列实测六值：Common／Rare／Epic／Legendary／Godly／Unique）
N_RARITY = 6
RARITY_WORDS = ("Common", "Rare", "Epic", "Legendary", "Godly", "Unique")
#: 商店稀有度概率向量长度（`shop.RARITY_ODDS` 行宽＝Common..Godly 五档）
N_RARITY_ODDS = 5
#: `pd` 位宽上限（`fightlib` 编解码表：Magic Ring 12／Superior Ring 18）
PD_MAX_BITS = 18
#: 商店槽位数（真机固定 5 槽）
N_SHOP_SLOTS = 5

_TYPE_WORDS: tuple[str, ...] | None = None


def type_words() -> tuple[str, ...]:
    """类型词表（CSV `type` ∪ `extraTypes` 去重后字典序；缓存）。"""
    global _TYPE_WORDS
    if _TYPE_WORDS is None:
        from layout.item_data_csv import rows as _csv_rows

        words: set[str] = set()
        for row in _csv_rows():
            word = str(row.get("type") or "").strip()
            if word:
                words.add(word)
            for extra in str(row.get("extraTypes") or "").split(","):
                extra = extra.strip()
                if extra:
                    words.add(extra)
        _TYPE_WORDS = tuple(sorted(words))
    return _TYPE_WORDS


@dataclass(frozen=True)
class Field:
    """设计稿一个字段位的展开（`fid` = 设计稿字段号，`names` = 特征名序列）。

    `names` 为空表示该字段走独立通道：身份走 `gid` 整数通道（embedding 表），
    点级行走 `PointTable`，合成面空字段不占列。
    """

    fid: str
    names: tuple[str, ...]
    note: str = ""


_CLASS_NAMES = tuple("class_%d" % i for i in range(N_CLASS))
_PD_NAMES = ("pd_present",) + tuple("pd_bit_%d" % i for i in range(PD_MAX_BITS))

#: 点级行的 token 列（A13）：逐槽 6 列，槽数上限 8（第 9 点起截断），末列溢出点数。
N_POINT_SLOTS = 8
POINT_SLOT_FIELDS: tuple[str, ...] = ("n", "threshold", "n_minus_threshold", "k", "base", "present")
_POINT_SLOT_NAMES: tuple[str, ...] = tuple(
    "point%d_%s" % (slot, name)
    for slot in range(N_POINT_SLOTS)
    for name in POINT_SLOT_FIELDS
) + ("point_overflow",)


def _static_fields(first: int, *, second: int | None = None) -> tuple[Field, ...]:
    """静态段六字段（职业／类型／额外类型／稀有度／价值／占格数）。

    `first` 起连续编号；`second` 给定时把六项合成**一个**字段位（`B2`／`C4`
    这类「静态段同 A2–A7」的写法）。
    """
    words = type_words()
    fields = (
        Field("A%d" % first, _CLASS_NAMES, "职业多选位（CSV `shop` 列解析，7 职业位）"),
        Field(
            "A%d" % (first + 1),
            tuple("type_%d" % i for i in range(len(words))),
            "类型多选位（CSV `type` 列词表 %d 词）" % len(words),
        ),
        Field(
            "A%d" % (first + 2),
            tuple("extra_type_%d" % i for i in range(len(words))),
            "额外类型多选位（CSV `extraTypes` 列词表同宽）",
        ),
        Field(
            "A%d" % (first + 3),
            ("rarity",),
            "稀有度序数 0–5（引擎枚举序 Common／Rare／Epic／Legendary／Godly／Unique）",
        ),
        Field("A%d" % (first + 4), ("value",), "价值（CSV `price` 列）"),
        Field("A%d" % (first + 5), ("cells_n",), "占格数"),
    )
    if second is None:
        return fields
    return (
        Field(
            second,
            tuple(n for f in fields for n in f.names),
            "静态段，同 A%d–A%d" % (first, first + 5),
        ),
    )


# ======================================================================
# 交易面字段表（T1／T2／T3；`825/设计-观测面-v8.md §八`、`825/权威/交易机制.md §九`）
# ======================================================================
#: T1：表级两标量（当期解析概率与在位位）——写在全局 token 的 G19；加成量＝B 价减
#: A 价，由两行 `value` 列解析得出，不单列（`825/权威/交易机制.md §三／§五`）
TRADE_PARAM_NAMES: tuple[str, ...] = ("trade_chance", "trade_active")

#: T2／T3 复用已拥有物品段的列布局（gid 走 `gid` 整数通道、静态段 A2–A7）。A 行代表
#: 描述符类别（`value` 列写该类件的描述符价，不带所在处）；B 行代表具体实例（＋`pd`
#: 按位展开）。两行在 token 表里靠 `kind` 区分，行在位即段存在位（无交易时全零）。
TRADE_A_FIELDS: tuple[Field, ...] = (
    Field("T2", tuple(n for f in _static_fields(2) for n in f.names), "静态段，同 A2–A7（`value` 列承载 A 类件的描述符价）"),
)

TRADE_B_FIELDS: tuple[Field, ...] = (
    Field("T3", tuple(n for f in _static_fields(2) for n in f.names), "静态段，同 A2–A7（`value` 列承载 B 件描述符价）"),
    Field("T3", _PD_NAMES, "`pd` 字面值（按位展开＋存在位，同 A15）"),
)

TRADE_A_FEAT_NAMES: tuple[str, ...] = tuple(n for f in TRADE_A_FIELDS for n in f.names)
TRADE_B_FEAT_NAMES: tuple[str, ...] = tuple(n for f in TRADE_B_FIELDS for n in f.names)


OWNED_FIELDS: tuple[Field, ...] = (
    Field("A1", (), "gid：走 `gid` 整数通道（519 类类别键，embedding 表映射）"),
    *_static_fields(2),
    Field("A8", ("x", "y"), "网格坐标整数（储物箱件填零）"),
    Field("A9", ("rot_0", "rot_90", "rot_180", "rot_270"), "朝向四向 one-hot（储物箱件填零）"),
    Field("A10", ("layer_general", "layer_bag", "layer_gem"), "层三向 one-hot"),
    Field("A11", ("locked",), "锁定位"),
    Field(
        "A12",
        ("craft_available",),
        "合成参与位（本件能否参与合成；配方对象化后其余六项由配方 token 段承载）",
    ),
    Field("A13", _POINT_SLOT_NAMES, "机制状态点级行：每槽 6 列（n／threshold／差值／k／base／存在位），第 9 点起截断"),
    Field("A14", ("socket_n", "socket_used"), "宝石槽：插槽总数／已镶数"),
    Field("A15", _PD_NAMES, "跨轮持久参数 `pd`（按位展开＋存在位）"),
    Field("A16", ("place_board", "place_storage"), "所在处两维 one-hot（盘面／储物箱，§一·五）"),
)

SHOP_FIELDS: tuple[Field, ...] = (
    Field("C1", tuple("slot_%d" % i for i in range(N_SHOP_SLOTS)), "槽位号五维 one-hot"),
    Field("C2", (), "gid：与盘面共享同一 embedding 表（空槽与已购残留记 −1）"),
    *_static_fields(4, second="C3"),
    Field("C4", ("price",), "价格（槽位实售 `sale_price`）"),
    Field("C5", ("on_sale",), "是否打折"),
    Field("C6", ("reservable",), "可保留（特殊商店不可保留）"),
    Field("C7", ("reserved",), "已保留"),
    Field("C8", ("bought",), "已买走且未补货（已购残留槽）"),
    Field("C9", (), "补货触发件 gid：走 `restock_from` id 通道（未补货记 −1）"),
    Field("C10", _PD_NAMES, "商店件的 `pd` 持久位（按位展开＋存在位，同 A15）"),
)

RECIPE_FIELDS: tuple[Field, ...] = (
    Field("R1", (), "配方号：走 `recipe` id 通道（配方 embedding 表，0＝无）"),
    Field("R2", (), "产物 gid：走 `gid` id 通道（与物品共用 embedding 表）"),
    Field(
        "R3",
        (),
        "原料槽 gid ×%d：走 `recipe_slots` id 通道（同种两份写两个槽）" % N_RECIPE_SLOTS,
    ),
    Field(
        "R4",
        tuple("slot_ready_%d" % i for i in range(N_RECIPE_SLOTS))
        + tuple("slot_missing_%d" % i for i in range(N_RECIPE_SLOTS)),
        "逐槽到位位与缺料位（同种两份分两槽）",
    ),
    Field("R5", ("slot_n", "bound_n", "ready"), "槽数／已到位数／全槽到位位（即 `craft_ready`）"),
)

GLOBAL_FIELDS: tuple[Field, ...] = (
    Field("G1", ("round",), "回合"),
    Field("G2", ("gold",), "金币"),
    Field("G3", ("hp_max",), "血量上限"),
    Field("G4", ("stamina_max",), "耐力上限"),
    Field("G5", ("stamina_usage",), "耐力消耗速率（每秒）"),
    Field("G6", ("gold_next",), "下回合获得金币数"),
    Field("G7", ("wins",), "胜场"),
    Field("G8", ("tries",), "剩余重试数"),
    Field("G9", ("rating",), "段位分"),
    Field("G10", _CLASS_NAMES, "职业七维 one-hot"),
    Field("G11", tuple("rarity_odds_%d" % i for i in range(N_RARITY_ODDS)), "商店稀有度分布"),
    Field("G12", ("treasure_cap",), "宝藏数上限"),
    Field("G13", ("treasure_n",), "已拥有宝藏数"),
    Field("G14", ("rerolls_this_round",), "本轮已手动刷新次数"),
    Field("G15", ("special_shop",), "是否特殊商店"),
    Field("G16", ("reroll_cost",), "当前手动刷新消耗金币数"),
    Field(
        "G17",
        (
            "bag_pity",
            "sale_acc",
            "unique_acc",
            "memory_n",
            "memory_sum",
            "memory_rolls",
            "bag_pity_left",
            "next_sale_chance",
        ),
        "商店账本：原始四项（记忆游标按件，取件种数与次数和）＋派生两项",
    ),
    Field("G18", ("n_folded",), "已拥有物品段溢出件数（超容量未进 token 与位图的件数）"),
    Field("G19", TRADE_PARAM_NAMES, "交易面两标量（T1：当期解析概率与在位位）"),
)

EMPTY_FIELDS: tuple[Field, ...] = (
    Field("E1", ("present",), "对象表对齐位（空对象 token 在位即 1）"),
)

#: 全部盘面物品段字段表：沿用空对象字段表（一行 `present`，段身份由 `kind` 区分）
BOARD_FIELDS: tuple[Field, ...] = EMPTY_FIELDS

#: 段 → 字段表（序同 `K_*`：已拥有物品／商店／空对象／全部盘面物品／交易 A／交易 B／配方／全局）
SEGMENT_FIELDS = (
    OWNED_FIELDS,
    SHOP_FIELDS,
    EMPTY_FIELDS,
    BOARD_FIELDS,
    TRADE_A_FIELDS,
    TRADE_B_FIELDS,
    RECIPE_FIELDS,
    GLOBAL_FIELDS,
)
#: 段 → 该段 token 行写入的特征名（无段前缀；交易两行是已拥有物品段的子集）
SEGMENT_FEAT_NAMES: tuple[tuple[str, ...], ...] = tuple(
    tuple(name for field in fields for name in field.names) for fields in SEGMENT_FIELDS
)
#: 列区间的特征名（序同 `COLUMN_SEGMENTS`：交易行不单列区间）
_COLUMN_FEAT_NAMES: tuple[tuple[str, ...], ...] = tuple(
    SEGMENT_FEAT_NAMES[k] for k in COLUMN_SEGMENTS
)
_OWNED_SLICE = (0, len(_COLUMN_FEAT_NAMES[0]))
_SHOP_SLICE = (_OWNED_SLICE[1], _OWNED_SLICE[1] + len(_COLUMN_FEAT_NAMES[1]))
_EMPTY_SLICE = (_SHOP_SLICE[1], _SHOP_SLICE[1] + len(_COLUMN_FEAT_NAMES[2]))
_BOARD_SLICE = (_EMPTY_SLICE[1], _EMPTY_SLICE[1] + len(_COLUMN_FEAT_NAMES[3]))
_RECIPE_SLICE = (_BOARD_SLICE[1], _BOARD_SLICE[1] + len(_COLUMN_FEAT_NAMES[4]))
_GLOBAL_SLICE = (_RECIPE_SLICE[1], _RECIPE_SLICE[1] + len(_COLUMN_FEAT_NAMES[5]))
#: 段 → (起始列, 结束列)；token 行只写自己那一段（交易两行复用已拥有物品段区间）
SEGMENT_SLICE: tuple[tuple[int, int], ...] = (
    _OWNED_SLICE,
    _SHOP_SLICE,
    _EMPTY_SLICE,
    _BOARD_SLICE,
    _OWNED_SLICE,
    _OWNED_SLICE,
    _RECIPE_SLICE,
    _GLOBAL_SLICE,
)
#: 全表特征名（段前缀消歧：`owned.x`／`shop.price` …；按列区间生成，交易行不加列）
FEAT_NAMES: tuple[str, ...] = tuple(
    "%s.%s" % (TOKEN_KIND_NAMES[k], name)
    for k, names in zip(COLUMN_SEGMENTS, _COLUMN_FEAT_NAMES)
    for name in names
)
F = _FEAT_INDEX = {n: i for i, n in enumerate(FEAT_NAMES)}
_OWNED_IDX: dict[str, int] = {name: i for i, name in enumerate(_COLUMN_FEAT_NAMES[0])}
_SEG_IDX: tuple[dict[str, int], ...] = tuple(
    (
        {name: SEGMENT_SLICE[k][0] + i for i, name in enumerate(names)}
        if k not in (K_TRADE_A, K_TRADE_B)
        else {name: int(_OWNED_IDX[name]) for name in names}
    )
    for k, names in enumerate(SEGMENT_FEAT_NAMES)
)
FEAT_DIM = len(FEAT_NAMES)

#: token 特征面导出 dtype（S5.1377）。取值面以计数、比例与阈值为主：跨 880 态长程扫描逐列实测
#: |值| 最大 679（`global.memory_sum`，次为 `global.hp_max` 350／`global.gold` 212），落在
#: float16 的整数精确表示域（2048）与表示上限（65504）之内。编码装配、批张量声明与两条载荷
#: 字段表按这条声明走；模型前向入口 `.float()` 升回 float32 计算。
FEAT_DTYPE = np.float16


def _zero_feats() -> np.ndarray:
    return np.zeros(FEAT_DIM, dtype=FEAT_DTYPE)


def feat_index(kind: int, name: str) -> int:
    """段内特征名 → 全表列号（段外名即拒绝）。"""
    try:
        return _SEG_IDX[int(kind)][str(name)]
    except KeyError as exc:
        raise ObsEncodeError(
            "段 %s 无特征 %r（段内表：%s）"
            % (TOKEN_KIND_NAMES[int(kind)], name, "、".join(SEGMENT_FEAT_NAMES[int(kind)][:6]))
        ) from exc


def object_token_index(obj: int, *, n_owned: int, n_held: int, n_shop: int) -> int:
    """三段面对象序号 → token 序号（已拥有物品段按容量截断；超容量件返回 -1）。

    `n_owned`＝已拥有物品全量件数、`n_held`＝进 token 表的件数（`min(n_owned, 容量)`）、
    `n_shop`＝商店槽数。段序
    `[已拥有物品][商店][空对象][全部盘面物品][交易 A][交易 B][配方][全局]`（配方段在对象段之后，
    对象序号折算只覆盖前四段）。
    """
    i = int(obj)
    owned_n = int(n_owned)
    held_n = int(n_held)
    shop_n = int(n_shop)
    if i < 0:
        return -1
    if i < owned_n:
        return i if i < held_n else -1
    if i < owned_n + shop_n:
        return held_n + (i - owned_n)
    if i == owned_n + shop_n:
        return held_n + shop_n
    if i == owned_n + shop_n + 1:
        return held_n + shop_n + 1
    return -1


# ======================================================================
# 点级特征位 schema（S5.1147）
# ======================================================================
POINT_SCHEMA = "bpb.obs.points.v1"

#: 点级数值列序（缺失格由存在位另给，禁补零冒充）
POINT_FEAT_NAMES: tuple[str, ...] = ("n", "threshold", "n_minus_threshold", "k", "base")

#: 逐行存在位列序（首列＝行在位，其余列＝该格数值可用）
POINT_FLAG_NAMES: tuple[str, ...] = ("row", "n", "threshold", "diff", "k", "base")

MISSING_NONE = ""
MISSING_RUNTIME = "runtime"
MISSING_GAP = "gap"
MISSING_NO_LOAD = "no_load"
MISSING_UNRESOLVED = "unresolved"

_PY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POINT_TABLE_PATH = os.path.join(_PY_ROOT, "eval", "mech", "tables", "effect_points_s5797.json")
POINT_CLASS_PATH = os.path.join(
    _PY_ROOT, "eval", "mech", "tables", "effect_point_unresolved_class_s51144.json"
)
