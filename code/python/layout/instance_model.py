# -*- coding: utf-8 -*-
"""layout.instance_model — S5.324: 实例引用与属性构造器（U 闭环数据面）。

真值表（`data/catalogs/star_truth_table.json`）的 U 位是**静态面**（无实例绑定）
未决项；实例级解析需要把「摆放时已知」的实例数据喂给 `layout/predicates.py` 的
绑定求值（`_Inst`：uid+gid+attrs）。本模块 = **属性构造器单一来源**：把 vanilla
实例属性（源码语义）与 sim 运行时数据面（`sim/crafting.BoardItem` 等）映射成
`_Inst.attrs`。

关键实现口径（与 `layout/predicates.py` 的派发一致）：
  - `attrs` 只放**原始属性/引用**，不预计算派生值——引擎会走 vanilla 脚本体
    （如 `MagicRing.hasCooldown`→`TriggerType.Every in effectDict`、
    `Gem.getGemMode`→`socket`/`getItem()`），预计算既冗余也会与脚本体分叉。
  - 枚举比较按**名字**：`_eval_in` 取 `("enum", kind, name)` 的 name 做键，
    故 `ringTypes` 存 Type 名（"Nature"…）、`effectDict` 键存 TriggerType 名。
  - 位运算按数值：`gainedStacks` = `Item.Stack` 位（`2<<(stackType-Lucky)`，
    MagicRing.gd:128）。

源码锚（vanilla）：
  - `Items/Exclusive/MagicRing.gd:9-14` TriggerType 枚举；`:16-27` stackToTypes；
    `:56-59` hasCooldown / hasStartofBattle；`:115-145` sortEffects
    （effectDict/gainedStacks/ringTypes 三属性装配）；`:146-153` gainsStack 等位查询
  - `Items/Gems/Gem.gd:60-64` getItem（socket 宿主）；`:66-95` getGemMode
    （socket!=null → 宿主 isWeapon ? Weapon : Armor；否则 placed ? Inventory : Inactive）
  - `Items/Exclusive/Chess/ChessPiece.gd:12-15` PieceColor；`:31-36` `"White" in name`
  - `Items/Item.gd:157-162` FaceDirection（rot 90°→0..3）
  - 绑定/锁定/熔炼：`Item.gd:455/5984`（locked）、`:6260/3497-3506`（fusing）、
    bond 面 = `Item.curRecipe/bondedIngredients/bondedBaseItem`
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from predicates import _Inst  # noqa: E402

# Game.EventType.Lucky（Game.gd:413-457；sim/events.py:59）——gainedStacks 位基。
EVENT_TYPE_LUCKY = 101

# TriggerType 枚举名（MagicRing.gd:9-14）——effectDict 键按名匹配（_eval_in 口径）。
RING_TRIGGER_NAMES: dict[int, str] = {
    0: "StartOfBattle", 1: "Every", 2: "PlayerLow", 3: "OppoLow",
}

# MagicRing.gd:16-27 stackToTypes：EventType → Type 名。
RING_STACK_TO_TYPE: dict[int, str] = {
    101: "Nature", 102: "Holy", 103: "Vampiric", 104: "Nature", 105: "Magic",
    106: "Holy", 107: "Fire", 108: "Nature", 109: "Dark", 110: "Ice",
}


class InstanceError(RuntimeError):
    """实例属性装配失败（显式报错，禁止静默回落静态面）。"""


@dataclass
class InstanceRef:
    """棋盘实例引用（uid 唯一；gid=物品 id；attrs=引擎绑定属性表）。"""

    uid: str
    gid: int
    attrs: dict[str, Any] = field(default_factory=dict)
    placed: bool = True

    def to_inst(self) -> _Inst:
        attrs = dict(self.attrs)
        attrs["placed"] = bool(self.placed)
        return _Inst(self.uid, self.gid, attrs)

    def attr_sig(self) -> tuple:
        """属性签名（缓存键用）：引用按 uid 折叠，容器递归稳定化。"""
        return _sig(self.attrs) + (("placed",), bool(self.placed))


def _sig(value: Any) -> Any:
    if isinstance(value, _Inst):
        return ("@", value.uid)
    if isinstance(value, InstanceRef):
        return ("@", value.uid)
    if isinstance(value, Mapping):
        return tuple(sorted((str(k), _sig(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_sig(v) for v in value]
        if isinstance(value, (set, frozenset)):
            items = sorted(items, key=repr)
        return tuple(items)
    if callable(value):
        return ("callable", getattr(value, "__name__", "?"))
    return (repr(value),)


# ------------------------------------------------------------ 属性构造器
def ring_stack_bit(stack_type: int) -> int:
    """`2<<(stackType-Lucky)`（MagicRing.gd:128 → Item.Stack 位空间）。"""
    return 2 << (int(stack_type) - EVENT_TYPE_LUCKY)


def ring_attrs(effects: Iterable[tuple[int, int]]) -> dict[str, Any]:
    """环 effects（[(triggerType, stackType)]）→ effectDict/gainedStacks/ringTypes。"""
    effect_dict: dict[str, list[tuple[int, int]]] = {}
    ring_types: list[str] = []
    bits = 0
    for trigger, stack in effects:
        t, s = int(trigger), int(stack)
        name = RING_TRIGGER_NAMES.get(t)
        if name is None:
            raise InstanceError(f"环 trigger 非法: {t}")
        effect_dict.setdefault(name, []).append((t, s))
        bits |= ring_stack_bit(s)
        ty = RING_STACK_TO_TYPE.get(s)
        if ty is None:
            raise InstanceError(f"环 stackType 非法（无 stackToTypes 映射）: {s}")
        if ty not in ring_types:
            ring_types.append(ty)
    return {"effectDict": effect_dict, "gainedStacks": bits, "ringTypes": ring_types}


def ring_attrs_from_pd(pd: str, num_effects: int) -> dict[str, Any]:
    """sim 持久位串 → 环属性（解码走 `sim/families.ring_decode_pd` 单一来源）。"""
    from sim.families import ring_decode_pd  # 延迟导入（避免 layout↔sim 环）
    return ring_attrs(ring_decode_pd(pd, int(num_effects)))


def face_direction_attrs(rot: int) -> dict[str, Any]:
    """FaceDirection = rot//90（Item.gd:157-162）。"""
    r = int(rot) % 360
    if r % 90:
        raise InstanceError(f"rot 非 90 倍数: {rot}")
    return {"faceDirection": r // 90}


def piece_color_attrs(identifier: str) -> dict[str, Any]:
    """ChessPiece.pieceColor（ChessPiece.gd:31-36：`"White" in name` → 1/0）。"""
    return {"pieceColor": 1 if "White" in str(identifier) else 0}


def _to_inst(value: Any) -> Any:
    """InstanceRef → `_Inst`（引擎身份面只看 `_Inst`；None/其他原样）。"""
    if isinstance(value, InstanceRef):
        return value.to_inst()
    return value


def bond_attrs(*, bonded_ingredients: Iterable[Any] = (),
               bonded_base_item: Any = None, bound: bool = False,
               locked: bool = False, fusing: bool = False) -> dict[str, Any]:
    """bond/lock/fuse 属性（Recombobulator 族与 isAvailableForCrafting 面）。"""
    return {
        "bondedIngredients": [_to_inst(v) for v in bonded_ingredients],
        "bondedBaseItem": _to_inst(bonded_base_item),
        "bound": bool(bound),
        "locked": bool(locked),
        "fusing": bool(fusing),
    }


def socket_host_attrs(*, is_weapon: bool, is_in_inventory: bool = True) -> dict[str, Any]:
    """socket 宿主 _Inst 的属性（`getItem` 自引用供 `socket.getItem()` 链）。"""
    return {"isWeapon": bool(is_weapon), "isInInventory": bool(is_in_inventory)}


def socket_host(uid: str, gid: int, *, is_weapon: bool,
                is_in_inventory: bool = True) -> InstanceRef:
    ref = InstanceRef(uid, gid, socket_host_attrs(
        is_weapon=is_weapon, is_in_inventory=is_in_inventory))
    ref.attrs["getItem"] = ref.to_inst()
    return ref


def gem_socket_attrs(host: InstanceRef | _Inst | None) -> dict[str, Any]:
    """Gem.socket（addToSocket:231-239 → 宿主物品；None = 未入槽）。"""
    return {"socket": _to_inst(host)}


def card_attrs(deck: InstanceRef | _Inst | None, chain_position: int) -> dict[str, Any]:
    """卡链面：deck 引用 + chainPosition（sim=DeckFamily.notify_chain_position）。"""
    return {"deck": _to_inst(deck), "chainPosition": int(chain_position)}


def placed_attrs(placed: bool) -> dict[str, Any]:
    """placed（Item.isPlaced；storage 挂载区 = False）。"""
    return {"placed": bool(placed)}


def is_weapon_gid(gid: int) -> bool:
    """gid → isWeapon（`types` 含 Weapon：Item.gd:955-956；CSV Melee/Ranged
    Weapon → Weapon+Melee/Ranged，Sheets/ItemBook.gd:738-751）。"""
    from item_data_csv import row_by_id
    from predicates import main_type_mapping
    row = row_by_id(int(gid))
    if row is None:
        raise InstanceError(f"gid 不在 ItemData 面: {gid}")
    types = tuple(main_type_mapping(str(row["type"])))
    extra = str(row.get("extraTypes") or "")
    for word in extra.split(","):
        w = word.strip().replace(" ", "")
        if w:
            types += (w,)
    return "Weapon" in types


# ------------------------------------------------------------ sim 适配
def gid_of_identifier(identifier: str) -> int:
    """identifier → gid（`item_data_csv` 单一来源；缺失硬报错）。"""
    from item_data_csv import row_by_name
    row = row_by_name(str(identifier))
    if row is None:
        raise InstanceError(f"物品名不在 ItemData 面: {identifier!r}")
    return int(row["id"])


class SimInstanceModel:
    """sim 运行时 → 实例属性表（lazy import sim 族代码，单一来源）。

    用法（消费面）：
        model = SimInstanceModel()
        ref = model.ref_of(board_item)                      # 基础面
        model.ring_pd(uid, pd, num_effects)                 # 环持久位
        model.socket(host_uid, gem_uid, is_weapon=True)      # 宝石入槽
        model.card_chain(deck_uid, card_uid, chain_pos)     # 卡链
        ref = model.get(uid)
    属性**增量装配**在同一 `InstanceRef.attrs`（uid 键控），后续 `same_uid` 复用。
    """

    def __init__(self, *, gid_lookup=gid_of_identifier) -> None:
        self._refs: dict[str, InstanceRef] = {}
        self._gid = gid_lookup

    # -- 基础面
    def ref_of(self, item: Any) -> InstanceRef:
        """`sim.crafting.BoardItem` → InstanceRef（uid/gid/placed/rot/bond 基础属性）。"""
        uid = getattr(item, "uid", None)
        if not uid:
            raise InstanceError("BoardItem 无 uid")
        gid = self._gid(item.identifier)
        ref = InstanceRef(uid, gid, {}, bool(getattr(item, "placed", True)))
        ref.attrs.update(face_direction_attrs(getattr(item, "rot", 0)))
        bond = getattr(item, "bond", None)
        if bond is None:
            raise InstanceError(f"BoardItem 无 bond 态: {uid}")
        bonded = [self._refs[u].to_inst() for u in getattr(bond, "bonded", []) or []
                  if u in self._refs]
        base = getattr(bond, "bound_to", None)
        ref.attrs.update(bond_attrs(
            bonded_ingredients=bonded,
            bonded_base_item=(self._refs[base].to_inst() if base in self._refs else None),
            bound=bool(base),
            locked=bool(getattr(item, "locked", False)),
            fusing=bool(getattr(item, "fusing", False))))
        if getattr(item, "is_gem", False):
            ref.attrs.setdefault("socket", None)
        self._refs[uid] = ref
        return ref

    def get(self, uid: str) -> InstanceRef:
        ref = self._refs.get(uid)
        if ref is None:
            raise InstanceError(f"实例未登记: {uid}")
        return ref

    def chess_color(self, uid: str, identifier: str) -> InstanceRef:
        ref = self.get(uid)
        ref.attrs.update(piece_color_attrs(identifier))
        return ref

    # -- 环持久位
    def ring_pd(self, uid: str, pd: str | None, num_effects: int) -> InstanceRef:
        ref = self.get(uid)
        if pd is None:
            raise InstanceError(f"环 pd 缺失（未生成）: {uid}")
        ref.attrs.update(ring_attrs_from_pd(pd, num_effects))
        return ref

    # -- 宝石 socket
    def socket(self, host_uid: str, gem_uid: str, *,
               is_weapon: bool) -> tuple[InstanceRef, InstanceRef]:
        """宝石入槽（宿主 isWeapon 来自数据面：catalog/types → Weapon）。"""
        host = self.get(host_uid)
        gem = self.get(gem_uid)
        host.attrs["isWeapon"] = bool(is_weapon)
        host.attrs["getItem"] = host.to_inst()
        gem.attrs.update(gem_socket_attrs(host))
        return host, gem

    # -- 卡链
    def card_chain(self, deck_uid: str, card_uid: str,
                   chain_position: int) -> tuple[InstanceRef, InstanceRef]:
        deck = self.get(deck_uid)
        card = self.get(card_uid)
        card.attrs.update(card_attrs(deck, chain_position))
        return deck, card


def refs_from_board(items: Iterable[Any]) -> dict[str, InstanceRef]:
    """整盘 BoardItem 序列 → {uid: InstanceRef}（bond 引用在二次遍解析）。"""
    model = SimInstanceModel()
    items = list(items)
    for it in items:
        model.ref_of(it)
    for it in items:  # bond 引用二次装配（前向引用）
        model.ref_of(it)
    return model._refs
