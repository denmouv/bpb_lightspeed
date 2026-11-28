"""sim.catalog —— descriptor 数据面（M2：ItemData_e.csv 权威 loader 接入）。

数据权威源：data/catalogs/ItemData_e.csv（S5.147 落位 git 跟踪区；46 列×519
行，name=identifier 运行时键）。加载器：python/layout/item_data_csv.py
（结构断言/索引/参数解析同语义）。

职责：identifier → ItemSpec（战斗面数值 + M2 数据面字段：item_types/
desc_params/desc_named/gain/use/remove）+ 词表映射（Item.Stack 词 → EventType
数值）。族语义（哪些 identifier 属于哪个族/覆写类）在 families.py 注册表，
本模块不消费族——零环依赖。

口径：
  - types（damage flags 词）：Melee Weapon→Melee / Ranged Weapon→Ranged /
    Weapon（CSV 2 行泛武器）→Melee+Ranged? —— v0 判定：词含 "Melee"→Melee、
    "Ranged"→Ranged；不含两者的武器词按游戏 ItemBook 拆分语义（S5.147：
    Melee Weapon/Ranged Weapon 为特判显示词，拆成 Weapon+Melee/Ranged），
    泛 Weapon 视为 Melee（ItemData 全表该两行无战斗池常用件，不深挖）。
  - item_types：type + extraTypes 逗号拆分（Type 枚举显示词：Food/Shield/
    Armor/Holy/Fire/Nature/…）——族/类词限定判定用，与 types 分离。
  - chance/chance2 带 tag 变体（`X:crit` 等）：数值取 X。
  - cd 含逗号（extraCds，全表 4 行）：主 cd=首段；extraCds 存 desc_params
    语义面不消费（M2 族用主 cd）。
  - desc_params：p1-p10 按列序的位置数值数组，**空 cell 补 0.0 占位**
    （descriptor.params 语义：vanilla ItemBook.gd:855-874 对 10 列逐列
    push_back，空列=0；下标 == getP(index)，Item.gd:3869 直读）；
    desc_named：带名参数（`数值:效果名`），getP_m("效果名") 直读。
  - stack 词面：gain/use/remove 列词 → Item.Stack 枚举词（descriptor 消费面）。
"""

from __future__ import annotations

from layout.item_data_csv import parse_gain_use_remove, parse_params, row_by_name

from .events import EventType
from .item import ItemSpec


def _product_names() -> frozenset[str]:
    """CSV recipes 列产物名集（crafted 数据面子集，P1-2b）。

    Item.gd isCraftedItem（5736-5738）= descriptor.originatingRecipes 非空
    （物是某配方产物）；本集=CSV recipes 列 `A*>B` 右侧名（去尾通配），
    不含 addCauldronRecipes 动态产物（Strong Divine/Mana/Vampiric Potion）。
    item_spec.crafted 消费**精确面** crafting.is_crafted_item（_BY_FUSED =
    CSV 配方 + Cauldron 产物），本常量保留为 CSV 子集参考。
    """
    from layout.item_data_csv import rows
    names: set[str] = set()
    for r in rows():
        for cell in (r.get("recipes") or "").split(","):
            cell = cell.strip()
            if ">" in cell:
                out = cell.split(">", 1)[1].strip()
                if out:
                    names.add(out.rstrip("*"))
    return frozenset(names)


PRODUCT_NAMES = _product_names()


def _is_crafted_item(identifier: str) -> bool:
    """isCraftedItem（Item.gd:5737-5739）：descriptor.originatingRecipes 非空。

    精确源=crafting 配方库 _BY_FUSED（CSV recipes 列 + addCauldronRecipes
    动态产物，S5.220 F7）；与 catalog.PRODUCT_NAMES 一致且多 3 件 Cauldron
    药水产物。"""
    from .crafting import is_crafted_item
    return is_crafted_item(identifier)

# Item.Stack 词 → EventType 数值（Item.gd:96-113 enum Stack 词面；同 Buff 型）
STACK_WORDS: dict[str, int] = {
    "Block": EventType.Block,
    "Lucky": EventType.Lucky,
    "Regeneration": EventType.Regeneration,
    "Vampirism": EventType.Vampirism,
    "Spikes": EventType.Spikes,
    "Mana": EventType.Mana,
    "Empower": EventType.Empower,
    "Heat": EventType.Heat,
    "Poison": EventType.Poison,
    "Blind": EventType.Blind,
    "Cold": EventType.Cold,
}
STACK_WORD_NAMES = {v: k for k, v in STACK_WORDS.items()}


def _chance_value(cell: str) -> float:
    """chance/chance2/shopChance 列：`X` 或 `X:tag` → X（S5.147 变体语义）。"""
    cell = (cell or "").strip()
    if not cell:
        return 0.0
    if ":" in cell:
        cell = cell.split(":", 1)[0]
    return float(cell)


def _can_activate(row: dict) -> bool:
    """CSV canActivate：空（默认 true）/no、false（42 商店展示物）。
    判据与 board_parse._can_activate 同源（几何候选过滤层独立消费）。"""
    return (row.get("canActivate") or "").strip().lower() not in ("no", "false")


def _cd_value(cell: str) -> float:
    """cd 列：主 cd=首段（extraCds 逗号扩展见 _extra_cds）。"""
    cell = (cell or "").strip()
    if not cell:
        return 0.0
    return float(cell.split(",", 1)[0])


def _extra_cds(cell: str) -> tuple[float, ...]:
    """cd 列逗号扩展 → descriptor.extraCds（ItemBook cd.split","；
    getBaseCooldownIndex(i≥1) 消费，S5.204）。"""
    cell = (cell or "").strip()
    parts = [p.strip() for p in cell.split(",")[1:]] if cell else []
    return tuple(float(p) for p in parts if p)


def _type_words(row: dict) -> tuple[str, ...]:
    """type+extraTypes → Type 显示词元组（v0 判定/族过滤用）。"""
    words = [row["type"]]
    ext = (row.get("extraTypes") or "").strip()
    if ext:
        words.extend(w.strip() for w in ext.split(",") if w.strip())
    return tuple(words)


def _damage_flags(row: dict) -> tuple[str, ...]:
    """攻击 damage flags 词（Weapon 面）。type 词含 Melee/Ranged → 对应 flags；
    泛 Weapon → Melee（ItemBook 拆分语义同源：Melee Weapon→Weapon+Melee…）。"""
    t = row["type"]
    if "Ranged" in t:
        return ("Ranged",)
    if "Melee" in t or t == "Weapon":
        return ("Melee",)
    return ()


def item_spec(identifier: str, *, affected: tuple[int, ...] = (),
              star_activation: int = 0,
              empty_affected_cells: int = 0,
              face_direction: int = 0,
              affected_secondary: tuple[int, ...] | None = None,
              affected_tertiary: tuple[int, ...] | None = None,
              empty_affected_cells_secondary: int = 0) -> ItemSpec:
    """identifier（=CSV name 列/运行时键）→ ItemSpec（含 M2 数据面）。

    affected/affected_secondary/tertiary（S5.682 槽位口径）：星格命中的
    **物品槽位**（装配序下标 = `character.items` 构造序），不是名字集——
    vanilla `getItemsInAffectedCells` 是逐格扫描的实例集（坑 S5679-1）。
    **None=无棋盘几何输入**（单测/直构路径）→
    get_affected_items_secondary 回退主名单（spec.affected），空元组=几何即空。
    装配路径（board_parse.assemble）恒传几何值。

    不在表（非法/未实装）→ ValueError（族注册表静态校验即红）。
    """
    row = row_by_name(identifier)
    if row is None:
        raise ValueError(f"ItemData 无 identifier: {identifier!r}")

    named = {}
    params = []
    for val, name in parse_params(row):
        params.append(val)
        if name is not None:
            named[name] = val
    gu = parse_gain_use_remove(row)
    tags = tuple(t.strip() for t in (row.get("tags") or "").split(",")
                 if t.strip())

    return ItemSpec(
        identifier,
        cd=_cd_value(row["cd"]),
        extra_cds=_extra_cds(row["cd"]),
        min_dam=int(float(row["minDam"] or 0)),
        max_dam=int(float(row["maxDam"] or 0)),
        accuracy=_chance_value(row["accuracy"]),
        chance=_chance_value(row["chance"]),
        chance2=_chance_value(row["chance2"]),
        stamina_cost=float(row["staminaCost"] or 0),
        block=int(float(row["block"] or 0)),
        types=_damage_flags(row),
        tags=tags,
        item_types=_type_words(row),
        can_activate=_can_activate(row),
        desc_params=tuple(params),
        desc_named=named,
        gain=tuple(gu["gain"]),
        use=tuple(gu["use"]),
        remove=tuple(gu["remove"]),
        affected=affected,
        star_activation=star_activation,
        empty_affected_cells=empty_affected_cells,
        affected_secondary=affected_secondary,
        affected_tertiary=affected_tertiary,
        empty_affected_cells_secondary=empty_affected_cells_secondary,
        rarity=(row.get("rarity") or "").strip(),
        crafted=_is_crafted_item(identifier),
        price=float(row.get("price") or 0),
        face_direction=face_direction,
        treasure=(row.get("shop") or "").strip() == "unique",
    )
