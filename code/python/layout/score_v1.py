"""> ⚠️ 已弃用（2026-09-29）：本模块属 layout v1（手写评分体系），由 layout v2 取代；禁止新管线调用（调用即抛 DeprecatedComponentError）。
冻结快照（无守卫、可运行）：825/work/archive/layout_v1_20260929/score_v1.py ｜ 调用面与去向清单：825/报告/S5.530-5.539/S5.531-落地管线v1退役.md §三

L1 评分函数 v1：score(layout, context) = Σ util(item, context) − penalty

方案：825/layout方案-v1.md §二（用户审核闭合，2026-08-29）
接口设计：L2 贪心求解器可调用——输入物品集合+棋盘结构（含旋转/位置）→ 得分。
无数据不行为（CLAUDE.md 原则 7）：未知触发词 / 无效果文本 / 无配方数据 → 0 分，不猜测。

成分（方案 §2.1/2.2）：
  1. star_align_value  触发条件满足：星格（f9 矩阵值 = affected 星格通道编码：
     2=Primary / 3=Secondary / 4=Tertiary / 5=Lightning 四条通道；本模块星位面
     只消费主星 Primary——L1 坐标与形状口径 §六 第 1 条，S5.724 逐值复算）
     被「per-item canAffect 谓词真值=T」的物品覆盖（S5.320 真值表判定；S569x 前
     为描述文本 $h 触发词 × trigger_map 近似——`match_item` 仍保留供分类标签面消费）
  2. synergy_value     家族协同：相邻同 family 物品对数（方案公式第 2 项）
  3. craft_value       合成预留：配方完成度/参与数/结果价值 − 缺失代价（recipe_data 注入，无数据 → 0）
  4. bag_util_value    容器利用：bag 容器格上放置物品价值 / bag 格数（用户意见 7：空位同价值）
  5. density_value     基础密度：cost / 占用格数（均值）

权重（方案 §2.3 表，Σw=1）：trigger 0.4 / synergy 0.1 / craft 0.3 / bag 0.1 / density 0.1

物理模型（几何权威面 M3 收口：shape/star 读 item_master——实体矩阵 0/1 bbox 归一，
=游戏 topLeft 碰撞语义；catalog f9 值 2/3/4/5 是四条 affected 星格通道（Primary/
Secondary/Tertiary/Lightning ↔ tscn CollisionMap tile4/6/10/11），四值一律不计实体
（星格通道与实体格「1」互斥分配，四值都不是碰撞实体格且都是星格，二者不互斥），
14 gid 前导空边归一同理）：
  - 占用格 = 形状内值 1（值 1 = 唯一碰撞实体编码，与 item_master.ENTITY_VALUES /
    board_parse.ENTITY_VALUE 同一定义；solve 合并视图 / 旧手工 fixture 里出现的
    3/4/5 是星格通道编码，不是实体格）
  - 星格 = star_cells 权威坐标（item_master stars ↔ f9 值 2 = Primary 主星通道，
    ↔ tscn CollisionMap tile4=Affected；S5.207 双源逐格 0 不一致。次级/三级/闪电
    三通道不在本模块消费面——见 item_master stars_secondary/stars_tertiary 与
    row_geom.LIGHTNING_CELLS）
  - 原始 f9 矩阵（含 3/4/5）禁直喂本模块：先过 item_master 归一（权威入口
    `load_catalog`；f9 未裁剪且为四通道编码，直喂会同时错锚点与错通道）
  - Bag 类物品（item_type=Bag）的占用格 = 容器格：其他物品实体格可覆盖其上（放入 bag）
  - 非 Bag 物品的实体格之间重叠 / 越界 → penalty
注：特征统计面用"非 0 计数"作 obs 特征口径（含星格），与本模块物理占用口径
    （值 1）不同——特征统计 vs 物理语义，两处各自正确。
"""

from __future__ import annotations

__version__ = "v1"
__deprecated__ = True
__frozen_at__ = "2026-09-29"
__superseded_by__ = "layout v2（待建）"

from _deprecated import guard as _dep_guard  # S5.531：layout v1 公开入口守卫

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent

import item_data_csv as idc  # noqa: E402  # S5.316：identifier 权威（CSV name 列）
import item_master as im  # noqa: E402  # M3：几何权威面（load_catalog 数据源）
import star_truth as st  # noqa: E402  # S5.320：星位配对真值表（判定面语义源）


def _repo_root(start: Path):
    # S5.93 代码入库：catalog 权威在仓库根 data/catalogs（git 跟踪）——向上找 .git
    d = start
    while True:
        if (d / ".git").exists():
            return d
        if d.parent == d:
            return None
        d = d.parent


_REPO_ROOT = _repo_root(ROOT)
CATALOG_PATH = ((_REPO_ROOT / "data" / "catalogs" / "item_catalog.json")
                if _REPO_ROOT else ROOT.parents[3] / "data" / "catalogs"
                / "item_catalog.json")
MAP_PATH = ROOT / "trigger_map.json"
CATALOG_SCHEMA = "item-catalog-v1"  # S5.316：运行时目录（_raw 原始产物禁止运行时直读）

# 形状值语义（M3 收口：几何面 item_master；值 = f9 affected 星格通道编码，L1 §六.1）
OCCUPIED_VALUES = (1,)       # 碰撞实体格——值 1 是唯一实体编码（与 item_master.ENTITY_VALUES、
                             # board_parse.ENTITY_VALUE 同一定义）。星格通道 2/3/4/5 一律非实体：
                             # 旧宽集 (1,3,5) 已删（S5.725）——它把次级/闪电星格当占位，只在
                             # 「原始 f9 直喂」时生效，而该路径禁止（见模块 docstring：先过
                             # item_master 归一，唯一权威入口 = load_catalog）
STAR_VALUES = (2,)           # 主星（Primary/affected）通道编码；次级/三级/闪电走 item_master
                             # stars_secondary/stars_tertiary 与 row_geom.LIGHTNING_CELLS
BAG_TYPE = "Bag"

# 默认权重（S5.48 定稿：全量网格搜索 ρ=0.376 + 2-fold CV=0.371 保持；
# 修正前基准 ρ=0.346。trigger 高于 synergy 因 synergy 与物品数强相关 0.466，
# star_align 提供正交信息；density 判别最弱 0.187 降至 0.055；Σw=1）
DEFAULT_WEIGHTS = {
    "trigger": 0.333,
    "synergy": 0.278,
    "craft": 0.167,
    "bag": 0.167,
    "density": 0.055,
}

# 分层权重 v2（S5.56 快速修正轮 3：S554-4 细分诊断倒挂根因=五成分权重与层内
# 判别力结构性错配——star 权重最高 0.333 但 10-14 层 ρ=-0.65 负判别，density
# 权重最低 0.055 却 ρ=+0.89 最强判别）→ density↑ star↓，保留 DEFAULT_WEIGHTS
# 向后兼容。数值经 S5.56 离线网格扫描 + 2-fold CV 定稿（s556_rescore.py）：
#   全量 ρ +0.457（strength_w=0.3，基线 +0.391）；CV 均值 +0.481（基线 +0.430）
#   10-14 层 -0.671 → +0.447 转正；15+ +0.239 → +0.354；Σw=1
# trigger 重扫定稿（S5.321 批2A，真值表口径；2026-09-15）：
#   S569x（文本近似 star）定稿 trigger=0.00；S5.320 起 star 判定源换成 per-item
#   `canAffect*` 谓词真值表（S5.321 批2A 修复 oracle 三缺陷后重生成）→ 重扫
#   （rescan_weights_s5321.py）trigger 九档单峰最优 trigger=0.02，坐标上升候选：
#   {trigger 0.02, synergy 0.2809, craft 0.1995, bag 0.2495, density 0.25}（4 位口径
#   显示值，Σ=0.9999）。判据（预注册，不劣 tol=0.005）三项全 pass：CV 均值
#   +0.4989→+0.5157；merged ρ +0.4851→+0.4947；S5.314 留出 ρ 0.1386→0.1427（四池全升）。
#   归一化口径（Σw=1 约束）：与重扫脚本 `weights_for()` 同式——trigger/density 固定，
#   其余预算 rest=1−0.02−0.25=0.73 按候选 synergy:craft:bag=0.2809:0.1995:0.2495
#   原比例拆分（即 rest·x/0.7299）；浮点全精度和恒等于 1.0（测试 `abs(Σw−1)<1e-9`）。
#   方向：真值口径下 craft 弱（ρ=+0.044）→ 权重让给 bag（ρ=+0.442）；trigger 0→0.02。
LAYERED_WEIGHTS = {
    "trigger": 0.02,
    "synergy": 0.2809384847239348,
    "craft": 0.19952733251130295,
    "bag": 0.24953418276476227,
    "density": 0.25,
}

# free 权重（S569x v2 E 类空闲星位，独立条件类型不入 Σw=1 主权重表）
# 默认 0 = 数据驱动（w_trigger 复扫下 star 族成分无判别力）；θ 注入可非零
# （RL 方案 §四：空闲星位类是显式条件类型之一，网络在线学习其价值）。
# score() 内 w.get("free", 0.0) 取值——weights dict 不含该键时无效。

# star_align 子权重（方案 §2.2：cover_value = w_match·trigger_strength + w_proxy·price_proxy）
MATCH_W = 0.6
PROXY_W = 0.4

# craft 子权重（方案 §5.2 公式；S5.48 静态表激活）
CRAFT_W = {"completion": 0.4, "count": 0.2, "fused": 0.3, "missing": 0.1}
CRAFT_COUNT_MAX = 8.0  # recipes_count 归一化上限（状态空间表 §4.2 f44）

# penalty：S5.48 修正——PENALTY_PER_CELL 1.0→0.1
# 依据：human-r7（22 件 9 bag，游戏 board_ok=True 且胜）旧口径 penalty=9 score=-7.8
# 过度惩罚；catalog shape 来自视觉 tile_data（S2），与游戏碰撞占用可能不一致 → 评分层
# 容忍度放宽，非法性由坑 57/90/144 掩码层（greedy legal）保证，评分层 penalty 只做温和惩罚
PENALTY_PER_CELL = 0.1

_H_PAT = re.compile(r"\$h\[([^\]]+)\]")
_NUM_PAT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_INT_PAT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])")
# E 类空闲星位语义（S569x v2，catalog 实证：Spear gid14 / Very Long Spear gid417）
#   "Destroy 4 <Block> for each free <Star> slot." —— 星格留空反依赖价值
_FREE_SLOT_PAT = re.compile(r"for each free <Star> slot", re.IGNORECASE)

# S5.243 C2：文本派生量（触发词/强度）缓存——纯函数（仅依赖 effect_text），求解链
# 每候选位重复读取（_cover_value/_triggers）→ 避免重复正则扫描。
_TEXT_CACHE: dict[str, dict] = {}


def _text_derived(text: str) -> dict:
    """effect_text 派生量单例：{words, strength, free_slot}（纯文本函数）。"""
    got = _TEXT_CACHE.get(text)
    if got is None:
        got = {
            "words": tuple(_H_PAT.findall(text)) if text else (),
            "strength": _text_strength(text),
            "free_slot": _free_slot_intensity(text),
        }
        if len(_TEXT_CACHE) > 4096:
            _TEXT_CACHE.clear()
        _TEXT_CACHE[text] = got
    return got


# S5.243 C2：实体格数缓存（shape 固定 → area 固定；热路径 _density_contrib 每候选调用）
_AREA_CACHE: dict = {}


# S5.243 C2：family 集合缓存（synergy 邻接判定每格重复构造 set；frozenset 支持 C 层求交）
_FAMILY_SET_CACHE: dict = {}


def family_set(family) -> frozenset:
    """family 元组 → frozenset（缓存；非哈希输入回退直构）。"""
    try:
        got = _FAMILY_SET_CACHE.get(family)
    except TypeError:
        return frozenset(family)
    if got is None:
        got = frozenset(family)
        if len(_FAMILY_SET_CACHE) > 4096:
            _FAMILY_SET_CACHE.clear()
        _FAMILY_SET_CACHE[family] = got
    return got


@dataclass(frozen=True)
class Item:
    """布局域物品（M3 几何单源化：权威构造经 sv.load_catalog()——shape=item_master
    实体 0/1 bbox 归一（f9 值 2/3/4/5 四条星格通道不计实体，14 gid 空边归一）、
    star_cells=item_master stars（主星 Primary 通道，相对 shape bbox 左上，悬空合法）。
    旧构造（greedy desc/手工 fixture，star_cells 缺省 None）形状含星标 2 的
    solve 合并视图 → 星从 shape 提取（回退路径，保持兼容）。"""

    gid: int
    identifier: str        # S5.316：运行时唯一键（CSV name/descriptor.getName）——匹配/引用面
    cost: float
    item_type: str         # S5.316：Item.Type 枚举键（CSV 层：Gem/Card/…；显示词不入）
    family: tuple[str, ...]
    classes: tuple[str, ...]
    effect_text: str
    shape: tuple[tuple[int, ...], ...]
    star_cells: tuple[tuple[int, int], ...] | None = None  # M3：权威星坐标（rot0，rel shape bbox 左上）
    display_name: str = ""  # S5.316：外显显示名层（仅 UI/日志；禁止作键）
    # S5.324 批 4：实例绑定（`instance_model.InstanceRef`；None=未绑定）。
    # compare/hash=False：不参与 Item 相等/哈希（同 gid 语义不变，dict 键面
    # 不受影响）；实例信息仅供 `inst_hit` 在线谓词求值消费。
    inst: Any = field(default=None, compare=False, hash=False, repr=False)

    # ---- 派生 ----
    @property
    def occupied(self) -> list[tuple[int, int]]:
        """实体格（值 1；星格通道 2/3/4/5 不是实体格）相对 (r, c) 列表"""
        return [
            (r, c)
            for r, row in enumerate(self.shape)
            for c, v in enumerate(row)
            if v in OCCUPIED_VALUES
        ]

    @property
    def stars(self) -> list[tuple[int, int]]:
        """星格相对 (r, c) 列表（M3：权威构造（star_cells 提供）→ 直接返回权威星
        坐标；旧构造 → shape 内 STAR_VALUES 提取（solve 合并视图回退）。"""
        if self.star_cells is not None:
            return list(self.star_cells)
        return [
            (r, c)
            for r, row in enumerate(self.shape)
            for c, v in enumerate(row)
            if v in STAR_VALUES
        ]

    @property
    def area(self) -> int:
        """实体格数（占用格数；S5.243 C2：按 shape 缓存——热路径每候选调用）"""
        try:
            got = _AREA_CACHE.get(self.shape)
        except TypeError:          # 非哈希形状（旧 fixture 传 list）→ 直接计算
            return len(self.occupied)
        if got is None:
            got = len(self.occupied)
            _AREA_CACHE[self.shape] = got
        return got

    @property
    def is_bag(self) -> bool:
        return self.item_type == BAG_TYPE

    @property
    def trigger_words(self) -> tuple[str, ...]:
        """效果文本中的 $h[] 触发词（原文；S5.243 C2：按 effect_text 缓存）"""
        return _text_derived(self.effect_text)["words"]

    @property
    def trigger_strength(self) -> float:
        """$l[] 数值强度 proxy（方案 §2.2 选项 A：文本解析）：
        百分比取 pct/100，数值取 min(1, n/10)；无数值 → 0（无数据不行为）
        S5.243 C2：按 effect_text 缓存。"""
        return _text_derived(self.effect_text)["strength"]

    @property
    def free_slot_strength(self) -> float | None:
        """E 类空闲星位强度（S569x v2）：文本含 "for each free <Star> slot" 语义 →
        归一化强度 min(1, n/10)（n=每空星位效果量，Spear 4→0.4 / Very Long Spear
        12→1.0）；无该语义 → None（无数据不行为）。S5.243 C2：按 effect_text 缓存。"""
        return _text_derived(self.effect_text)["free_slot"]


def _text_strength(text: str) -> float:
    if not text:
        return 0.0
    best = 0.0
    for m in _NUM_PAT.finditer(text):
        best = max(best, float(m.group(1)) / 100.0)
    for m in _INT_PAT.finditer(text):
        v = float(m.group(1))
        if v > 0:
            best = max(best, min(1.0, v / 10.0))
    return best


def _free_slot_intensity(text: str) -> float | None:
    """E 类空闲星位强度解析（S569x v2）："for each free <Star> slot" 前最后一个数值
    = 每空星位效果量（Spear "Destroy 4 <Block>"→4）；无语义 → None；
    有语义无数值 → 1.0 默认；强度归一化 min(1, n/10)（与 trigger_strength 同口径）"""
    if not text:
        return None
    m = _FREE_SLOT_PAT.search(text)
    if not m:
        return None
    nums = _INT_PAT.findall(text[: m.start()])
    n = float(nums[-1]) if nums else 1.0
    return min(1.0, n / 10.0) if n > 0 else 1.0


# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------
# S5.263：catalog 单例缓存（path → {gid: Item}；只读消费约定同 _TRIGGER_MAP_CACHE）
_CATALOG_CACHE: dict[str, dict[int, Item]] = {}


def load_catalog(path: Path | None = None) -> dict[int, Item]:
    """item_catalog.json（schema item-catalog-v1）518 条 → {gid: Item}
    （M3 几何单源化：shape/star_cells 读 item_master 权威值——shape=实体 0/1
    bbox 归一、star_cells=权威星坐标；S5.316 两层收口：identifier=CSV name
    运行时唯一键、display_name=显示层仅 UI/日志、type=Item.Type 枚举键）。
    旧 schema / _raw 原始产物路径 → 硬报错（不静默回落）。
    path 参数保留（自定义目录行源，几何面不变仍读 item_master）。

    S5.263：同 path 缓存复用（模块级单例，与 load_trigger_map 同模式）——
    删除前每次调用重读 catalog JSON + 重建 518 Item（V 打分 design_matrix
    每次布局各调一次 → 长跑热点）。Item 为 frozen dataclass（不可变），
    返回 dict 供只读消费（调用方不得就地改写——全量审计无写入点；
    竞态/线程：GIL 下 dict get/set 原子，最多重复构建一次、内容等价；
    进程：spawn 子进程独立导入天然隔离）。"""
    p = Path(path) if path else CATALOG_PATH
    key = str(p)
    got = _CATALOG_CACHE.get(key)
    if got is None:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or doc.get("schema") != CATALOG_SCHEMA:
            raise ValueError(
                "catalog 必须为 %s（%s）；旧解码产物/旧 schema 已归档为生成器输入"
                "（data/catalogs/_raw/，运行时禁止直读）——重跑 build_item_catalog.py"
                % (CATALOG_SCHEMA, p))
        got = {}
        for k, row in doc["items"].items():
            gid = int(k)
            ident = str(row["identifier"])
            if not ident or idc.row_by_id(gid) is None:  # 两层一致性硬校验
                raise ValueError("catalog gid %d identifier 非法/无 CSV 行" % gid)
            got[gid] = Item(
                gid=gid,
                identifier=ident,
                cost=float(row["cost"]),
                item_type=str(row["type"] or ""),
                family=tuple(row["family"] or ()),
                classes=tuple(row["classes"] or ()),
                effect_text=str(row["effect_text"] or ""),
                shape=im.shape(gid),
                star_cells=im.stars(gid),
                display_name=str(row.get("display_name") or ""),
            )
        _CATALOG_CACHE[key] = got
    return got


# S5.243 C2：映射表/匹配索引单例缓存（solve 每调用一次 → 训练逐步重复加载；
# 内容只读 → 同 path 复用同一 dict。返回对象不得就地修改（调用方约定）。
_TRIGGER_MAP_CACHE: dict[str, dict] = {}
_MATCH_INDEX_CACHE: dict[int, tuple[dict, dict]] = {}   # id(tmap) → (tmap, idx)


def load_trigger_map(path: Path | None = None) -> dict:
    """trigger_map.json → dict（类别映射表；同 path 缓存复用，只读）"""
    p = Path(path) if path else MAP_PATH
    key = str(p)
    got = _TRIGGER_MAP_CACHE.get(key)
    if got is None:
        with open(p, encoding="utf-8") as f:
            got = json.load(f)
        _TRIGGER_MAP_CACHE[key] = got
    return got


def build_match_index(tmap: dict) -> dict[str, dict]:
    """映射表 categories → {label: entry}（供匹配查找；同一 tmap 对象缓存复用）"""
    key = id(tmap)
    got = _MATCH_INDEX_CACHE.get(key)
    if got is not None and got[0] is tmap:
        return got[1]
    idx = {}
    for group in tmap["categories"].values():
        for entry in group:
            idx[entry["label"]] = entry
    _MATCH_INDEX_CACHE[key] = (tmap, idx)
    return idx


# ---------------------------------------------------------------------------
# 实例级判定（S5.324 批 4）：表 U 且双侧实例齐备 → 在线谓词求值
# ---------------------------------------------------------------------------
_RESOLVER: Any = None


def get_instance_resolver():
    """`layout.instance_resolve.InstanceResolver` 懒加载单例。

    只在对（表 U 且双侧带 inst）时才构建/调用——初始化成本（VanillaIndex
    解析源码语料）一次性；无实例路径零开销、零依赖（无 BPB_VANILLA_SRC 时
    不构建）。构建/求值失败 → 硬报错（InstanceError 家族，禁止静默回落）。
    """
    global _RESOLVER
    if _RESOLVER is None:
        from instance_resolve import default_resolver
        _RESOLVER = default_resolver()
    return _RESOLVER


def inst_hit(owner: Item, cover: Item, channel: str = "primary") -> bool | None:
    """实例级命中判定：True/False/None（None=无实例绑定或残余 U，不计命中）。

    仅覆盖**表 U** 对（调用方先查表：T/F 直答不变）；owner/cover 任一
    `inst` 缺失 → None（保守，与无实例面行为一致）。
    """
    oi = getattr(owner, "inst", None)
    ci = getattr(cover, "inst", None)
    if oi is None or ci is None:
        return None
    return get_instance_resolver().resolve(
        owner.gid, channel, cover.gid, owner=oi, target=ci)


def match_item(item: Item, entry: dict) -> bool:
    """物品是否匹配映射条目（条目 match 规则）
    item_names = **identifier** 精确匹配（S5.316：trigger_map 生成期已把 display
    名映射为 identifier；display 名不入匹配面）。item_types = Item.Type 枚举键
    （CSV 层：Gem/Card/…）。"""
    match = entry.get("match", {})
    if "item_types" in match:
        return item.item_type in match["item_types"]
    if "item_names" in match:
        return item.identifier in match["item_names"]
    if "classes" in match:
        return bool(item.classes) and any(c in item.classes for c in match["classes"])
    if "family" in match:
        if match["family"].get("match") == "empty_family":
            return len(item.family) == 0
        return any(t in item.family for t in match["family"].get("tags", []))
    if "pattern" in match:
        return match["pattern"] in item.effect_text
    return False


# ---------------------------------------------------------------------------
# 布局几何
# ---------------------------------------------------------------------------
def rotate_shape(shape: Sequence[Sequence[int]], rot: int) -> tuple[tuple[int, ...], ...]:
    """形状矩阵旋转 rot 度（0/90/180/270，顺时针）"""
    rot = rot % 360
    if rot == 0:
        return tuple(tuple(r) for r in shape)
    h, w = len(shape), len(shape[0]) if shape else 0
    if rot == 90:  # noqa: PLR2004
        # (r,c) -> (c, h-1-r)
        return tuple(tuple(shape[h - 1 - r][c] for r in range(h)) for c in range(w))
    if rot == 180:  # noqa: PLR2004
        return tuple(tuple(shape[h - 1 - r][w - 1 - c] for c in range(w)) for r in range(h))
    # 270: (r,c) -> (w-1-c, r)
    return tuple(tuple(shape[r][w - 1 - c] for r in range(h)) for c in range(w))


def _rotate_cell(cell: tuple[int, int], h: int, w: int, rot: int) -> tuple[int, int]:
    """星坐标随形状旋转映射（与 rotate_shape 同变换，含悬空负坐标/越界坐标）。"""
    r, c = cell
    rot = rot % 360
    if rot == 90:  # noqa: PLR2004
        return (c, h - 1 - r)
    if rot == 180:  # noqa: PLR2004
        return (h - 1 - r, w - 1 - c)
    if rot == 270:  # noqa: PLR2004
        return (w - 1 - c, r)
    return cell


def rotate_star_cells(
    star_cells: Sequence[tuple[int, int]], h: int, w: int, rot: int
) -> list[tuple[int, int]]:
    """权威星坐标列表旋转（M3：star_cells 分离存储，旋转随 shape dims 映射）。"""
    return [_rotate_cell(cell, h, w, rot) for cell in star_cells]


# S5.243 C2：旋转占位偏移缓存——placement_cells 是 solve 链最热函数（profile
# 前：solve 时间 67% 落在本函数族），形状/星坐标固定 → (shape, star_cells, rot)
# 完全决定 (占用格偏移, 星格偏移)（与放置原点无关）。缓存后热路径只做平移。
_ROT_OFFSET_CACHE: dict = {}
_ROT_OFFSET_CACHE_MAX = 8192


def rotation_offsets(
    item: Item, rot: int
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """物品旋转 rot 后的 (占用格偏移, 星格偏移) 元组（相对放置原点，与
    placement_cells 几何口径逐位一致；缓存键=(shape, star_cells, rot%360)）。"""
    rq = rot % 360
    key = None
    got = None
    try:
        key = (item.shape, item.star_cells, rq)
        got = _ROT_OFFSET_CACHE.get(key)
    except TypeError:          # 非哈希形状（旧 fixture 传 list）→ 跳过缓存
        key = None
    if got is None:
        shape = rotate_shape(item.shape, rq)
        occ = tuple((r, c) for r, line in enumerate(shape)
                    for c, v in enumerate(line) if v in OCCUPIED_VALUES)
        if item.star_cells is not None:
            h = len(item.shape)
            w = len(item.shape[0]) if item.shape else 0
            stars = tuple(_rotate_cell(cell, h, w, rq) for cell in item.star_cells)
        else:
            stars = tuple((r, c) for r, line in enumerate(shape)
                          for c, v in enumerate(line) if v in STAR_VALUES)
        got = (occ, stars)
        if key is not None:
            if len(_ROT_OFFSET_CACHE) >= _ROT_OFFSET_CACHE_MAX:
                _ROT_OFFSET_CACHE.clear()
            _ROT_OFFSET_CACHE[key] = got
    return got


def placement_cells(
    item: Item, row: int, col: int, rot: int = 0
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """物品放置在 (row, col) 旋转 rot 后的 (占用格, 星格) 世界坐标
    星源（M3）：item.star_cells（权威，非 None）→ 旋转映射 + 世界偏移；
    None（solve 合并视图/旧构造）→ 从旋转形状提取 STAR_VALUES。"""
    occ_off, star_off = rotation_offsets(item, rot)
    return ([(row + r, col + c) for r, c in occ_off],
            [(row + r, col + c) for r, c in star_off])


def placement_occ(item: Item, row: int, col: int, rot: int = 0) -> list[tuple[int, int]]:
    """物品放置在 (row, col) 旋转 rot 后的占用格世界坐标（不构造星格表）；
    热路径（合法性判定只消费占用格）用——与 placement_cells[0] 逐位一致。"""
    occ_off, _ = rotation_offsets(item, rot)
    return [(row + r, col + c) for r, c in occ_off]


def canonical_order(
    layout: Iterable[tuple[Item, int, int, int]]
) -> list[tuple[Item, int, int, int]]:
    """布局条目规范序（S5.239a）：bag（容器层）恒在普通物品之前。

    格级归属（`_validate` 的 bag 容器豁免、`star_align_parts` 的星格覆盖物、
    `synergy_value` 的邻接物）按序写入「最后占用者」语义——游戏棋盘两层模型
    （`825/权威/棋盘与物品机制.md`：bag 层在下、物品层在上），bag 与背包类物品内容物
    同格是常态。若普通物品先于 bag 入序（引擎 obs/实态条目序在 unplace-all
    全量重排后会变成「普通 → bag」——撤序=摆序栈逆序），bag 会被误判为
    「覆盖已占用格」（penalty 0.1/格）、星格覆盖物会被误判为 bag。

    评分入口统一规范序 → 成分值与输入顺序解耦（稳定分区：bag / 非 bag 两区，
    区内保持输入相对序）。分支语义差异（S5.95 用户权威）：
      - **状态谓词**（本模块）：bag ∩ 普通物品 = 背包类物品内容物，合法；
      - **动作谓词**（`greedy_v1._BoardState.legal` / 游戏 place）：bag 目标格
        必须全空（bag 不可盖任何已放物品），由求解器/掩码层保证。
    """
    pl = list(layout)
    return [p for p in pl if p[0].is_bag] + [p for p in pl if not p[0].is_bag]


def _iter_placements(layout: Iterable[tuple[Item, int, int, int]]):
    for item, r, c, rot in canonical_order(layout):
        yield item, r, c, rot, *placement_cells(item, r, c, rot)


def _grid_from_placements(
    layout: Iterable[tuple[Item, int, int, int]], board_rows: int, board_cols: int
) -> dict:
    """布局 → 世界坐标占用格索引：{(r,c): (item, is_bag)}（含 bag 容器格）"""
    grid: dict[tuple[int, int], tuple[Item, bool]] = {}
    for item, r, c, rot in canonical_order(layout):
        occ, _ = placement_cells(item, r, c, rot)
        for cell in occ:
            grid[cell] = (item, item.is_bag)
    return grid


def _validate(
    layout: Iterable[tuple[Item, int, int, int]], board_rows: int, board_cols: int
) -> float:
    """非法布局 penalty：非 bag 实体格重叠（bag 容器格可被覆盖）
    返回 penalty 值（≥0，score 中扣除）

    S5.48 修正：bag 覆盖后更新首占者（原 bug：首占者不更新 → bag 上再放物品
    被误判与"被 bag 覆盖的非 bag 物品"冲突——human-r7 9 bag 重叠误判实证）。
    坑 57/90 口径：bag 容器格可被普通物品覆盖（放入 bag）；非 bag 实体格重叠才罚。

    S5.95 修正（用户 2026-09-02 权威纠正：bag 盖 bag 不合法）：**bag 覆盖已占用
    格（含 bag）皆罚**——bag 物品目标格必须全空；与 greedy legal() 同口径
    （求解器/训练链只产出人类可达布局，bag 容器内容物只能是普通物品，bag 不可
    作另一 bag 的内容物）。

    S5.239a 修正（状态谓词口径）：判定按 `canonical_order` 规范序（bag 先）——
    bag ∩ 普通物品 = 背包类物品内容物（合法），bag ∩ bag = 罚（bag 层互斥）；本函数只做
    **状态谓词**（布局集合），动作序合法性（bag 目标格必须全空）由
    `greedy_v1._BoardState.legal` / 掩码层保证。修正前按输入序判定，引擎实态序
    在 unplace-all 全量重排后为「普通 → bag」→ 背包类物品内容物被误罚 0.1/格
    （S5.239a 实证：同物品重排 score 0.4358→0.2365，差=penalty 0.2）。

    S5.54 修正（越界豁免）：**越界不再罚**——S553-5 棋盘口径修正 + catalog shape
    与游戏实际占用系统性不一致实证（Potion Belt 4×2 shape 在游戏 2×4 容器等，
    互搏真实 build 152/220 板被误判 oob，oob 占 penalty 81% 且与 n_items +0.885
    相关）→ 越界分量是 shape 数据失真假阳性，非真实布局错误；布局合法性由
    坑 57/90/144 掩码层保证（greedy legal），评分层 penalty 只做温和重叠惩罚。
    """
    pen = 0.0
    placed: dict[tuple[int, int], tuple[bool, Item]] = {}  # cell -> (is_bag_container, item)
    for item, r, c, rot in canonical_order(layout):
        occ, _ = placement_cells(item, r, c, rot)
        for rr, cc in occ:
            prev = placed.get((rr, cc))
            if prev is None:
                placed[(rr, cc)] = (item.is_bag, item)
                continue
            prev_is_bag, prev_item = prev
            if item.is_bag:
                # S5.95 + S5.239a：canonical_order 下 bag 区先入序 → 此处必为
                #   bag 盖 bag（两层模型 bag 层互斥）→ 罚
                pen += PENALTY_PER_CELL
                continue
            if prev_is_bag:
                # 物品放入 bag 容器格 → 合法；S5.87 修正（last_occ 语义）：格归物品
                #   占用（首占者保持 bag 会让后续物品重复入格与游戏实际矛盾——
                #   greedy legal 同口径；bag 内物品互斥）
                placed[(rr, cc)] = (False, item)
                continue
            pen += PENALTY_PER_CELL
    return pen


# ---------------------------------------------------------------------------
# 成分
# ---------------------------------------------------------------------------
def star_align_parts(
    layout: Iterable[tuple[Item, int, int, int]],
    truth: st.StarTruthTable | None = None,
) -> tuple[float, float]:
    """成分 1 拆分（S569x v2）：返回 (命中项, free 项)
    star_align_value() = 两项之和；score() 中二者分别乘独立权重
    w["trigger"] / w.get("free", 0.0)——空闲星位是独立条件类型（RL方案 §四
    第 1 层「空闲星位类（反依赖）」），不与命中项共享 trigger 权重（否则
    trigger=0 定稿下 free 项永久无效，θ 无法独立学习）。

    命中项（S5.320 真值语义；S5.330 纯逐格）：
    star_hits = Σ_items Σ_命中星格 cover_value(星格, 覆盖物品)
    cover_value = w_match·trigger_strength(覆盖物品) + w_proxy·price_proxy(覆盖物品)
    - 星格被覆盖物品 gid 在 owner 的 primary 通道真值为 T → 命中（谓词判定源=
      `data/catalogs/star_truth_table.json`，per-item `canAffect` 谓词转译）；
      F/U（unknown）/ 无数据 → 不计命中（unknown 不二值化）
    - owner 无真值数据（非星主/未收录 gid）→ 无数据不行为（不计命中）
    - price_proxy = cost/100（意见 8：价值 proxy 非硬编码效果强度）

    历史沿革：S5.56–S5.329 曾要求 ≥2 星格命中才计贡献、命中数超 2 按 2/n_hit
    缩放（压制单链单星格假阳性）；用户 2026-09-16 判定该门控不应存在，S5.330
    移除——命中数/缩放不再参与，每个命中星格全额计入。

    free 项（S569x v2 E 类空闲星位语义，catalog 实证：Spear gid14 Destroy 4 Block /
    Very Long Spear gid417 Destroy 12 Block per free slot）：
    star_free = free_slots(布局) · Σ_items min(1, intensity_i/10)
    - free_slots = 布局中未被任何实体格覆盖的星格数（全板口径：任何物品的
      空闲星位都给 free-slot 语义物品供价值，反依赖：星位留空即获益）
    - 与命中项正交：同一星格要么被覆盖（命中项）要么空置（free 项），互斥不双计
    - 无 free-slot 语义物品 → 0（无数据不行为）
    """
    _dep_guard("score_v1", "star_align_parts")
    placements = canonical_order(layout)
    if truth is None:
        truth = st.load_truth_table()
    tgt_idx = truth.target_index
    grid: dict[tuple[int, int], tuple[Item, bool]] = {}
    occ_cells: set[tuple[int, int]] = set()
    star_cells: set[tuple[int, int]] = set()
    for item, r, c, rot in placements:
        occ, stars = placement_cells(item, r, c, rot)
        for cell in occ:
            grid[cell] = (item, item.is_bag)
        occ_cells.update(occ)
        star_cells.update(stars)

    hits = 0.0
    char_true = st.CHAR_TRUE
    for item, r, c, rot in placements:
        vals = truth.values(item.gid, st.CHANNELS[0])
        if vals is None:
            continue  # 无数据不行为：owner 无真值行（非星主/未收录）
        _, stars = placement_cells(item, r, c, rot)
        hit_sum = 0.0
        for cell in stars:
            cover = grid.get(cell)
            if cover is None:
                continue
            cover_item, _ = cover
            ci = tgt_idx.get(cover_item.gid)
            if ci is None:
                continue
            c = vals[ci]
            if c == char_true:
                pass
            elif c == st.CHAR_UNKNOWN:
                # S5.324 批 4：表 U + 双侧实例 → 在线谓词求值；非 True
                # （False / 残余 U / 无绑定）一律不计命中（三值语义不变）
                if inst_hit(item, cover_item) is not True:
                    continue
            else:
                continue
            hit_sum += MATCH_W * cover_item.trigger_strength + PROXY_W * (cover_item.cost / 100.0)
        hits += hit_sum

    # ---- E 类空闲星位（S569x v2，与命中项正交）----
    free = 0.0
    strengths = [
        s for s in (it.free_slot_strength for it, *_ in placements)
        if s is not None
    ]
    if strengths and star_cells:
        free_slots = len(star_cells - occ_cells)
        free = free_slots * sum(strengths)
    return hits, free


def star_align_value(
    layout: Iterable[tuple[Item, int, int, int]],
    truth: st.StarTruthTable | None = None,
    include_free: bool = True,
) -> float:
    """成分 1：触发条件满足（命中项 + free 项之和；S569x v2 拆分见 star_align_parts）
    include_free=False 回退旧行为（仅命中项，供对照/兼容）。
    详见 star_align_parts docstring（公式与实证）。"""
    _dep_guard("score_v1", "star_align_value")
    hits, free = star_align_parts(layout, truth)
    return hits + free if include_free else hits


def synergy_value(layout: Iterable[tuple[Item, int, int, int]]) -> float:
    """成分 2（方案公式项）：家族协同——相邻同 family 物品对
    相邻 = 两物品实体格存在曼哈顿距离 1 的对；family 交集非空"""
    _dep_guard("score_v1", "synergy_value")
    placements = canonical_order(layout)
    cell_item: dict[tuple[int, int], Item] = {}
    for item, r, c, rot in placements:
        occ, _ = placement_cells(item, r, c, rot)
        for cell in occ:
            cell_item[cell] = item
    pairs = 0
    seen = set()
    fam = family_set
    for cell, item in cell_item.items():
        fa = fam(item.family)
        if not fa:
            continue
        ga = item.gid
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nbr = cell_item.get((cell[0] + dr, cell[1] + dc))
            if nbr is None:
                continue
            gb = nbr.gid
            if gb == ga:
                continue
            if not (fa & fam(nbr.family)):
                continue
            key = (ga, gb) if ga < gb else (gb, ga)
            if key in seen:
                continue
            pairs += 1
            seen.add(key)
    return pairs


def craft_value(
    layout: Iterable[tuple[Item, int, int, int]],
    recipe_data: dict[int, dict] | None = None,
    fused_in_layout: bool = True,
) -> float:
    """成分 3：合成预留（方案 §5.2 公式，S5.48 静态配方表激活）
    craft(item) = w1·completion + w2·(count/8) + w3·fused_value − w4·missing_ratio
    每物品 / max(1, n)。recipe_data 无数据 → 0（无数据不行为）。

    S5.48 修正：recipe_data 从游戏侧补推格式改为**静态配方表构建**格式：
      {gid: {"count": int, "fused_value": float, "recipes": [
          {"fused": gid, "ingredients": [[gid,...],...]}  # 组数组（组内=等价可选成分）
      ]}}
    由 build_recipe_data(recipes.json) 生成。completion/missing 按**布局成分覆盖**计算：
      completion = 配方成分组被布局内物品（除自身）覆盖的比例（均值）
      missing_ratio = 未完成组占比（1 - completion 的配方级平均）
    completion 与物品位置无关（只与布局物品集合有关）——greedy 增量 Δcraft 用
    count/fused 布局无关部分即可（solve 最终全量评分含 completion，权威）。

    S5.56 修正（S554-4 诊断：craft completion 囤料假阳性——419 类 build 成分
    覆盖度 0.83 全败，合成结果不在布局内 → completion 虚高）→ fused_in_layout=True
    时配方合成结果（fused gid）不在布局 → 该配方 completion=0（材料白囤，missing
    罚照常）。旧行为 = fused_in_layout=False。
    """
    _dep_guard("score_v1", "craft_value")
    placements = list(layout)
    if not recipe_data:
        return 0.0
    gids_in_layout = {p[0].gid for p in placements}
    total = 0.0
    for item, *_ in placements:
        rd = recipe_data.get(item.gid)
        if not rd:
            continue  # 无配方数据物品 → 0（无数据不行为）
        recipes = rd.get("recipes", []) or []
        completions = []
        if recipes:
            for rec in recipes:
                fused = rec.get("fused", -1)
                fused_present = fused in gids_in_layout
                if fused_in_layout and not fused_present:
                    completions.append(0.0)
                    continue
                ingr_groups = rec.get("ingredients", []) or []
                if not ingr_groups:
                    completions.append(1.0)
                    continue
                done = 0
                for grp in ingr_groups:
                    if any(g in gids_in_layout for g in grp):
                        done += 1
                completions.append(done / len(ingr_groups))
            completion = sum(completions) / len(completions) if completions else 0.0
            missing_ratio = 1.0 - completion
        else:
            # 无配方成分数据（旧格式/无数据不行为）→ 不虚构 completion/missing
            completion, missing_ratio = 0.0, 0.0
        total += (
            CRAFT_W["completion"] * completion
            + CRAFT_W["count"] * min(rd.get("count", 0), CRAFT_COUNT_MAX) / CRAFT_COUNT_MAX
            + CRAFT_W["fused"] * rd.get("fused_value", 0.0)
            - CRAFT_W["missing"] * missing_ratio
        )
    return total / max(1, len(placements))


def build_recipe_data(
    recipes: dict[int, list[dict]],
    cat: dict[int, Item] | None = None,
    fused_cost: dict[int, float] | None = None,
) -> dict[int, dict]:
    """静态配方表 → score_v1 craft recipe_data（S5.48）
    recipes: recipes.json 的 "recipes" 字典 {gid: [{fused, base, catalyst, ingredients}, ...]}
    cat: catalog（fused 物品 cost 查表）；fused_cost: 预计算 fused gid → cost 映射
    （避免重复 load_catalog；无 cat 且无 fused_cost → fused_value 仅按 count 归一化）
    """
    cat_map = cat if cat is not None else load_catalog()
    out: dict[int, dict] = {}
    for gid_s, entries in recipes.items():
        gid = int(gid_s)
        fused_vals = []
        cleaned = []
        for e in entries:
            fused = int(e.get("fused", -1))
            if fused_cost is not None and fused in fused_cost:
                fused_vals.append(min(fused_cost[fused] / 50.0, 1.0))
            elif fused in cat_map:
                fused_vals.append(min(cat_map[fused].cost / 50.0, 1.0))
            # ingredients 清洗：-1（null）/-2（类型成分未解析）组保留计数但 gid 无效
            ingr = [[int(g) for g in grp if int(g) >= 0] for grp in e.get("ingredients", []) if grp]
            cleaned.append({"fused": fused, "ingredients": ingr})
        if not cleaned:
            continue
        out[gid] = {
            "count": len(cleaned),
            "fused_value": (sum(fused_vals) / len(fused_vals)) if fused_vals else 0.0,
            "recipes": cleaned,
        }
    return out


def load_recipes(path: Path | None = None) -> dict:
    """recipes.json → dict（静态配方表，S5.48 dump）"""
    p = Path(path) if path else ROOT / "recipes.json"
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def bag_util_value(layout: Iterable[tuple[Item, int, int, int]]) -> float:
    """成分 4：容器利用（方案 §2.2 + 用户意见 7：bag 空位同价值）
    bag_util = Σ_bag (bag 内放置物品价值 / bag 容器格数) / n_bags
    - bag 内放置 = 其他物品实体格落在 bag 容器格上
    - 价值 = 物品 cost/100（空位同价值：分母含全部容器格，未占格贡献 0）"""
    _dep_guard("score_v1", "bag_util_value")
    placements = list(layout)
    bags = [p for p in placements if p[0].is_bag]
    if not bags:
        return 0.0
    cell_owner: dict[tuple[int, int], Item] = {}
    for item, r, c, rot in placements:
        if item.is_bag:
            continue
        occ, _ = placement_cells(item, r, c, rot)
        for cell in occ:
            cell_owner[cell] = item
    total = 0.0
    for item, r, c, rot in bags:
        occ, _ = placement_cells(item, r, c, rot)
        if not occ:
            continue
        inside = sum(
            (cell_owner.get(cell).cost / 100.0) if cell_owner.get(cell) else 0.0 for cell in occ
        )
        total += inside / len(occ)  # 空位同价值：分母=全部容器格
    return total / len(bags)


def density_value(layout: Iterable[tuple[Item, int, int, int]]) -> float:
    """成分 5：基础密度（方案 §2.2）
    density = mean_items(cost / 占用格数)；无效果物品的兜底价值（base 战力代理）"""
    _dep_guard("score_v1", "density_value")
    placements = list(layout)
    if not placements:
        return 0.0
    total = 0.0
    for item, *_ in placements:
        if item.area <= 0:
            continue
        total += item.cost / item.area
    return total / len(placements)


# 绝对强度归一化上限（S5.54：S553-6 缺绝对强度维度——craft/density 均值化
# 稀释绝对强度；互搏胜率由物品数主导 ρ(win_rate,n_items)=+0.531）
STRENGTH_MAX_ITEMS = 40.0  # n_items 上限（互搏 423 库 4-52，40 为中高）
STRENGTH_MAX_PRICE = 500.0  # total_price 上限（高价值 build 参考）


def strength_value(layout: Iterable[tuple[Item, int, int, int]]) -> float:
    """成分 6（S5.54 新增，绝对强度维度）：跨物品数判别代理
    strength = (n_items/40 + total_price/500) / 2（双代理平均，归一化 ≈ [0,1]）
    - 均值化成分（craft/density/bag_util）随物品数增被稀释 → 与 n_items 负相关；
      strength 是计数/总额代理 → 与 n_items 正相关，补偿绝对强度
    - 通过 score(strength_w=...) 加入（默认 0 不改变既有行为）"""
    _dep_guard("score_v1", "strength_value")
    placements = list(layout)
    if not placements:
        return 0.0
    n = len(placements)
    tp = sum(item.cost for item, *_ in placements)
    return (n / STRENGTH_MAX_ITEMS + tp / STRENGTH_MAX_PRICE) / 2.0


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def score_components(
    layout: Iterable[tuple[Item, int, int, int]],
    board: tuple[int, int] = (7, 9),
    weights: dict[str, float] | None = None,
    recipe_data: dict[int, dict] | None = None,
    truth: st.StarTruthTable | None = None,
    fused_in_layout: bool = True,
) -> dict:
    """各成分原始值 + penalty（供 L2 增量评分 / 评测调试）
    board: (rows, cols)，默认 (7,9)=7 行 × 9 列（63 格；BPB 真实棋盘 9 列 × 7 行，
    S553-5 修正：旧默认 (9,7) 系行列颠倒，对低物品数布局影响小故历史 ρ 未察觉）
    S5.56 修正：透传 fused_in_layout（默认修正后行为）。
    S5.320：truth = 星位真值表（缺省懒加载）；star 成分判定源 = per-item 谓词真值。
    S5.330：star 命中为纯逐格口径（无命中数下限/cap 缩放）。
    """
    _dep_guard("score_v1", "score_components")
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)
    placements = canonical_order(layout)
    star_hits, star_free = star_align_parts(placements, truth)
    return {
        "star_align_value": star_hits,
        "free_star_value": star_free,
        "synergy_value": synergy_value(placements),
        "craft_value": craft_value(placements, recipe_data, fused_in_layout),
        "bag_util_value": bag_util_value(placements),
        "density_value": density_value(placements),
        "strength_value": strength_value(placements),
        "penalty": _validate(placements, *board),
        "n_items": len(placements),
        "weights": w,
    }


def score(
    layout: Iterable[tuple[Item, int, int, int]],
    board: tuple[int, int] = (7, 9),
    weights: dict[str, float] | None = None,
    recipe_data: dict[int, dict] | None = None,
    truth: st.StarTruthTable | None = None,
    strength_w: float = 0.0,
    fused_in_layout: bool = True,
) -> float:
    """score = w_trigger·star_align + w_synergy·synergy + w_craft·craft
               + w_bag·bag_util + w_density·density − penalty
               + strength_w·strength（S5.54 绝对强度维度，默认 0 关闭）

    layout: (Item, row, col, rotation) 序列；board: (rows, cols) 默认 (7,9)
    =7 行 × 9 列（BPB 真实棋盘 9 列 × 7 行，S553-5 修正）
    weights: 覆盖默认权重（strategy 输出 w_trigger 等，方案 §2.3）
    recipe_data: 游戏侧补推合成数据（无 → craft=0）
    truth: 星位真值表（缺省懒加载 data/catalogs/star_truth_table.json）
    strength_w: 绝对强度代理权重（0=关闭；互搏跨物品数评测建议 0.3~0.6）
    fused_in_layout: craft completion 要求合成结果在布局内（S5.56；默认 True）
    """
    _dep_guard("score_v1", "score")
    comp = score_components(layout, board, weights, recipe_data, truth,
                            fused_in_layout)
    w = comp["weights"]
    return (
        w["trigger"] * comp["star_align_value"]
        + w.get("free", 0.0) * comp["free_star_value"]
        + w["synergy"] * comp["synergy_value"]
        + w["craft"] * comp["craft_value"]
        + w["bag"] * comp["bag_util_value"]
        + w["density"] * comp["density_value"]
        - comp["penalty"]
        + strength_w * comp["strength_value"]
    )


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cat = load_catalog()
    print(f"catalog 加载: {len(cat)} 物品")
    print(f"触发词映射表: {MAP_PATH}")
    print(f"默认权重: {DEFAULT_WEIGHTS}（Σ={sum(DEFAULT_WEIGHTS.values())}）")
