"""sim.combat_prepare —— 战斗装配面（S5.1247，解析推进第三步）。

本模块承载「盘面 → 开战」之间的装配语义：道具规格注入（环 pd、充能反查、卡链实例键、
镶嵌三元组）、布局重排（parse 剔行对齐、图内规范序、对手背包类物品先序）、以及开战前的
宿主状态收尾（编辑模式回 Default、交易面复位、switchToCombat 钩子、对手抽取、战斗种子
一掷）。战斗本体与开打仍在 `sim/combat.SimEngine`；结算与轮推进在 `sim/run_engine.py`。

宿主面以 `CombatHost` 协议表达（`board`／`opponent`／`shop`／`trade`／`rng`／`round`／
`wins`／`max_health`／`cur_health`／`stamina`／`edit_mode`／`set_edit_mode`／
`switch_to_combat_all`／`last_fight_round`／`last_opp_rd`）；对手数据面另以
`OpponentProvider`／`OpponentRound` 两个结构协议表达（对手源与轮数据的实现位于
`sim/run_engine.py`）。`sim/run_engine.py::RunEngine` 继承本模块的 `CombatPrepare` 并
结构化满足这两个协议。

单源分工：
  * 盘面几何与放置判定 = `sim/board_state.PlayerBoard`（S5.1207）；
  * 物品操作语义与环 pd 硬错 `RingPdError` = `sim/item_actions`（S5.1209）；
  * 布局几何与装配表 = `sim/board_parse`（`parse_layout`／`assemble`／`charge_cell_map`）；
  * 图内规范序 = `sim/complete_graph.canonical_layout`；
  * 战斗核 = `sim/combat.SimEngine`；
  * 开战步分段计时 = `sim/combat_split.CombatSplit`（`opponent` 段的计时点在本模块
    `_sample_round_data`；缺省关）。

机制口径见 `825/权威/战斗装配与等价类.md §一`（`SimSetup` 结构、socket 三元组、pd 写入
`spec.desc_named["pd"]`）与 §二（卡链 key 面）、`825/权威/物品族与战斗面机制.md §二`
（充能反查面两表 `charge_cells`／`lightning_affects`）。

**本模块不 import `run_engine`／`backend`**（含函数体内嵌套导入；用例以 `ast` 逐节点断言）。
"""

from __future__ import annotations

import time
from typing import Any, Protocol, runtime_checkable

from layout.row_geom import LIGHTNING_CELLS, rotate_rel_cells

from .board_parse import (
    assemble,
    bag_first_order,
    charge_cell_map,
    geometry_problems,
    parse_layout,
)
from .board_state import EditMode, PlayerBoard, gid_of
from .combat_split import CombatSplit
from .crafting import types_of
from .inventory_hooks import max_stamina_of
from .item_actions import RingPdError
from .rng import RngApi
from .shop import ShopEngine
from .trade import TradeEngine


def _socket_specs(names: list[str]) -> list[tuple]:
    """B4 socket 消费链（S5.160）：BoardItem.gems / roundData gems
    （identifier 列表，数据面装载 S5.153）→ (cls, spec) 装配规格。
    未登记宝石→GemFamilyItem 零效果占位（S5.163：ItemBase 不接受 host，
    会在 _instantiate(host=...) 报 TypeError——旧实现隐性假设宝石全登记）。"""
    from .catalog import item_spec
    from .families import REGISTRY, GemFamilyItem
    from .item import ItemBase

    out = []
    for name in names:
        spec = item_spec(name)
        cls = REGISTRY.get(name)
        if cls is None:
            cls = GemFamilyItem
        out.append((cls, spec))
    return out


# S5.178：装配几何重试上限（vanilla while true 无上限，池尽→reflection；
# 防御：候选源异常重复返回非法候选时不死循环）
_MAX_ASSEMBLY_RETRIES = 50
# charge 归属 id 基址（玩家/对手两侧不撞；见 _attach_charge_specs）
_CHARGE_BASE_P = 0
_CHARGE_BASE_O = 1 << 20
# 卡链实例键基址（同惯例：两侧不撞；见 _attach_card_chain_specs）
_CARD_BASE_P = 0
_CARD_BASE_O = 1 << 20


def _attach_pd_specs(items: list[tuple], placements: list[Any], pd_list: list[str]) -> None:
    """pd（RunData 持久位字符串）→ ring spec.desc_named["pd"]（S5.178）。

    RunData.gd:255-265：tuple["pd"]=getDataPersistentBits 位流的
    BitStream.toGodotString()（每 6 bit 一字符 + 62）；装配后 setData 恢复
    （Game.gd:2893-2896）。仅 MagicRing 族（PD_RING_NAMES）消费。
    """
    from .families import PD_RING_NAMES

    if not pd_list:
        return
    for entry, p, pd in zip(items, placements, pd_list):
        if pd and p.identifier in PD_RING_NAMES:
            entry[1].desc_named["pd"] = pd


def _attach_charge_specs(items: list[tuple], placements: list[Any], base: int) -> None:
    """charge 反查面（S5.178）：本侧物品层格 → 归属 id + 自身 origin/id。

    ElectricalCharge.onNewCellEntered 用 inventory.getItemInCell（filledCells
    =非背包类物品碰撞格）找被充能物；sim 战斗内无棋盘几何（item.py 不可改，
    __slots__ 禁动态属性）→ 装配期把本侧 cell→id 映射 + 自身 topLeft 写进
    spec.desc_named（两侧共享同一 dict 对象；id 跨侧不撞）。

    S5.204 几何修正：①`charge_paths` = 类常量（topLeft 相对 rot0）按 rot 旋转
    （vanilla chargeCells 是 collisionMap 局部格，真机经 getGlobalPointsForCells
    映射到棋盘格，Item.gd:1040-1046）；②`lightning_affects` = 本物 tile 11
    （Affected.Lightning）命中格的 (charge_id, 占格数)——真机
    getItemsInAffectedCells_cached/countItemsInAffectedCells_cached
    （Item.gd:1152-1159）口径，供 ThunderDrake 族消费。
    """
    cell_map = charge_cell_map(placements, base)
    if not cell_map:
        return
    from layout.item_master import shape as master_shape

    for i, (entry, p) in enumerate(zip(items, placements)):
        if p.is_bag:
            continue
        d = entry[1].desc_named
        d["charge_cells"] = cell_map
        d["charge_origin"] = (p.x, p.y)
        d["charge_id"] = base + i
        paths = getattr(entry[0], "CHARGE_PATHS", None) or []
        lcells = LIGHTNING_CELLS.get(p.gid)
        if not (paths or lcells):
            continue
        shp = master_shape(p.gid)
        h, w = len(shp), len(shp[0])
        if paths:
            d["charge_paths"] = tuple(rotate_rel_cells(path, h, w, p.rot) for path in paths)
        if lcells:
            aff: dict[int, int] = {}
            for dx, dy in rotate_rel_cells(lcells, h, w, p.rot):
                cid = cell_map.get((p.x + dx, p.y + dy))
                if cid is not None:
                    aff[cid] = aff.get(cid, 0) + 1
            d["lightning_affects"] = tuple(sorted(aff.items()))


def card_chain_walk(items: list[Any], star_cells: Any) -> tuple[int | None, list[int]]:
    """Deck of Cards 链走链（S5.324 批 4 提取；唯一实现）。

    vanilla 卡链靠星格命中取下一张（Card.getNextCard →
    Item.getItemsInAffectedCells_cached，Card.gd:63-67），同名重复卡按占用格
    区分实例（DeckofCards.gd:35-56：affected[0] 起逐张 getNextCard 直到重复）。
    本函数 = 该走链的几何实现：
      items    = 可索引序列（元素需 .identifier/.occ/.is_bag）——布局面
                 （board_parse.PlacedItem）与棋盘条目（crafting.BoardItem）共用；
      star_cells = callable(i) → 第 i 项星格世界坐标序列（PlacedItem.stars /
                 BoardItem.star_cells() 同源 item_master 变换，顺序一致）。
    返回 (甲板下标 | None, 有序链上卡下标表)；无甲板 → (None, [])。
    """
    deck_i = next((i for i, p in enumerate(items) if p.identifier == "Deck of Cards"), None)
    if deck_i is None:
        return None, []
    by_cell: dict[tuple[int, int], int] = {}
    for i, p in enumerate(items):
        if p.is_bag:
            continue
        for cell in p.occ:
            by_cell[cell] = i
    used = {deck_i}
    order: list[int] = []
    cur = deck_i
    for _ in range(len(items) + 1):
        target = None
        for cell in star_cells(cur):
            j = by_cell.get(cell)
            if j is not None and j not in used and "Card" in types_of(items[j].identifier):
                target = j
                break
        if target is None:
            break
        used.add(target)
        order.append(target)
        cur = target
    return deck_i, order


def card_chain_positions(items: list[Any]) -> dict[str, tuple[str, int]]:
    """棋盘条目（crafting.BoardItem，placed 序任意）→ {卡 uid: (甲板 uid, chainPosition)}。

    chainPosition 口径 = DeckofCards.updateCards（DeckofCards.gd:47-56）
    `notifyChainPosition(self, i, chainLength)` 的 i（0 起）；链上卡归位，
    非链上卡不在返回表内（调用方按
    `Card.notifyChainPosition(-1)` 语义补 deck=None/chainPosition=-1）。
    无甲板 → {}。**仅传 placed 条目**（storage 条目坐标未定，不得入 by_cell）。
    """
    deck_i, order = card_chain_walk(items, lambda i: items[i].star_cells())
    if deck_i is None:
        return {}
    deck_uid = items[deck_i].uid
    return {items[i].uid: (deck_uid, pos) for pos, i in enumerate(order)}


def _attach_card_chain_specs(items: list[tuple], placements: list[Any], base: int) -> None:
    """卡链实例键（S5.205b-G3）：Deck of Cards 链几何 → spec.desc_named。

    vanilla 卡链靠星格命中取下一张（Card.getNextCard →
    Item.getItemsInAffectedCells_cached），同名重复卡按占用格区分实例；
    sim 战斗内无棋盘几何（item.py __slots__）→ 装配期把链写进 desc_named：
    链上每卡 ``card_key`` + 非末卡 ``card_chain_next``，甲板 ``card_chain``
    =有序键表。无甲板 → 不动。走链 = `card_chain_walk` 单一实现。
    """
    deck_i, order = card_chain_walk(placements, lambda i: placements[i].stars)
    if deck_i is None:
        return
    used = {deck_i, *order}
    nxt = {order[k]: order[k + 1] for k in range(len(order) - 1)}
    keys = {i: f"cc{base + i}" for i in used}
    for i in used:
        d = items[i][1].desc_named
        d["card_key"] = keys[i]
        if i in nxt:
            d["card_chain_next"] = keys[nxt[i]]
    items[deck_i][1].desc_named["card_chain"] = tuple(keys[j] for j in order)


def _attach_socket_specs(items: list[tuple], socket_lists: list[list[str]]) -> list[tuple]:
    """装配表（(cls, spec) 二元组）+ 并行 socket 宝石名列表（与 items 同序）
    → 三元组 (cls, spec, gem_specs)（仅非空 host 带第三元素；SimSetup 实例化
    时 gem 挂宿主 socket_gems，三 pass 递归驱动）。"""
    out = []
    for entry, gems in zip(items, socket_lists):
        if gems:
            out.append((entry[0], entry[1], _socket_specs(gems)))
        else:
            out.append(entry)
    return out


def _parse_keep(rows: list[list[int]], placements: list[Any]) -> list[int] | None:
    """parse 剔行 → 保留行的原始下标（None=逐行对应，无需对齐）。

    S5.465（M6 主链序接线）：`complete_graph.canonical_layout` 要求
    行/装配逐行对应；平行面（sockets/pd）先按本表对齐再随 canonical
    perm 重排（同 S5.464 `duel_batch._build_side` 口径）。剔行后仍对不齐
    → 硬错（不静默丢面）。
    """
    if len(placements) == len(rows):
        return None
    keep: list[int] = []
    for i, row in enumerate(rows):
        got, probs = parse_layout([row])
        if got and not probs:
            keep.append(i)
    if len(keep) != len(placements):
        raise ValueError(
            "parse 剔行后平行面对齐失败（rows=%d placements=%d kept=%d）"
            % (len(rows), len(placements), len(keep))
        )
    return keep


def _pd_face(seq: list[str | None]) -> list[str | None] | None:
    """pd 面归一：逐项全空 ⇒ 整面未记录（None）。

    M6 数据源（cache/l3/语料）无 pd 位面时 `rd.items` 无 "pd" 键——逐项
    读出全 None 不能当作「已记录但环缺 pd」送 canonical（S5.453 环硬校验
    会误报）；逐项混合时才视为已记录面。
    """
    return None if all(v is None for v in seq) else list(seq)


@runtime_checkable
class OpponentRound(Protocol):
    """对手单轮数据的读面（`sim/run_engine.py::OpponentRoundData` 的结构协议）。"""

    items: list[dict[str, Any]]
    """逐件数据（`RowData` 键面：gid 或 identifier＋x／y＋rot 或 f；可选 gems／pd）。"""

    health: float
    """对手最大生命值（`SimSetup.health`）。"""

    stamina: float
    """对手初始耐力（`SimSetup.stamina`）。"""

    is_reflection: bool
    """dark reflection（`checkValidity=false`）：装配几何校验免检（Game.gd:2780）。"""

    def rows(self) -> list[list[int]]:
        """→ M4 布局行 `[[gid, x, y, rot], ...]`。"""
        ...


@runtime_checkable
class OpponentProvider(Protocol):
    """对手源读面（`sim/run_engine.py::OpponentSource` 的结构协议）。

    `next_candidate` 是可选成员：装配几何非法时按 `getattr` 取，缺该成员或返回
    None 即「无下一候选」，保留首个候选（Game.gd:2641-2647 的整只重选语义）。
    """

    def round_data(self, round_num: int, wins: int | None = None) -> OpponentRound:
        """按 (轮号, 胜场) 取一轮对手数据。"""
        ...


@runtime_checkable
class CombatHost(Protocol):
    """战斗装配面的宿主协议（十五成员：盘面／对手／商店／交易／随机流／跑局标量／
    编辑模式／开战信号面／战斗历史面）。"""

    board: PlayerBoard
    """盘面面（placed 条目表、镶嵌名表、破坏性移除；S5.1207）。"""

    opponent: OpponentProvider | None
    """对手源（按轮取对手数据；装配期经它抽当前对手）。"""

    shop: ShopEngine | None
    """商店状态机（开战前须已进店；`assert` 前置）。"""

    trade: TradeEngine | None
    """交易引擎（离店收尾 `reset()`）。"""

    rng: RngApi
    """run 级随机流（战斗种子一掷 `next_u64`）。"""

    round: int
    """当前轮（对手抽取键与 `last_fight_round` 取值）。"""

    wins: int
    """当前胜场（对手抽取键）。"""

    max_health: int
    """玩家最大生命值（`SimSetup.health`）。"""

    cur_health: int
    """玩家当前生命值（`SimSetup.cur_health`，回合间保留面）。"""

    stamina: int
    """玩家职业基础耐力（`max_stamina_of` 的 base）。"""

    edit_mode: EditMode
    """编辑模式（非 Default → 开战入口切回 Default 并掉箱）。"""

    last_fight_round: int
    """上战轮号（obs 战斗投影面；装配期写入）。"""

    last_opp_rd: Any
    """上战对手轮数据（obs 对手面复用实战场；装配期写入）。"""

    def set_edit_mode(self, mode: int) -> dict[str, Any] | None:
        """setInventoryEditMode（Game.gd:3274-3315）：切回 Default 时掉箱。"""
        ...

    def switch_to_combat_all(self) -> None:
        """开战信号面（Game.gd switching_to_combat）：逐件 `on_switch_to_combat` 钩子。"""
        ...


class CombatPrepare:
    """战斗装配面（宿主协议的实现面；`RunEngine` 继承本类）。

    成员分组：四个规格注入辅助（环 pd／充能／卡链／镶嵌）与它们共用的装配单点
    （`_socket_specs`／`card_chain_walk`／`_parse_keep`／`_pd_face`），以及装配入口
    `combat_prepare`。所有读写只经 `CombatHost` 十五成员与 `sim/board_parse`、
    `sim/complete_graph`、`sim/combat` 三个模块的公开面。
    """

    board: PlayerBoard
    opponent: OpponentProvider | None
    shop: ShopEngine | None
    trade: TradeEngine | None
    rng: RngApi
    round: int
    wins: int
    max_health: int
    cur_health: int
    stamina: int
    edit_mode: EditMode
    last_fight_round: int
    last_opp_rd: Any
    combat_split: CombatSplit | None

    def _sample_round_data(self, resample_opponent: bool | int) -> Any:
        """对手抽样（开战准备第一段；计时点单源，段名 `opponent`）。

        `resample_opponent` 语义同 `combat_prepare`：False／0 = 用当前对手；True = 重抽 1 次；
        整数 n≥1 = 重抽 n 次（每次调 `round_data`，取最后一次结果）。装配几何重试用的
        `next_candidate` 抽样不在本方法内，其耗时记入 `prepare`。
        """
        split = self.combat_split
        mark = time.perf_counter() if split is not None else 0.0
        rd = self.opponent.round_data(self.round, wins=int(self.wins))
        n_resample = (
            int(resample_opponent)
            if not isinstance(resample_opponent, bool)
            else (1 if resample_opponent else 0)
        )
        for _ in range(max(0, n_resample)):
            rd = self.opponent.round_data(self.round, wins=int(self.wins))
        if split is not None:
            split.book("opponent", mark)
        return rd

    def combat_prepare(
        self, battle_seed: int | None = None, resample_opponent: bool | int = False
    ) -> dict[str, Any]:
        """开战准备（`fight` 第一段：对手数据 → 装配 → 战斗种子消费，不跑战斗核）。

        机会节点「开战结算」的后状态截断点：编辑模式回 Default、交易面收尾、
        switchToCombat 钩子、对手抽取、战斗种子消费（`next_u64` 一掷）全部属
        动作的确定效果；胜负未定，结算由 `settle_combat` 分支给出。

        S5.229 搜索/叶评估扩展参数：

          - ``battle_seed=None``（默认）→ 战斗种子 = run 级 rng 派生
            （``self.rng.next_u64() % 2**32``，vanilla 等价路径）；
            显式整数 → **覆盖派生路径且不消耗 run 级 rng**——同快照同
            seed 可逐位复现同一场战斗（S5.227 Q3b 缺口补齐）；
          - ``resample_opponent`` → 叶评估对手重抽：False/0=用当前对手；
            True=重抽 1 次；整数 n≥1=重抽 n 次（每次调
            ``opponent.round_data()``，用最后一次结果——源自身语义决定
            推进方式：经验源推采样 rng / 轮询源推游标 / 匹配源重排取下一）。

        跨分叉多样性用法（S5.227 Q3b 偏移重抽的固化形态）：同一快照的 K
        份副本分别传 ``resample_opponent=k``（k=0..K-1）→ 各取源分布的
        第 k+1 个样本；战斗内方差用不同 ``battle_seed`` 控制。
        """
        assert self.opponent is not None
        assert self.shop is not None
        # 开战入口（switchToCombatPressed → Game.gd:2571 setInventoryEditMode
        # (Default)）：模式非 Default → 切回（含掉箱——同模式短路不重推，
        # Game.gd:3275-3277）；initOpponent 用 INVENTORY.getItems() 在
        # 掉箱之后（:2657）。
        if self.edit_mode != EditMode.Default:
            self.set_edit_mode(EditMode.Default)
        # 离开商店 → ChestnutTrade.onShopClosed → endTrade（S5.177-F）
        if self.trade is not None:
            self.trade.reset()
        self.switch_to_combat_all()
        self.last_fight_round = int(self.round)  # S5.163：战斗轮（obs 投影面）
        rd = self._sample_round_data(resample_opponent)
        # 玩家侧装配：board 全 placed 条目（含 bag——真机 INVENTORY
        # getItems() 含背包类物品，背包类物品族 inert 参与战斗）→ M4 装配 → SimSetup
        placed_p = list(self.board.placed_items())
        rows_p = [[gid_of(it.identifier), it.x, it.y, it.rot] for it in placed_p]
        # B4 socket 消费链（S5.160）：placed host 的 .gems（socket 宝石
        # 不占棋盘格，rows 无表达——数据面装载 S5.153）→ 装配表三元组，
        # SimEngine 实例化时宝石挂宿主 socket_gems 参与三 pass。
        socket_map_p = [list(it.gems) for it in placed_p]
        # S5.324 批 4 (b)：环 pd 在**创建点**定型（报价携带 / 合成继承 /
        # 生成物当场擩定，MagicRing.gd:167-190/294-300）——装配面只读；
        # 缺失 → 硬错（禁止惰性擩定，工程原则②，无静默回落）。
        from .families import PD_RING_NAMES

        pd_in_p: list[str | None] = []
        for it in placed_p:
            if it.identifier in PD_RING_NAMES:
                pd = it.pd
                if not isinstance(pd, str) or not pd:
                    raise RingPdError(
                        f"环 pd 缺失（{it.identifier} uid={it.uid}）——S5.324 "
                        "批 4：创建点应已定型（报价 pd / 合成继承）"
                    )
            else:
                pd = None
            pd_in_p.append(pd)
        # S5.465 序接线（M6 主链）：预洗牌序 = 图内规范序（同图 ⇒ 同序；
        # 战斗差异只由 seed 决定）。parse 剔行 → 平行面按 keep 对齐
        # （S5.464 duel_batch 口径），canonical 后行/面同 perm 重排；
        # 对外 rows 下标经 src_perm 显式映射（不回退）。
        placements_in_p, problems_p = parse_layout(rows_p)
        keep_p = _parse_keep(rows_p, placements_in_p)
        if keep_p is not None:
            rows_p = [rows_p[i] for i in keep_p]
            socket_map_p = [socket_map_p[i] for i in keep_p]
            pd_in_p = [pd_in_p[i] for i in keep_p]
        from .complete_graph import canonical_layout

        cl_p = canonical_layout(rows_p, sockets=socket_map_p, pd=_pd_face(pd_in_p))
        perm_p = list(cl_p.perm)
        placements_p = [placements_in_p[i] for i in perm_p]
        socket_map_p = list(cl_p.sockets)
        pd_p = (
            [("" if v is None else str(v)) for v in cl_p.pd]
            if cl_p.pd is not None
            else [""] * len(perm_p)
        )
        src_perm_p = [keep_p[i] for i in perm_p] if keep_p is not None else perm_p
        build_p = assemble(placements_p)
        _attach_pd_specs(build_p.items, placements_p, pd_p)
        _attach_charge_specs(build_p.items, placements_p, _CHARGE_BASE_P)
        _attach_card_chain_specs(build_p.items, placements_p, _CARD_BASE_P)
        from .combat import SimEngine, SimSetup

        # S5.184 B2：玩家初始战斗耐力 = 职业 base + 库存 Stamina Sack 数
        # （Character.gd:965-979；self.stamina=base，装配表含背包类物品内容物、
        # 不含 storage/socket 宝石）。
        p_stamina = max_stamina_of((it.identifier for it in placed_p), self.stamina)
        p_setup = SimSetup(
            items=_attach_socket_specs(build_p.items, socket_map_p),
            health=self.max_health,
            stamina=p_stamina,
            placements=placements_p,
            cur_health=self.cur_health,
            src_perm=src_perm_p,
        )
        # 对手侧（RoundData → 布局行 → M4；items 条目 gems 键同样注入）
        # S5.178 装配几何重试：Game.gd:2641-2647 while true: initOpponent
        # （几何非法 → addOpponentItem -1 → 整只重选，同轮下一候选；
        # reflection 免检 Game.gd:2780）。problems_o 口径不变（parse 问题），
        # 几何问题单独记 geo_problems_o（M5 计数护栏）。
        rows_o = rd.rows()
        placements_in_o, problems_o = parse_layout(rows_o)
        retries_o = 0
        next_candidate = getattr(self.opponent, "next_candidate", None)
        while True:
            geo = [] if rd.is_reflection else geometry_problems(placements_in_o)
            if not geo and not problems_o:
                break
            nxt = (
                next_candidate(self.round, wins=int(self.wins))
                if next_candidate is not None
                else None
            )
            if nxt is None:
                break
            retries_o += 1
            if retries_o > _MAX_ASSEMBLY_RETRIES:
                break
            rd = nxt
            rows_o = rd.rows()
            placements_in_o, problems_o = parse_layout(rows_o)
        self.last_opp_rd = rd  # S5.171：obs 对手面复用实战场（禁重抽）
        geo_problems_o = [] if rd.is_reflection else geometry_problems(placements_in_o)
        # 对手数据面 gems/pd（与 rows 逐项对齐；S5.153/S5.324 数据面）
        o_gems_in: list[list[str]] = []
        o_pd_in: list[str | None] = []
        for it in rd.items:
            g = it.get("gems") or []
            if not isinstance(g, list):
                g = []
            o_gems_in.append([x for x in g if isinstance(x, str)])
            v = it.get("pd")
            o_pd_in.append(v if isinstance(v, str) and v else None)
        keep_o = _parse_keep(rows_o, placements_in_o)
        if keep_o is not None:
            rows_o = [rows_o[i] for i in keep_o]
            o_gems_in = [o_gems_in[i] for i in keep_o]
            o_pd_in = [o_pd_in[i] for i in keep_o]
        # S5.465 序接线（M6 主链）：图内规范序（同图 ⇒ 同序）→ 对手侧
        # 背包类物品先序（Game.gd:2780/2792 ItemSort.sort_BagOrder，S5.454b 保留）；
        # gems/pd 平行面随组合 perm 显式重排。
        cl_o = canonical_layout(rows_o, sockets=o_gems_in, pd=_pd_face(o_pd_in))
        perm_o = list(cl_o.perm)
        placements_o = [placements_in_o[i] for i in perm_o]
        placements_o, bf_o = bag_first_order(placements_o)
        perm_o = [perm_o[i] for i in bf_o]  # 规范序 ∘ 背包类物品先序 = 组合 perm
        o_gems = [list(o_gems_in[i]) for i in perm_o]
        o_pd = (
            [("" if o_pd_in[i] is None else str(o_pd_in[i])) for i in perm_o]
            if cl_o.pd is not None
            else [""] * len(perm_o)
        )
        src_perm_o = [keep_o[i] for i in perm_o] if keep_o is not None else perm_o
        build_o = assemble(placements_o)
        _attach_pd_specs(build_o.items, placements_o, o_pd)
        _attach_charge_specs(build_o.items, placements_o, _CHARGE_BASE_O)
        _attach_card_chain_specs(build_o.items, placements_o, _CARD_BASE_O)
        o_setup = SimSetup(
            items=_attach_socket_specs(build_o.items, o_gems),
            health=rd.health,
            stamina=rd.stamina,
            placements=placements_o,
            src_perm=src_perm_o,
        )
        engine = SimEngine(
            seed=(
                self.rng.next_u64() % (2**32) if battle_seed is None else int(battle_seed) % (2**32)
            )
        )
        return {
            "engine": engine,
            "p_setup": p_setup,
            "o_setup": o_setup,
            "build_p": build_p,
            "build_o": build_o,
            "problems_p": problems_p,
            "problems_o": problems_o,
            "geo_problems_o": geo_problems_o,
            "retries_o": retries_o,
        }
