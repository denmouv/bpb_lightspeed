"""sim.ablation —— 受控消融编辑面（S5.441 批 1）：本体/边元操作 + 行级删除。

设计稿 `825/设计-受控消融-v1.md`（用户 2026-09-20 批复口径）。本模块 =
**评估装置扩展**：只增加编辑面，不改战斗逻辑；**默认关闭**（无掩码时与常规
路径逐位一致）。冻结处置见 825/历史-交接/路线决策-202609.md §五·一（非 P0）。

════════════════════════════════════════════════════════════════════
元操作（两个平行原子操作 + 组合特例）
════════════════════════════════════════════════════════════════════
- **M_self(v)**（本体消融）：关闭 v 作为独立实体的效果通道（主动/周期驱动、
  三 pass 启动钩子、事件回调、装配期回调），保留占位与全部入/出边
  （`spec.affected` 槽位集不动、v 仍是受影响名单的命中实例）。
  实现 = 装置层**类交换**（`muted_class`，P1：动态子类遮蔽效果入口；pass
  方法以「宝石递归 only」版本复刻基类结构）；Chess Piece 走 acting 通道
  （见下「本体效果通道」段）。
- **M_edge(e)**（边消融）：切断一条 `(src_idx, dst_idx, kind)` 边（kind ∈
  primary/secondary/tertiary/lightning）——实现 = 引擎解析层**实例级过滤**
  （`SimSetup.exp_mask`，P2：`ItemBase` 受影响物查找按掩码过滤；None=零影响）。
  名字级 spec 手术做不到实例精度（同名多实例会连带），故不走 P1（S5.682 起
  spec.affected 本身即实例槽位集，但掩码仍是引擎解析层口径）。
  kind=`contains`（S5.564）：袋→内容物交付遍历按掩码跳过指定 dst
  （`families.BagFamilyItem._deliver_*`；结构面/计数照常）。
- **remove(v)**（引擎级删除）：行级剔除（含几何/占位），在装配前对 rows/
  sockets/pd 同步过滤——即 S5.396「−1 = 直接删行」臂。
- **组合**：`SideMask.full_delete(i, edges)` = `M_self(i)` + 关闭 i 的全部
  邻接边（图级完整删除；占位按 M_self 语义保留，几何层删除用 remove）。

索引口径（S5.464）：掩码序号对外 = **本次装置 rows（after remove）序**
（parse 问题 → 硬报错）；装配面按图内规范序重排（`complete_graph.
canonical_layout`，同图 ⇒ 同序）后掩码经**逆置换重映射**到组装序，对外
语义不变。`AblationSide.index_map[k]` = 组装序 k → **原始 rows 序**；
`meta.perm_assembly_to_rows[k]` = 组装序 k → rows（after remove）序。

════════════════════════════════════════════════════════════════════
默认路径零影响
════════════════════════════════════════════════════════════════════
- `run_arm(..., exp_mode=False)` 且无掩码/无 remove → 与 `duel_batch.sim_pair`
  同链同参（逐位一致；测试 `test_s5441_ablation.py::test_default_path_*`）。
- `SimSetup.exp_mask=None` → 引擎 `_instantiate` 不写掩码属性、查找过滤
  恒 False（仅一次 `getattr` 短路）。
- charge 面（S5.454 duel-2 默认开启）：`build_side`/`run_arm` 默认装
  charge 反查表（`combat_prepare._attach_charge_specs`，对齐主链 M6；p base=0 /
  o base=1<<20）——含 charge 物锚的臂读数口径与 duel-2 一致；显式
  `charge=False` 仅用于对拍/历史复现。
- 卡链键 + 对手侧背包类物品先序（S5.454 duel-3 默认开启）：`build_side`/`run_arm`
  默认装卡链实例键（`combat_prepare._attach_card_chain_specs`）且 **o 侧**装配
  前背包类物品先序（`board_parse.bag_first_order` = Game.gd:2792/2844）——臂读数
  口径与 duel-3 一致；显式 `card=False`/`bag_first=False` 仅用于对拍/
  历史复现。掩码/`index_map` 对外下标口径不变（仍=去除 remove 后的
  rows 序；背包类物品序重排由内部索引重映射吸收）。
- 掩码/remove 非空必须 `exp_mode=True` 显式开启（否则 `AblationError`）。

════════════════════════════════════════════════════════════════════
本体效果通道（侦察结论；粗粒度实施）
════════════════════════════════════════════════════════════════════
C1 冷却驱动（trigger → do_cooldown_effect；Weapon 攻击/周期物品）
C2 三 pass 启动钩子（prepare/pre_combat_start/combat_start/post_combat_start
   及各族直接覆写的 pass 方法体）
C3 事件响应回调（on_dealt_damage/on_item_activated/on_state_changed/…；订阅
   点主要是 C2）
C4 装配期回调（on_affected_item_added，SimEngine._bind_affected_hooks）
C5 数据面（spec 数值/名字/类型/星格激活计数/受影响名单）
C6 结构面（placements 占位/背包类物品容器/chess 几何/charge 映射）

`muted_class` 按类自动选路（两通道，缓存）：

- **粗粒度通道**（默认）= 关闭 C1–C4；保留 C5/C6。边效果与本体效果的分割：
out-edge「源作用于目标」由源本体代码执行（M_self 后**空传**——结构保留、
效果不执行）；in-edge「目标被他人看见/计数/施加状态」保留（他人仍按名解析
到 v，v 数据面可被读写）。语义完备性由此实测锚定（见报告 §一）。
- **acting 通道**（`ChessPiece` 子类，S5.503 用户裁决）：棋子「移动正常，
  但不触发本棋子吃/被吃效果」——**动作与结构桩照常**：`prepare` 原实现体
  （move_cells 重算）、`on_piece_moved`/`on_piece_captured`/`on_eliminated_by`
  （清格/移格/被吃标记）、`get_move_cells`/`get_capture_cells`（棋盘照常选靶）；
  **只关效果入口**：`do_capturing_effect`/`do_eliminated_effect`/
  `do_cooldown_effect` + 93 钩子（含 `on_prepare` 的棋盘监听连接、
  `on_any_piece_captured`）。meta `mute_mode="structural_acting"` 逐件登记。

已知遮蔽面（透明登记，meta `shadowed_pass_overrides`）：被粗粒度 mute 的类若
直接覆写 pass 方法（Food.prepare 加速 / RangerCollar.prepare 耐力因子 /
Lamp.prepare 动态类型 / Dagger.prepare 连接 …），其方法体被「宝石递归 only」
版本取代——C1–C4 效果与 pass 桩一并停摆；acting 通道保留原 pass 实现体，
故不登记为遮蔽。

用法（批 2 主入口）::

    from sim.ablation import SideMask, run_arm, geometric_edges
    edges = geometric_edges(placements)          # 实例级几何边（选靶用）
    m = SideMask().m_self(3).m_edge(0, 1, "primary")
    res = run_arm("self-3", p_rows, o_rows, seeds=range(8),
                  p_mask=m, exp_mode=True)
    res.rows   # 每 seed 一行（winner/duration/n_events/…）

CLI::

    python -m sim.ablation edges --rows rows.json
    python -m sim.ablation run --job job.json --out rows.jsonl [--meta meta.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field, replace
from typing import Any, Sequence

from .board_parse import (assemble, bag_first_order, geometry_problems,
                         parse_layout)
from .combat import MAX_EVENTS_DEFAULT, SimEngine, SimSetup
from .complete_graph import canonical_layout
from .inventory_hooks import max_stamina_of_placements
from .versioning import duel_version

SCHEMA_ROW = "bpb.ablation.fight.v1"
SCHEMA_JOB = "bpb.ablation.job.v1"
#: 实例级边掩码合法 kind（S5.564：+contains——袋→内容物交付面消费点 =
#: `families.BagFamilyItem` 交付遍历；其余四新类（embedded/card_chain/
#: charge_step）各自走专用断法，未登记（登记即无消费点 = 静默空刀）。
EDGE_KINDS = ("primary", "secondary", "tertiary", "lightning", "contains")
DEFAULT_HEALTH = 25.0


class AblationError(ValueError):
    """消融装置硬错（索引/掩码/护栏问题；不静默回落）。"""


# ---------------------------------------------------------------------------
# 掩码结构（序列化可复现）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SideMask:
    """一方盘面的消融掩码（实例级）。

    - ``self_off``：M_self 目标（placements 序号；本体效果通道 C1–C4 关闭）
    - ``edge_off``：M_edge 目标 {(src_idx, dst_idx, kind)}（src→dst 边关闭）
    """

    self_off: frozenset = frozenset()
    edge_off: frozenset = frozenset()

    def __post_init__(self) -> None:
        so = set()
        for i in self.self_off:
            iv = int(i)
            if iv < 0:
                raise AblationError(f"self_off 序号非法: {iv}")
            so.add(iv)
        eo = set()
        for edge in self.edge_off:
            try:
                src, dst, kind = edge
            except (TypeError, ValueError) as exc:
                raise AblationError(f"edge_off 元素非法: {edge!r}") from exc
            s, d = int(src), int(dst)
            if s < 0 or d < 0:
                raise AblationError(f"edge_off 序号非法: {edge!r}")
            if s == d:
                raise AblationError(f"edge_off 自环非法: {edge!r}")
            k = str(kind)
            if k not in EDGE_KINDS:
                raise AblationError(
                    f"edge_off kind 非法: {k!r}（合法 {EDGE_KINDS}）")
            eo.add((s, d, k))
        object.__setattr__(self, "self_off", frozenset(so))
        object.__setattr__(self, "edge_off", frozenset(eo))

    # ---------------------------------------------------------- 元操作
    def m_self(self, i: int) -> "SideMask":
        return replace(self, self_off=self.self_off | {int(i)})

    def m_edge(self, src: int, dst: int, kind: str) -> "SideMask":
        return replace(self, edge_off=self.edge_off | {(int(src), int(dst),
                                                        str(kind))})

    def m_edges(self, edges: Sequence[Sequence[Any]]) -> "SideMask":
        out = self
        for e in edges:
            out = out.m_edge(e[0], e[1], e[2])
        return out

    def full_delete(self, i: int, edges: Sequence[Sequence[Any]]) -> "SideMask":
        """图级完整删除 = M_self(i) + 关闭 i 的全部邻接边（src/dst 两侧）。"""
        iv = int(i)
        inc = [(int(e[0]), int(e[1]), str(e[2])) for e in edges
               if int(e[0]) == iv or int(e[1]) == iv]
        return replace(self, self_off=self.self_off | {iv},
                       edge_off=self.edge_off | set(inc))

    # ---------------------------------------------------------- 查询/序列化
    def is_empty(self) -> bool:
        return not self.self_off and not self.edge_off

    def edges_of(self, src: int) -> tuple:
        return tuple(sorted(e for e in self.edge_off if e[0] == int(src)))

    def blocks(self, src: int, dst: int, kind: str) -> bool:
        return (int(src), int(dst), str(kind)) in self.edge_off

    def to_dict(self) -> dict[str, Any]:
        return {
            "self_off": sorted(self.self_off),
            "edge_off": [list(e) for e in sorted(self.edge_off)],
        }

    @classmethod
    def from_dict(cls, doc: dict[str, Any] | None) -> "SideMask":
        if doc is None:
            return cls()
        if not isinstance(doc, dict):
            raise AblationError(f"掩码 doc 非 dict: {doc!r}")
        unknown = set(doc) - {"self_off", "edge_off"}
        if unknown:
            raise AblationError(f"掩码 doc 含未知键: {sorted(unknown)}")
        return cls(self_off=frozenset(doc.get("self_off") or ()),
                   edge_off=frozenset(tuple(e) for e in
                                      (doc.get("edge_off") or ())))

    def canonical(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=True,
                          separators=(",", ":"), sort_keys=True)


def mask_key(p_mask: SideMask | None, o_mask: SideMask | None) -> str | None:
    """两侧掩码的复现键（sha1 16 进制前 16 位；两侧皆 None → None）。"""
    if p_mask is None and o_mask is None:
        return None
    doc = {
        "p": (None if p_mask is None else p_mask.to_dict()),
        "o": (None if o_mask is None else o_mask.to_dict()),
    }
    payload = json.dumps(doc, ensure_ascii=True, separators=(",", ":"),
                         sort_keys=True)
    return hashlib.sha1(payload.encode("ascii")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# M_self：本体消融（类交换，P1）
# ---------------------------------------------------------------------------
# 效果回调集（sim 全体 ``def on_*`` 名称的并集；遮蔽未定义名无害）。
_MUTE_HOOKS = (
    "on_affected_item_added", "on_affected_item_removed",
    "on_after_effect_finished", "on_any_piece_captured",
    "on_armor_used_heat", "on_attack", "on_banana_activated",
    "on_battle_rage_ended", "on_battle_rage_started", "on_block_changed",
    "on_buff_changed", "on_buff_ended", "on_buff_timeout", "on_buffs_changed",
    "on_card_revealed", "on_character_attacked", "on_charge_entered_cell",
    "on_charge_left", "on_charge_received", "on_charge_timer_timeout",
    "on_combat_end", "on_combat_start", "on_damaged", "on_dealt_damage",
    "on_debuffed", "on_debuffs_changed", "on_dragon_attacked",
    "on_eliminated_by", "on_empower_changed", "on_fatigue_damage_changed",
    "on_fatigue_started", "on_gain_threshold", "on_heal_or_block_changed",
    "on_heat_changed", "on_hp_low", "on_invu_started", "on_item_activated",
    "on_item_activated1", "on_item_activated2", "on_item_attacks",
    "on_item_bought", "on_item_gave_block", "on_item_identified",
    "on_item_inside_activated", "on_item_inside_emitted_charge",
    "on_item_used_stamina", "on_lifesteal_timeout", "on_luck_changed",
    "on_lucky_changed", "on_mana_changed", "on_moon_armor_activated",
    "on_moon_shield_activated", "on_oppo_damaged", "on_opponent_attacked",
    "on_opponent_blind_changed", "on_opponent_buffs_changed",
    "on_opponent_cold_changed", "on_opponent_damaged",
    "on_opponent_debuffs_changed", "on_opponent_poison_changed",
    "on_overheal", "on_piece_captured", "on_piece_moved", "on_player_damaged",
    "on_post_combat_start", "on_potion_emptied", "on_potion_triggered",
    "on_pre_combat_start", "on_pre_deal_damage_early",
    "on_pre_deal_damage_late", "on_prepare", "on_regen_changed",
    "on_reincarnate", "on_reroll", "on_run_start", "on_screen_names",
    "on_shield_blocked", "on_shield_or_armor_activated", "on_shop_entered",
    "on_speed_timeout", "on_spikes_changed", "on_stamina_used",
    "on_state_changed", "on_stone_attacked", "on_stun",
    "on_switch_to_combat", "on_tick", "on_timeout",
    "on_trigger_item_activated", "on_trigger_potion", "on_use_threshold",
    "on_vampirism_changed", "on_weapon_attacked",
)

# 结构桩方法（acting 通道不遮蔽：清格/移格/标记被棋盘几何依赖）。
_STRUCTURAL_STUBS = ("on_piece_moved", "on_piece_captured", "on_eliminated_by")

# 卡族结构/动作钩子（card 通道不遮蔽：翻面状态/链推进/链位通知；S5.521）
_CARD_STRUCTURAL_HOOKS = ("on_prepare", "on_pre_combat_start",
                          "on_state_changed", "on_combat_end")

# socket 宝石模式效果入口（Gem.gd 模式 dispatch 子方法；S5.521 embedded 臂）
_GEM_MODE_ENTRIES = ("prepare_inventory", "prepare_weapon", "prepare_armor",
                     "combat_start_inventory", "combat_start_weapon",
                     "combat_start_armor", "combat_end_inventory",
                     "combat_end_weapon", "combat_end_armor")
# 宝石非钩子效果入口（信号处理器/冷却驱动；名字不在 on_* 钩子集内）
_GEM_EXTRA_ENTRIES = ("do_cooldown_effect", "pre_attack", "pre_take_damage",
                      "trigger", "repeat_combat_start")


def _noop(self, *args, **kwargs) -> None:
    return None


def _muted_prepare(self) -> None:
    """基类 prepare 的「宝石递归 only」版（去 on_prepare）。"""
    self.chance_rng.reset()
    self.damage_range_rng.reset()
    for gem in self.get_gems_no_null():
        gem.prepare()


def _muted_phase(self, phase: str) -> None:
    for gem in self.get_gems_no_null():
        getattr(gem, phase)()


def _muted_pre_combat_start(self) -> None:
    _muted_phase(self, "pre_combat_start")


def _muted_combat_start(self) -> None:
    _muted_phase(self, "combat_start")


def _muted_post_combat_start(self) -> None:
    _muted_phase(self, "post_combat_start")


def _muted_combat_end(self) -> None:
    """基类 combat_end 的收拾面（去 on_combat_end）。"""
    self.deactivate_cooldown()
    self.disconnect_combat()
    for gem in self.get_gems_no_null():
        gem.combat_end()


_MUTED_CLASS_CACHE: dict[type, type] = {}
_GEM_MUTED_CLASS_CACHE: dict[type, type] = {}
_CARD_MUTED_CLASS_CACHE: dict[type, type] = {}

_PASS_METHODS = ("prepare", "pre_combat_start", "combat_start",
                 "post_combat_start", "combat_end")


def shadowed_pass_overrides(cls: type, muted: type | None = None
                           ) -> tuple[str, ...]:
    """被 mute 遮蔽的 pass 方法覆写（透明登记；基类实现与结构桩不算）。

    `muted` 缺省 = `muted_class(cls)`；这些覆写的方法体（含效果与桩）在 mute
    后由「宝石递归 only」版本取代（acting 通道保留原实现 → 不登记）。
    """
    from .item import ItemBase
    muted = muted_class(cls) if muted is None else muted
    out = []
    for name in _PASS_METHODS:
        real = getattr(cls, name, None)
        if real is getattr(ItemBase, name, None):
            continue
        if getattr(muted, name, None) is real:
            continue            # mute 保留原实现（结构桩）
        out.append(name)
    return tuple(out)


def mute_mode(cls: type) -> str:
    """M_self 通道名（"coarse"/"structural_acting"；meta 透明登记用）。"""
    return "structural_acting" if _is_chess_piece(cls) else "coarse"


def gem_muted_class(cls: type) -> type:
    """socket 宝石「效果入口禁用」类交换（S5.521 embedded 臂）。

    保留：socket 归属（宿主子级/addToSocket 语义）、`gem_mode`、`get_gem_power`、
    `change_gem_power`、谓词面（can_block/can_modify_chance…）、三 pass 递归骨架
    （`prepare`/`combat_start`/`combat_end` 仍递归自身子宝石）；
    关闭：模式 dispatch 子方法（prepare/combat_start/combat_end × weapon/armor/
    inventory）+ 冷却驱动（do_cooldown_effect/trigger）+ 全部 `on_*` 钩子 +
    信号处理器（pre_attack/pre_take_damage）。

    语义 = 「宝石还在 socket 里，但不产效果」（结构照常、效果入口关）。
    """
    cached = _GEM_MUTED_CLASS_CACHE.get(cls)
    if cached is not None:
        return cached
    ns: dict[str, Any] = {name: _noop for name in _MUTE_HOOKS}
    ns.update({name: _noop for name in _GEM_MODE_ENTRIES})
    ns.update({name: _noop for name in _GEM_EXTRA_ENTRIES})
    ns["__doc__"] = (f"ExpGemMuted({cls.__name__})——受控消融 socket 宝石"
                      "效果入口关闭（结构/socket 归属保留）")
    muted = type(f"ExpGemMuted{cls.__name__}", (cls,), ns)
    _GEM_MUTED_CLASS_CACHE[cls] = muted
    return muted


def card_muted_class(cls: type) -> type:
    """卡牌「效果入口禁用」类交换（S5.521 card_chain 臂）。

    保留：链结构/动作面（`on_prepare` 翻面重置、`on_pre_combat_start` 停 cd、
    `on_state_changed` face_up 记账、`on_combat_end` 复位、`start_activation`/
    `trigger` 链推进、`get_next_card`/`notify_chain_position`/`can_affect`）；
    关闭：`do_reveal_effect`（卡效果唯一入口；其尾 `activate()` 随之不触发）
    + 全部 `on_*` 钩子（除上列结构钩子）。

    语义 = 「卡照常被翻开、链照常推进，但卡自己不产效果」（不断链）。
    """
    cached = _CARD_MUTED_CLASS_CACHE.get(cls)
    if cached is not None:
        return cached
    ns: dict[str, Any] = {name: _noop for name in _MUTE_HOOKS}
    for keep in _CARD_STRUCTURAL_HOOKS:
        ns.pop(keep, None)
    ns.update({"do_reveal_effect": _noop,
               "__doc__": (f"ExpCardMuted({cls.__name__})——受控消融卡牌"
                            "效果入口关闭（翻开行为/链推进保留）")})
    muted = type(f"ExpCardMuted{cls.__name__}", (cls,), ns)
    _CARD_MUTED_CLASS_CACHE[cls] = muted
    return muted


def _is_card_item(cls: type) -> bool:
    """Card 族判据（类侧；S5.521）。"""
    from .families import CardFamilyItem
    return issubclass(cls, CardFamilyItem)


def _is_gem_item(cls: type) -> bool:
    """Gem 族判据（类侧；S5.521）。"""
    from .families import GemFamilyItem
    return issubclass(cls, GemFamilyItem)


def _is_chess_piece(cls: type) -> bool:
    """Chess Piece 族判据（类侧；桩被棋盘逻辑依赖，走 acting 通道）。"""
    from .families import ChessPieceItem
    return issubclass(cls, ChessPieceItem)


def muted_class(cls: type) -> type:
    """M_self 类交换：cls → 效果通道关闭的静态子类（缓存；按类选通道）。"""
    cached = _MUTED_CLASS_CACHE.get(cls)
    if cached is not None:
        return cached
    if _is_chess_piece(cls):
        muted = _acting_muted_class(cls)
    else:
        muted = _coarse_muted_class(cls)
    _MUTED_CLASS_CACHE[cls] = muted
    return muted


def _coarse_muted_class(cls: type) -> type:
    """粗粒度通道（默认）：93 钩子 + 冷却驱动 + 5 个 pass 方法全遮蔽。"""
    ns: dict[str, Any] = {name: _noop for name in _MUTE_HOOKS}
    ns.update({
        "do_cooldown_effect": _noop,
        "trigger": _noop,
        "repeat_combat_start": _noop,
        "prepare": _muted_prepare,
        "pre_combat_start": _muted_pre_combat_start,
        "combat_start": _muted_combat_start,
        "post_combat_start": _muted_post_combat_start,
        "combat_end": _muted_combat_end,
        "__doc__": (f"ExpMuted({cls.__name__})——受控消融 M_self 类交换"
                    "（效果通道 C1-C4 关闭；宝石递归保留）"),
    })
    return type(f"ExpMuted{cls.__name__}", (cls,), ns)


def _acting_muted_class(cls: type) -> type:
    """acting 通道（`ChessPiece` 子类；S5.503 用户裁决）。

    - 保留结构桩（`_STRUCTURAL_STUBS` + 原 `prepare` 实现体：move_cells 重算 /
      清格/移格/被吃标记——棋盘几何一致性依赖）；
    - 保留动作入口（`get_move_cells`/`get_capture_cells` 原实现：棋子照常被
      棋盘选为吃子/移动主体，走子/吃子/被吃动作照常发生）；
    - 关效果入口：`do_capturing_effect`/`do_eliminated_effect`/`do_cooldown_effect`
      + 全部 hooks（含 `on_prepare` 的棋盘监听连接、`on_any_piece_captured`）。
    """
    ns: dict[str, Any] = {name: _noop for name in _MUTE_HOOKS}
    for stub in _STRUCTURAL_STUBS:
        ns.pop(stub, None)          # 结构桩保留（继承真实实现体）
    ns.update({
        "do_capturing_effect": _noop,
        "do_eliminated_effect": _noop,
        "do_cooldown_effect": _noop,
        "trigger": _noop,
        "repeat_combat_start": _noop,
        "pre_combat_start": _muted_pre_combat_start,
        "combat_start": _muted_combat_start,
        "post_combat_start": _muted_post_combat_start,
        "combat_end": _muted_combat_end,
        "__doc__": (f"ExpMuted({cls.__name__})——受控消融 M_self 类交换"
                    "（acting：结构桩与动作保留；效果入口关闭）"),
        # 注：prepare 不覆盖 → 原实现体（结构段）保留，其 on_prepare 调用
        # 命中 noop（效果入口）。
    })
    return type(f"ExpMuted{cls.__name__}", (cls,), ns)


# ---------------------------------------------------------------------------
# 实例级几何边（选靶用；与 IR 边同源但保实例）
# ---------------------------------------------------------------------------
def geometric_edges(placements: Sequence[Any], *, items: Sequence[Any] | None = None,
                    charge_base: int = 0) -> list[dict[str, Any]]:
    """placements → 实例级几何边表。

    主/次/三级星格：星主 i 的星格 ∩ 目标 j 的 occ（仅 bag 过滤，口径同
    `board_parse.affected_slots`：`canActivate` 不禁；逐格命中的实例，S5.682）；
    ``hit_cells``=命中星格数。lightning 边
    只在 ``items``（装配表，(cls, spec) 二元组或 spec）给定时产出——口径 =
    `desc_named["lightning_affects"]`（先由 `combat_prepare._attach_charge_specs`
    装配期写入，``charge_base`` 为其 id 基址）；不给 items 时行为不变
    （M5 duel/常规扫描路径未接 charge ⇒ 无 lightning 边）。
    """
    out: list[dict[str, Any]] = []
    for i, p in enumerate(placements):
        for kind, cells in (("primary", p.stars),
                            ("secondary", p.stars_secondary),
                            ("tertiary", p.stars_tertiary)):
            cell_set = set(cells)
            if not cell_set:
                continue
            for j, q in enumerate(placements):
                if j == i or q.is_bag:
                    continue
                hit = cell_set & set(q.occ)
                if hit:
                    out.append({"src": i, "dst": j, "kind": kind,
                                "src_name": p.identifier,
                                "dst_name": q.identifier,
                                "hit_cells": len(hit)})
    if items is not None:
        out.extend(_lightning_edges(placements, items, base=int(charge_base)))
    return out


def _spec_of(entry: Any) -> Any:
    """装配表条目（(cls, spec[, gem_specs]) 元组或 spec 本体）→ spec。"""
    return entry[1] if isinstance(entry, (tuple, list)) else entry


def _lightning_edges(placements: Sequence[Any], items: Sequence[Any],
                     *, base: int = 0) -> list[dict[str, Any]]:
    """lightning 边：attractor（tile 11 闪电格主人）→ 命中格上物品。

    ``desc_named["lightning_affects"]`` = ((charge_id, 占格数), …)；
    charge_id = base + 目标实例序（combat_prepare._attach_charge_specs 口径）。
    与 layout_ir 同源（S5.276 O2），但保实例序号。
    """
    out: list[dict[str, Any]] = []
    n = len(placements)
    for i, entry in enumerate(items):
        spec = _spec_of(entry)
        d = getattr(spec, "desc_named", None)
        aff = d.get("lightning_affects") if isinstance(d, dict) else None
        for cid, cnt in (aff or ()):
            j = int(cid) - int(base)
            if j == i or not (0 <= j < n):
                continue
            out.append({"src": i, "dst": j, "kind": "lightning",
                        "src_name": str(placements[i].identifier),
                        "dst_name": str(placements[j].identifier),
                        "hit_cells": int(cnt)})
    return out


def lightning_face(placements: Sequence[Any], items: Sequence[Any],
                   *, base: int = 0) -> dict[str, Any]:
    """charge 面选靶清单（发射器 / 闪电格主人 / lightning 边）。

    - ``emitters``：类常量 CHARGE_PATHS 非空（ElectricalCharge 发射器）；
    - ``attractors``：desc_named["lightning_affects"] 非空（tile 11 主人）；
    - ``edges``：lightning 边（attractor → 命中物）。
    全部按实例序（placements 序）升序。
    """
    emitters: list[int] = []
    attractors: list[int] = []
    for i, entry in enumerate(items):
        cls = entry[0] if isinstance(entry, (tuple, list)) else None
        spec = _spec_of(entry)
        if getattr(cls, "CHARGE_PATHS", None):
            emitters.append(i)
        d = getattr(spec, "desc_named", None)
        if isinstance(d, dict) and d.get("lightning_affects"):
            attractors.append(i)
    return {"emitters": emitters, "attractors": attractors,
            "edges": _lightning_edges(placements, items, base=base)}


# ---------------------------------------------------------------------------
# 装置：一方装配（含掩码/removal）
# ---------------------------------------------------------------------------
@dataclass
class AblationSide:
    """一方消融装配产物（SimSetup + 复现 meta）。"""

    setup: SimSetup
    placements: list
    mask: SideMask
    removed: tuple[int, ...]
    index_map: tuple[int, ...]
    meta: dict[str, Any] = field(default_factory=dict)


def build_side(rows: Sequence[Sequence[int]], *, r: int = 1,
               health: float | None = None,
               sockets: Sequence[Sequence[str] | None] | None = None,
               pd: Sequence[str | None] | None = None,
               mask: SideMask | None = None,
               remove: Sequence[int] = (),
               charge: bool = True, charge_base: int = 0,
               card: bool = True, bag_first: bool = False,
               ) -> AblationSide:
    """rows → 消融装配（parse 问题硬报错；几何问题记 meta 不阻断）。

    `remove` 序号=**原始 rows 序**；掩码序号=去除 remove 后的 rows 序（对外
    口径）。sockets/pd 若给，必须与原始 rows 逐项对齐（同 `duel_batch.
    _build_side` 口径），随 remove 同步过滤。

    序接线（S5.464）：装配面按**图内规范序**重排（同图 ⇒ 同序），掩码/
    sockets/pd 经同一 `perm` 重映射；`index_map`（组装序 → 原始 rows 序）
    对外口径不变。

    `card`（S5.454 duel-3 默认 True）：装卡链实例键
    （`combat_prepare._attach_card_chain_specs`）。
    `bag_first`（duel-3）：装配前背包类物品先序（`board_parse.bag_first_order` =
    Game.gd:2792/2844 对手侧 `ItemSort.sort_BagOrder`）——**只应对 o 侧
    （对手位）传 True**。排序的内部重排由索引重映射吸收：掩码/`index_map`
    对外口径不变（仍=去除 remove 后的 rows 序），sockets/pd 平行列表随
    排序同步重排。
    """
    raw_rows = [list(x) for x in rows]
    n_raw = len(raw_rows)
    removed = tuple(sorted({int(i) for i in remove}))
    for i in removed:
        if not 0 <= i < n_raw:
            raise AblationError(f"remove 序号越界: {i}（rows={n_raw}）")
    if sockets is not None and len(sockets) != n_raw:
        raise AblationError(
            f"sockets 长度 {len(sockets)} != rows {n_raw}（逐项对齐口径）")
    if pd is not None and len(pd) != n_raw:
        raise AblationError(
            f"pd 长度 {len(pd)} != rows {n_raw}（逐项对齐口径）")
    keep = [i for i in range(n_raw) if i not in set(removed)]
    rows_f = [raw_rows[i] for i in keep]
    sockets_f = None if sockets is None else [sockets[i] for i in keep]
    pd_f = None if pd is None else [pd[i] for i in keep]

    placements, problems = parse_layout(rows_f)
    if problems:
        raise AblationError(
            "parse 问题使索引语义漂移（消融面拒绝静默剔行）: %s"
            % "；".join(problems[:3]))
    mask = mask if mask is not None else SideMask()
    n = len(placements)
    for i in sorted(mask.self_off):
        if not 0 <= i < n:
            raise AblationError(f"self_off 序号越界: {i}（placements={n}）")
    for src, dst, kind in sorted(mask.edge_off):
        if not (0 <= src < n and 0 <= dst < n):
            raise AblationError(
                f"edge_off 序号越界: {(src, dst, kind)}（placements={n}）")
    perm = list(range(n))       # 组装序 → 本次装置 rows（after remove）序
    # S5.464 序接线：预洗牌物品序 = 图内规范序（同图 ⇒ 同序）
    cl = canonical_layout(rows_f, sockets=sockets_f, pd=pd_f)
    perm = list(cl.perm)
    placements = [placements[i] for i in perm]
    if bag_first:            # duel-3：对手侧背包类物品先序（重映射吸收内部重排）
        placements, bf = bag_first_order(placements)
        perm = [perm[i] for i in bf]
    # 掩码重映射（对外口径=rows（after remove）序 → 内部=组装序）
    inv = [0] * n
    for new_i, old_i in enumerate(perm):
        inv[old_i] = new_i
    if any(inv[i] != i for i in range(n)):
        mask = SideMask(
            self_off=frozenset(inv[i] for i in mask.self_off),
            edge_off=frozenset((inv[s], inv[d], k)
                               for s, d, k in mask.edge_off))
    if sockets_f is not None:
        sockets_f = [sockets_f[i] for i in perm]
    if pd_f is not None:
        pd_f = [pd_f[i] for i in perm]
    index_map = [keep[i] for i in perm]      # 组装序 → 原始 rows 序
    build = assemble(placements)
    items = build.items
    muted_names: list[dict[str, Any]] = []
    for i in sorted(mask.self_off):
        cls, spec = items[i]
        shadowed = shadowed_pass_overrides(cls)
        items[i] = (muted_class(cls), spec)
        muted_names.append({"index": i, "name": spec.name,
                            "class": cls.__name__,
                            "mute_mode": mute_mode(cls),
                            "shadowed_pass_overrides": list(shadowed)})
    if sockets_f is not None:
        from .combat_prepare import _attach_socket_specs
        items = _attach_socket_specs(items, [list(s or ()) for s in sockets_f])
    if pd_f is not None:
        from .combat_prepare import _attach_pd_specs
        _attach_pd_specs(items, placements, [str(p or "") for p in pd_f])
    n_emit = n_attr = 0
    if charge:
        from .combat_prepare import _attach_charge_specs
        _attach_charge_specs(items, placements, int(charge_base))
        face = lightning_face(placements, items, base=int(charge_base))
        n_emit, n_attr = len(face["emitters"]), len(face["attractors"])
    if card:
        from .combat_prepare import _attach_card_chain_specs
        _attach_card_chain_specs(items, placements, int(charge_base))
    geo = geometry_problems(placements)
    stamina = max_stamina_of_placements(placements)
    hp = DEFAULT_HEALTH if health is None else float(health)
    setup = SimSetup(items=items, placements=placements, stamina=stamina,
                     health=hp, round=int(r),
                     exp_mask=None if mask.is_empty() else mask)
    meta = {
        "n_rows_raw": n_raw,
        "removed": list(removed),
        "index_map": index_map,
        "n_placements": n,
        "problems": [],
        "geometry_problems": list(geo),
        "muted": muted_names,
        "self_off": sorted(mask.self_off),
        "edge_off": [list(e) for e in sorted(mask.edge_off)],
        "n_affected_star": int(build.meta["n_affected_star"]),
        "n_items": int(build.meta["n_items"]),
        "n_bag": int(build.meta["n_bag"]),
        "n_registered": int(build.meta["n_registered"]),
        "unregistered": list(build.meta["unregistered"]),
        "stamina": stamina,
        "health": hp,
        "round": int(r),
        "charge": bool(charge),
        "charge_base": int(charge_base),
        "card": bool(card),
        "bag_first": bool(bag_first),
        "perm_assembly_to_rows": list(perm),
        "n_charge_emitters": int(n_emit),
        "n_lightning_attractors": int(n_attr),
    }
    return AblationSide(setup=setup, placements=placements, mask=mask,
                        removed=removed, index_map=tuple(index_map), meta=meta)


# ---------------------------------------------------------------------------
# 装置：跑臂
# ---------------------------------------------------------------------------
@dataclass
class ArmResult:
    """一条手术臂 × seeds 的产物。"""

    arm: str
    exp_mode: bool
    mask_key: str | None
    rows: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def run_arm(arm: str, p_rows: Sequence[Sequence[int]],
            o_rows: Sequence[Sequence[int]], seeds: Sequence[int], *,
            r: int = 1, health: float | None = None,
            p_mask: SideMask | None = None, o_mask: SideMask | None = None,
            p_remove: Sequence[int] = (), o_remove: Sequence[int] = (),
            p_sockets: Sequence[Sequence[str] | None] | None = None,
            o_sockets: Sequence[Sequence[str] | None] | None = None,
            p_pd: Sequence[str | None] | None = None,
            o_pd: Sequence[str | None] | None = None,
            charge: bool = True,
            card: bool = True,
            bag_first: bool = True,
            below_master: bool = True,
            max_events: int = MAX_EVENTS_DEFAULT,
            exp_mode: bool = False,
            effect_off: Any = None,
            effect_counters: bool = False,
            collect_records: bool = False) -> ArmResult:
    """一条臂（双侧掩码/removal/效果断刀）× seeds → 逐场行。

    掩码或 remove 非空时须 ``exp_mode=True``（显式开启；默认关闭）。
    `effect_off`（S5.735 批 1B）：`effect_switch.EffectMask`——按「效果边（组）」
    断刀；非空同样须 ``exp_mode=True``，且**默认 None ⇒ 与基线逐位一致**。
    `effect_counters`（S5.735 批 2C 诊断）：只统计效果兑现次数、**不切断**，
    同样须 ``exp_mode=True``（默认关 ⇒ 零写入）。
    装配每臂一次、跨 seed 复用（同 `duel_batch.sim_pair` 纪律）。

    `card`/`bag_first`（S5.454 duel-3 默认开）：卡链实例键双侧装；背包类物品先序
    只作用于 **o 侧（对手位）**（p 侧=player 保序）。显式关闭仅用于对拍/
    历史复现。
    """
    p_mask = None if p_mask is None or p_mask.is_empty() else p_mask
    o_mask = None if o_mask is None or o_mask.is_empty() else o_mask
    if effect_off is not None and effect_off.is_empty():
        effect_off = None
    has_edit = (bool(p_remove) or bool(o_remove)
                or p_mask is not None or o_mask is not None
                or effect_off is not None)
    if (has_edit or effect_counters) and not exp_mode:
        raise AblationError(
            f"臂 {arm!r} 携带掩码/removal/效果断刀/效果计数 但 exp_mode=False——"
            "编辑面须显式开启（默认路径零影响纪律）")
    p_side = build_side(p_rows, r=r, health=health, sockets=p_sockets,
                        pd=p_pd, mask=p_mask, remove=p_remove,
                        charge=charge, charge_base=0, card=card)
    o_side = build_side(o_rows, r=r, health=health, sockets=o_sockets,
                        pd=o_pd, mask=o_mask, remove=o_remove,
                        charge=charge, charge_base=1 << 20, card=card,
                        bag_first=bag_first)
    key = mask_key(p_mask, o_mask) if has_edit else None
    if effect_off is not None:
        key = ((key + "|") if key else "") + "fx:" + effect_off.sha_key()
    eff_counts: dict[str, int] = {}
    engine = SimEngine(seed=0, below_master=below_master,
                       max_events=max_events)
    out = ArmResult(arm=str(arm), exp_mode=bool(exp_mode), mask_key=key)
    problems: list[str] = []
    from . import effect_switch as ES
    ES.reset_counters()                       # 先清计数（activate 内登记共激活违规）
    ES.activate_counters(bool(effect_counters))
    with ES.use(effect_off):
        for seed in seeds:
            engine.seed = int(seed)
            res = engine.run(p_side.setup, o_side.setup)
            trunc = 0 if (res.ctx is not None and res.ctx.fight_ended) else 1
            if trunc:
                problems.append(f"seed {seed}: max_events={max_events} 截断"
                                "（fight_ended=False——结果不可信，保行待审计）")
            row: dict[str, Any] = {
                "schema": SCHEMA_ROW,
                "arm": str(arm),
                "seed": int(seed),
                "exp_mode": bool(exp_mode),
                "mask_key": key,
                "winner": int(res.winner),
                "round_result": int(res.round_result),
                "duration": float(res.duration),
                "n_events": int(res.n_events),
                "player_hp": float(res.player_hp),
                "opponent_hp": float(res.opponent_hp),
                "trunc": int(trunc),
            }
            if collect_records:
                row["records"] = res.records
            out.rows.append(row)
        eff_counts = ES.counters()
    ES.activate_counters(False)              # 诊断模式复位（不泄漏到后续臂）
    out.meta = {
        "arm": str(arm),
        "exp_mode": bool(exp_mode),
        "has_edit": bool(has_edit),
        "mask_key": key,
        "effect_off": (None if effect_off is None else effect_off.to_dict()),
        "effect_counters": bool(effect_counters),
        "effect_applied": eff_counts,
        "p_mask": (None if p_mask is None else p_mask.to_dict()),
        "o_mask": (None if o_mask is None else o_mask.to_dict()),
        "n_seeds": len(list(seeds)),
        "problems": problems,
        "p": p_side.meta,
        "o": o_side.meta,
        "below_master": bool(below_master),
        "round": int(r),
        "health": (DEFAULT_HEALTH if health is None else float(health)),
    }
    out.meta["duel_version"] = duel_version()
    out.meta["card"] = bool(card)
    out.meta["bag_first"] = bool(bag_first)   # = o（对手）侧背包类物品先序
    return out


# ---------------------------------------------------------------------------
# CLI（job 驱动；默认关闭——非空掩码须 exp_mode）
# ---------------------------------------------------------------------------
def _side_doc(doc: dict[str, Any], which: str) -> dict[str, Any]:
    if not isinstance(doc, dict) or "rows" not in doc:
        raise AblationError(f"job.{which} 缺 rows")
    return doc


def _read_job(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    if not isinstance(job, dict):
        raise AblationError("job 非 dict")
    return job


def cmd_run(args: argparse.Namespace) -> int:
    job = _read_job(args.job)
    p_doc = _side_doc(job.get("p") or {}, "p")
    o_doc = _side_doc(job.get("o") or {}, "o")
    r = int(job.get("round", 1))
    health = job.get("health")
    seeds = [int(s) for s in (job.get("seeds") or [1])]
    arms = job.get("arms") or [{"name": "ctrl"}]
    rows_all: list[dict[str, Any]] = []
    metas: list[dict[str, Any]] = []
    for i, arm_doc in enumerate(arms):
        name = str(arm_doc.get("name") or f"arm{i}")
        exp_mode = bool(arm_doc.get("exp_mode", False))
        p_mask = SideMask.from_dict(arm_doc.get("p"))
        o_mask = SideMask.from_dict(arm_doc.get("o"))
        p_rem = list(arm_doc.get("p_remove") or ())
        o_rem = list(arm_doc.get("o_remove") or ())
        res = run_arm(
            name, p_doc["rows"], o_doc["rows"], seeds, r=r,
            health=(None if health is None else float(health)),
            p_mask=p_mask, o_mask=o_mask, p_remove=p_rem, o_remove=o_rem,
            p_sockets=p_doc.get("sockets"), o_sockets=o_doc.get("sockets"),
            p_pd=p_doc.get("pd"), o_pd=o_doc.get("pd"),
            exp_mode=exp_mode, collect_records=bool(args.records))
        rows_all.extend(res.rows)
        metas.append(res.meta)
    out_path = args.out
    with open(out_path, "w", encoding="utf-8") as fh:
        for row in rows_all:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    meta_path = args.meta or (out_path + ".meta.json")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump({"schema": SCHEMA_JOB, "job": job,
                   "n_rows": len(rows_all), "arms": metas}, fh,
                  ensure_ascii=False, indent=1)
    print(f"[ablation] rows={len(rows_all)} -> {out_path}"
          f"（meta -> {meta_path}）")
    return 0


def cmd_edges(args: argparse.Namespace) -> int:
    with open(args.rows, encoding="utf-8") as fh:
        doc = json.load(fh)
    rows = doc["rows"] if isinstance(doc, dict) else doc
    placements, problems = parse_layout([list(x) for x in rows])
    if problems:
        raise AblationError("parse 问题: %s" % "；".join(problems[:3]))
    build = assemble(placements)
    # affected*_slots = 命中**物品槽位**（装配序下标；S5.682 实例集口径）
    nodes = [{"i": i, "name": p.identifier, "gid": int(p.gid),
              "can_activate": bool(p.can_activate), "is_bag": bool(p.is_bag),
              "affected_slots": list(spec.affected or ()),
              "affected_secondary_slots": (
                  None if spec.affected_secondary is None
                  else list(spec.affected_secondary)),
              "affected_tertiary_slots": (
                  None if spec.affected_tertiary is None
                  else list(spec.affected_tertiary))}
             for i, (p, (cls, spec)) in enumerate(zip(placements,
                                                      build.items))]
    out = {"n": len(placements),
           "nodes": nodes,
           "geometric_edges": geometric_edges(placements)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m sim.ablation")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="跑臂（job JSON → 行 JSONL）")
    p_run.add_argument("--job", required=True)
    p_run.add_argument("--out", required=True)
    p_run.add_argument("--meta", default=None)
    p_run.add_argument("--records", action="store_true",
                       help="行内附事件记录（调试用）")
    p_run.set_defaults(fn=cmd_run)
    p_edge = sub.add_parser("edges", help="盘面节点/几何边清单（选靶用）")
    p_edge.add_argument("--rows", required=True, help="rows JSON（list 或 {rows}）")
    p_edge.set_defaults(fn=cmd_edges)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(list(argv) if argv is not None else None)
    return int(args.fn(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
