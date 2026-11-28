"""sim.matchmaking —— vanilla 对手匹配全链 + handicap 复刻（S5.175 P0-1/P0-2）。

对照源码（行号 = 825/work/decrypted_src_vanilla_1.1.9b 实测）：
  - Core/RunDatabase.gd:311-355 getNextOpponentData（feasible 游标顺序取
    首个 isValid；TooManyUniques 例外 feasibleRuns.size()<100）；
  - Core/RunDatabase.gd:356-367 getDarkReflectionData（池耗尽 → 玩家自身
    镜像；数据源 = RunDatabase.serializeRound 571-609 的玩家当轮快照）；
  - Core/RunDatabase.gd:380-553 sortOpponents（feasible 过滤
    getNumRounds()>=curRound → 引擎流 shuffle → 13 项 mmScore → 升序）；
  - Core/RunDatabase.gd:41-43 rematchSameOpponentTimeout=12 /
    UNRANKED_RATING=-1000 / recentOpponentNames；
  - Utility/RunData.gd:329-345 isValid 包装 + 365-527 isRoundValid 逐轮校验；
  - Core/Game.gd:2509-2533 isSoftballRound/isSoftballStats/isItemHandicapStats
    （实现见 sim.run_rules）；
  - Core/Game.gd:2607-2619 handicap 汇总 + clamp；2775-2821 initOpponent
    droppedItems 应用（BagOrder 排序后跳过；背包类物品/武器顺延）；
  - Core/Game.gd:3853-3860 Unranked 不提交 rating（rating 仅作 handicap
    与 mmScore 门控输入）。

复刻口径注记：
  1. Godot Array.sort_custom 非稳定排序；但输入先经均匀 shuffle（429）→
     稳定排序在均匀随机输入上的同分相对序分布等价（同分序 = shuffle 序）。
  2. RunData.isValid 包装层只区分 Invalid/Questionable，**不传递**
     isRoundValid 的 TooManyUniques（既不判 Invalid 也不判 Questionable →
     被吞；RunDatabase.gd:334 的 TooManyUniques 分支在 vanilla 为死代码）。
     复刻保留逐轮判定值（round_validity）供审计，is_valid 与 vanilla 同。
  3. mmScore 的 RNG 消费顺序（vanilla 语义序）：inspectClasses flip(0.5)
     （Unranked）→ targetWins 半概率 -1 → 逐 run 噪声 randf_range(0,0.05)；
     isValid 内的 Questionable/TooManyUniques flip 亦消费 Util.rng。
  4. shuffle 在 vanilla 走引擎全局流（与 Util.rng 独立，S5.165）；sim 单流
     下默认共用 rng，可注入独立 shuffle_rng（分布等价，逐位不可对齐）。
  5. droppedItems 的 dropIndex 在 **BagOrder 排序前** 的物品数组上抽取
     （Game.gd:2787-2792），排序后按 itemIndex==dropIndex+1 命中；
     sort_BagOrder 语义=**背包类物品在前、非背包类物品在后**（Godot sort_custom 比较器
     返回 true 时前者在前；r1 真机不丢件率反演实证，见 drop_items）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import numpy as np

from .run_rules import (LEAGUES, MAX_WINS, SUBCLASS_ROUND, gold_at,
                        max_health_at)
from .crafting import RECIPES_CLASS_AVAIL as _CLASS_AVAIL_RECIPES

# RunDatabase.gd:3 / 41
UNRANKED_RATING = -1000.0
REMATCH_TIMEOUT = 12

# Utility/RunData.gd:316-323 raritiesPerRound（round 1..6 的
# Epic/Legendary/Godly 上限；索引 round-1）
RARITIES_PER_ROUND: tuple[tuple[int, int, int], ...] = (
    (0, 0, 0), (1, 0, 0), (2, 0, 0), (99, 1, 0), (99, 2, 0), (99, 99, 1),
    (99, 99, 2))

# RunData.gd:310-314 金币可疑度系数
GOLD_SUS_FACTOR1 = 0.9
GOLD_SUS_FACTOR2 = 1.1
GOLD_SUS_FACTOR3 = 1.25
GOLD_INVALID_FACTOR = 1.3
GOLD_LOW_FACTOR = 0.5

# 判定值（Utility/RunData.gd:27-32 Validity 枚举）
OK = "ok"
QUESTIONABLE = "questionable"
INVALID = "invalid"
TOO_MANY_UNIQUES = "too_many_uniques"

# Item.Rarity（Items/Item.gd:148-155）
_RARITY_INDEX = {"Common": 0, "Rare": 1, "Epic": 2, "Legendary": 3,
                 "Godly": 4, "Unique": 5}
# Item.Tag.Singular（Items/Item.gd:83-94）
_TAG_SINGULAR = 128

# ItemDescriptor.StuffedClasses（Items/ItemDescriptor.gd:9-20）
_CLASS_BIT = {"Ranger": 1, "Reaper": 2, "Berserker": 4, "Pyromancer": 8,
              "Mage": 16, "Adventurer": 32, "Engineer": 64}
_NEUTRAL_CLASSES = 127
_STUFFED_BY_NAME = {"Undefined": -1, "None": 0, "Ranger": 1, "Reaper": 2,
                    "Berserker": 4, "Pyromancer": 8, "Mage": 16,
                    "Adventurer": 32, "Engineer": 64, "Neutral": 127}
# 徒章（ItemBook.gd:1018-1024 classBadges；下标=职业位 0..6）
_CLASS_BADGES = ("Leaf Badge", "Skull Badge", "Wolf Badge", "Flame Badge",
                 "Magic Badge", "Twine Badge", "Cog Badge")

# Speak with Animals 的 pets 常量（Items/Exclusive/SpeakwithAnimals.gd:5-17；
# addAppropriations 对每个宠物 addAppropriatingItem("Speak with Animals")）
_SPEAK_WITH_ANIMALS_PETS: tuple[str, ...] = (
    "Rat", "Squirrel", "Rat Chef", "Hedgehog", "Squirrel Archer",
    "Hyper Hedgehog", "Carrot Goobert", "Snowmaster", "Forest Dragon",
    "Toad", "Poison Goobert", "Poison Frog", "Ruby Chonk", "Frog Prince",
    "Crow", "Ice Dragon",
    "Courage Puppy", "Wisdom Puppy", "Power Puppy",
    "Armored Courage Puppy", "Armored Wisdom Puppy", "Armored Power Puppy",
    "Cheese Goobert", "Steel Dragon",
    "Chili Goobert", "Fire Shelly", "Phoenix", "Phoenix2",
    "Emerald Whelp", "Sapphire Whelp", "Amethyst Whelp", "Obsidian Dragon",
    "Cat Spirit", "Owl Spirit", "Badger Spirit", "Cupcake Goobert",
    "Cupcake Dragon", "Broccoli Goobert", "Dragon Knight", "Jynx Staff",
    "Robodog", "Toast Goobert", "Mecha Bat", "Thunder Drake",
    "Goobling", "Shelly", "Steel Goobert", "Blood Goobert", "Ruby Whelp")

CLASS_NAMES: tuple[str, ...] = ("Ranger", "Reaper", "Berserker", "Pyromancer",
                                "Mage", "Adventurer", "Engineer")

#: 段位八档下界（`825/权威/段位与评分机制.md §一` 八段轴；与 leagueThresholds
#: 同源：0/50/120/200/300/400/480/550），用于候选缓存的分档键
TIER_LOWER: tuple[float, ...] = (0.0, 50.0, 120.0, 200.0, 300.0, 400.0,
                                 480.0, 550.0)
#: 评分噪声带宽（mmScore 第 13 项 `randf_range(0, 0.05)` 的上界）。该幅度远小于
#: 十三项里任何一项的间隔，噪声只在同一总分内翻转次序 ⇒ 旧算法的选中项等于
#: 「最低分集内均匀取一员」，缓存路径据此取用
NOISE_BAND = 0.05


def tier_index_of(rating: float) -> int:
    """评分 → 段位档下标（八档；低于首档归 0，高于末档归 7）。"""
    value = float(rating)
    index = 0
    for i, lower in enumerate(TIER_LOWER):
        if value >= lower:
            index = i
    return index


def win_term(their_wins: int, target_wins: int) -> float:
    """mmScore 第 9 项（RunDatabase.gd:524-530）：胜差的非对称罚分。"""
    diff = int(their_wins) - int(target_wins)
    return 10.0 * diff if diff > 0 else 5.0 * abs(diff)

_DEFAULT_DB: "DescriptorDB | None" = None


def default_db() -> "DescriptorDB":
    """进程级 DescriptorDB 单例（CSV 只读；~0.04s 构建）。"""
    global _DEFAULT_DB
    if _DEFAULT_DB is None:
        _DEFAULT_DB = DescriptorDB()
    return _DEFAULT_DB


# ======================================================================
# 名称位流编解码（BitStream.serializeString/deserializeString 直译）
# ======================================================================

def encode_name(name: str) -> str:
    """Util.sharedBitstream.serializeString（BitStream.gd:45-49）直译。"""
    bits: list[int] = []
    for byte in name.encode("utf-8"):
        for d in range(7, -1, -1):
            bits.append((byte >> d) & 1)
    out = []
    value = 0
    digit = 0
    for bit in bits:
        digit += 1
        value = (value << 1) + bit
        if digit == 6:
            out.append(value + 62)
            digit = 0
            value = 0
    if digit > 0:
        out.append((value << (6 - digit)) + 62)
    return bytes(out).decode("ascii")


def decode_name(encoded: str) -> str:
    """BitStream.deserializeString（BitStream.gd:51-58）直译（审计用）。"""
    bits: list[int] = []
    for ch in encoded:
        v = ord(ch) - 62
        if not (0 <= v <= 63):
            return ""
        for d in range(5, -1, -1):
            bits.append((v >> d) & 1)
    out = bytearray()
    for i in range(len(bits) // 8):
        byte = 0
        for b in bits[i * 8:i * 8 + 8]:
            byte = (byte << 1) + b
        out.append(byte)
    return out.decode("utf-8", errors="replace")


# ======================================================================
# 池数据模型（RunData 面）
# ======================================================================

@dataclass
class PoolRound:
    """对手单轮数据（deserializeStream 输出子集：health/stamina/items）。"""
    health: int
    stamina: int
    items: list[dict[str, Any]] = field(default_factory=list)
    # items 条目：{"gid","x","y","f"[,"g": [gemIndex,...]]}（f=面方向 0..3）

    def with_items(self, items: list[dict[str, Any]]) -> "PoolRound":
        return PoolRound(self.health, self.stamina, list(items))


@dataclass
class PoolRun:
    """对手池条目（RunData 直译：encodedName/playerId/rating/class/results/rounds）。"""
    encoded_name: str = ""
    player_id: str = ""
    rating: float = UNRANKED_RATING
    character_class: int = 1
    results: list[int] = field(default_factory=list)   # 18 项 RoundResult
    rounds: list[PoolRound] = field(default_factory=list)
    loadout: int = 0
    mm_score: float = 0.0

    def get_num_rounds(self) -> int:
        return len(self.rounds)

    def get_wins_at_round(self, round_num: int) -> int:
        """getWinsAtRound（RunData.gd:277-282）：前 roundNum 轮的胜场。"""
        wins = 0
        for i in range(max(0, int(round_num))):
            if i < len(self.results) and self.results[i] == 0:  # RoundResult.Win
                wins += 1
        return wins

    def deserialize_round(self, round_index: int) -> dict[str, Any] | None:
        """deserializeRound（RunData.gd:154-156）+ createRoundDict（163-186）。

        round_index 为 1-based；越界 → None（vanilla rounds[i-1] 越界会崩，
        复刻防御返回 None——调用方按无数据兜底）。
        """
        if not (1 <= int(round_index) <= len(self.rounds)):
            return None
        rd = self.rounds[int(round_index) - 1]
        return {
            "health": rd.health,
            "stamina": rd.stamina,
            "items": list(rd.items),
            "class": self.character_class,
            "loadout": self.loadout,
            "name": decode_name(self.encoded_name) if self.encoded_name else "",
            "chibi": False,
            "skins": [],
        }

    # ------------------------------------------------------------ 校验辅助
    def item_counts_until(self, round_num: int) -> dict[int, int] | None:
        """countItems（RunData.gd:288-298）直译。

        vanilla `for roundI in untilRound:` 迭代 0..R-1；
        `deserializeRound(0) ⇒ rounds[-1]`（末轮）⇒ 计数集合 =
        **{末轮} ∪ {1..R-1}**（R=1 时仅末轮；非 {1..R}）。
        轮数据缺失/解码失败 → None（vanilla deserializeRound 失败 → null）。
        """
        r = int(round_num)
        n = len(self.rounds)
        if n <= 0:
            return {}
        counts: dict[int, int] = {}
        indices = [n] + list(range(1, r))       # 末轮 + 1..R-1
        for r_i in indices:
            rd = self.deserialize_round(r_i)
            if rd is None:
                return None
            for it in rd["items"]:
                gid = it.get("gid")
                if gid is None:
                    return None
                counts[int(gid)] = counts.get(int(gid), 0) + 1
        return counts


def encode_round_items(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """玩家快照 items（gid/x/y/rot）→ 池口径（gid/x/y/f[+g]）。"""
    out = []
    for it in items:
        rot = it.get("rot")
        if rot is None:
            rot = it.get("f", 0) * 90
        entry = {"gid": int(it.get("gid", it.get("identifier"))),
                 "x": int(it["x"]), "y": int(it["y"]),
                 "f": int(rot) // 90}
        gems = it.get("gems") or it.get("g")
        if gems:
            entry["g"] = list(gems)
        out.append(entry)
    return out


# ======================================================================
# 描述符数据面（validity 检查用；CSV = data/catalogs/ItemData_e.csv）
# ======================================================================

@dataclass
class DescriptorInfo:
    gid: int
    name: str
    rarity: int
    price: float
    item_type: str
    classes: int
    random_unique_pool: bool
    is_subclass: bool
    is_bag: bool
    is_weapon: bool
    is_gem: bool
    singular: bool
    uniquest: float
    appropriating: tuple[int, ...]


class DescriptorDB:
    """CSV 描述符索引（ItemBook._ready 装载序直译，只读）。

    装载序（vanilla Sheets/ItemBook.gd，行号实测）：
      1. 行解析（717-944）：types = 主类型 + extraTypes；demo 列释放态
         （`nooo`=Unreleased，BETA=false 下 stats 整块不装载——price/rarity/
         tags/params 保持默认，classes 停留 Undefined）；
      2. released 门控第二循环（1096-1121）：gateItem / `appropriated` 列 /
         recipes 列（Recipe.init 遇未释放成分或产物 → 整条丢弃）；
      3. addCauldronRecipes（1273-1284，FULLVERSION）：Potion+Cauldron*→Strong X；
      4. calcClassAvailability（1286-1346）：
         a) craftingDepth 深度序 calcClassAvailability（183-197）：gateItem
            继承（classes==None 时取 gate 当前值）+ originatingRecipes 逐条
            AND(全料 = baseItem + ingredients；类型成分跳过) 再 OR；
         b) 全体追加（ItemDescriptor.addAppropriatingItem，Neutral 早退）：
            赠品（1307-1312，canBeGifted）/徒章（1314-1318）/铁匠锤
            （1320-1322）/Food→Amulet of Feasting（1326-1327；hasType 含
            extraTypes）/Dig Deeper（1329-1332，price∈[3,6]）/成品→Furcifer
            Prime（1334-1335）/法杖→Rainbow Potion（1337-1339）；
         c) 逐深度 calcAppropriation（213-224）：传导全料（含 baseItem）的
            appropriatingItems（去重）+ gateItem；
      5. class_override 覆盖（1130-1137；仅 released 行）；
      6. items_initialized → addAppropriations（1345-1351）：49 宠物
         （Items/Exclusive/SpeakwithAnimals.gd 常量）← Speak with Animals。
    """

    def __init__(self) -> None:
        from layout.item_data_csv import parse_params, rows as csv_rows
        self.by_gid: dict[int, DescriptorInfo] = {}
        self.gem_index: dict[int, int] = {}      # gid → gemList 下标
        self.gem_by_index: dict[int, int] = {}
        self.num_gems = 0
        rows = list(csv_rows())
        self._gid_order: list[int] = [int(r["id"]) for r in rows]
        names: dict[str, int] = {}
        for row in rows:
            names[row["name"]] = int(row["id"])
            if (row.get("type") or "").strip() == "Gem":
                gid = int(row["id"])
                self.gem_index[gid] = self.num_gems
                self.gem_by_index[self.num_gems] = gid
                self.num_gems += 1
        self._names = names
        self._rows = {int(r["id"]): r for r in rows}

        # ---- 1) 行面（第一循环 717-944）
        self._released: dict[int, bool] = {}
        self._types: dict[int, tuple[str, ...]] = {}
        self._price: dict[int, float] = {}
        self._rarity: dict[int, int] = {}
        self._tags: dict[int, int] = {}
        self._raw_classes: dict[int, int] = {}
        self._override: dict[int, int | None] = {}
        for row in rows:
            gid = int(row["id"])
            released = (row.get("demo") or "").strip() != "nooo"
            self._released[gid] = released
            self._types[gid] = self._types_of(row)
            if not released:
                # `if loadItem:` 块整体跳过（808-944）：stats 保持默认
                self._price[gid], self._rarity[gid], self._tags[gid] = 0.0, 0, 0
                self._raw_classes[gid] = -1      # classes 停留 Undefined
                self._override[gid] = None
                continue
            self._price[gid] = float(row.get("price") or 0)
            self._rarity[gid] = _RARITY_INDEX.get(
                (row.get("rarity") or "").strip(), 0)
            self._tags[gid] = self._tags_of(row)
            shop = (row.get("shop") or "").strip()
            self._raw_classes[gid] = self._classes_of(row, shop)
            override = (row.get("class_override") or "").strip()
            self._override[gid] = (self._sum_classes(override)
                                   if override else None)

        # ---- 2/3) released 门控：gate / appropriated / recipes
        self._gate: dict[int, int] = {}
        self._base_appr: dict[int, set[int]] = {}
        for row in rows:
            gid = int(row["id"])
            if not self._released[gid]:
                continue
            gate = (row.get("gateItem") or "").strip()
            if gate and gate in names:
                self._gate[gid] = names[gate]
            self._base_appr[gid] = {
                names[n.strip()] for n in
                (row.get("appropriated") or "").split(",")
                if n.strip() and n.strip() in names}
        self._recipes: dict[int, list[tuple[int, tuple[int | None, ...]]]] = {}
        for rec in _CLASS_AVAIL_RECIPES:   # parseRecipe 行序 + addCauldronRecipes
            # 相位 1+3 切面：Toolbox 替代/护符交叉在 ItemBook.gd:1145/1152
            # 注册，晚于 calcClassAvailability（1126）→ 不进 classes/
            # craftingDepth/appropriation（且护符交叉相互构成配方环）。
            base_gid = names.get(rec.base)
            if base_gid is None or not self._released[base_gid]:
                continue
            ings: list[int | None] = []
            ok = True
            for i, ing_name in enumerate(rec.ingredients):
                if rec.is_type_ingredient(i):    # Item.Type 键 → int 位
                    ings.append(None)
                    continue
                ing_gid = names.get(ing_name)
                if ing_gid is None or not self._released[ing_gid]:
                    ok = False                   # Recipe.init 丢弃整条
                    break
                ings.append(ing_gid)
            if not ok:
                continue
            fused_gid = names.get(rec.fused)
            if fused_gid is None or not self._released[fused_gid]:
                continue
            self._recipes.setdefault(fused_gid, []).append(
                (base_gid, tuple(ings)))

        # ---- 4a) 深度序 classes（gate 继承 + 配方 AND 全料）
        depth: dict[int, int] = {}
        visiting: set[int] = set()

        def _depth(gid: int) -> int:
            cached = depth.get(gid)
            if cached is not None:
                return cached
            recs = self._recipes.get(gid)
            if not recs:
                depth[gid] = 0
                return 0
            if gid in visiting:
                raise RuntimeError(f"[DescriptorDB] 配方环 gid={gid}")
            visiting.add(gid)
            d = 0
            for base, ings in recs:
                for ing in (base, *ings):
                    if ing is not None:
                        d = max(d, _depth(ing))
            visiting.discard(gid)
            depth[gid] = d + 1
            return depth[gid]

        # craftingDepthBuckets：按深度升序，同深度保持 CSV 行序（push 序）
        order = sorted(self._gid_order, key=_depth)
        cls_now: dict[int, int] = dict(self._raw_classes)
        for gid in order:
            cls = cls_now[gid]
            gate = self._gate.get(gid)
            if gate is not None and cls == 0:
                cls = cls_now[gate]
            recs = self._recipes.get(gid)
            if recs:
                if cls == -1:
                    cls = 0
                for base, ings in recs:
                    rc = _NEUTRAL_CLASSES
                    for ing in (base, *ings):
                        if ing is not None:
                            rc &= cls_now[ing]
                    cls |= rc
            if cls == -1:
                cls = 0
            cls_now[gid] = cls

        # ---- 4b) 赠品/徒章/食物/挖深/成品/法杖/铁匠锤（Neutral 早退）
        appr: dict[int, set[int]] = {
            gid: set(self._base_appr.get(gid, ())) for gid in self._gid_order}
        self._add_baseline_apprs(appr, cls_now)

        # ---- 4c) 逐深度 calcAppropriation（传导全料 + gateItem）
        for gid in order:
            if cls_now[gid] == _NEUTRAL_CLASSES:
                continue
            for base, ings in self._recipes.get(gid, ()):
                for ing in (base, *ings):
                    if ing is not None:
                        appr[gid] |= appr[ing]
            gate = self._gate.get(gid)
            if gate is not None:
                appr[gid].add(gate)

        # ---- 5/6) class_override → 终值；宠物 appropriation
        final_cls: dict[int, int] = {}
        for gid in self._gid_order:
            override = self._override[gid]
            final_cls[gid] = (override if override is not None
                              else cls_now[gid])
        speak_gid = names.get("Speak with Animals")
        if speak_gid is not None:
            for pet in _SPEAK_WITH_ANIMALS_PETS:
                pet_gid = names.get(pet)
                if pet_gid is not None and final_cls[pet_gid] != _NEUTRAL_CLASSES:
                    appr[pet_gid].add(speak_gid)

        for gid in self._gid_order:
            row = self._rows[gid]
            named: dict[str, float] = {}
            if self._released[gid]:
                for value, effect in parse_params(row):
                    if effect:
                        named[effect] = float(value)
            shop = (row.get("shop") or "").strip()
            self.by_gid[gid] = DescriptorInfo(
                gid=gid, name=row["name"],
                rarity=self._rarity[gid],
                price=self._price[gid],
                item_type=(row.get("type") or "").strip(),
                classes=final_cls[gid],
                random_unique_pool=(self._released[gid] and shop == "unique"),
                is_subclass=(self._released[gid] and ">" in shop),
                is_bag=((row.get("type") or "").strip() == "Bag"),
                is_weapon=((row.get("type") or "").strip()
                           in ("Melee Weapon", "Ranged Weapon", "Weapon")),
                is_gem=((row.get("type") or "").strip() == "Gem"),
                singular=bool(self._tags[gid] & _TAG_SINGULAR),
                uniquest=float(named.get("uniquest", 0.0)),
                appropriating=tuple(sorted(appr[gid])))
        self.empty_socket_id = self._binary_ceil(self.num_gems + 1) - 1

    # ------------------------------------------------------------ 追加面
    def _add_baseline_apprs(self, appr: dict[int, set[int]],
                            cls_now: dict[int, int]) -> None:
        """calcClassAvailability 的全体 addAppropriatingItem 段（1307-1339）。"""
        names = self._names
        for gid in self._gid_order:
            if cls_now[gid] == _NEUTRAL_CLASSES:
                continue
            cls = cls_now[gid]
            if self._can_be_gifted(gid, cls):
                for nm in ("Present", "Rainbow Badge",
                           "Stable Recombobulator", "Bag of Giving"):
                    if nm in names:
                        appr[gid].add(names[nm])
            if "Food" in self._types[gid] and self._rarity[gid] <= 4:
                if "Amulet of Feasting" in names:
                    appr[gid].add(names["Amulet of Feasting"])
            if gid in self._recipes and "Furcifer Prime" in names:
                appr[gid].add(names["Furcifer Prime"])
            if 3 <= self._price[gid] <= 6 and "Dig Deeper" in names:
                appr[gid].add(names["Dig Deeper"])
            if self._tags[gid] & 32 and "Rainbow Potion" in names:
                appr[gid].add(names["Rainbow Potion"])
            for ci in range(7):
                if cls & (1 << ci):
                    badge = _CLASS_BADGES[ci]
                    if badge in names:
                        appr[gid].add(names[badge])
            if self._rows[gid]["name"] == "Forging Hammer":
                for nm in ("Rainbow Badge", "Wolf Badge", "Bag of Giving"):
                    if nm in names:
                        appr[gid].add(names[nm])

    @staticmethod
    def _tags_of(row: dict[str, str]) -> int:
        """Table.getFlags("tags",Item.Tag)（Table.gd:38-44）直译。"""
        tags = {"None": 0, "Lifesteal": 1, "Stone": 2, "Scroll": 8,
                "Dragon": 16, "Staff": 32, "BattleRage": 64,
                "Singular": 128, "Transient": 256, "Bow": 512}
        total = 0
        for flag in (row.get("tags") or "").replace(" ", "").split(","):
            if flag:
                total += tags.get(flag, 0)
        return total

    @staticmethod
    def _types_of(row: dict[str, str]) -> tuple[str, ...]:
        """types 数组（ItemBook.gd:751-766）：主类型 + extraTypes。

        Melee/Ranged Weapon 主类型在 vanilla 映射为 Weapon（Melee/Ranged
        由延迟 addItemType 追加）——hasType 语义面（例：Food 可出现在
        extraTypes，Light Flower 334）。
        """
        main = (row.get("type") or "").strip()
        out: list[str] = []
        if main == "Melee Weapon":
            out += ["Weapon", "Melee"]
        elif main == "Ranged Weapon":
            out += ["Weapon", "Ranged"]
        elif main:
            out.append(main)
        for word in (row.get("extraTypes") or "").replace(" ", "").split(","):
            if word:
                out.append(word)
        return tuple(out)

    @staticmethod
    def _sum_classes(spec: str) -> int:
        """Table.getEnuStuffed（class_override 列）：枚举名求和。"""
        cls = 0
        for word in spec.replace(" ", "").split(","):
            cls += _STUFFED_BY_NAME.get(word, 0)
        return cls

    def _can_be_gifted(self, gid: int, cls: int) -> bool:
        """canBeGifted（ItemBook.gd:1512-1523）：非 Unique/非 Transient
        且对某已解锁职业可用（FULLVERSION → 7 职业全解锁）。"""
        if self._rarity[gid] == 5:
            return False
        if self._tags[gid] & 256:           # Transient
            return False
        return bool(cls & _NEUTRAL_CLASSES)

    @staticmethod
    def _binary_ceil(n: int) -> int:
        v = 1
        while v < n:
            v <<= 1
        return v

    @staticmethod
    def _classes_of(row: dict[str, str], shop: str) -> int:
        """ItemBook.gd:826-942 shop 列 classes 解析（与 sim.shop 同语义）。"""
        if shop == "no":
            return 0
        if shop in ("unique", "special"):
            return _NEUTRAL_CLASSES
        if ">" in shop:
            return _CLASS_BIT.get(shop.split(">", 1)[0], 0)
        if row.get("type") == "Skill":
            parts = shop.split(" ")
            if len(parts) < 2:
                return _NEUTRAL_CLASSES
            cls = 0
            for name in parts[0].split(","):
                # ItemBook.gd:913-916：StuffedClasses[className]（含 Neutral=127）
                cls += _STUFFED_BY_NAME.get(name.strip(), 0)
            return cls or 0
        if shop in _CLASS_BIT:
            return _CLASS_BIT[shop]
        if shop == "":
            return _NEUTRAL_CLASSES
        return 0

    def get(self, gid: int) -> DescriptorInfo | None:
        return self.by_gid.get(int(gid))


# ======================================================================
# 逐轮有效性（RunData.isRoundValid 直译）
# ======================================================================

class RunValidator:
    """isValid/isRoundValid 复刻（RunData.gd:329-527）。

    参数面：
      - db：DescriptorDB（CSV 数据面）；
      - class_health/class_gold：职业基础值（CharacterClass.tres，7 职业
        一致 25/5/13——sim.classes_data 直读）；
      - start_price：getStartInventoryPrice(class, loadout) 可注入
        （默认用 classes_data 起始物品价格和）；
      - own_uniques：ItemBook.getNumInventoryUniques()（选人玩家当前棋盘
        unique 数；仅影响 Questionable/TooManyUniques 翻硬币，默认 0）；
      - rng：Util.rng 面（flip 消费）；None → 恒 0.5 判定（确定性，测试用）。
      - cache：按 (id(run), current_round) 缓存 isValid 结果（性能；vanilla
        每次重掷 flip——分布等价，逐位不可对齐）。
    """

    def __init__(self, db: DescriptorDB | None = None, *, rng: Any = None,
                 class_health: dict[str, int] | None = None,
                 class_gold: dict[str, int] | None = None,
                 start_price: Callable[[int, int], float] | None = None,
                 own_uniques: int = 0, cache: bool = True) -> None:
        self.db = db if db is not None else DescriptorDB()
        self.rng = rng
        self.class_health = class_health or {c: 25 for c in CLASS_NAMES}
        self.class_gold = class_gold or {c: 13 for c in CLASS_NAMES}
        self.own_uniques = int(own_uniques)
        self.cache = bool(cache)
        self._cache: dict[tuple[int, int], str] = {}
        self._start_price = start_price or self._default_start_price
        self.stats: dict[str, int] = {}

    # ------------------------------------------------------------ 工具
    def _flip(self, chance: float) -> bool:
        if self.rng is None:
            return False
        return bool(self.rng.flip(chance))

    def _default_start_price(self, class_idx: int, loadout: int) -> float:
        from .classes_data import starting_items
        name = CLASS_NAMES[class_idx] if 0 <= class_idx < len(CLASS_NAMES) \
            else "Reaper"
        total = 0.0
        for ident, _face, _x, _y in starting_items(name, loadout):
            info = self.db.by_gid.get(self._gid_of_name(ident))
            if info is not None:
                total += info.price
        return total

    def _gid_of_name(self, name: str) -> int:
        for gid, info in self.db.by_gid.items():
            if info.name == name:
                return gid
        return -1

    def _bump(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    # ------------------------------------------------------------ 逐轮
    def round_validity(self, run: PoolRun, round_num: int,
                       current_round: int) -> str:
        """isRoundValid（RunData.gd:365-527）直译。"""
        db = self.db
        # isClassUnlocked（Game.gd:1916-1920）：FULLVERSION → showExclusiveContent
        # → 恒 true（sim 全职业解锁面）
        rd = run.deserialize_round(round_num)
        if rd is None:
            self._bump("sus_6")
            return INVALID
        cls = int(rd["class"])
        health = int(rd["health"])
        base_hp = self.class_health.get(
            CLASS_NAMES[cls] if 0 <= cls < len(CLASS_NAMES) else "Reaper", 25)
        if health != max_health_at(base_hp, round_num):
            self._bump("sus_1_health")
            return INVALID
        items = rd["items"]
        if int(rd["stamina"]) > 20:
            self._bump("sus_2_stamina_gt20")
            return INVALID
        num_uniques = 0
        unique_limit = 1.0
        for it in items:
            gid = int(it["gid"])
            if gid == self._gid_of_name("Platin Customer Card"):
                unique_limit += 1
            if gid == self._gid_of_name("Uniquely Unique"):
                info = db.get(gid)
                unique_limit += (info.uniquest if info else 0.0)
        item_counter = run.item_counts_until(round_num)
        if item_counter is None:
            self._bump("sus_11_counter")
            return INVALID
        inventory_price = 0.0
        num_subclass = 0
        bonus_stamina = 0
        num_rarity = [0, 0, 0]
        for it in items:
            gid = int(it["gid"])
            info = db.get(gid)
            if info is None:
                self._bump("sus_unknown_gid")
                return INVALID
            if not self._available_for(info, cls, item_counter):
                self._bump("sus_4_class")
                return INVALID
            if info.singular and self._count_gid(items, gid) > 1:
                self._bump("sus_9_singular")
                return INVALID
            if info.rarity == 5 and self._count_gid(items, gid) > 1:
                self._bump("sus_9b_unique_dup")
                return INVALID
            if info.random_unique_pool:
                num_uniques += 1
                if num_uniques > unique_limit:
                    self._bump("sus_7_uniques")
                    return INVALID
                if current_round == round_num:
                    if num_uniques >= 1 and self.own_uniques == 0 \
                            and self._flip(0.5):
                        self._bump("sus_7c_questionable")
                        return QUESTIONABLE
            if info.is_subclass:
                num_subclass += 1
                if num_subclass > 0 and round_num < SUBCLASS_ROUND:
                    self._bump("sus_12_subclass_early")
                    return INVALID
                if num_subclass > 1:
                    self._bump("sus_12b_subclass_dup")
                    return INVALID
            if info.rarity in (2, 3, 4) and round_num < len(RARITIES_PER_ROUND):
                num_rarity[info.rarity - 2] += 1
            if info.name == "Stamina Sack":
                bonus_stamina += 1
            inventory_price += info.price
            for gem_index in it.get("g") or []:
                gem_index = int(gem_index)
                if gem_index >= db.num_gems and gem_index != db.empty_socket_id:
                    self._bump("sus_13_gem_index")
                    return INVALID
                if gem_index == db.empty_socket_id:
                    continue
                gem_gid = db.gem_by_index.get(gem_index)
                gem = db.get(gem_gid) if gem_gid is not None else None
                if gem is None:
                    self._bump("sus_13_gem_index")
                    return INVALID
                if not self._available_for(gem, cls, item_counter):
                    self._bump("sus_4g_gem_class")
                    return INVALID
                if gem.random_unique_pool:
                    num_uniques += 1
                    if num_uniques > unique_limit:
                        self._bump("sus_7b_gem_uniques")
                        return INVALID
                    if num_uniques == 1 and self.own_uniques == 0:
                        if self._flip(0.6):
                            self._bump("sus_gem_tmu")
                            return TOO_MANY_UNIQUES
                inventory_price += gem.price
        if 5 + bonus_stamina != int(rd["stamina"]):
            self._bump("sus_2b_stamina")
            return INVALID
        gold_in_round = gold_at(self.class_gold.get(
            CLASS_NAMES[cls] if 0 <= cls < len(CLASS_NAMES) else "Reaper", 13),
            round_num)
        if round_num == 1:
            gold_in_round = gold_in_round * GOLD_SUS_FACTOR1
        elif round_num <= 3:
            gold_in_round = gold_in_round * GOLD_SUS_FACTOR2
        else:
            gold_in_round = gold_in_round * GOLD_SUS_FACTOR3
        # vanilla 怪癖（RunData.gd:490）：`if loadout==RandomLoadout or
        # Game.Loadout.RandomCharacter:` —— 第二个操作数是常量 3（truthy）
        # → 条件恒真，**所有 run 都走 RandomLoadout 分支**
        # （max(L1,L2)+2；真机 r1 逐职业最大可接受价 = floor(our_gold)+2
        # 实证全 7 职业一致）。loadout 实际值对本判定无影响。
        gold_in_round += max(self._start_price(cls, 0),
                             self._start_price(cls, 1))
        gold_in_round += 2
        lower = gold_in_round * GOLD_LOW_FACTOR
        upper = gold_in_round * GOLD_INVALID_FACTOR
        gold_in_round = float(int(gold_in_round // 1))    # floor
        if inventory_price > upper:
            self._bump("sus_3c_price_high")
            return INVALID
        if inventory_price > gold_in_round:
            self._bump("sus_3_price")
            return QUESTIONABLE
        if inventory_price < lower:
            self._bump("sus_3b_price_low")
            return QUESTIONABLE
        if round_num < len(RARITIES_PER_ROUND):
            for rarity in range(3):
                if num_rarity[rarity] > RARITIES_PER_ROUND[round_num - 1][rarity]:
                    self._bump("sus_10_rarity")
                    return QUESTIONABLE
        return OK

    def _available_for(self, info: DescriptorInfo, class_idx: int,
                       item_counter: dict[int, int]) -> bool:
        """isAvailableForClassOrAppropriated（RunData.gd:356-364）。"""
        bit = 1 << class_idx if 0 <= class_idx < 32 else 0
        if info.classes & bit:
            return True
        for gid in info.appropriating:
            if item_counter.get(gid, 0) != 0:
                return True
        return False

    @staticmethod
    def _count_gid(items: list[dict[str, Any]], gid: int) -> int:
        return sum(1 for it in items if int(it["gid"]) == gid)

    # ------------------------------------------------------------ 包装
    def is_valid(self, run: PoolRun, current_round: int) -> str:
        """isValid（RunData.gd:329-345）直译：只返回 OK/INVALID。"""
        key = (id(run), int(current_round))
        if self.cache and key in self._cache:
            return self._cache[key]
        num_questionable = 0
        n = run.get_num_rounds()
        result = OK
        for round_num in range(1, n + 1):
            validity = self.round_validity(run, round_num, current_round)
            if validity == INVALID:
                result = INVALID
                break
            if validity == QUESTIONABLE:
                if round_num == current_round:
                    result = INVALID
                    break
                num_questionable += 1
        if result == OK and n > 0 and num_questionable / float(n) > 0.3:
            self._bump("sus_invalid_3_rate")
            result = INVALID
        if self.cache:
            self._cache[key] = result
        return result


# ======================================================================
# 玩家门控输入
# ======================================================================

class MatchmakingProfile:
    """玩家侧输入（Game 单例状态子集：模式/评分/局计数/身份）。

    Unranked 训练语境（AIBridge startUnrankedPressed，CustomRules 默认值）：
    mode="Unranked"、custom_rules_active=False → weAreUnranked=True、
    curRating=0；rating 表来自 backpack.save rating3（训练环境全 0）。
    """

    def __init__(self, *, class_name: str = "Reaper",
                 rating_by_class: dict[str, float] | None = None,
                 runs_started: int = 1, run_wins: int = 0,
                 identifier: str = "", name: str = "",
                 mode: str = "Unranked", custom_rules_active: bool = False,
                 switch_mode: bool = False, full_version: bool = True,
                 beta: bool = False) -> None:
        self.class_name = class_name
        self.rating_by_class = dict(rating_by_class or {})
        self.runs_started = int(runs_started)
        self.run_wins = int(run_wins)
        self.identifier = identifier
        self.name = name
        self.mode = mode
        self.custom_rules_active = bool(custom_rules_active)
        self.switch_mode = bool(switch_mode)
        self.full_version = bool(full_version)
        self.beta = bool(beta)

    def rating(self, class_name: str | None = None) -> float:
        return float(self.rating_by_class.get(class_name or self.class_name,
                                              0.0))


# ======================================================================
# 候选索引与缓存（按 池版本 × 回合 × 段位档 物化一次）
# ======================================================================

class CandidateIndex:
    """一个（池版本 × 回合 × 段位档 × 模式门控）的候选索引（只读）。

    只存**逐次开战不变的量**：候选集合（`round >= 回合` 的池条目，池序）、
    逐局胜场 `get_wins_at_round(回合-1)`、职业、rating、是否 unranked、
    以及十三项里与逐次状态无关的固定分项（模式隔离 +1000、10 胜隔离 +1000）。
    逐次开战变化的项（自身/同名、rematch、职业四项、胜差、rating 影射、噪声）
    在 `Matchmaker.sort_opponents_cached` 里按当前状态合成——十三项一项不少。

    物化面不含任何随机消费，是（池, 回合, 段位档）的纯函数；因此同一进程内
    多个环境共享同一档索引不会互相影响。
    """

    __slots__ = ("runs", "n", "base", "wins", "cls", "cls_safe", "rating",
                 "unranked", "by_player_id", "by_encoded_name",
                 "_win_base", "_rating_vec", "_cls_vec")

    def __init__(self) -> None:
        self.runs: list[PoolRun] = []
        self.n = 0
        self.base = np.zeros(0, dtype=np.float64)
        self.wins = np.zeros(0, dtype=np.int64)
        self.cls = np.zeros(0, dtype=np.int8)
        self.cls_safe = np.zeros(0, dtype=np.int64)
        self.rating = np.zeros(0, dtype=np.float64)
        self.unranked = np.zeros(0, dtype=bool)
        self.by_player_id: dict[str, np.ndarray] = {}
        self.by_encoded_name: dict[str, np.ndarray] = {}
        self._win_base: dict[int, np.ndarray] = {}
        self._rating_vec: dict[float, np.ndarray] = {}
        self._cls_vec: dict[tuple, np.ndarray] = {}

    # ------------------------------------------------------------ 合成面
    def win_base(self, target_wins: int) -> np.ndarray:
        """固定分项 + 胜差项（第 9 项）；按 target_wins 缓存（11 种取值）。"""
        got = self._win_base.get(int(target_wins))
        if got is not None:
            return got
        diff = self.wins - int(target_wins)
        term = np.where(diff > 0, 10.0 * diff, 5.0 * np.abs(diff))
        got = self.base + term
        self._win_base[int(target_wins)] = got
        return got

    def rating_vec(self, cur_rating: float) -> np.ndarray:
        """rating 项（第 12 项，含离值 +12）；按精确评分缓存。"""
        key = float(cur_rating)
        got = self._rating_vec.get(key)
        if got is not None:
            return got
        diff = np.abs(key - self.rating)
        vec = np.minimum(1.0, np.maximum(0.0, diff / 1000.0))
        vec = vec + np.where(diff > 150.0, 12.0, 0.0)
        if self.unranked.any():
            vec = np.where(self.unranked, 0.0, vec)
        self._rating_vec[key] = vec
        return vec

    def class_vec(self, min_classes: tuple[int, ...],
                  max_classes: tuple[int, ...],
                  last_class: int | None,
                  prev_class: int | None) -> np.ndarray:
        """职业四项（第 5~8 项）：按职业查表后摊到候选上。"""
        key = (min_classes, max_classes, last_class, prev_class)
        got = self._cls_vec.get(key)
        if got is not None:
            return got
        lut = np.zeros(128, dtype=np.float64)
        for cls in min_classes:
            lut[int(cls)] -= 0.1
        for cls in max_classes:
            lut[int(cls)] += 0.1
        if last_class is not None and 0 <= int(last_class) < 128:
            lut[int(last_class)] += 0.2
        # 连撞三项是嵌套条件（vanilla：`[-1].class == run.class` 成立时再判
        # `[-2].class == run.class`）⇒ 只有前后两只对手同职业时才叠加 +22
        if (prev_class is not None and last_class is not None
                and int(prev_class) == int(last_class)
                and 0 <= int(prev_class) < 128):
            lut[int(prev_class)] += 22.0
        vec = lut[self.cls_safe]
        if len(self._cls_vec) > 64:
            self._cls_vec.clear()
        self._cls_vec[key] = vec
        return vec


def build_candidate_index(mm: "Matchmaker", cur_round: int,
                          we_are_unranked: bool) -> CandidateIndex:
    """物化一个档位的候选索引（无随机消费）。

    对应 sortOpponents 的两段：feasible 过滤（`getNumRounds() >= curRound`）
    与逐 run 的十三项里只依赖（run, 回合, 模式门控）的固定分项。
    """
    index = CandidateIndex()
    runs = [run for run in mm.pool if run.get_num_rounds() >= int(cur_round)]
    n = len(runs)
    index.runs = runs
    index.n = n
    if n == 0:
        return index
    rounds_before = int(cur_round) - 1
    base = np.zeros(n, dtype=np.float64)
    wins = np.zeros(n, dtype=np.int64)
    cls = np.zeros(n, dtype=np.int8)
    rating = np.zeros(n, dtype=np.float64)
    unranked = np.zeros(n, dtype=bool)
    by_player_id: dict[str, list[int]] = {}
    by_encoded_name: dict[str, list[int]] = {}
    for i, run in enumerate(runs):
        their_wins = int(run.get_wins_at_round(rounds_before))
        wins[i] = their_wins
        cls[i] = int(run.character_class)
        rating[i] = float(run.rating)
        they_unranked = run.rating == UNRANKED_RATING
        unranked[i] = they_unranked
        term = 0.0
        if we_are_unranked != they_unranked:
            term += 1000.0
        if their_wins == MAX_WINS:
            term += 1000.0
        base[i] = term
        if run.player_id:
            by_player_id.setdefault(run.player_id, []).append(i)
        if run.encoded_name:
            by_encoded_name.setdefault(run.encoded_name, []).append(i)
    index.base = base
    index.wins = wins
    index.cls = cls
    index.cls_safe = np.clip(cls.astype(np.int64), 0, 127)
    index.rating = rating
    index.unranked = unranked
    index.by_player_id = {k: np.asarray(v, dtype=np.int64)
                          for k, v in by_player_id.items()}
    index.by_encoded_name = {k: np.asarray(v, dtype=np.int64)
                             for k, v in by_encoded_name.items()}
    return index


class CandidateCache:
    """候选索引缓存：键 =（回合 × 段位档 × 模式门控），池版本由缓存自身承载。

    命中与失效都可观测（`stats`）：`hit`／`miss`／`new_round`／`new_tier`／
    `new_gate` 计数，`entries` 为当前档数。
    """

    __slots__ = ("pool_version", "entries", "stats")

    def __init__(self, pool_version: str) -> None:
        self.pool_version = str(pool_version)
        self.entries: dict[tuple[int, int, bool, str], CandidateIndex] = {}
        self.stats: dict[str, int] = {"hit": 0, "miss": 0, "new_round": 0,
                                      "new_tier": 0, "new_gate": 0,
                                      "new_salt": 0}

    def key_of(self, cur_round: int, cur_rating: float,
               we_are_unranked: bool, salt: str = "") -> tuple[int, int, bool, str]:
        """档位键：回合 × 段位档 × 模式门控 × 候选集盐。

        `salt` 由对手源给出，用于同一池版本下候选集另有切分的情形（分档课程池
        按回合取档），空串表示整池。
        """
        return (int(cur_round), tier_index_of(cur_rating),
                bool(we_are_unranked), str(salt))

    def get(self, mm: "Matchmaker", cur_round: int, cur_rating: float,
            we_are_unranked: bool, salt: str = "") -> tuple[CandidateIndex, bool]:
        """取档位索引；返回 (索引, 是否命中)。未命中就地物化并记账失效原因。"""
        key = self.key_of(cur_round, cur_rating, we_are_unranked, salt)
        got = self.entries.get(key)
        if got is not None:
            self.stats["hit"] += 1
            return got, True
        self.stats["miss"] += 1
        if not any(k[0] == key[0] for k in self.entries):
            self.stats["new_round"] += 1
        elif not any(k[1] == key[1] for k in self.entries):
            self.stats["new_tier"] += 1
        elif not any(k[3] == key[3] for k in self.entries):
            self.stats["new_salt"] += 1
        else:
            self.stats["new_gate"] += 1
        index = build_candidate_index(mm, cur_round, we_are_unranked)
        self.entries[key] = index
        return index, False


#: 进程级共享缓存（按池版本登记；语料池版本内容寻址，同版本即同池）
_SHARED_CACHES: dict[str, CandidateCache] = {}


def shared_cache(pool_version: str) -> CandidateCache:
    """按池版本取进程级共享缓存（同版本复用；空版本号 → 硬报错）。"""
    token = str(pool_version)
    if not token:
        raise ValueError("候选缓存需要非空池版本号")
    got = _SHARED_CACHES.get(token)
    if got is None:
        got = _SHARED_CACHES[token] = CandidateCache(token)
    return got


# ======================================================================
# 匹配器（sortOpponents + getNextOpponentData + dark reflection）
# ======================================================================

class Matchmaker:
    """RunDatabase 匹配状态机（一局一个实例，跨轮保持 recent 记录）。

    用法（每次战斗开场）：
      mm.sort_opponents(cur_round, player_wins)
      rd = mm.next_opponent(cur_round, round_reduction)   # dict | 镜像
      mm.apply_handicap(rd, dropped_items, player_round=None)
    """

    def __init__(self, pool: Iterable[PoolRun], *,
                 profile: MatchmakingProfile,
                 rng: Any,
                 shuffle_rng: Any = None,
                 validator: RunValidator | None = None,
                 validate: bool = True) -> None:
        self.pool = list(pool)
        self.profile = profile
        self.rng = rng
        self.shuffle_rng = shuffle_rng if shuffle_rng is not None else rng
        self.validator = validator
        self.validate = bool(validate)
        # RunDatabase.gd:36-43 状态
        self.feasible_runs: list[PoolRun] = []
        self.cur_opponent_index = 0
        self.recent_opponent_runs: list[PoolRun] = []
        self.recent_opponent_names: list[str] = []
        self.face_dark_reflection = False
        self.faced_no_connection_dark_reflection = 0
        self.cur_round = 1
        # 统计（审计面）
        self.stats: dict[str, int] = {}

    # ------------------------------------------------------------ 生命周期
    def start_run(self) -> None:
        """startRun（RunDatabase.gd:303-307）：清 recent 记录。"""
        self.recent_opponent_runs.clear()
        self.recent_opponent_names.clear()
        self.faced_no_connection_dark_reflection = 0

    # ------------------------------------------------------------ 打分
    def _mode_gates(self) -> tuple[float, bool]:
        """模式与评分门控（sortOpponents 前两段）：→ (cur_rating, we_are_unranked)。"""
        cur_rating = 0.0
        we_are_unranked = False
        if self.profile.mode == "Unranked":
            if self.profile.switch_mode:
                cur_rating = 0.0          # getSwitchModeRating（sim 无排位分）
                we_are_unranked = False
            elif self.profile.custom_rules_active:
                we_are_unranked = True
            else:
                we_are_unranked = True    # CustomRules.UNRANKED 默认
        elif self.profile.mode == "Ranked":
            we_are_unranked = False
            cur_rating = self.profile.rating()
        else:                              # History/Lobbies 面（sim 不达）
            we_are_unranked = True
        return cur_rating, we_are_unranked

    def sort_opponents(self, cur_round: int, player_wins: int) -> None:
        """sortOpponents（RunDatabase.gd:380-553）直译。"""
        self.cur_round = int(cur_round)
        encoded_player_name = encode_name(self.profile.name) \
            if self.profile.name else ""
        self.feasible_runs = []
        self.cur_opponent_index = 0

        # ---------------------------------------------------- 评分/模式门控
        cur_rating, we_are_unranked = self._mode_gates()

        # ---------------------------------------------------- feasible 过滤
        for run in self.pool:
            if run.get_num_rounds() >= self.cur_round:
                self.feasible_runs.append(run)
        # feasibleRuns.shuffle()（引擎全局流；sim 单流/注入流）
        self._shuffle(self.feasible_runs)

        # ---------------------------------------------------- 职业平衡面
        class_counter = [0] * 7
        min_classes: list[int] = []
        max_classes: list[int] = []
        if self.profile.mode == "Unranked":
            inspect_classes = bool(self.rng.flip(0.5))
        else:
            inspect_classes = bool(self.rng.flip(0.8))
        if self.profile.full_version and inspect_classes:
            for run in self.recent_opponent_runs:
                if 0 <= run.character_class < 7:
                    class_counter[run.character_class] += 1
            lo = min(class_counter)
            hi = max(class_counter)
            min_classes = [i for i, v in enumerate(class_counter) if v == lo]
            max_classes = [i for i, v in enumerate(class_counter) if v == hi]

        recent_names_dict: dict[str, int] = {}
        for i, name in enumerate(self.recent_opponent_names):
            recent_names_dict[name] = i

        target_wins = int(player_wins)
        from .run_rules import is_below_league
        if is_below_league(self.profile.rating(), LEAGUES["Master"]):
            if self.rng.randf() < 0.5:
                target_wins = max(target_wins - 1, 0)

        # ---------------------------------------------------- mmScore
        for run in self.feasible_runs:
            run.mm_score = 0.0
            if self.profile.identifier and run.player_id == self.profile.identifier:
                run.mm_score += 10000
            elif encoded_player_name and run.encoded_name == encoded_player_name:
                run.mm_score += 5000

            they_are_unranked = run.rating == UNRANKED_RATING
            if we_are_unranked != they_are_unranked:
                run.mm_score += 1000

            rematch_malus = 0.0
            matched_before = recent_names_dict.get(run.encoded_name, -1)
            if matched_before != -1:
                last_encounter = len(self.recent_opponent_names) - matched_before
                if last_encounter <= REMATCH_TIMEOUT:
                    if last_encounter < 5:
                        rematch_malus += 1100
                    else:
                        rematch_malus += 131
                    rematch_malus += (REMATCH_TIMEOUT - last_encounter)
                elif last_encounter <= REMATCH_TIMEOUT + 10:
                    rematch_malus += 0.2
                elif last_encounter <= REMATCH_TIMEOUT + 20:
                    rematch_malus += 0.1
            run.mm_score += rematch_malus

            if self.profile.full_version and inspect_classes:
                if run.character_class in min_classes:
                    run.mm_score -= 0.1
                if run.character_class in max_classes:
                    run.mm_score += 0.1
                if self.recent_opponent_runs and \
                        self.recent_opponent_runs[-1].character_class == \
                        run.character_class:
                    run.mm_score += 0.2
                    if len(self.recent_opponent_runs) >= 2 and \
                            self.recent_opponent_runs[-2].character_class == \
                            run.character_class:
                        run.mm_score += 22

            their_wins = run.get_wins_at_round(self.cur_round - 1)
            win_dif = their_wins - target_wins
            if win_dif > 0:
                run.mm_score += 10 * win_dif
            else:
                run.mm_score += 5 * abs(win_dif)

            if their_wins == MAX_WINS:
                run.mm_score += 1000

            if not they_are_unranked:
                rank_diff = abs(cur_rating - run.rating)
                run.mm_score += min(1.0, max(0.0, rank_diff / 1000.0))
                if rank_diff > 150:
                    run.mm_score += 12

            run.mm_score += self.rng.randf_range(0, 0.05)

        # 升序（Godot sort_custom 非稳定；shuffle 均匀 → 稳定序分布等价）
        self.feasible_runs.sort(key=lambda r: r.mm_score)
        self.stats["feasible"] = len(self.feasible_runs)
        self.stats["inspect_classes"] = 1 if inspect_classes else 0

    def _shuffle(self, arr: list[Any]) -> None:
        """Godot Array.shuffle（引擎全局流）——Fisher-Yates（均匀）。"""
        rng = self.shuffle_rng
        for i in range(len(arr) - 1, 0, -1):
            j = int(rng.randi_range(0, i))
            arr[i], arr[j] = arr[j], arr[i]

    # ------------------------------------------------------------ 缓存命中路径
    def compose_scores(self, index: CandidateIndex, cur_round: int,
                       player_wins: int) -> tuple[np.ndarray, int, bool]:
        """按当前逐次状态合成十三项总分 → (总分数组, target_wins, inspect_classes)。

        随机消费序与 sortOpponents 前两段同式：inspectClasses flip → targetWins
        randf。第 13 项噪声在此不计（由调用方在最低分集内一次抽取替代）。
        """
        self.cur_round = int(cur_round)
        cur_rating, _we_are_unranked = self._mode_gates()
        encoded_player_name = encode_name(self.profile.name) \
            if self.profile.name else ""
        inspect_classes = bool(self.rng.flip(
            0.5 if self.profile.mode == "Unranked" else 0.8))
        target_wins = int(player_wins)
        from .run_rules import is_below_league
        if is_below_league(self.profile.rating(), LEAGUES["Master"]):
            if self.rng.randf() < 0.5:
                target_wins = max(target_wins - 1, 0)

        # 固定分项（模式隔离 ＋ 10 胜隔离）＋ 胜差项
        score = index.win_base(target_wins).copy()
        # 第 1、2 项：自身 ＋10000 / 同名 ＋5000（vanilla 为 elif）
        own = None
        if self.profile.identifier:
            own = index.by_player_id.get(self.profile.identifier)
            if own is not None:
                score[own] += 10000.0
        if encoded_player_name:
            hits = index.by_encoded_name.get(encoded_player_name)
            if hits is not None:
                if own is not None:
                    hits = np.setdiff1d(hits, own, assume_unique=True)
                if hits.size:
                    score[hits] += 5000.0
        # 第 4~7 项：rematch 四档
        if self.recent_opponent_names:
            total = len(self.recent_opponent_names)
            last_seen: dict[str, int] = {}
            for i, name in enumerate(self.recent_opponent_names):
                last_seen[name] = i
            idx_parts: list[np.ndarray] = []
            val_parts: list[np.ndarray] = []
            for name, matched_before in last_seen.items():
                distance = total - matched_before
                if distance <= REMATCH_TIMEOUT:
                    malus = (1100.0 if distance < 5 else 131.0) \
                        + (REMATCH_TIMEOUT - distance)
                elif distance <= REMATCH_TIMEOUT + 10:
                    malus = 0.2
                elif distance <= REMATCH_TIMEOUT + 20:
                    malus = 0.1
                else:
                    continue
                hits = index.by_encoded_name.get(name)
                if hits is None:
                    continue
                idx_parts.append(hits)
                val_parts.append(np.full(hits.size, float(malus)))
            if len(idx_parts) == 1:
                score[idx_parts[0]] += val_parts[0]
            elif idx_parts:
                score[np.concatenate(idx_parts)] += np.concatenate(val_parts)
        # 第 5~8 项：职业四项
        if self.profile.full_version and inspect_classes:
            class_counter = [0] * 7
            for run in self.recent_opponent_runs:
                if 0 <= run.character_class < 7:
                    class_counter[run.character_class] += 1
            lo = min(class_counter)
            hi = max(class_counter)
            min_classes = tuple(i for i, v in enumerate(class_counter) if v == lo)
            max_classes = tuple(i for i, v in enumerate(class_counter) if v == hi)
            recent = self.recent_opponent_runs
            last_class = recent[-1].character_class if recent else None
            prev_class = recent[-2].character_class if len(recent) >= 2 else None
            score += index.class_vec(min_classes, max_classes, last_class,
                                     prev_class)
        # 第 12 项：rating 影射
        if not index.unranked.all():
            score += index.rating_vec(cur_rating)
        return score, target_wins, inspect_classes

    def sort_opponents_cached(self, index: CandidateIndex, cur_round: int,
                              player_wins: int) -> None:
        """缓存命中路径：合成十三项总分，在噪声可达的最低集内取一员。

        旧算法的第 13 项是逐候选抽 `randf_range(0, NOISE_BAND)` 后取总分最低者，
        等价于「在总分与最小值之差不超过噪声可达幅度的候选里按噪声次序取一员」。
        缓存路径不逐候选抽值，改为：先按带宽 `NOISE_BAND` 数出近邻集大小 B，再按
        「B 个近邻的噪声最小值≈带宽×平方根(2/(B+1))」定出实际可达幅度，在该幅度内
        等概率取一员。近邻集为 1 时幅度为 0（取唯一最低分候选）。
        """
        score, _target_wins, inspect_classes = self.compose_scores(
            index, cur_round, player_wins)
        low = float(score.min())
        wide = float(np.count_nonzero(score <= low + NOISE_BAND))
        reach = NOISE_BAND * math.sqrt(2.0 / (wide + 1.0))
        pick_set = np.flatnonzero(score <= low + reach)
        pick = int(pick_set[int(self.rng.randi_range(0, int(pick_set.size) - 1))])
        order = list(index.runs)
        order[0], order[pick] = order[pick], order[0]
        self.feasible_runs = order
        self.cur_opponent_index = 0
        self.stats["feasible"] = index.n
        self.stats["inspect_classes"] = 1 if inspect_classes else 0
        self.stats["min_set"] = int(pick_set.size)

    # ------------------------------------------------------------ 取对手
    def next_opponent(self, cur_round: int, round_reduction: int = 0
                      ) -> dict[str, Any]:
        """getNextOpponentData（RunDatabase.gd:311-355）直译。"""
        if self.face_dark_reflection:
            return self.dark_reflection()
        opponent: PoolRun | None = None
        i = self.cur_opponent_index
        while i < len(self.feasible_runs):
            self.cur_opponent_index += 1
            run = self.feasible_runs[i]
            validity = OK
            if self.validate and self.validator is not None:
                validity = self.validator.is_valid(run, int(cur_round))
            if validity == OK or (validity == TOO_MANY_UNIQUES
                                  and len(self.feasible_runs) < 100):
                opponent = run
                break
            self.stats["skipped_invalid"] = \
                self.stats.get("skipped_invalid", 0) + 1
            i += 1
        if opponent is None:
            self.stats["dark_reflection"] = \
                self.stats.get("dark_reflection", 0) + 1
            return self.dark_reflection()
        self.recent_opponent_runs.append(opponent)
        self.recent_opponent_names.append(opponent.encoded_name)
        if round_reduction > 0:
            cur = opponent.deserialize_round(int(cur_round))
            prev = opponent.deserialize_round(int(cur_round) - int(round_reduction))
            if cur is None:
                return self.dark_reflection()
            if prev:
                cur["items"] = list(prev["items"])
            return cur
        rd = opponent.deserialize_round(int(cur_round))
        if rd is None:
            return self.dark_reflection()
        return rd

    def dark_reflection(self, player_round: dict[str, Any] | None = None
                        ) -> dict[str, Any]:
        """getDarkReflectionData（RunDatabase.gd:356-367）直译。

        player_round = 玩家当轮快照 {"health","stamina","items"}（serializeRound
        口径：base max health / max base stamina / INVENTORY.getItems()）。
        """
        self.faced_no_connection_dark_reflection += 1
        base = {"health": 25, "stamina": 5, "items": []}
        if player_round:
            base = {"health": int(player_round.get("health", 25)),
                    "stamina": int(player_round.get("stamina", 5)),
                    "items": list(player_round.get("items", []))}
        base["class"] = self.profile.class_name
        base["name"] = "OPPONENT_PLACEHOLDER"
        base["chibi"] = False
        base["skins"] = []
        base["reflection"] = True
        return base

    # ------------------------------------------------------------ handicap
    def handicap(self, cur_round: int, *, wins: int, losses: int
                 ) -> tuple[int, int]:
        """战斗开场 handicap（Game.gd:2609-2623）→ (roundReduction, droppedItems)。"""
        from .run_rules import compute_handicap
        return compute_handicap(
            int(cur_round), wins=int(wins), losses=int(losses),
            rating=self.profile.rating(), runs_started=self.profile.runs_started,
            run_wins=self.profile.run_wins, beta=self.profile.beta,
            mode=self.profile.mode, switch_mode=self.profile.switch_mode)

    def apply_handicap(self, rd: dict[str, Any], dropped_items: int) -> dict[str, Any]:
        """initOpponent 丢件（Game.gd:2776-2822）直译（原地改 rd["items"]）。"""
        if dropped_items >= 1 and "reflection" not in rd:
            items = rd.get("items") or []
            if items:
                drop_index = int(self.rng.randi_range(0, len(items) - 1))
                rd["items"] = self.drop_items(items, drop_index)
        return rd

    def drop_items(self, items: list[dict[str, Any]], drop_index: int
                   ) -> list[dict[str, Any]]:
        """BagOrder 排序 + 跳过 dropIndex（背包类物品/武器顺延）→ 保留列表。

        Game.gd:2787-2806：dropIndex 在未排序数组上抽取；排序键 =
        sort_BagOrder（**背包类物品在前、非背包类物品在后**——Game.gd:5387-5388
        `int(item1["d"].isBag())>int(item2["d"].isBag())` 作 sort_custom 比较器，
        true=前者在前）；
        命中索引（1-based）时若为背包类物品/武器则 dropIndex+1（顺延到下一件），
        否则跳过该件。真机 r1 实证：raw10 对手 0/23 不丢件、raw6-9 不丢件率
        3%-12%——与背包类物品前序一致（非背包类物品前序会给出 52%-66% 不丢件，与数据矛盾）。
        """
        db = self.validator.db if self.validator is not None else None
        if db is None:
            db = default_db()
        ordered = self._bag_order(items, db)
        out: list[dict[str, Any]] = []
        for i, it in enumerate(ordered):
            if i == drop_index:
                info = db.get(int(it["gid"])) if db is not None else None
                if info is not None and (info.is_bag or info.is_weapon):
                    drop_index += 1
                else:
                    continue
            out.append(it)
        return out

    @staticmethod
    def _bag_order(items: list[dict[str, Any]], db: DescriptorDB | None
                   ) -> list[dict[str, Any]]:
        """sort_BagOrder（Game.gd:5394-5395）：背包类物品在前，非背包类物品在后（稳定分区）。"""
        def is_bag(it: dict[str, Any]) -> int:
            if db is None:
                return 0
            info = db.get(int(it["gid"]))
            return 1 if (info is not None and info.is_bag) else 0
        bags = [it for it in items if is_bag(it)]
        non_bags = [it for it in items if not is_bag(it)]
        return bags + non_bags
