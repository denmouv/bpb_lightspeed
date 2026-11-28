"""sim.item_actions —— 物品操作语义面（S5.1209，解析推进第二步）。

本模块承载八类原子动作里「物品操作」的执行语义：购买与落物替换链、卖出与内容物回流、
离板与落板、镶嵌装配（镶入／取下／逐槽重编号）、熔炼链（就绪扫描、产物三分支、
宝石承接、砸开爆炸、Recombobulator）、以及它们共用的单点（掉箱、断链、名表校验）。
宿主面以 `sim/run_host.py::RunHost` 协议表达（七成员：`board`／`shop`／`crafting`／
`rng`／`counters`／`log`／`cfg`），`sim/run_engine.py::RunEngine` 继承本模块的
`ItemActions` 并结构化满足该协议。生成面（熔炼产物、五型替换池）单源在
`sim/generate.py`，本模块只做落点与状态差分。

单源判据分工：
  * 盘面几何与放置判定 = `sim/board_state.PlayerBoard`（S5.1207）；
  * 动作读写面 = `sim/action_rw.ACTION_RW`（写面差分与读面核对）；
  * 动作编译 = `sim/action_face`（位姿 → 引擎原语）；
  * 本模块只放执行语义，不复制上面三处的表与判据。

机制口径见 `825/权威/物品族与战斗面机制.md §一`（宝石 socket：装载清占格、宿主名表按槽插入、
无同型限制）、`825/权威/合成机制.md §三·二／§三·三`（熔炼触发点两处、催化剂不消耗、
按 `CraftingPriority` 降序结算）、`825/权威/交易机制.md §六`（接受交易不移除金币、不走
onItemSold；本模块的 `sell` 只走普通卖出分支）、`825/权威/背包内容物效果交付面.md`
（袋对内容物的交付面；背包内容物离场回流见 `sell` 与 `unplace_item`）。

**本模块不 import `run_engine`／`backend`**（含函数体内嵌套导入；用例以 `ast` 逐节点断言）。
"""

from __future__ import annotations

from typing import Any, Callable

from . import chance as chance_probe
from .board_state import (
    EditMode,
    PlayerBoard,
    SocketConsistencyError,
    _is_bag_identifier,
    gid_of,
    occ_of,
)
from .crafting import (
    RECOMBOBULATOR_NAMES,
    BoardItem,
    CraftingManager,
    allow_generating_fusion_item,
    crafting_priority,
    fuse_consumes,
    has_pinata,
)
from .generate import (
    anvil_generate,
    explode_generate,
    recombobulator_generate,
    replacement_products,
)
from .prices import COG, sell_price_of
from .rng import RngApi
from .run_host import RunCounters
from .shop import AMULET_NAMES, AMULET_UNIDENTIFIED, UNIDENTIFIED_SKILL, ShopEngine


# ==================== 环 pd 辅助 ====================
class RingPdError(RuntimeError):
    """环 pd 缺失（S5.324 批 4：pd 在**创建点**定型——报价携带/合成继承/
    生成物当场擩定；战斗装配面只读，缺失即硬错暴露，禁止惰性擩定）。"""


def _ring_num_effects(identifier: str) -> int:
    """MagicRing.numEffects = getP("effects")（逐物品 CSV 参数）。"""
    from .catalog import item_spec

    return int(item_spec(identifier).desc_named.get("effects") or 0)


def _ring_effects_of(item: BoardItem) -> list[tuple[int, int]]:
    """环 BoardItem 持久位 → effect 列表（缺失 → RingPdError）。"""
    from .families import ring_decode_pd

    pd = getattr(item, "pd", None)
    if not isinstance(pd, str) or not pd:
        raise RingPdError(
            f"环 pd 缺失（{item.identifier} uid={item.uid}）——S5.324 批 4："
            "创建点（报价/合成/生成）定值，禁止惰性擩定"
        )
    return ring_decode_pd(pd, _ring_num_effects(item.identifier))


def _inherit_ring_pd(base: BoardItem, ingredient: BoardItem, rng) -> str:
    """合成环 pd 继承（MagicRing.onCraftedFrom，MagicRing.gd:294-300）。

    effects = base.effects + ingredients[0].effects → effects.remove(
    Util.rng.randi_range(0,3))——**1 掷 run rng**（消费时刻=合成结算）。
    机会节点判决点：删除位置 4 选 1（`ring.inherit`），熔炼变体可枚举。
    """
    from . import chance as chance_probe
    from .families import ring_encode_pd

    effs = _ring_effects_of(base) + _ring_effects_of(ingredient)
    idx = int(rng.randi_range(0, 3))
    idx = chance_probe.site_int("ring.inherit", 0, 3, idx)
    if idx >= len(effs):
        raise RingPdError(
            f"合成环效果数不足（{base.identifier}+{ingredient.identifier} → "
            f"{len(effs)}）：onCraftedFrom remove 索引 {idx} 越界"
        )
    del effs[idx]
    return ring_encode_pd(effs)


class ItemActions:
    """物品操作语义（宿主协议的实现面；`RunEngine` 继承本类）。

    方法分六组：编辑模式门控与掉箱 → 购买与落物替换链 → 卖出与内容物回流 →
    离板与落板 → 镶嵌装配 → 熔炼链。所有方法只读写 `RunHost` 七成员与
    本类方法；事件流经 `self.log`，状态差分经 `self.board`／`self.shop`／
    `self.crafting`，随机源只经 `self.rng`。
    """

    board: PlayerBoard
    shop: ShopEngine | None
    crafting: CraftingManager | None
    rng: RngApi
    counters: RunCounters
    log: Callable[..., dict[str, Any]]

    # ==================== 编辑模式门控与掉箱 ====================
    def pick_allowed(self, item: BoardItem) -> bool:
        """isPickingPossible 模式门控（Game.gd:3311-3315
        setItemEditMode：BagLayer→仅背包类物品 / ItemLayer→仅非背包类物品 / Default→全部）。
        """
        if self.counters.edit_mode == EditMode.BagLayer:
            return bool(item.is_bag)
        if self.counters.edit_mode == EditMode.ItemLayer:
            return not item.is_bag
        return True

    def _push_floating_to_storage(self) -> list[str]:
        """pushFloatingItemsToStorage（Inventory.gd:401-406）：placed 非背包类物品
        悬空件 → storage。同一对象迁移（vanilla pushToStorage 同对象；保留
        uid/gems/state）+ 同源单点 `_unplace_uid_same_object`（含槽内宝石摘槽回落）。
        返回被推 uid 列表。
        """
        assert self.crafting is not None
        pushed: list[str] = []
        for it in list(self.board.placed_items()):
            if it.is_bag or not self.board.is_floating(it):
                continue
            self._unplace_uid_same_object(it.uid)
            pushed.append(it.uid)
        if pushed:
            self.log("floating_to_storage", items=list(pushed))
        return pushed

    # ==================== 购买与落物替换链 ====================
    def buy(
        self,
        slot: int,
        x: int | None = None,
        y: int | None = None,
        rot: int = 0,
        *,
        hold: bool = False,
    ) -> dict[str, Any]:
        """买槽物品（扣款）+ 放置。

        真机 buy → 拖拽 → 玩家放置（两动作）；模拟器合一：x/y/rot 给
        定则落板校验；auto_place 开（或未给坐标）→ 自动找位；无处放
        → 物品进 storage（真机拖拽态在棋盘外可保留——模拟器 storage
        兜底，注记）。hold=True（批 2 env 后端：AI 动作面 buy→place 两段
        同构，AIBridge _do_buy 后物品落挂载区）→ 物品进 storage 不进
        bond/棋盘；随后由 place_item 落板。"""
        assert self.shop is not None
        if not (0 <= slot < 5):
            return self.log("buy_fail", reason="slot")
        offer = self.shop.offers[slot]
        # S5.163 修正：reserved（冻结）槽**可买**——vanilla Interface/ShopOffer.gd:307
        # buy() 不检查 reserved（反而 setReserved(false)），AIBridge mask.buy 同款
        # （AIBridgeTrain.gd:1755 仅 not bought + 价格/金币）。旧实现按 reserved 拒
        # → 与真机 buy 掩码不一致（真机 90% 成功 vs sim 56%）。
        if offer.item is None or offer.bought:
            return self.log("buy_fail", reason="invalid", slot=slot)
        price = int(offer.price)
        if self.counters.gold < price:
            return self.log("buy_fail", reason="gold", cost=price)
        ident = offer.item.identifier
        if hold:
            bought_item = offer.item
            self.counters.gold -= price
            item = self.board.add_item(ident, 0, 0, 0, to_storage=True, pd=offer.pd or None)
            offer.bought = True
            offer.bought_name = ident
            offer.item = None
            offer.pd = ""
            offer.reserved = False  # S5.163：vanilla buy() 同款（冻结态买入即解冻）
            self.shop.items_bought_this_round += 1
            # S5.176：选一轮（技能/子类）买一 → 结束选择 + 普通刷新
            # S5.182：G2 onBought 计数 + G1 八链槽替换（传入购买实例）
            # S5.186：G9 onBought 生成（gold=扣价后金；产物已入 storage）
            res = self.shop.on_item_bought(slot, bought_item, gold=self.counters.gold)
            self.counters.gold -= res.gold_spent
            # S5.205：落物 identify 替换链（存 storage 路径）
            idr = self._identify_after_drop(item, to_storage=True)
            self.counters.gold -= idr.get("identified_gold", 0)
            return self.log(
                "buy",
                slot=slot,
                item=ident,
                price=price,
                hold=True,
                uid=item.uid,
                generated=list(res.generated),
                gold_spent=res.gold_spent,
                **idr,
            )
        if x is None or y is None:
            if self.counters.auto_place:
                pos = self.board.find_place(ident, mode=self.counters.edit_mode)
                if pos is None:
                    return self.log("buy_fail", reason="no_space")
                x, y, rot = pos
            else:
                return self.log("buy_fail", reason="no_pos")
        ok, why = self.board.can_place(ident, x, y, rot, mode=self.counters.edit_mode)
        if not ok:
            return self.log("buy_fail", reason="place", why=why)
        bought_item = offer.item
        self.counters.gold -= price
        item = self.board.add_item(ident, x, y, rot, pd=offer.pd or None)
        offer.bought = True
        offer.bought_name = ident
        offer.item = None
        offer.pd = ""
        offer.reserved = False  # S5.163：vanilla buy() 同款（冻结态买入即解冻）
        self.shop.items_bought_this_round += 1
        assert self.crafting is not None
        self.crafting.item_added(item.uid)
        # S5.176：选一轮（技能/子类）买一 → 结束选择 + 普通刷新
        # S5.182：G2 onBought 计数 + G1 八链槽替换（传入购买实例）
        # S5.186：G9 onBought 生成（gold=扣价后金；产物已入 storage）
        res = self.shop.on_item_bought(slot, bought_item, gold=self.counters.gold)
        self.counters.gold -= res.gold_spent
        # S5.205：落物 identify 替换链（棋盘路径；vanilla 在
        # Shop.onItemBought 后的 dropped 信号 → deferred identify）
        idr = self._identify_after_drop(item, to_storage=False)
        self.counters.gold -= idr.get("identified_gold", 0)
        ev = self.log(
            "buy",
            slot=slot,
            item=ident,
            price=price,
            x=x,
            y=y,
            rot=rot,
            generated=list(res.generated),
            gold_spent=res.gold_spent,
            **idr,
        )
        if self.counters.edit_mode == EditMode.Default:
            pushed = self._push_floating_to_storage()
            if pushed:
                ev["pushed"] = pushed
        return ev

    def _identify_after_drop(self, item: BoardItem | None, *, to_storage: bool) -> dict[str, Any]:
        """S5.205：购后 identify 替换链（落物时触发）。

        vanilla：`Item.onDropped(dropRes)` 且
        `wasAddedToInventory(dropRes) or dropRes==AddedToStorageBox`
        → `prepareReplacement()` + deferred identify（棋盘=inventory
        .replaceItem；storage=移除自身+新物 addToStorageBox）：
          - Amulet Unidentified（AmuletUnidentified.gd:9-36）：
            ItemBook.generateItem(Util.pickRandomElement(ItemBook.amulets))
            ——池=amuletNames 9 项（ItemBook.gd:111-121）；
          - Unidentified Skill（UnidentifiedSkill.gd:8-40）：
            skillPool.pick_random()（入槽快照）→ generateItem →
            末尾 `skill.onBought()`（两路径均调，:38）；
          - Snowman（Snowman.gd:9-46）：2 个 Snowball（棋盘=replaceItem
            原位 + 第二占用格 top-left；storage=移除自身+2 入 storage）；
          - Lootbox（Lootbox.gd:20-75）：移除自身 → 宝藏分支（
            `ItemBook.getTreasureCapacity()>0` 且 rollShopChance；v0 宝藏
            商店面未建模=capacity 恒 0 → 不进入）→ 物品池（Filter.
            Gated+Crafted）setPrice(value)+getRandomItem 逐一扣价直至
            value≤0，全部入 storage（value=p1 named gold=10）。

        返回事件字段（空 dict=无替换）；gold_spent 由调用方扣。产物池与抽样单源在
        `sim/generate.py::replacement_products`，本函数只做落点。sim 两路（盘面落物／
        储物箱落物）同落点＝储物箱（PD-014）。"""
        if item is None:
            return {}
        ident = item.identifier
        if ident == "Snowman":
            return self._replace_snowman(item, to_storage=to_storage)
        if ident == "Hypercube":
            return self._replace_hypercube(item, to_storage=to_storage)
        if ident == "Lootbox":
            return self._replace_lootbox(item)
        if ident == AMULET_UNIDENTIFIED:
            names = list(replacement_products(self, ident).products)
            if not names:
                return {}
            new_name = names[0]
            new_item = self._replace_dropped(item, new_name)
            self.log(
                "identify", item=ident, result=new_name, uid=new_item.uid if new_item else None
            )
            return {"identified": new_name, "identified_uid": new_item.uid if new_item else None}
        if ident == UNIDENTIFIED_SKILL:
            assert self.shop is not None
            picked = replacement_products(self, ident)
            if not picked.products:  # 池空（vanilla skillPool.pick_random 亦然）
                return {}
            skill_name = picked.products[0]
            new_item = self._replace_dropped(item, skill_name)
            res = self.shop.on_item_identified(skill_name, gold=self.counters.gold)
            self.log(
                "identify",
                item=ident,
                result=skill_name,
                uid=new_item.uid if new_item else None,
                generated=list(res.generated),
            )
            return {
                "identified": skill_name,
                "identified_uid": new_item.uid if new_item else None,
                "identified_generated": list(res.generated),
                "identified_gold": res.gold_spent,
            }
        return {}

    def _replace_snowman(self, old: BoardItem, *, to_storage: bool) -> dict[str, Any]:
        """Snowman.replaceWithSnowballs（Snowman.gd:16-46）：2 个 Snowball。

        棋盘路径：snowball1=_replace_dropped（sim 口径：入储物箱，PD-014）；
        snowball2=原物第二占用格 top-left（vanilla addItemByTopLeft 返回值
        被忽略=失败则留在手上——sim 以 storage 兜底避免物品丢失）。
        storage 路径：移除自身 + 2 物入 storage（产物名表单源
        `sim/generate.py::replacement_products`）。"""
        occ = list(old.occ)
        names = replacement_products(self, "Snowman").products
        first = self._replace_dropped(old, names[0])
        second: BoardItem | None = None
        if to_storage:
            second = self.board.add_item(names[1], 0, 0, 0, to_storage=True)
        elif len(occ) > 1:
            x, y = occ[1]
            ok, _ = self.board.can_place(names[1], x, y, old.rot)
            if ok:
                second = self.board.add_item(names[1], x, y, old.rot)
                if self.crafting is not None:
                    self.crafting.item_added(second.uid)
        if second is None and not to_storage:
            second = self.board.add_item(names[1], 0, 0, 0, to_storage=True)
        self.log(
            "drop_replace",
            item="Snowman",
            result=[first.identifier if first else None, second.identifier if second else None],
        )
        return {
            "replaced": "Snowman",
            "replaced_uids": [first.uid if first else None, second.uid if second else None],
        }

    def _replace_lootbox(self, old: BoardItem) -> dict[str, Any]:
        """Lootbox.generateItems（Lootbox.gd:20-75）：开箱产金值 p1=10。

        产物池与抽样单源在 `sim/generate.py::replacement_products`（filters=
        Gated+Crafted、`setPrice(value)` 扣价循环）；本函数只做移除与落箱。
        宝藏分支（:44-56）由 `ItemBook.getTreasureCapacity()>0` 门控——
        v0 宝藏商店面未建模（obs treasure_capacity 恒 0，S5.205 口径）。"""
        self.board.remove_item(old.uid)  # 断链 = remove_item 钩子（S5.331）
        result = replacement_products(self, old.identifier)
        produced = list(result.generated)
        self.log("drop_replace", item="Lootbox", result=produced)
        return {"replaced": "Lootbox", "replaced_generated": produced}

    def _replace_hypercube(self, old: BoardItem, *, to_storage: bool) -> dict[str, Any]:
        """Hypercube.replaceWithCubes（Hypercube.gd:17-59）：4 Cube 替换。

        cubes=ItemBook.hyperCubes（ItemBook.gd:1090-1093）顺序=Chrome Cube/
        Gold Cube/Plastic Cube/Bismuth Cube；棋盘路径 cells=occupiedCells
        （原位 addItemByTopLeft，朝向复制面 v0 无状态）→ 落位失败降级
        storage（vanilla addItemByTopLeft 失败物留在手上；sim 以 storage
        兜底避免丢失，同 _replace_snowman 口径）；storage 路径移除自身后
        4 物全入 STORAGEBOX（名表单源 `sim/generate.py::replacement_products`）。"""
        occ = list(old.occ)
        self.board.remove_item(old.uid)  # 断链 = remove_item 钩子（S5.331）
        made: list[BoardItem | None] = []
        for i, name in enumerate(replacement_products(self, "Hypercube").products):
            if to_storage:
                made.append(self.board.add_item(name, 0, 0, 0, to_storage=True))
                continue
            x, y = occ[i] if i < len(occ) else (old.x, old.y)
            ok, _ = self.board.can_place(name, x, y, old.rot)
            if ok:
                new = self.board.add_item(name, x, y, old.rot)
                if self.crafting is not None:
                    self.crafting.item_added(new.uid)
            else:
                new = self.board.add_item(name, 0, 0, 0, to_storage=True)
            made.append(new)
        self.log(
            "drop_replace", item="Hypercube", result=[m.identifier if m else None for m in made]
        )
        return {"replaced": "Hypercube", "replaced_uids": [m.uid if m else None for m in made]}

    def _replace_dropped(self, old: BoardItem, new_name: str) -> BoardItem | None:
        """替换链落点（vanilla `Inventory.replaceItem` 面；sim 口径见 PD-014）。

        旧物移除（`crafting.item_removed` 单点，vanilla
        `Inventory.removeItem:648`）→ `self._place_replacement`（**入储物箱**）：
        原落物路径（盘面落物／储物箱落物）不改变产物落点。新物 add 后由调用方
        `crafting.item_added`（vanilla 信号同构）。
        """
        self.board.remove_item(old.uid)  # 断链 = remove_item 钩子（S5.331）
        return self._place_replacement(new_name)

    def _place_replacement(self, new_name: str, *, pd: str | None = None) -> BoardItem:
        """合成/替换产物落点单点（sim 口径：**统一入储物箱**，见 PD-014）。

        vanilla `Inventory.replaceItem`（`Core/Inventory.gd:803-827`）是三步：
        `topLeft + getCraftingOffset(朝向)` → `aroundOffsets` 九序逐个试
        `canAddItem` → 九序全不成 `pushToStorage`。sim 不走位移与九序试探，
        产物一律 `pushToStorage`（`to_storage=True`）：

          * 盘面几何因此不会因产物尺寸大于基底（`Rope←Twine`、`Pan` 系满格产物、
            `Pandamonium` 等）而与邻件撞格或落到容器格之外；
          * 代价是产物不在盘面原位出现（vanilla 会贴基底原位），属**登记的解析差异**，
            口径与影响面见 `825/权威/解析差异台账.md` PD-014。

        调用方负责在此之前让基底与料件离场，并在返回后自行登记
        `crafting.item_added`（vanilla `Item.addToInventory:1336` 的注册点）。
        `pd` = 产物持久位（环合成继承；其余物品恒 None）。
        """
        return self.board.add_item(new_name, 0, 0, 0, to_storage=True, pd=pd)

    def sell(self, uid: str) -> dict[str, Any]:
        """卖出（真机拖到 SELLBOX 的普通卖出分支 Sellbox.sellItem:233-248）。

        金 = ceil(price*0.5) ＋ onItemSold 面。交易换物不走本函数（S5.1181：动作面
        独立「交换」操作直调 `accept_trade`，本函数对任意实例一律按普通卖出结算）。

        D1b（S5.433）：卖背包类物品时背包类物品内容物回流储物箱（Item.gd:2692-2694
        `pushItemsToStorage(draggedInsideItems)`；拖入储物箱分支
        2674-2676 同构）。内容物快照须在背包类物品离场前取（bag_contents
        依赖 bag.placed；vanilla=拖拽时刻 getItemsInside，Item.gd:2565）。
        """
        item = None
        for it in self.board.items:
            if it.uid == uid:
                item = it
                break
        if item is None:
            return self.log("sell_fail", reason="no_item")
        if not self.pick_allowed(item):
            return self.log("sell_fail", reason="edit_mode")
        bag_contents: list[str] = []
        if item.is_bag and item.placed:
            bag_contents = [c.uid for c in self.board.bag_contents(item)]
        if item.is_socketed:
            # 按宝石实例出售（S5.1136）：先摘槽（宿主名表腾位），再走普通卖出
            # ——金币口径同一般物品（`sell_price_of` = ceil(price*0.5)）。
            self._detach_socket(item)
        # pushGemsToStorage（Item.gd:2693 → 3003-3008）：socket 宝石实例入储物箱
        # （可再卖）；vanilla 时点 = 宿主离场前（S5.428 D1：交换分支同源回流，
        # 由 `accept_trade` 内同一单点执行）
        gems_pushed = self._push_gems_to_storage(item)
        self.board.remove_item(uid)  # 断链 = remove_item 钩子（S5.331）
        self.forget_bag_carry(uid)
        assert self.crafting is not None
        # onSold 覆写（Item.gd:2683 在结算金币前调用）——Cog → fuseAll
        fuse_events = self._on_sold_hooks(item.identifier)
        gain = sell_price_of(item.identifier)
        self.counters.gold += gain
        if self.shop is not None:
            self.shop.sold_before[item.identifier] = True
        # pushItemsToStorage(draggedInsideItems)（Item.gd:2692-2694）：
        # vanilla 时点 = SELLBOX.sellItem 之后（D1b，S5.433）
        contents_pushed = self._push_bag_contents_to_storage(bag_contents)
        ev = self.log("sell", item=item.identifier, gold=gain)
        if fuse_events:
            ev["fuses"] = fuse_events
        if gems_pushed:
            ev["gems_to_storage"] = list(gems_pushed)
        if contents_pushed:
            ev["bag_contents_to_storage"] = list(contents_pushed)
        return ev

    # ==================== 背包内容与槽内宝石回流 ====================
    def _push_bag_contents_to_storage(self, uids: list[str]) -> list[str]:
        """pushItemsToStorage（Item.gd:2692-2694 Sold 分支 →
        Storagebox.gd:116-134）：背包类物品内容物逐件迁移 storage（同对象，保
        uid/gems/状态；先 crafting.item_removed 解链——vanilla
        `INVENTORY.removeItem`（Inventory.gd:648）路径）。

        入参 uids 由调用方在背包类物品仍 placed 时经 board.bag_contents 取得
        （vanilla=拖拽时刻 getItemsInside 快照）。
        """
        pushed: list[str] = []
        for cuid in uids:
            for it in self.board.items:
                if it.uid == cuid and it.placed:
                    self._unplace_uid_same_object(cuid)
                    pushed.append(cuid)
                    break
        if pushed:
            self.log("bag_contents_to_storage", items=list(pushed))
        return pushed

    def _push_gems_to_storage(self, item: BoardItem) -> list[str]:
        """pushGemsToStorage（Item.gd:2680-2694 Sold 分支 → 3003-3008）：
        宿主 sockets 内每颗宝石 pushToStorage（入储物箱，可再卖）。

        vanilla 逐 socket：`gem.pushToStorage(STORAGEBOX.center)`（同对象迁移，
        `Item.gd:1581-1586` → `STORAGEBOX.addItem`）。sim 面（S5.1136）：宝石是
        宿主子实例，迁移**同对象**进行（uid／实例态 gemPower 等全保留），槽位按
        序腾空并逐槽重编号。
        """
        names = [str(g) for g in (getattr(item, "gems", None) or ()) if str(g)]
        pushed: list[str] = []
        for gem in self.board.socket_gems_of(item):
            self._detach_socket(gem)
            pushed.append(gem.uid)
        if pushed:
            self.log(
                "gems_to_storage", host=str(item.identifier), gems=list(names), uids=list(pushed)
            )
        return pushed

    def _on_sold_hooks(self, identifier: str) -> list[dict[str, Any]]:
        """Item.onSold 覆写面（B1/S5.185）。

        仅 Cog 覆写（Cog.gd:15-20 → Game.fuseAll，Game.gd:5101-5115）：
        此时 Cog 已离场（vanilla 为拖拽态，不在 INVENTORY.getItemsAndGems()
        内）→ 对其余棋盘全 ready 链结算。vanilla 实际结算延迟
        PRE_FUSE_DUR_COG(0.2)+FUSE_DUR(1.0)=1.2s，sim 同帧结算（时点差
        已记账：无 RNG 参与，仅同帧可见态）。
        """
        if identifier == COG:
            return self._fuse_all_ready()
        return []

    # ==================== 离板与落板 ====================
    def unplace_item(self, uid: str, *, carry_bag_contents: bool | None = None) -> tuple[bool, str]:
        """placed 条目 → storage（同对象迁移，保 uid/gems/状态）。

        拾取门控=pick_allowed（与 place/sell 同源）；解链 crafting.item_removed
        后置 placed=False + 坐标/occ 归零——语义同 _push_floating_to_storage
        单件面（vanilla 拖拽离板：对象不变）。供 place 执行链重摆前置
        （旧实现直删 board.items → 条目丢失 + 重摆 place_fail no_item）。

        S5.256（v4）背包类物品连带：`carry_bag_contents=None` → 按当前模式（Default 收背包类物品
        连带内容，BagLayer 只背包类物品动=内容留原格悬浮）——内容同对象迁移入 storage，
        并登记 `bag_carry`（后续 Default 重新上场时自动带回）。显式 True/False
        覆盖模式判定（重排批量 unplace 用 False：全部重摆，无需连带记录）。
        """
        item = None
        for it in self.board.items:
            if it.uid == uid:
                item = it
                break
        if item is None or not item.placed:
            return False, "sim: 无 placed 物品"
        if not self.pick_allowed(item):
            return False, "sim: 编辑模式不可拾取"
        if item.is_bag:
            carry = (
                self.counters.edit_mode == EditMode.Default
                if carry_bag_contents is None
                else bool(carry_bag_contents)
            )
            if carry:
                carried = [c.uid for c in self.board.bag_contents(item)]
                for cuid in carried:
                    self._unplace_uid_same_object(cuid)
                if carried:
                    self.counters.bag_carry[item.uid] = carried
        self._unplace_uid_same_object(item.uid)
        return True, ""

    def _unplace_uid_same_object(self, uid: str) -> None:
        """同对象迁移单件面（unplace_item 内部件；前提=已过门控）。

        条目离开盘面的单点过渡：落 storage 态 ＋ 断合成链 ＋ **摘槽**——槽内宝石经
        `_push_gems_to_storage` 回落储物箱位姿（台账 PD-013，镶嵌态宝石只在宿主在盘时
        存在）。宿主与槽内宝石各发一次 itemRemoved（`Item.removeFromInventory:1371-1378`）。
        """
        for it in self.board.items:
            if it.uid != uid:
                continue
            it.placed = False  # 先落 storage 态（同 _push_floating_to_storage）
            assert self.crafting is not None
            self.crafting.item_removed(uid)
            self._push_gems_to_storage(it)
            it.x, it.y, it.rot = 0, 0, 0
            it.occ = occ_of(it.identifier, 0, 0, 0)
            return

    def stored_bag_contents(self, bag_uid: str) -> list[str]:
        """背包类物品连带记录中**仍在 storage** 的条目 uid（死引用防御：已卖/已重摆的剔除）。
        Default 重新上场背包类物品时自动带回的输入面。"""
        rec = self.counters.bag_carry.get(str(bag_uid)) or []
        alive = {it.uid for it in self.board.items if not it.placed}
        return [u for u in rec if u in alive]

    def forget_bag_carry(self, uid: str) -> None:
        """条目离场（卖出/交易）时清连带记录（自身作为背包类物品 + 作为内容两向）。"""
        uid = str(uid)
        self.counters.bag_carry.pop(uid, None)
        for k, v in list(self.counters.bag_carry.items()):
            if uid in v:
                v2 = [u for u in v if u != uid]
                if v2:
                    self.counters.bag_carry[k] = v2
                else:
                    self.counters.bag_carry.pop(k, None)

    def place_item(
        self, uid: str, x: int, y: int, rot: int, from_storage: bool = False
    ) -> dict[str, Any]:
        """storage/拖拽态条目 → 落板（buy 自动放置之外的移动面）。

        模式面（S5.238）：拾取门控 pick_allowed + can_place(mode)；
        Default 下放置成功后 pushFloatingItemsToStorage（tryAddItem
        尾巴，Inventory.gd:586-587）。"""
        item = None
        for it in self.board.items:
            if it.uid == uid:
                item = it
                break
        if item is None or item.placed:
            return self.log("place_fail", reason="no_item")
        if item.is_socketed:
            return self.log("place_fail", reason="socketed")
        if not self.pick_allowed(item):
            return self.log("place_fail", reason="edit_mode")
        ok, why = self.board.can_place(item.identifier, x, y, rot, mode=self.counters.edit_mode)
        if not ok:
            return self.log("place_fail", reason="place", why=why)
        item.placed = True
        item.x, item.y, item.rot = x, y, rot
        item.occ = occ_of(item.identifier, x, y, rot)
        assert self.crafting is not None
        self.crafting.item_added(uid)
        ev = self.log("place", item=item.identifier, x=x, y=y, rot=rot)
        if self.counters.edit_mode == EditMode.Default:
            pushed = self._push_floating_to_storage()
            if pushed:
                ev["pushed"] = pushed
        return ev

    def place_item_auto(self, uid: str) -> dict[str, Any]:
        """storage 条目 → 落板（S5.237：自动找位，不指定坐标）。

        findPlaceForItem（Inventory.gd:667-675）语义：首个合法位（UP/RIGHT
        两向）；无位 → place_fail no_space。from_storage 动作面用。
        """
        item = None
        for it in self.board.items:
            if it.uid == uid:
                item = it
                break
        if item is None or item.placed:
            return self.log("place_fail", reason="no_item")
        if item.is_socketed:
            return self.log("place_fail", reason="socketed")
        if not self.pick_allowed(item):
            return self.log("place_fail", reason="edit_mode")
        spot = self.board.find_place(item.identifier, mode=self.counters.edit_mode)
        if spot is None:
            return self.log("place_fail", reason="no_space")
        x, y, rot = spot
        return self.place_item(uid, x, y, rot)

    # ==================== 镶嵌装配面 ====================
    # ---- socket 装配面（L4b / S5.547；实例面 S5.1136）----
    def place_socket(self, uid: str, host_uid: str, k: int) -> dict[str, Any]:
        """storage 宝石条目 → 宿主 socket（B4/S5.547 执行面）。

        vanilla 对应：宝石拖入宿主 socket → reparent 宿主 socket 子级
        （`Items/Item.gd:2979-3045`、`Gem.gd:187-206`），occupiedCells 清空
        （**不占棋盘格**），`ownerType` 置 Socket；宿主在玩家盘面时发
        `CraftingManager.itemAdded`（`Gem.gd:231-239`，宝石进合成候选）。
        sim 面（S5.1136）：宝石保留为 `board.items` 内的宿主子实例（**uid
        不变**、`socket_host`/`socket_slot` 定型、`occ` 置空）；`placed` 保持
        镶嵌前的值（源码 `addToSocket` 不改该位），在盘判定走
        `CraftingManager._is_placed`（= `Gem.isPlaced`：读宿主）。宿主 `gems`
        名表按槽位插入——名表与实例表逐槽一致（`PlayerBoard.
        check_socket_consistency` 兜底）。

        校验（不静默）：宝石条目存在且未 placed、未镶嵌；宿主存在且 placed；宿主
        有插槽；`k` 为紧凑面可表达位（`0 <= k <= len(host.gems)` 且
        `k < 插槽数`）——`k > len(host.gems)`（空洞）**硬拒**，不夹取
        （sim `gems` 紧凑名列表无空槽占位）。
        """
        uid, host_uid = str(uid), str(host_uid)
        k = int(k)
        gem = None
        host = None
        for it in self.board.items:
            if it.uid == uid:
                gem = it
            elif it.uid == host_uid:
                host = it
        if gem is None or gem.placed or gem.is_socketed:
            return self.log("place_socket_fail", reason="no_item")
        if host is None or not host.placed:
            return self.log("place_socket_fail", reason="no_host")
        from layout.socket_cells import count as _sock_count

        n_sock = int(_sock_count(gid_of(host.identifier)))
        if n_sock <= 0:
            return self.log("place_socket_fail", reason="no_socket", host=str(host.identifier))
        if k > len(host.gems):
            return self.log(
                "place_socket_fail",
                reason="socket_gap",
                k=k,
                n_filled=len(host.gems),
                n_sockets=n_sock,
            )
        if not 0 <= k < n_sock:
            return self.log("place_socket_fail", reason="socket_index", k=k, n_sockets=n_sock)
        name = str(gem.identifier)
        self._bind_gem_slot(gem, host, k)
        assert self.crafting is not None
        self.crafting.item_added(gem.uid)  # Gem.gd:238-239
        self.board.check_socket_consistency()
        return self.log(
            "place_socket",
            item=name,
            host=str(host.identifier),
            host_uid=host_uid,
            gem_uid=uid,
            k=k,
            n_sockets=n_sock,
        )

    def unsocket(self, uid: str) -> dict[str, Any]:
        """已镶宝石摘下 → 储物箱（S5.1136；同对象迁移，保 uid／实例态）。

        对应 vanilla 把宝石从宿主 socket 拖出（`Gem.gd` 无独立周期、
        `Item.gd:2979-3045` 装载面的逆向）：清 `socket_host`／`socket_slot`、
        宿主 `gems` 名表腾位并逐槽重编号、宝石落 storage 态（placed=False、
        位姿归零、occ 复算）。宿主与盘面其余件不动。
        """
        uid = str(uid)
        gem = None
        for it in self.board.items:
            if it.uid == uid:
                gem = it
                break
        if gem is None:
            return self.log("unsocket_fail", reason="no_item")
        if not gem.is_socketed:
            return self.log("unsocket_fail", reason="not_socketed")
        if not self.pick_allowed(gem):
            return self.log("unsocket_fail", reason="edit_mode")
        host_uid = str(gem.socket_host)
        self._detach_socket(gem)
        return self.log("unsocket", item=gem.identifier, uid=uid, host_uid=host_uid)

    def _bind_gem_slot(self, gem: BoardItem, host: BoardItem, k: int) -> None:
        """宝石实例挂宿主槽位 k：名表插入 ＋ 尾槽重编号 ＋ 实例态定型。

        `Item.setGem:3038-3046` ／ `Gem.addToSocket:231-239`：占用格清空、宿主名表
        按槽位序插入。调用方负责合成候选注册（宿主在盘面时
        `CraftingManager.itemAdded`，`Gem.gd:238-239`）。
        """
        host.gems.insert(k, str(gem.identifier))
        for other in self.board.socket_gems_of(host):
            if int(other.socket_slot) >= k:
                other.socket_slot = int(other.socket_slot) + 1
        gem.socket_host = host.uid
        gem.socket_slot = k
        gem.x, gem.y, gem.rot = 0, 0, 0
        gem.occ = ()

    def _detach_socket(self, gem: BoardItem) -> None:
        """镶嵌态宝石摘槽（同对象回 storage；名表腾位 + 逐槽重编号）。

        `_push_gems_to_storage`（宿主出售）、`unsocket`（单颗取下）与熔炼消耗
        共用本单点。熔炼窗口内的宝石摘槽不发断链信号（`Gem.gd:251-254`
        `if not fusing and canCombine()`）。
        """
        host_uid = str(gem.socket_host)
        host = None
        for it in self.board.items:
            if it.uid == host_uid:
                host = it
                break
        if host is None:
            raise SocketConsistencyError(
                "宝石 %s(%s) 的宿主 %r 不在条目表" % (gem.identifier, gem.uid, host_uid)
            )
        k = int(gem.socket_slot)
        if not 0 <= k < len(host.gems):
            raise SocketConsistencyError(
                "宝石 %s(%s) 槽位号 %d 越出宿主 %s 名表长度 %d"
                % (gem.identifier, gem.uid, k, host.identifier, len(host.gems))
            )
        del host.gems[k]
        gem.socket_host = None
        gem.socket_slot = -1
        for other in self.board.socket_gems_of(host):
            if int(other.socket_slot) > k:
                other.socket_slot = int(other.socket_slot) - 1
        gem.placed = False
        gem.x, gem.y, gem.rot = 0, 0, 0
        gem.occ = occ_of(gem.identifier, 0, 0, 0)
        if not gem.fusing and self.crafting is not None:
            self.crafting.item_removed(gem.uid)
        self.board.check_socket_consistency()

    # ==================== 熔炼链 ====================
    def _fuse_all_ready(self) -> list[dict[str, Any]]:
        """Game.startRound 熔炼链：全就绪实例扫 ready_to_fuse → 逐链结算。

        扫描面（`Game.gd:3620-3621` `INVENTORY.getItemsAndGems` ＋
        `Item.gd:3464-3468` shopEntered 递归到槽内宝石）：在盘件 ＋ 在盘宿主
        槽内宝石。
        结算（`Recipe.gd:185-278`）产物落点三分支：背包类物品产物 → 储物箱；
        槽内宝石作基底 → 原槽位替换；其余 → base 原位。其余支另由
        `allowGeneratingFusionItem` 分流（`Recipe.gd:231-232`）：Piggybank 砸开
        配方且盘面持 Piggy Pinata 时不生成产物（`Recipe.gd:271-278`），熔炼结算
        前先按 `explode()`（`Piggybank.gd:47-73`）生成一堆物品入储物箱。非催化
        bonded 移除；
        催化保留（bond 清 + fusing 复位 + 重检）；产物重入 CraftingManager。
        镶嵌态宝石作料时摘槽后销毁（`Recipe.gd:193-199`）；催化剂为自身槽内
        宝石时回储物箱（`Recipe.gd:190-191`）；宝石承接按 `Recipe.gd:244-266`
        （base 槽内 ＋ 非催化料槽内 → 产物插槽，余量回储物箱）。
        **队列快照**（S5.331）：vanilla shopEntered 逐件 addToCraftingQueue
        → startFusing_inShop 逐项执行——队列=入店时就绪集，本 pass 不重扫；
        熔炼过程中新就绪（催化复位/产物注册后成链）留待下一次进店结算。
        **结算序**（S5.1150）：`sortedCraftingPriorities` 按 `CraftingPriority`
        降序（`Util.sortDict` → `DictSorter.sort` 取 `dict[k1]>dict[k2]`，
        Util.gd:1603-1609、1649-1650）：宝石自身 3 → 含宝石料 2 → 其余 1；
        同档按盘面注册序。"""
        assert self.crafting is not None
        events: list[dict[str, Any]] = []
        uid_of = self.crafting._index()
        ready = [it for it in self.board.fusable_items() if it.ready_to_fuse()]
        ready.sort(key=lambda it: -crafting_priority(it, uid_of))
        for base in ready:
            # vanilla startFusing:3497-3506 就绪复检（前序熔炼可改变状态）
            if not (base.placed or base.is_socketed) or not base.ready_to_fuse():
                continue
            recipe = base.cur_recipe
            # Recombobulator 合成面（Recombobulator.gd:31-72）：无 CSV 配方
            # （cur_recipe 恒 None）→ 星环 bond 池生成入 storage，不走
            # Recipe.fuse。
            if base.identifier in RECOMBOBULATOR_NAMES:
                events.extend(self._recombobulator_fuse(base))
                continue
            # fusing 位（Item.startFusing:3497-3506 自身置位 + fuse:6301
            # 邻件置位）：sim 熔炼同帧结算，置位仅作窗口内语义（消耗件
            # 随即移除；isAvailableForCrafting 同帧内不可再入）。
            base.fusing = True
            for _uid in list(base.bond.bonded):
                _ing = self.crafting._index().get(_uid)
                if _ing is not None:
                    _ing.fusing = True
            assert recipe is not None
            consumed, kept = fuse_consumes(base, self.crafting._index())
            fused_name = recipe.fused
            # 槽内宝石作基底（Recipe.gd:216-229）：产物落原槽位，槽位号取自
            # 摘槽前的实例态。
            socket_host, socket_slot = self._fuse_socket_target(base)
            # 产物生成判据（Recipe.gd:231-278）：背包类物品产物（:204）与槽内宝石
            # 作基底（:216）两支先命中、不查 `allowGeneratingFusionItem`；其余由该
            # 判据分流——Piggybank 砸开配方且盘面持 Piggy Pinata → 不生成产物。
            generate_product = (
                socket_host is not None
                or _is_bag_identifier(fused_name)
                or allow_generating_fusion_item(base, recipe, has_pinata(self.board.items))
            )
            gems_to_storage: list[str] = []
            if generate_product:
                # 宝石承接清单（Recipe.gd:244-266）：先离场（保实例）再随产物落定。
                plan_socket, plan_storage = self._fuse_gem_transfer(
                    base, consumed, fused_name, socket_host is not None
                )
                for _k, gem in plan_socket:
                    self._detach_socket(gem)
                for gem in plan_storage:
                    self._detach_socket(gem)
            else:
                # 砸开熔炼的爆炸生成面（`Piggybank.gd:75-80`）：`finishFusing()`
                # 首行调 `explode()`，此时熔炼尚未结算（基底与料件仍在盘面、
                # 槽内宝石未回箱、Pinata 仍在盘）——池面按这一刻的状态取；
                # 生成面与进店炸开共用 `generate.explode_generate`，本函数只
                # 记生成堆，基底移除与料件／宝石去向由下方本支照旧（`Recipe.gd:271-278`）。
                exploded = explode_generate(self, base.identifier)
                # 不生成产物（Recipe.gd:271-278）：非催化料与基底逐个
                # `pushGemsToStorage`（宝石实例同对象回储物箱），基底
                # `inventory.removeItem` ＋ `discard(false)`；不实例化产物、
                # 不调 `Game.onItemCrafted`、宝石不进任何插槽。
                plan_socket, plan_storage = [], []
                for it in consumed[1:]:
                    gems_to_storage.extend(g.identifier for g in self.board.socket_gems_of(it))
                    self._push_gems_to_storage(it)
                gems_to_storage.extend(g.identifier for g in self.board.socket_gems_of(base))
                self._push_gems_to_storage(base)
            # 料侧结算（Recipe.gd:187-201）：镶嵌态宝石作料先摘槽
            # （Recipe.gd:193-197 `socket.onPickupGem()`）——清宿主槽位与 gems
            # 名表、逐槽重编号；实例销毁在下方 remove_item（discard(false)）。
            for it in consumed:
                if it.is_socketed:
                    self._detach_socket(it)
            # 催化复位（catalystFusingFinished:6453-6457）：fusing 清、bond 清；
            # 催化剂为 base 自身槽内宝石时回储物箱（Recipe.gd:190-191）。
            for it in kept:
                it.fusing = False
                it.bond = type(it.bond)()
                if it.is_socketed and str(it.socket_host) == base.uid:
                    self._detach_socket(it)
            # 移除 consumed：inventory.removeItem（Recipe.gd:198-201）→
            # removeFromInventory:1371-1378；链清理 = remove_item 钩子
            # （S5.331 单点）。base 侧释放的催化料在此步回 pending。
            for it in consumed:
                self.board.remove_item(it.uid)
            # 催化重检（catalystFusingFinished:6457 的 itemAdded；真机在
            # 移除批之后同帧处理）。
            for it in kept:
                self.crafting.item_added(it.uid)
            kept.clear()
            if not generate_product:
                # 不生成产物收尾（Recipe.gd:271-278）：基底已 removeItem + discard，
                # 无产物实例、无 onItemCrafted（== 不触 Anvil）、无承接。
                self.board.check_socket_consistency()
                events.append(
                    {
                        "type": "fuse",
                        "base": base.identifier,
                        "fused": None,
                        "no_product": True,
                        "consumed": [x.identifier for x in consumed],
                        "to_storage": False,
                        "in_socket": None,
                        "gems_socketed": [],
                        "gems_to_storage": gems_to_storage,
                        "exploded": exploded,
                    }
                )
                continue
            # 产物 pd（S5.324 批 4，(b)）：环合成按 MagicRing.onCraftedFrom
            # （MagicRing.gd:294-300）从 base+配料[0] 继承（1 掷 run rng，
            # 消费时刻=合成结算）。
            from .families import PD_RING_NAMES

            fused_pd = None
            if fused_name in PD_RING_NAMES:
                ings = consumed[1:]
                if not ings:
                    raise RingPdError(
                        f"环合成无配料（{base.identifier} → {fused_name}）："
                        "onCraftedFrom 需 ingredients[0]"
                    )
                fused_pd = _inherit_ring_pd(base, ings[0], self.rng)
            # 产物落点（sim 口径，PD-014）：槽内宝石基底 → 原槽位；其余（含背包类物品）
            # 一律经 `_place_replacement` 入储物箱——不走 vanilla 的合成位移与
            # aroundOffsets 九序试探，产物绝不落在被占格或容器格之外。
            if socket_host is not None:
                item = self.board.add_item(fused_name, 0, 0, 0, to_storage=True, pd=fused_pd)
                self._bind_gem_slot(item, socket_host, socket_slot)
            else:
                item = self._place_replacement(fused_name, pd=fused_pd)
            # 产物注册（vanilla Inventory.replaceItem:803-827 →
            # addItemByTopLeft/pushToStorage → Item.addToInventory:1336
            # CraftingManager.itemAdded；`Gem.addToSocket:238-239` 同面；
            # S5.331——之后才可参与新配方）。
            self.crafting.item_added(item.uid)
            # 承接宝石入产物插槽（Recipe.gd:251-262 setGem）：宿主在盘面时
            # 逐颗重入候选（Gem.gd:238-239）。
            for k, gem in plan_socket:
                self._bind_gem_slot(gem, item, k)
                if item.placed:
                    self.crafting.item_added(gem.uid)
            self.board.check_socket_consistency()
            # Game.onItemCrafted（Recipe.gd:213/228/268）→ Anvil.onCraft
            # （Anvil.gd:11-15）：棋盘 Anvil 逐个生成 Flame 至邻格。
            self._notify_anvil_crafted()
            events.append(
                {
                    "type": "fuse",
                    "base": base.identifier,
                    "fused": fused_name,
                    "consumed": [x.identifier for x in consumed],
                    "to_storage": not item.placed,
                    "in_socket": socket_host.uid if socket_host is not None else None,
                    "gems_socketed": [gem.identifier for _k, gem in plan_socket],
                    "gems_to_storage": [gem.identifier for gem in plan_storage],
                }
            )
        if events:
            self.log("fuses", data=events)
        return events

    def _fuse_socket_target(self, base: BoardItem) -> tuple[BoardItem | None, int]:
        """槽内宝石作基底时的产物落点（`Recipe.gd:216-229`）：(宿主, 槽位号)。

        非镶嵌态 → (None, -1)。宿主条目缺失即硬报错（同一判据
        `PlayerBoard.check_socket_consistency`）。"""
        if not (base.is_gem and base.is_socketed):
            return (None, -1)
        for it in self.board.items:
            if it.uid == str(base.socket_host):
                return (it, int(base.socket_slot))
        raise SocketConsistencyError(
            "宝石 %s(%s) 的宿主 %r 不在条目表" % (base.identifier, base.uid, base.socket_host)
        )

    def _fuse_gem_transfer(
        self,
        base: BoardItem,
        consumed: list[BoardItem],
        fused_name: str,
        socket_base: bool,
    ) -> tuple[list[tuple[int, BoardItem]], list[BoardItem]]:
        """宝石承接清单（`Recipe.gd:244-266`）→ (入产物插槽, 回储物箱)。

        来源序 = base 槽内宝石（槽位序）＋ 非催化料槽内宝石（bond 序）
        （`Recipe.gd:246-249`：`bItem.getGemsNoNull()` 后逐非催化料追加）。
        插槽上限 = 产物静态面槽数；槽位号按承接顺序 0..n-1 编号（宿主槽位名表
        在 sim 是紧凑列表，同 `place_socket` 对空洞的硬拒口径）。熔炼中的宝石
        不参与承接（`Recipe.gd:255-266` 逐颗 `if not gem.fusing`）。
        背包类物品产物只迁 base 自身槽内宝石（`Recipe.gd:204-206`
        `pushGemsToStorage`）；槽内宝石作基底时宝石自身无插槽、料侧同为宝石
        （`Recipe.gd:216-229`）。"""
        if socket_base:
            return ([], [])
        if _is_bag_identifier(fused_name):
            return ([], [g for g in self.board.socket_gems_of(base) if not g.fusing])
        gems = list(self.board.socket_gems_of(base))
        for it in consumed[1:]:
            gems.extend(self.board.socket_gems_of(it))
        from layout.socket_cells import count as socket_count

        n_sock = int(socket_count(gid_of(fused_name)))
        in_slot: list[tuple[int, BoardItem]] = []
        to_storage: list[BoardItem] = []
        for gem in gems:
            if gem.fusing:
                continue
            if len(in_slot) < n_sock:
                in_slot.append((len(in_slot), gem))
            else:
                to_storage.append(gem)
        return (in_slot, to_storage)

    def _notify_anvil_crafted(self) -> None:
        """Game.item_crafted 通知面（Recipe.gd:213/228/268 三路径均在产物
        落定后 Game.onItemCrafted → emit_signal）：棋盘 Anvil（Anvil.gd:11-15）
        逐个 placeGeneratedItem(Flame, getAdjacentCells(occupiedCells))。

        生成面单源在 `sim/generate.py::anvil_generate`。"""
        anvil_generate(self)

    def _recombobulator_fuse(self, base) -> list[dict[str, Any]]:
        """Recombobulator.onFusingFinished（Recombobulator.gd:37-72）直译。

        validBonds=base.bond.bonded（全部；Recombobulator 无催化位）→
        `generate.recombobulator_generate` 池生成入 storage；unstable 熔后
        自身移除（inventory.removeItem+discard），stable 保留（activate）。"""
        assert self.crafting is not None
        uid_of = self.crafting._index()
        bonds = [uid_of[u] for u in base.bond.bonded if u in uid_of]
        bond_names = [b.identifier for b in bonds]
        stable = base.identifier == "Stable Recombobulator"
        result = recombobulator_generate(self, base.identifier, bond_names)
        # base 版 onFusingFinished（Item.gd:6426-6438）：validBonds 逐个
        # removeItem+discard；unstable 再 removeItem(self)+discard；stable
        # 收尾 CraftingManager.itemAdded(self)（:6437）——重入合成面。
        # 移除链清理 = remove_item 钩子单点（S5.331）。
        for it in [*bonds, *([] if stable else [base])]:
            self.board.remove_item(it.uid)
        if stable:
            self.crafting.item_added(base.uid)
        ev = {
            "type": "fuse",
            "base": base.identifier,
            "fused": None,
            "recombobulator": True,
            "stable": stable,
            "consumed": bond_names,
            "generated": result["generated"],
            "value_left": result["value"],
            "to_storage": True,
        }
        self.log("fuses", data=[ev])
        return [ev]
