"""sim.effect_switch —— 效果边断刀面（S5.735 批 1B）。

受控消融的**第三种原子操作**：`M_effect(件, 开关组)`（效果边/开关组消融）。
与既有两原子并列（`825/设计-受控消融-v1.md`；`sim/ablation.py`）：

* `M_self`（本体消融）＝ 关闭整件物品的全部效果入口（类交换）；
* `M_edge`（几何边消融）＝ 切断一条几何关系（星格/包含/镶嵌/卡链）；
* **`M_effect`（本模块）＝ 关闭该件的**一条效果边（组）**——粒度是「开关组」，
  即 vanilla 里**同源同开关**的一段效果施放代码点（例：招财猫 `gold>40` 的
  全池加速是一个 `onPrepare` 循环 ⇒ 只能整组断，禁断出不可实现的中间态）。

为什么要这一层（`825/历史-交接/路线决策-202610.md` §五·十一 阶段 A）：几何边成立 ≠ 效果成立（天平/招财猫/
法师帽/披风/彩虹药水/Joker），断几何边读不出效果边的价值。阶段 A 的主指标仍是
断边测试的 ΔWR，所以必须能把「效果边（组）」本身断掉。

════════════════════════════════════════════════════════════════════
纪律（与 `sim.ablation` 同一范式）
════════════════════════════════════════════════════════════════════
1. **默认关闭**：`_ACTIVE is None` ⇒ :func:`off` 恒 False、:func:`note_applied`
   立即返回——默认路径**零语义变化**（逐位对拍见
   `sim/test_s5735_effect_switch.py::test_default_path_bitwise`）。
2. **显式开启**：唯一入口 = :func:`activate` / :func:`use`（语义＝实验模式）；
   带 effect mask 跑臂的装置要求 `exp_mode=True`（`ablation.run_arm` 硬拦）。
3. **整组开关**：掩码元素是 `(件名, 开关组)`，不是单条目标边；同组的全部目标边
   一起断。
4. **只断载荷、不断结构与节奏**：被断的点只跳过**载荷施放**（addSpeed /
   giveBlock / makeInvulnerable / 派发……），占位、冷却、事件钩子、激活链与
   其余效果**照常**；随机数消耗只在载荷自身随机时才随之改变（rng 面载荷
   天然不可与基线逐位对齐，逐条在 `load_class` 里登记）。
5. **禁填 0 冒充**：不可断的效果面（运行态分支/rng 面/无载荷原子）不注册开关组，
   在 `eval/mech/tables/effect_switch_map.*` 里带原因码（`relation=not_computable`）。
6. **绑定形态两条**（S5.831 `binding`，口径 `效果点机制口径 §二·二`）：
   `atom`＝载荷是**一次调用**（守卫否决调用）；`trigger`＝**触发级整体断**
   （该件的攻击动作**整体不发生**：不耗耐力、不出手、不产命中事件、不触发
   `onWeaponAttacked`/`on_dealt_damage`/`pre_deal_damage*` 一类派生回调）。
   后者只有攻击伤害一族（`<gid>.attack`）；该件**仍占格、仍可被强化/加速**
   （那些是别人的效果点）。**禁**两种错刀：①「只把结算伤害置零、保留出手与
   命中事件」（＝断不完整 ⇒ 系统性低估强度，S5.828 的错法，本卡已删除）；
   ②「min/max 伤害归零」（会翻 `canDamage`，连带把该件踢出磨刀石接收件集合，
   坑 `S5824-5`）。

════════════════════════════════════════════════════════════════════
开关组粒度（谁与谁必须同组）
════════════════════════════════════════════════════════════════════
* 一组 = **一个代码点**（一个 `if`/一条语句/一个 `for` 循环体）；
* 同一循环里逐目标施放的**同一条载荷** = 一组（招财猫的全池加速、法师帽按稀有度
  的三种载荷各自成组，因为 vanilla 是三条独立语句）；
* 一处「先扣资源再给载荷」的不可分链（披风：`useMana` 与 `makeInvulnerable`
  同一次激活）= 一组；
* 门量计算（`getCounterValue` 等）**不是效果边**，不注册开关组（登记在台账
  `relation=not_computable / reason=quantity_face`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Mapping, Sequence

SCHEMA_SWITCH = "bpb.sim.effect_switch.v1"
SCHEMA_MASK = "bpb.sim.effect_mask.v1"

#: 载荷类别（与 `eval/mech/tables/gate_payload.csv` 的 load_class 同词表 + 扩展）
LOAD_CLASSES = ("channel", "aux", "dispatch", "runtime_gated", "rng_face",
                "cost_face")

#: 几何在**这条效果边**里扮演什么角色（「几何≠效果」的机器可读判据）：
#: * `scope`——目标集=某几何关系（星格/包含/镶嵌）的命中集 ⇒ 断几何边≈断效果边；
#: * `gate_quantity`——几何只进**门量**（受影响物价和/件数/唯一名数），目标集另有
#:   来源 ⇒ 断单条几何边只改门量、不等于断效果边；
#: * `none`——几何完全不参与（全侧池/自身/对手/链前缀/运行态）。
GEOMETRY_ROLES = ("scope", "gate_quantity", "none")

#: 开关组的**载荷绑定形态**（该组被断时"刀落在哪"；S5.831 改口径）：
#: * `atom`——载荷原子（`atom_ids`）落在该组：断刀面＝原子级施放守卫
#:   （`guard()`/`targets()`，载荷施放调用不发出）；
#: * `trigger`——**触发级整体断**：载荷不是一次可跳过的调用，而是「该件的攻击
#:   动作」本身（耐力成本 → 命中掷骰 → 伤害结算 → 出手宣告）。断刀面＝一个
#:   判定（:func:`attack_cut`）统一抑制该动作的**全部**可观测产物，`atom_ids`
#:   为空（该族无原子面；禁为它臆造原子）。该件仍占格、仍可被强化/加速。
BINDINGS = ("atom", "trigger")


class EffectSwitchError(ValueError):
    """效果开关面误用（未注册组/未显式开启/副作用越界）。"""


@dataclass(frozen=True)
class SwitchGroup:
    """一个效果边（组）＝ 一个源码级抑制点。

    `name` = sim 运行时键（`spec.name`）；`gid` = 物品数据面 gid；
    `anchor_vanilla` / `anchor_sim` = 出处锚（vanilla 行号 + sim 行号，禁空）；
    `scope` = 作用域面（self / primary / secondary / tertiary / all_side /
    all_pool / opponent）；`load_class` = 载荷类别；`co_activated` = 物理上
    只能与之同开关的组（禁单断）；`binding` = 载荷绑定形态（见 :data:`BINDINGS`，
    `trigger` 族无原子面＝触发级整体断）。
    """

    gid: int
    name: str
    group: str
    label: str
    anchor_vanilla: str
    anchor_sim: str
    scope: str
    load_class: str
    co_activated: tuple[str, ...] = ()
    geometry_role: str = "none"
    atom_ids: tuple[str, ...] = ()
    notes: str = ""
    binding: str = "atom"

    def __post_init__(self) -> None:
        if self.geometry_role not in GEOMETRY_ROLES:
            raise EffectSwitchError(
                f"{self.gid}.{self.group}: geometry_role="
                f"{self.geometry_role!r} 不在 {GEOMETRY_ROLES}")
        if self.binding not in BINDINGS:
            raise EffectSwitchError(
                f"{self.gid}.{self.group}: binding={self.binding!r} "
                f"不在 {BINDINGS}")
        bad = [a for a in self.atom_ids if not str(a).startswith(
            f"{int(self.gid)}/")]
        if bad:
            raise EffectSwitchError(
                f"{self.gid}.{self.group}: atom_ids 须以 '{self.gid}/' 开头，"
                f"越界项 {bad}")
        if self.binding == "trigger" and self.atom_ids:
            raise EffectSwitchError(
                f"{self.gid}.{self.group}: binding=trigger 不得带 "
                f"atom_ids（载荷是「攻击动作」而非原子调用；禁臆造原子面）")

    @property
    def key(self) -> str:
        return f"{int(self.gid)}.{self.group}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "gid": int(self.gid), "name": self.name, "group": self.group,
            "label": self.label, "anchor_vanilla": self.anchor_vanilla,
            "anchor_sim": self.anchor_sim, "scope": self.scope,
            "load_class": self.load_class,
            "co_activated": list(self.co_activated),
            "geometry_role": self.geometry_role,
            "atom_ids": list(self.atom_ids),
            "binding": self.binding,
            "notes": self.notes,
        }


def _g(gid: int, name: str, group: str, label: str, vanilla: str, sim: str,
       scope: str, load_class: str, *, co: Sequence[str] = (),
       geometry_role: str = "none", atom_ids: Sequence[str] = (),
       notes: str = "", binding: str = "atom") -> SwitchGroup:
    if load_class not in LOAD_CLASSES:
        raise EffectSwitchError(f"{gid}.{group}: load_class={load_class!r} "
                                f"不在 {LOAD_CLASSES}")
    return SwitchGroup(int(gid), name, group, label, vanilla, sim, scope,
                       load_class, tuple(co), geometry_role,
                       tuple(atom_ids), notes, binding)


#: **开关组注册表**（(name, group) → 组）。逐条带 vanilla 行号 + sim 行号。
SWITCH_GROUPS: dict[tuple[str, str], SwitchGroup] = {}


def _register(*rows: SwitchGroup) -> None:
    for row in rows:
        key = (row.name, row.group)
        if key in SWITCH_GROUPS:
            raise EffectSwitchError(f"重复注册开关组 {key}")
        SWITCH_GROUPS[key] = row


# ---------------------------------------------------------------------------
# 六件门控件（S5.735 批 1B：招财猫 + 天平/法师帽/披风/彩虹药水/Joker 开关点清单）
# ---------------------------------------------------------------------------
_register(
    # —— 273 招财猫（Items/Exclusive/LuckyCat.gd:23-34）——
    _g(273, "Lucky Cat", "crit_res",
       "gold>gold1(20) ⇒ 角色抗暴击 +chance(15%)",
       "LuckyCat.gd:30-31", "sim/families.py:2614-2615(crit_res)",
       "self", "channel", geometry_role="gate_quantity",
       atom_ids=("273/LuckyCatItem/on_prepare/2",),
       notes="一条作用于**角色**的效果边（不是逐目标边）；门量=受影响物价和"
             "（受影响=6 主星格命中集∩canAffect 恒真 ⇒ **星格影响门量**）；"
             "**覆盖缺口已于 S5.771 闭合**（重扫后 Θ 产出 change_crit_resistance "
             "原子，前此只有数据面 + tier2 加速 2 个原子）"),
    _g(273, "Lucky Cat", "godly_speed",
       "gold>gold2(40) ⇒ 全池 Godly∧hasCooldown 逐件 +speed(0.15)",
       "LuckyCat.gd:32-34,86-87", "sim/families.py:2616-2622(godly_speed)",
       "all_side", "channel", geometry_role="gate_quantity",
       atom_ids=("273/LuckyCatItem/on_prepare/3",),
       notes="vanilla 一个 onPrepare 循环施放 ⇒ **整组开关**（不可逐件单断）；"
             "载荷作用域＝全侧 inventory.getItems()∩canAffect_global"
             "（几何不参与目标集，只经门量参与）"),
    # —— 376 天平（Items/Exclusive/Scale.gd）——
    _g(376, "Scale", "self_speed_min",
       "onPrepare 自身 +speed(0.02×min(c1,c2))（连续项，无门）",
       "Scale.gd:41-44", "sim/families.py:14711(self_speed_min)",
       "self", "aux", geometry_role="gate_quantity",
       atom_ids=("376/ScaleItem/on_prepare/2",),
       notes="聚合量=两侧价和最小值（连续项，非门）；几何只经两侧星格价和进来"),
    _g(376, "Scale", "balance_primary",
       "|c1−c2|≤gold(5) ⇒ 主星格逐件 +speed(0.30)",
       "Scale.gd:45-47", "sim/families.py:14712-14714(balance_primary)",
       "primary", "aux", co=("balance_secondary",), geometry_role="scope",
       atom_ids=("376/ScaleItem/on_prepare/3",),
       notes="目标集=主星格命中集（几何作目标选择器）；另受跨侧配平门 |c1−c2|≤5"),
    _g(376, "Scale", "balance_secondary",
       "|c1−c2|≤gold(5) ⇒ 副星格逐件 +speed(0.30)",
       "Scale.gd:45,48-49", "sim/families.py:14715-14716(balance_secondary)",
       "secondary", "aux", co=("balance_primary",), geometry_role="scope",
       atom_ids=("376/ScaleItem/on_prepare/4",),
       notes="同 balance_primary（同一配平门）"),
    _g(376, "Scale", "cd_branch",
       "冷却：mana<regen⇒+4 层 mana；regen<mana⇒+3 regen；相等⇒flip 二选一",
       "Scale.gd:51-63", "sim/families.py:14718-14729(cd_branch)",
       "self", "runtime_gated", geometry_role="none",
       atom_ids=("376/ScaleItem/do_cooldown_effect/5",
                 "376/ScaleItem/do_cooldown_effect/6",
                 "376/ScaleItem/do_cooldown_effect/7",
                 "376/ScaleItem/do_cooldown_effect/8"),
       notes="运行态资源比较门 + rng(flip)：断后仍 activate()（节奏面保留）"),
    # —— 341 法师帽（Items/Exclusive/MageHat.gd:16-24）——
    _g(341, "Mage Hat", "block_common",
       "onCombatStart 主星格 Common 数 ×block(10) ⇒ giveBlock",
       "MageHat.gd:16-20", "sim/families.py:11738-11739(block_common)",
       "primary", "channel", geometry_role="gate_quantity",
       atom_ids=("341/MageHatItem/on_combat_start/3",),
       notes="载荷落在自身（block）；几何只经**主星格 Common 件数**进来"),
    _g(341, "Mage Hat", "mana_rare",
       "副星格 Rare 数 ×mana(4) ⇒ giveMana",
       "MageHat.gd:17-21", "sim/families.py:11740-11741(mana_rare)",
       "secondary", "channel", geometry_role="gate_quantity",
       atom_ids=("341/MageHatItem/on_combat_start/4",),
       notes="载荷落在自身（层）；几何只经副星格 Rare 件数进来"),
    _g(341, "Mage Hat", "edf_epic",
       "三级星格 Epic 数 ×damreduction(10%) ⇒ 对手效果伤害乘区 -0.1/件",
       "MageHat.gd:18-24", "sim/families.py:11742-11744(edf_epic)",
       "tertiary", "aux", geometry_role="gate_quantity",
       atom_ids=("341/MageHatItem/on_combat_start/5",),
       notes="落在**对手**身上的乘区（方向面：out→opponent）；几何只经三级星格"
             "Epic 件数进来"),
    # —— 342 披风（Items/Exclusive/ShinyMantle.gd）——
    _g(342, "Shiny Mantle", "invu",
       "冷却：无敌 dur=dur_base(1)+dur_bonus(0.2)×gemDurFactor + 扣法力的不可分链",
       "ShinyMantle.gd:69,74-83", "sim/families.py:14608-14624(invu)",
       "self", "runtime_gated", geometry_role="none",
       atom_ids=("342/ShinyMantleItem/do_cooldown_effect/6",
                 "342/ShinyMantleItem/do_cooldown_effect/7"),
       notes="载荷=makeInvulnerable(+buffTimer)；扣 mana 与无敌同一次激活 ⇒ 同组；"
             "断后仍 activate()（节奏面保留）；时长档位由 gem 价和量化（库存面，"
             "非星格几何）"),
    _g(342, "Shiny Mantle", "blind_on_invu",
       "己方无敌开始 ⇒ 对手 +blind(3) 层致盲",
       "ShinyMantle.gd:95-96", "sim/families.py:14605-14606(blind_on_invu)",
       "opponent", "channel", geometry_role="none",
       atom_ids=("342/ShinyMantleItem/on_invu_started/4",),
       notes="事件回调载荷（onInvuStarted）；断 invu 会连带不触发，但**反向独立**"
             "（可单独断本组，无敌照常）"),
    # —— 245 Joker（Items/Exclusive/Joker.gd:32-54）——
    _g(245, "Joker", "rnd_buffs",
       "doRevealEffect ⇒ giveRandomBuffs(buffs=7)（类型随机）",
       "Joker.gd:32-33", "sim/families.py:12656(rnd_buffs)",
       "self", "rng_face", geometry_role="none",
       atom_ids=("245/JokerItem/do_reveal_effect/5",)),
    _g(245, "Joker", "crit_res_pairs",
       "doRevealEffect ⇒ pairs>0 时 gainCritResistStacks(pairs)",
       "Joker.gd:34-35", "sim/families.py:12657-12658(crit_res_pairs)",
       "self", "channel", geometry_role="gate_quantity",
       atom_ids=("245/JokerItem/do_reveal_effect/6",),
       notes="门量=pairs（链前缀同名牌计数，链面非星格几何）；"
             "**覆盖缺口已于 S5.771 闭合**（重扫后 Θ 产出 gain_crit_resist_stacks "
             "原子；前此 /5-/7 只登记 buffs/耐力/重放）"),
    _g(245, "Joker", "chain_stamina",
       "doRevealEffect ⇒ triplets>0 时全侧 changeStaminaFactor(-25×triplets)",
       "Joker.gd:37-40", "sim/families.py:12659-12662(chain_stamina)",
       "all_side", "aux", geometry_role="gate_quantity",
       atom_ids=("245/JokerItem/do_reveal_effect/7",),
       notes="乘区（耐力因子）⇒ aux，不进通道量；作用域=全侧；门量=triplets"),
    _g(245, "Joker", "quad_reveals",
       "doRevealEffect ⇒ quads>0 时随机重放 quads×cards(2) 次揭示（可递归）",
       "Joker.gd:42-54", "sim/families.py:12663-12673(quad_reveals)",
       "order", "dispatch", geometry_role="gate_quantity",
       atom_ids=("245/JokerItem/do_reveal_effect/8",),
       notes="派发面：重放其它卡的效果；目标随机 ⇒ 断后 rng 流亦变"),
    # —— 346 彩虹药水（Items/Exclusive/RainbowPotion.gd）——
    _g(346, "Rainbow Potion", "books_mana",
       "onCombatStart 副星格唯一 Book 名数 ×mana(1) ⇒ giveMana + 临时最大耐力",
       "RainbowPotion.gd:69-73", "sim/families.py:14837-14841(books_mana)",
       "secondary", "channel", geometry_role="gate_quantity",
       atom_ids=("346/RainbowPotionItem/on_combat_start/4",),
       notes="唯一名计数（isAffectingDistinct=secondary/tertiary）；"
             "giveMana 与临时耐力同块施放 ⇒ 同组"),
    _g(346, "Rainbow Potion", "staffs_buffs",
       "三级星格唯一 Staff 名数 ×buffs(7) ⇒ giveRandomBuffs（类型随机）",
       "RainbowPotion.gd:75-77", "sim/families.py:14842-14844(staffs_buffs)",
       "tertiary", "rng_face", geometry_role="gate_quantity",
       atom_ids=("346/RainbowPotionItem/on_combat_start/5",)),
    _g(346, "Rainbow Potion", "trigger_potions",
       "onTriggerPotion：己方药水池 shuffle → 唯一名取前 potions(2) 瓶逐瓶触发",
       "RainbowPotion.gd:31-60", "sim/families.py:14815-14830(trigger_potions)",
       "all_side", "dispatch", geometry_role="none",
       atom_ids=("346/RainbowPotionItem/on_trigger_potion/3",),
       notes="派发面：规模=min(唯一药水名数, potions)，作用域=药水池（非星格）；"
             "断后不 shuffle（rng 流亦变）"),
    # —— 10 磨刀石（Items/Whetstone.gd:8-11；S5.823 首例「单件效果点」接线）——
    _g(10, "Whetstone", "apply_start_of_battle",
       "onCombatStart 主星格命中∩canBeEmpowered 逐件 +bonusDamage(p1=1)",
       "Whetstone.gd:8-11", "sim/families.py:319-322(apply_start_of_battle)",
       "primary", "channel", geometry_role="scope",
       atom_ids=("10/WhetstoneItem/apply_start_of_battle/1",),
       notes="目标集=主星格命中集∩canBeEmpowered（几何作**目标选择器**）；"
             "断后仍 activate()（节奏面保留）、不消耗额外 rng（无 rng 面）；"
             "**同族 501 Whetstone2 / 502 Whetstone3 extends 同一段代码**——"
             "本组只按 NAME='Whetstone' 命中 gid 10，501/502 需各自注册"
             "（本卡不做，见 S5.823 报告「推广成本」）"),
)

# ---------------------------------------------------------------------------
# 攻击载荷族（S5.828）：`<gid>.attack` —— 武器**冷却出手**的伤害量
# ---------------------------------------------------------------------------
#: 攻击组族名＝点入口族名（点 `<gid>.attack#1` ↔ 组 `<gid>.attack`，同名同源）
GROUP_ATTACK = "attack"

#: 全族同源锚（vanilla）：出手路径（基类 `Weapon.gd`）+ 伤害结算（`Character.gd`）
ANCHOR_ATTACK_VANILLA = (
    "Items/Weapon.gd:11-13(doCooldownEffect) + Items/Weapon.gd:7-9"
    "(attack→dealDamage) + Core/Character.gd:536-537(takeDamage 伤害结算)")
#: 全族同源锚（sim）：触发级整体断的三处接线（耐力成本面 / 攻击构造面 /
#: 出手宣告面），行号随 `item.py` 现行实现（S5.831）
ANCHOR_ATTACK_SIM = (
    "sim/item.py:841(use_stamina 耐力成本面) + sim/item.py:1846"
    "(deal_damage 攻击构造面) + sim/item.py:1923(activate 出手宣告面)")


def _weapon_rows() -> tuple[Mapping[str, Any], ...]:
    """ItemData CSV 的武器行（`type` 含 `Weapon`）——**数据驱动，禁手抄**。

    唯一来源＝`data/catalogs/ItemData_e.csv`（权威 loader
    `layout.item_data_csv`，与 `sim/catalog.py` 同一份）；本模块不给任何
    手抄 gid/名字表（口径：磨刀石接收件判据程序化生成，不入手抄清单）。
    """
    from layout.item_data_csv import rows
    return tuple(r for r in rows() if "Weapon" in str(r.get("type") or ""))


def _can_damage_row(row: Mapping[str, Any]) -> bool:
    """CSV 判据 `minDam > 0 ∨ Tag.Lifesteal`。

    = sim `ItemBase.can_damage()`（`sim/item.py:470`）＝vanilla
    `Item.gd:5357`——**只读判据**，不参与任何断刀（断刀不碰这些参数）。
    """
    tags = {t.strip() for t in str(row.get("tags") or "").split(",")
            if t.strip()}
    return int(float(row.get("minDam") or 0)) > 0 or "Lifesteal" in tags


def attack_roster() -> tuple[dict[str, Any], ...]:
    """武器全清单（CSV 数据面直读；**禁手抄**）。

    每行：`gid` / `name`（＝运行时键）/ `can_damage`（`isWeapon ∧ canDamage`
    的可算形态）/ `min_dam` / `max_dam` / `accuracy` / `cd` / `type`。
    `can_damage=False` 的 2 件**结构上不吃 damage** ⇒ 不注册攻击组、点表记
    `n_a`（见 :data:`ATTACK_N_A`），不静默漏掉。
    """
    out: list[dict[str, Any]] = []
    for row in _weapon_rows():
        out.append({
            "gid": int(str(row.get("id"))),
            "name": str(row.get("name") or ""),
            "type": str(row.get("type") or ""),
            "can_damage": _can_damage_row(row),
            "min_dam": int(float(row.get("minDam") or 0)),
            "max_dam": int(float(row.get("maxDam") or 0)),
            "accuracy": float(row.get("accuracy") or 0),
            "cd": str(row.get("cd") or ""),
        })
    return tuple(out)


#: `n_a`（无伤害武器）：结构上不吃 damage ⇒ 无攻击载荷可断
ATTACK_N_A: tuple[tuple[int, str], ...] = tuple(
    (r["gid"], r["name"]) for r in attack_roster() if not r["can_damage"])

#: 攻击组固定备注（逐组同文：断刀语义 + 耦合声明 + 谓词面）
ATTACK_NOTE = (
    "**触发级整体断**（S5.831；L1 效果点机制口径 §二·二）：本件本次攻击**整体不发生**——"
    "不耗耐力、不出手、不掷命中/暴击、不消耗随机数、不产 DealDamage/"
    "MissedAttack/Activation 事件、不触发 `onWeaponAttacked`/`on_dealt_damage`/"
    "`pre_deal_damage*`/尖刺/吸血等派生回调。**耦合（如实登记，不是缺陷）**："
    "①共享耐力让渡给其它武器；②该件同一代码块里的**同体其他效果点**（毒/弹药/状态/"
    "自伤等，属别的点）照常发生——本刀只断「攻击动作」，不是断整件（`M_self` 才是）。"
    "该件仍占格、仍可被强化/加速（那些是别人的效果点）。"
    "零参数面（不碰 minDam/maxDam/cd/staminaCost/block）⇒ 6 谓词零翻转。")


def _register_attack_groups() -> None:
    """按 CSV 逐件注册 `<gid>.attack`（`load_class=channel` /
    `geometry_role=none` / `binding=trigger` / `atom_ids=()`）。"""
    for row in attack_roster():
        if not row["can_damage"]:
            continue
        label = ("冷却出手 ⇒ 触发级整体断（不耗耐力/不出手/不产命中事件；"
                 "min %d / max %d / acc %s%%；含磨刀石等 bonus damage）"
                 % (row["min_dam"], row["max_dam"],
                    ("%g" % row["accuracy"])))
        _register(_g(row["gid"], row["name"], GROUP_ATTACK, label,
                     ANCHOR_ATTACK_VANILLA, ANCHOR_ATTACK_SIM,
                     "opponent", "channel", geometry_role="none",
                     binding="trigger", notes=ATTACK_NOTE))


_register_attack_groups()

#: 反向索引：gid → 该件的开关组（有序）
BY_GID: dict[int, tuple[SwitchGroup, ...]] = {}
for _row in SWITCH_GROUPS.values():
    BY_GID.setdefault(_row.gid, ())
    BY_GID[_row.gid] = tuple(sorted(BY_GID[_row.gid] + (_row,),
                                    key=lambda r: r.key))


def groups_of_gid(gid: int) -> tuple[SwitchGroup, ...]:
    """该件的全部开关组（未注册 ⇒ 空元组，不静默造组）。"""
    return BY_GID.get(int(gid), ())


def group_of(gid: int, group: str) -> SwitchGroup:
    """按 (gid, group) 取注册行；未注册即硬报错（禁静默空刀）。"""
    for row in groups_of_gid(gid):
        if row.group == group:
            return row
    raise EffectSwitchError(f"未注册的开关组 gid={gid} group={group!r}"
                            f"（已注册 {[r.group for r in groups_of_gid(gid)]}）")


# ---------------------------------------------------------------------------
# 掩码面（件的哪一组、哪一侧被断）
# ---------------------------------------------------------------------------
SIDES: tuple[str, ...] = ("p", "o")
#: 侧键 → `Character.player_id`（SimEngine 口径：p=0 / o=1）
SIDE_PID: dict[str, int] = {"p": 0, "o": 1}


@dataclass(frozen=True)
class EffectMask:
    """效果断刀掩码：`(name, group, side)` 三元组集合（side ∈ p/o/both）。"""

    items: frozenset[tuple[str, str, str]] = frozenset()

    def __post_init__(self) -> None:
        for name, group, side in self.items:
            key = (str(name), str(group))
            if key not in SWITCH_GROUPS:
                raise EffectSwitchError(
                    f"掩码含未注册开关组 {key}（禁静默空刀；注册表见 "
                    f"SWITCH_GROUPS）")
            if side not in SIDES and side != "both":
                raise EffectSwitchError(f"侧键 {side!r} 非法（p/o/both）")

    # ---- 构造面（链式）--------------------------------------------------
    def cut(self, gid: int, group: str, side: str = "p") -> "EffectMask":
        row = group_of(gid, group)
        return EffectMask(self.items | {(row.name, group, side)})

    def cut_gid(self, gid: int, side: str = "p") -> "EffectMask":
        """整件的全部开关组（= 该件的效果面全断；与 M_self 区别：本体保留）。"""
        out = self
        for row in groups_of_gid(gid):
            out = EffectMask(out.items | {(row.name, row.group, side)})
        return out

    def merge(self, other: "EffectMask") -> "EffectMask":
        return EffectMask(self.items | other.items)

    # ---- 查询面 ---------------------------------------------------------
    def is_empty(self) -> bool:
        return not self.items

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(f"{SWITCH_GROUPS[(n, g)].gid}.{g}@{s}"
                            for n, g, s in self.items))

    def gids(self) -> tuple[int, ...]:
        return tuple(sorted({SWITCH_GROUPS[(n, g)].gid for n, g, _s
                             in self.items}))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_MASK,
            "items": [{"name": n, "group": g, "side": s,
                       "gid": SWITCH_GROUPS[(n, g)].gid}
                      for n, g, s in sorted(self.items)],
            "keys": list(self.keys()),
        }

    def sha_key(self) -> str:
        return "|".join(self.keys())


EMPTY_MASK = EffectMask()


# ---------------------------------------------------------------------------
# 激活面（默认关闭；唯一开启入口）
# ---------------------------------------------------------------------------
#: 当前激活的掩码（None = 默认路径：`off()` 恒 False、零写入）
_ACTIVE: EffectMask | None = None
#: **诊断模式**：只计数不切断（`off()` 恒 False）——用于测「效果兑现率」，
#: 默认关闭；与掩码互不干扰。
_COUNT_ONLY: bool = False
#: 效果点命中计数（**只在实验模式下写**；默认路径零写入）
APPLIED: dict[tuple[str, str, str], int] = {}
#: **未注册同族子类**的命中计数（S5.823）：代码点被 `extends` 共用时（磨刀石族
#: `Whetstone2Item`/`Whetstone3Item` 继承 `WhetstoneItem.apply_start_of_battle`），
#: 未注册的名字也会走到 `targets()`/`guard()`。这里**单独记账**——既不污染已注册
#: 组的命中键（`counters()` 按 `(name, group)` 回查注册表，未注册名字无键可查），
#: 也不静默丢（可见、可断言；装置层可据此判「这刀断的是哪件」）。
APPLIED_UNREGISTERED: dict[tuple[str, str, str], int] = {}
#: 未闭合组告警（同组共激活的组被拆断 ⇒ 记一次，供装置层报红）
CO_ACTIVATION_VIOLATIONS: list[dict[str, Any]] = []


def require_exp_mode(exp_mode: bool, *, what: str = "effect mask") -> None:
    """带 effect mask 跑臂必须显式 `exp_mode=True`（默认路径零影响纪律）。"""
    if not exp_mode:
        raise EffectSwitchError(
            f"{what} 需显式开启 exp_mode=True（受控消融实验模式；默认关闭）")


def _check_co_activation(mask: EffectMask) -> None:
    """共激活组完整性：一组被断而 `co_activated` 组未断 ⇒ 登记（不静默）。"""
    for name, group, side in sorted(mask.items):
        row = SWITCH_GROUPS[(name, group)]
        for other in row.co_activated:
            okey = (name, other, side)
            if okey not in mask.items:
                CO_ACTIVATION_VIOLATIONS.append({
                    "item": name, "group": group, "missing": other,
                    "side": side,
                    "why": "同门同刻施放（co_activated）⇒ 拆断会造出不可实现的"
                           "中间态；本卡只登记不拦（装置层按需整组断）",
                })


def activate(mask: EffectMask) -> None:
    """开启效果断刀面（唯一入口；幂等替换）。空掩码 ⇒ 等于关闭。"""
    global _ACTIVE
    if not isinstance(mask, EffectMask):
        raise EffectSwitchError("activate() 只接受 EffectMask")
    if mask.is_empty():
        _ACTIVE = None
        return
    _check_co_activation(mask)
    _ACTIVE = mask


def deactivate() -> None:
    """关掉断刀面（**不动**诊断计数开关；后者由 `activate_counters` 管）。"""
    global _ACTIVE
    _ACTIVE = None


def activate_counters(on: bool = True) -> None:
    """诊断模式：只统计效果兑现次数，**不切断任何效果**（默认关）。"""
    global _COUNT_ONLY
    _COUNT_ONLY = bool(on)


def active_mask() -> EffectMask | None:
    return _ACTIVE


def reset_counters() -> None:
    APPLIED.clear()
    APPLIED_UNREGISTERED.clear()
    CO_ACTIVATION_VIOLATIONS.clear()


def counters() -> dict[str, int]:
    """命中计数快照（键 = `gid.group@side`；只含**已注册**组）。"""
    return {f"{SWITCH_GROUPS[(n, g)].gid}.{g}@{s}": int(v)
            for (n, g, s), v in sorted(APPLIED.items())}


def counters_unregistered() -> dict[str, int]:
    """未注册同族子类的命中快照（键 = `name.group@side`；不参与点级读数）。"""
    return {f"{n}.{g}@{s}": int(v)
            for (n, g, s), v in sorted(APPLIED_UNREGISTERED.items())}


class use:                                    # noqa: N801 —— 上下文管理器
    """`with effect_switch.use(mask):` —— 激活/复原（嵌套安全）。"""

    def __init__(self, mask: EffectMask | None) -> None:
        self._mask = mask
        self._prev: EffectMask | None = None

    def __enter__(self) -> "EffectMask | None":
        global _ACTIVE
        self._prev = _ACTIVE
        if self._mask is not None:
            activate(self._mask)
        else:
            deactivate()
        return _ACTIVE

    def __exit__(self, *exc: Any) -> None:
        global _ACTIVE
        _ACTIVE = self._prev


# ---------------------------------------------------------------------------
# 消费点（物品代码内唯一的两个钩子）
# ---------------------------------------------------------------------------
def _side_of(item: Any) -> str:
    ch = getattr(item, "owner_character", None)
    pid = getattr(ch, "player_id", None)
    if pid is None:
        raise EffectSwitchError(
            f"{getattr(item, 'name', item)!r} 无 owner_character.player_id"
            "——效果断刀面需要分侧（p=0/o=1）")
    for side, want in SIDE_PID.items():
        if int(pid) == want:
            return side
    raise EffectSwitchError(f"未知 player_id={pid!r}")


def off(item: Any, group: str) -> bool:
    """该实例的这条效果边（组）是否被断。

    **默认路径**：`_ACTIVE is None` ⇒ 一次属性判断后返回 False（零写入）。
    """
    mask = _ACTIVE
    if mask is None:
        return False
    name = getattr(item, "name", None)
    if name is None:                       # pragma: no cover —— 物品必有 name
        return False
    side = _side_of(item)
    return ((name, group, side) in mask.items
            or (name, group, "both") in mask.items)


def note_applied(item: Any, group: str, n: int = 1) -> None:
    """登记「本效果边确实兑现了 n 次」（实验模式命中证据；默认路径零写入）。"""
    if _ACTIVE is None and not _COUNT_ONLY:
        return
    name = str(getattr(item, "name", ""))
    side = _side_of(item)
    key = (name, group, side)
    if (name, group) not in SWITCH_GROUPS:
        # 同族子类共用代码点但**未注册**（`Whetstone2Item`/`Whetstone3Item`
        # extends `WhetstoneItem`）：单独记账，不污染已注册组的键（S5.823）。
        APPLIED_UNREGISTERED[key] = APPLIED_UNREGISTERED.get(key, 0) + int(n)
        return
    APPLIED[key] = APPLIED.get(key, 0) + int(n)


def guard(item: Any, group: str, fn: Any, *args: Any, n: int = 1,
          **kwargs: Any) -> Any:
    """**施放守卫**（物品代码里的载荷点唯一的接线形态）。

    * 未被断 ⇒ `fn(*args)` 正常施放并计数（`n` = 本次兑现的目标数）；
    * 被断 ⇒ **不调用**、不计数、返回值 None（结构与节奏由调用方保持）。

    默认路径（无掩码/无诊断）⇒ `off()` 恒 False、`note_applied()` 零写入，
    行为与改前**逐位一致**（只多两次属性判断）。实参照常求值（vanilla 同序），
    故不会改变随机数消耗次序。
    """
    if off(item, group):
        return None
    note_applied(item, group, n)
    return fn(*args, **kwargs)


def targets(item: Any, group: str, items: Any) -> list:
    """**逐目标施放守卫**：未被断 ⇒ 返回目标列表（并计数 len）；被断 ⇒ 空列表。

    用于 `for x in ES.targets(self, "组", self.get_affected_items()): ...`——
    整组开关（同组全部目标一起断），且行数不变（不新增循环）。
    """
    seq = list(items)
    if off(item, group):
        return []
    note_applied(item, group, len(seq))
    return seq


def _group_in_active_mask(name: Any, group: str) -> bool:
    """该组是否出现在当前掩码里（任一侧）——决定要不要记诊断计数。"""
    mask = _ACTIVE
    if mask is None:
        return False
    return any(n == name and g == group for n, g, _s in mask.items)


def attack_cut(item: Any, group: str = GROUP_ATTACK) -> bool:
    """**攻击动作是否被断**（`binding=trigger` 族唯一判定；S5.831）。

    三处接线（`sim/item.py` 的 `use_stamina` 耐力成本面 / `deal_damage` 攻击
    构造面 / `activate` 出手宣告面）**只读这一个判定** ⇒「不耗耐力、不出手、
    不产命中事件、不触发派生回调」同进同退，不存在半刀态。

    * 未注册该组（非武器 / 无伤害武器 `n_a`）⇒ False（不误伤别的件）；
    * 默认路径（`_ACTIVE is None`）⇒ 一次属性读后 False（零写入）；
    * 分侧：按 `item.owner_character.player_id`（p=0/o=1）判定。

    断刀**不要求**与基线逐位一致（那不是断刀的判据，见 L1 效果点机制口径 §二·二）：
    - 随机数流会变（命中/暴击/伤害掷骰都不再发生）；
    - 盘面演化本来就该不同——那正是被测量的差别。
    """
    if _ACTIVE is None:
        return False
    name = getattr(item, "name", None)
    if (name, group) not in SWITCH_GROUPS:
        return False
    return off(item, group)


def attack_swing(item: Any, group: str = GROUP_ATTACK) -> bool:
    """**攻击动作门**（`ItemBase.deal_damage` 的唯一接线；S5.831）。

    True ⇒ 本次攻击**整体不发生**（调用方返回空结果：不掷骰、不发事件、不记
    派生回调）；False ⇒ 照常攻击，并按诊断口径登记命中计数（`counters()`）。

    计数面只在「该组出现在当前掩码」或 `activate_counters(True)` 时登记——
    避免无关掩码臂里混进攻击组计数（诊断面只该含被断/被监视的组）。
    """
    if attack_cut(item, group):
        return True
    name = getattr(item, "name", "")
    if _COUNT_ONLY or _group_in_active_mask(name, group):
        note_applied(item, group)
    return False


# ---------------------------------------------------------------------------
# 谓词消费面前置自检（S5.828；L1 `效果点机制口径 §二·三`）
# ---------------------------------------------------------------------------
#: 参数消费面 6 谓词（断刀/剂量注入**前**必须快照比对，翻转即硬报错）
PREDICATE_FACE: tuple[tuple[str, str], ...] = (
    ("can_damage", "Item.gd:5357 ← baseMinDamage>0 ∨ Tag.Lifesteal"),
    ("can_be_empowered", "Item.gd:3640 ← isWeapon() ∧ canDamage()"),
    ("can_use_stamina", "Item.gd:5360 ← baseStaminaCost>0"),
    ("has_cooldown", "Item.gd:3746 ← descriptor.cd != 0"),
    ("can_block", "Item.gd:3646 ← descriptor.block"),
    ("can_heal_or_lifesteal", "Item.gd:5363 ← hasParam(heal|lifesteal)"),
)


def predicate_snapshot(items: Iterable[Any]) -> list[dict[str, Any]]:
    """6 谓词快照（**逐实例按传入顺序编号**——同件多把武器也不串键）。"""
    out: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        ch = getattr(it, "owner_character", None)
        row: dict[str, Any] = {"idx": idx,
                               "name": str(getattr(it, "name", "")),
                               "player_id": getattr(ch, "player_id", None)}
        for attr, _src in PREDICATE_FACE:
            fn = getattr(it, attr, None)
            if fn is None:
                raise EffectSwitchError(
                    f"{row['name']}: 缺谓词 {attr}()（sim/item.py 与 Item.gd "
                    "不同锚 ⇒ 前置自检不可用，禁跳过）")
            row[attr] = bool(fn())
        out.append(row)
    return out


def assert_no_predicate_flip(before: Sequence[Mapping[str, Any]],
                            after: Sequence[Mapping[str, Any]], *,
                            allow: Sequence[tuple[int, str]] = ()) -> None:
    """断刀/注入前后比对；**任何翻转即硬报错**（不是警告）。

    `allow`＝显式登记的「谓词级联臂」（L1 效果点机制口径 §二·三 R3：必须跨翻转点时才允许，
    逐条登记 `(idx, 谓词)`），未登记项一律报错。
    """
    allow_set = {(int(i), str(a)) for i, a in allow}
    if len(before) != len(after):
        raise EffectSwitchError(
            f"谓词快照长度变化 {len(before)} → {len(after)}（盘面实例集被改动，"
            "前置自检不成立）")
    flips: list[str] = []
    for b, a in zip(before, after):
        for attr, _src in PREDICATE_FACE:
            if attr not in b or attr not in a:
                raise EffectSwitchError(f"快照缺字段 {attr}（禁跳过比对）")
            if bool(b[attr]) != bool(a[attr]):
                if (int(b["idx"]), attr) in allow_set:
                    continue
                flips.append(f"{b['name']}@{b.get('player_id')}.{attr}: "
                             f"{bool(b[attr])} → {bool(a[attr])}")
    if flips:
        raise EffectSwitchError(
            "谓词翻转（断刀/注入非法，L1 效果点机制口径 §二·三）："
            + "；".join(sorted(flips)))


class predicate_watch:                     # noqa: N801 —— 上下文管理器
    """`with ES.predicate_watch(items) as w:` —— 退出时硬报错（谓词翻转）。

    **断刀/剂量注入的标准前置**：进入时快照、退出时比对；`w.allow(...)` 用于
    显式登记「谓词级联臂」（R3，须配对照臂）。异常路径不比对（不掩盖原异常）。
    """

    def __init__(self, items: Iterable[Any],
                 allow: Sequence[tuple[int, str]] = ()) -> None:
        self._items = list(items)
        self._allow = list(allow)
        self._before: list[dict[str, Any]] = []

    def allow(self, idx: int, attr: str) -> None:
        """登记一个允许翻转的 (实例序号, 谓词)（谓词级联臂）。"""
        self._allow.append((int(idx), str(attr)))

    def __enter__(self) -> "predicate_watch":
        self._before = predicate_snapshot(self._items)
        return self

    def __exit__(self, *exc: Any) -> None:
        if exc and exc[0] is not None:
            return
        assert_no_predicate_flip(self._before, predicate_snapshot(self._items),
                                 allow=self._allow)


def registry_doc() -> dict[str, Any]:
    """注册表文档（台账/报告用；确定性排序）。"""
    return {
        "schema": SCHEMA_SWITCH,
        "n_groups": len(SWITCH_GROUPS),
        "n_gids": len(BY_GID),
        "gids": sorted(BY_GID),
        "groups": [SWITCH_GROUPS[k].to_dict() for k in sorted(SWITCH_GROUPS)],
    }


def iter_groups(*, gids: Iterable[int] | None = None) -> Iterator[SwitchGroup]:
    want = None if gids is None else {int(g) for g in gids}
    for key in sorted(SWITCH_GROUPS):
        row = SWITCH_GROUPS[key]
        if want is None or row.gid in want:
            yield row


__all__ = [
    "ANCHOR_ATTACK_SIM", "ANCHOR_ATTACK_VANILLA", "APPLIED",
    "APPLIED_UNREGISTERED", "ATTACK_N_A", "ATTACK_NOTE", "BINDINGS", "BY_GID",
    "CO_ACTIVATION_VIOLATIONS", "EMPTY_MASK", "EffectMask", "EffectSwitchError",
    "GEOMETRY_ROLES", "GROUP_ATTACK", "LOAD_CLASSES", "PREDICATE_FACE",
    "SCHEMA_MASK", "SCHEMA_SWITCH", "SIDES", "SIDE_PID", "SWITCH_GROUPS",
    "SwitchGroup", "activate", "activate_counters", "active_mask",
    "assert_no_predicate_flip", "attack_cut", "attack_roster", "attack_swing",
    "counters",
    "counters_unregistered", "deactivate", "group_of", "groups_of_gid", "guard",
    "iter_groups", "note_applied", "off", "predicate_snapshot",
    "predicate_watch", "registry_doc", "require_exp_mode", "reset_counters",
    "targets", "use",
]
