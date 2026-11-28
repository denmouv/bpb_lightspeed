"""sim.item —— Item 战斗面基类直译 + 冷却 DES 化核（S5.144 M1；Items/Item.gd）。

对照源码行号：Item.gd（6558 行）战斗相关段落：
  464-482 冷却/触发字段面（triggerTime/iterationCooldown/chanceRng/
    damageRangeRng/speedScale/bonusDam*/crit*/doubleActivation 等）
  3356-3412 prepare/preCombatStart/combatStart/postCombatStart（三 pass）
  3647-3733 getMinDamage/getMaxDamage/randDamage（empower/typed factor/
    bonusDamageFactor 链）
  3742-3758 getSpeed（speed() + stackSpeedMods，(1+s) 或 1/(1-s)，clamp 0.1-10）
  3805-3812 adjustCooldown（对手 below Master/Lobbies → ×randf_range(0.975,
    1.05)，其余 ×randf_range(0.95,1.05)）
  3814-3827 getAccuracy（base+bonus+character buffAccuracyMod）
  3867-3878 getChance 等（bonusChance mult/additive）
  3995-4030 critChancePercent/critTokens/critSeverity（BASE_CRIT_SEVERITY=2）
  4213-4224 useStamina（Insufficient → OutOfStamina 事件+metric）
  4407-4461 rollChance/trigger/doCooldownEffect/advanceCooldown* /_physics_process
  4686-4740 activate（同秒上限 3 / Activation 事件 / fightEnded 门）
  5324-5328 activateCooldown/deactivateCooldown
  5694-5707 connectForCombat/connectForCombat_signal/disconnectCombat
数值/字段面 = descriptor 直读（v0 ItemSpec 输入；ItemDescriptor.gd:25-67）。

DES 化说明（帧驱动 60Hz 积分 → 事件驱动，规划 §6.2 R3/E1）：
  _physics_process 的 `triggerTime -= delta*speed` 在 v0 由“到期事件注册 +
  速度/晕眩变化时重排（rearm_cd）”替代：fire 事件精确到期（trigger_time 归
  零误差 <1e-9），触发链与 while triggerTime<=0 连环语义（advanceCooldown*）
  原样保留。任何影响 getSpeed() 的状态变化（heat/cold stack、stun、速度类
  参数修改）必须经 ctx.speed_dirty(character) 重排——契约入 spec。
"""

# ruff: noqa: PLR0913, PLR2004, SIM108  （直译 Item.gd 签名/公式魔法数/if 结构，保源码对应）

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from layout.predicates import STACK_BITS as _STACK_BITS
from layout.predicates import _flags as _stack_flags

from .balanced import BalancedRange, BalancedRng
from .damage import DamageResult, DamageSource
from .effect_switch import attack_cut, attack_swing
from .events import EventType
from .gdmath import gd_int, gd_round

if TYPE_CHECKING:
    from .character import Character
    from .context import GameContext

BASE_CRIT_SEVERITY = 2.0


def _check_slots(values, field: str) -> list[int]:
    """受影响名单**槽位集**硬校验（S5.682）：只接受非负整数实例槽位。

    旧「名字集」口径已删（坑 S5679-1）——传入 str 等非整数值即硬报错，
    防「按名字声明 → 匹配为空」的静默错口径（工程原则 1/2）。
    """
    out: list[int] = []
    for v in values:
        if not isinstance(v, int) or isinstance(v, bool):
            raise TypeError(
                "ItemSpec.%s 只接受实例槽位（int；S5.682 起为实例集口径），"
                "得到 %r——名字集口径已删除" % (field, v))
        if v < 0:
            raise ValueError("ItemSpec.%s 槽位不得为负：%r" % (field, v))
        out.append(int(v))
    return out

# 武器主类型词（ItemDescriptor.gd:308-309 isWeapon = Item.Type.Weapon ∈
# types；ItemBook.gd:753-762 把 Melee/Ranged Weapon 拆成 Weapon+Melee/
# Ranged，CSV 主类型词原样保留三段式）。
_WEAPON_MAIN_TYPES = frozenset({"Weapon", "Melee Weapon", "Ranged Weapon"})

# Item.Priority（Item.gd:69-76）
PRIORITY_LOWEST = -10000
PRIORITY_LOW = -1000
PRIORITY_NORMAL = 0
PRIORITY_HIGH = 1000
PRIORITY_HIGHEST = 10000

# Item.StackChangeType（Item.gd:259-267）
ADDED_PLAYER = 0
ADDED_OPPONENT = 1
REMOVED_PLAYER = 2
REMOVED_OPPONENT = 3
USED_PLAYER = 4
USED_OPPONENT = 5


class ItemSpec:
    """v0 布局输入的最小物品数值面（descriptor 直读字段子集）。

    对照 ItemDescriptor.gd:25-67 与 Item 消费点：cd/minDam/maxDam/accuracy/
    chance/chance2/staminaCost/block/types。critChancePercent 初始 0
    （游戏中全部来自增益链，descriptor 无该字段）。extraCds/params 等 M2
    数据面（descriptor 表由 S5.146/ItemBook 提供）时再扩展。
    """

    __slots__ = ("name", "cd", "min_dam", "max_dam", "accuracy", "chance",
                 "chance2", "stamina_cost", "block", "types", "tags",
                 # M2 数据面（descriptor 全字段；默认值零变化，既有构造兼容）：
                 "item_types", "desc_params", "desc_named", "gain", "use",
                 "remove", "gain_bits", "use_bits", "remove_bits",
                 "affected", "star_activation", "can_activate",
                 # P1-2b 器物面（S5.152）：rarity（Lucky Cat Godly 判定）、
                 # crafted（配方产物集，crafting.is_crafted_item 精确面）、
                 # price（spec=descriptor price 列；Lucky Cat 受价值计数用）
                 # S5.200：empty_affected_cells（受影响格中背包类物品内空格数，Spear
                 # getNumEmptyAffectedCells 几何输入）
                 # S5.207：affected_secondary/tertiary（次级/三级受影响星几何
                 # 命中名单，board_parse.assemble 注入；None=无棋盘几何输入）
                 # + empty_affected_cells_secondary（次级星空格数）
                 # S5.203：face_direction（放置朝向 0=UP/1=RIGHT/2=DOWN/3=LEFT，
                 # Spin to Win 四向分派输入；rot/90，Item.gd:2037-2038）
                 "rarity", "crafted", "price", "empty_affected_cells",
                 "face_direction",
                 # S5.204：extra_cds（CSV cd 列逗号扩展=descriptor.extraCds，
                 # getBaseCooldownIndex 消费；Wisp 12,5 双 cd 面）
                 # S5.206：treasure（descriptor.randomUniquePool=CSV
                 # shop 列 "unique"；isTreasure 消费，Fedora canAffect）
                 "extra_cds", "treasure",
                 "affected_secondary", "affected_tertiary",
                 "empty_affected_cells_secondary")

    def __init__(self, name: str, cd: float = 0.0, min_dam: int = 0,
                 max_dam: int | None = None, accuracy: float = 100.0,
                 chance: float = 0.0, chance2: float = 0.0,
                 stamina_cost: float = 0.0, block: int = 0,
                 types: tuple[str, ...] = (), tags: tuple[str, ...] = (),
                 item_types: tuple[str, ...] = (), desc_params: tuple = (),
                 desc_named: dict | None = None, gain: tuple[str, ...] = (),
                 use: tuple[str, ...] = (), remove: tuple[str, ...] = (),
                 affected: tuple[int, ...] = (), star_activation: int = 0,
                 can_activate: bool = True, rarity: str = "",
                 crafted: bool = False, price: float = 0.0,
                 empty_affected_cells: int = 0, face_direction: int = 0,
                 extra_cds: tuple[float, ...] = (), treasure: bool = False,
                 affected_secondary: tuple[int, ...] | None = None,
                 affected_tertiary: tuple[int, ...] | None = None,
                 empty_affected_cells_secondary: int = 0,
                 ) -> None:
        self.name = name
        self.cd = float(cd)
        self.min_dam = min_dam
        self.max_dam = min_dam if max_dam is None else max_dam
        self.accuracy = accuracy
        self.chance = chance
        self.chance2 = chance2
        self.stamina_cost = stamina_cost
        self.block = block
        self.types = list(types)
        self.tags = list(tags)
        # M2 数据面：item_types=CSV type+extraTypes 原始词（族/类词限定判定用，
        # 与 types=damage flags 词分离）；desc_params/named=descriptor p1-p10
        # 位置/命名参数；gain/use/remove=Item.Stack 词（descriptor 消费面）；
        # affected=星格命中的**物品槽位**（装配序下标=character.items 构造序；
        # S5.682 实例集口径，旧名字集已删——坑 S5679-1）；
        # star_activation=星位激活计数输入（跨回合状态由整局面 M6 维护）。
        self.item_types = list(item_types)
        self.desc_params = tuple(desc_params)
        self.desc_named = dict(desc_named) if desc_named else {}
        self.gain = list(gain)
        self.use = list(use)
        self.remove = list(remove)
        # Stack 位掩码（Item.gd:5366-5383 gainedStacks 语义；ItemBook.gd:
        # 876-878 逐词 `flags += enu[flag]` = **加法**非或——泛词 Buff(254)/
        # Debuff(1792) 展开与进位（"Buff,Lucky"=256=Poison 位）必须原样复刻）。
        self.gain_bits = _stack_flags(",".join(self.gain), _STACK_BITS)
        self.use_bits = _stack_flags(",".join(self.use), _STACK_BITS)
        self.remove_bits = _stack_flags(",".join(self.remove), _STACK_BITS)
        self.affected = _check_slots(affected, "affected")
        self.star_activation = int(star_activation)
        self.can_activate = can_activate
        self.rarity = rarity
        self.crafted = crafted
        self.price = float(price)
        self.empty_affected_cells = int(empty_affected_cells)
        # None=无棋盘几何输入（棋盘未接线/单测直构）→ 次级/三级名单
        # 回退主名单（spec.affected）；空 list=几何即空（S5.207）
        self.affected_secondary = (
            None if affected_secondary is None
            else _check_slots(affected_secondary, "affected_secondary"))
        self.affected_tertiary = (
            None if affected_tertiary is None
            else _check_slots(affected_tertiary, "affected_tertiary"))
        self.empty_affected_cells_secondary = int(
            empty_affected_cells_secondary)
        self.face_direction = int(face_direction) % 4
        self.extra_cds = tuple(float(c) for c in extra_cds)
        self.treasure = bool(treasure)

    @classmethod
    def weapon(cls, name: str, cd: float, min_dam: int, max_dam: int,
               accuracy: float = 100.0, stamina_cost: float = 0.0,
               ranged: bool = False) -> ItemSpec:
        return cls(name, cd=cd, min_dam=min_dam, max_dam=max_dam,
                   accuracy=accuracy, stamina_cost=stamina_cost,
                   types=("Ranged",) if ranged else ("Melee",))


class ItemBase:
    """Item 基类（战斗面直译）。M1 范围=冷却驱动链+数值面+事件面；物品效果
    钩子（onCombatStart/onDealtDamage 等）=默认空，M2 物品族覆写。"""

    # ------------------------------------------------------------------ 字段面
    def __init__(self, ctx: GameContext, spec: ItemSpec,
                 owner_character: Character) -> None:
        self.ctx = ctx
        self.spec = spec
        self.name = spec.name
        self.owner_character = owner_character
        # 本侧**实例槽位**（S5.682）：= 本侧构造序 = `character.items` 下标；
        # 生产链（assemble → SimSetup.items → SimEngine._instantiate）与
        # placements 装配序同序（socket 宝石 instantiate 后即 pop，不占槽位；
        # `SimEngine._instantiate` 尾有同序自检）。受影响名单按本槽位匹配
        # （spec.affected = 槽位集合），取代旧的「按名字匹配本侧全部同名实例」。
        self._inst_index = len(owner_character.items)
        owner_character.items.append(self)
        # charge 归属面（S5.204 基类装载）：装配期 combat_prepare._attach_charge_specs
        # 写入 spec.desc_named；接收方（非 emitter）不经过 ChargeEmitterItem
        # 构造，而 charge 反查按 _charge_id 逐物比对（Inventory.getItemInCell
        # 语义）→ 必须在基类装载。
        self._charge_id = spec.desc_named.get("charge_id")
        self._charge_origin = spec.desc_named.get("charge_origin") or (0, 0)
        self._charge_cells = spec.desc_named.get("charge_cells") or {}
        # 朝向（Item.gd:404 faceDirection；S5.203 Spin to Win 四向分派输入）
        self.face_direction = int(getattr(spec, "face_direction", 0)) % 4

        # 每 Item 2 个 RNG（Item.gd:472-473）
        self.chance_rng = BalancedRng(ctx.rng)
        self.damage_range_rng = BalancedRange(ctx.rng)

        # 数值面（_ready 从 descriptor 装载）
        self.base_cooldown_override = spec.cd
        self.speed_scale = 0.0
        self.bonus_min_dam = 0.0
        self.bonus_max_dam = 0.0
        self.removable_dam = 0.0
        self.bonus_damage_factor = 1.0
        self.stamina_factor = 1.0
        self.crit_chance_percent = 0.0
        self.crit_tokens = 0
        self.crit_severity = BASE_CRIT_SEVERITY
        self.bonus_chance_percent_mult = 0.0
        self.bonus_chance_percent_additive1 = 0.0
        self.bonus_chance_percent_additive2 = 0.0
        self.bonus_accuracy = 0.0
        self.double_activation_chance = 0.0
        self.double_attack_effect_chance = 0.0
        self.buff_powers: dict[int, float] = {}
        self.buff_amplification_chances: dict[int, float] = {}
        for t in range(EventType.Block, EventType.Cold + 1):
            self.buff_powers[t] = 1.0
            self.buff_amplification_chances[t] = 0.0
        # 效果参数乘/加面（Item.gd:3910-3923 paramMult/paramAdd）
        self.param_mult: dict[str, float] = {}
        self.param_add: dict[str, float] = {}

        # 效果钩子标志（has_method 面：M2 物品覆写时置 True）
        self.has_pre_deal_damage_early_effect = False
        self.has_pre_deal_damage_late_effect = False
        self.has_dealt_damage_effect = False

        self.damage_source: DamageSource | None = None
        self._has_on_combat_start = False
        self._make_damage_source()

        # 冷却面（DES：fire 事件 + 分段流逝结算）
        self.trigger_time = 0.0
        self.iteration_cooldown = 0.0
        self.cd_active = False
        self._cd_handle: int | None = None
        self._cd_since = 0.0
        # S5.171：触发中重入标记（效果内 speed_dirty→rearm_cd 不得重排本物——
        # 否则与 _fire_trigger 收尾重复注册 → 同刻双发→热速正反馈指数级级联）
        self._firing = False

        # 激活节流（Item.gd:464-467 / 4681-4686：activationsThisFrame 绑
        # Util.time（物理帧常量）→ 帧号语义；S5.356 对 DES 事件钟对齐）
        self.last_activation_frame = -1
        self.activations_this_frame = 0
        # checkTriggerCount 帧面（Item.gd:4400-4409，Util.time 秒语义）
        self.last_trigger_time = -1e18
        self.triggers_this_frame = 0

        # 消耗/事件连接面
        self.consumed = False
        self._combat_connections: list[Any] = []  # connectForCombat_signal

        # B4 socket 面（S5.160）：socket 宝石实例（宿主子级——不入 all_items/
        # character.items，三 pass 由宿主 get_gems_no_null 递归驱动，Gem.gd
        # addToSocket reparent 语义等价）。平铺宝石（Inventory 模式）为装配表
        # 直接成员，不走本列表。
        self.socket_gems: list[ItemBase] = []

        # M5 对账备料：简单 metric 计数（非胜负面；扩展在 M5）
        # 类型：多数键为 int，`overheal` 可为 float（vanilla 缺口
        # `getMaxHealth()-curHealth` 是浮点 ⇒ 溢出量带小数；Character.gd:747-748）
        self.metrics: dict[str, float] = {
            "damage": 0, "heal": 0, "overheal": 0, "misses": 0,
            "activations": 0, "out_of_stamina": 0, "damage_blocked": 0,
        }
        # 动态类型面（Item.gd:420 dynamicTypes：type→来源物 instance_id 集；
        # hasType=descriptor.types ∨ dynamicTypes；Corrupted Armor/Sun Armor
        # 的 Holy↔Dark / Fire↔Holy 登记，S5.212）
        self.dynamic_types: dict[str, set[int]] = {}

    # ------------------------------------------------------------------ 定位
    def character(self) -> Character:
        return self.owner_character

    def opponent(self) -> Character:
        return self.owner_character.opponent

    def has_character(self) -> bool:
        return self.owner_character is not None

    def is_opponent_item(self) -> bool:
        return self.owner_character.player_id == 1

    def is_same_side(self, other: "ItemBase") -> bool:
        """同侧判据（受影响名单查询域用；S5.382）。

        vanilla 受影响查询域=getOwnOrPlayerInventory()（Item.gd:1104-1108/
        1178-1185）——sim 的能力边界=character 侧（两层容器/子 inventory
        细粒度由布局几何名单近似，见 spec）。"""
        return self.owner_character is other.owner_character

    def get_name(self) -> str:
        return self.name

    def is_bag(self) -> bool:
        """isBag（Item.gd:952-954）：默认 false；Bag 族覆写 true。"""
        return False

    def is_crafted(self) -> bool:
        """isCrafted（Item.gd:5720-5722：descriptor.isCraftedItem=
        originatingRecipes 非空）→ sim 数据面=crafting.is_crafted_item
        （_BY_FUSED 配方图产物集，S5.426；接线 catalog.py:62-69）。"""
        return self.spec.crafted

    def is_treasure(self) -> bool:
        """isTreasure（Item.gd:5723-5724）= descriptor.randomUniquePool
        （ItemBook.gd:900 shop 列 =="unique" 分支置位）→ sim=CSV shop
        列判据（Fedora canAffect / ShopOffer 宝藏槽共用）。"""
        return bool(self.spec.treasure)

    def is_neutral(self) -> bool:
        """isNeutral（ItemDescriptor.gd:160-161：isNeutral=classes==ItemBook.
        Neutral）。sim classes 面=ItemBook._ready shop 列解析（与
        shop.ShopCatalog._classes_of 同源；recipe/gate 派生位未建模）。"""
        from .shop import item_classes_bit
        return item_classes_bit(self.spec.name) == 127

    def gains_stack(self, stack_name: str) -> bool:
        """gainsStack（Item.gd:5366-5368：descriptor.gainedStacks & Stack[name]
        ），如 "Mana"（Scholar Bag canApplyEffect）。"""
        return bool(self.spec.gain_bits & _STACK_BITS[stack_name])

    def gains_buffs(self) -> bool:
        """gainsBuffs（Item.gd:5376-5378：gainedStacks & Stack.Buff=254）。"""
        return bool(self.spec.gain_bits & _STACK_BITS["Buff"])

    def inflicts_debuffs(self) -> bool:
        """inflictsDebuffs（Item.gd:5382-5383：gainedStacks & Stack.Debuff
        =1792）。"""
        return bool(self.spec.gain_bits & _STACK_BITS["Debuff"])

    def can_activate(self) -> bool:
        """canActivate（Item.gd:3643-3645）：descriptor.canActivate（CSV
        canActivate='no'=42 商店展示物不入棋盘；can_activate 数据面 catalog
        装载，默认 true）。"""
        return self.spec.can_activate

    def get_gems_no_null(self) -> list:
        """getGemsNoNull（Item.gd:3022-3024）：socket 宝石列表（B4/S5.160 接通
        ——prepare/preCombatStart/combatStart/postCombatStart/combatEnd 三 pass
        递归面已由本基类循环驱动）。无 socket 物品=空。"""
        return list(self.socket_gems)

    def is_gem(self) -> bool:
        """isGem（Item.gd:…/Gem.gd）：默认 False；Gem 族覆写 True。"""
        return False

    # ------------------------------------------------------------ 战斗三 pass
    def prepare(self) -> None:
        """Item.prepare（Item.gd:3345-3355：cacheAffectedItemsForCombat 几何面
        M4 输入侧处理；RNG reset + gem 递归 + onPrepare）。"""
        self.chance_rng.reset()
        self.damage_range_rng.reset()
        for gem in self.get_gems_no_null():
            gem.prepare()
        self.on_prepare()

    def on_prepare(self) -> None:
        pass

    def pre_combat_start(self) -> None:
        """preCombatStart（Item.gd:3359-3370）：有 cd → 首击=完整 cd 抖动。"""
        for gem in self.get_gems_no_null():
            gem.pre_combat_start()
        if self.has_cooldown():
            self.iteration_cooldown = self.adjust_cooldown()
            self.trigger_time = self.iteration_cooldown
            self.activate_cooldown()
        self.on_pre_combat_start()

    def on_pre_combat_start(self) -> None:
        pass

    def combat_start(self) -> None:
        """combatStart（Item.gd:3377-3388）：宝石递归 + onCombatStart（Start of
        battle 效果，M2 覆写；三 pass 分离保证全部 Start 先于后续交互）。"""
        for gem in self.get_gems_no_null():
            gem.combat_start()
        if self.has_start_of_battle():
            self.on_combat_start()

    def has_start_of_battle(self) -> bool:
        return self._has_on_combat_start

    def _make_damage_source(self) -> None:
        """基类默认无 damageSource（Weapon._ready 才建；Item.gd 中 damageSource
        仅 Weapon/攻击物品覆写）。有 spec.types 者自动建（M2 族直接覆写）。"""
        pass

    def on_combat_start(self) -> None:
        pass

    def post_combat_start(self) -> None:
        for gem in self.get_gems_no_null():
            gem.post_combat_start()
        self.on_post_combat_start()

    def on_post_combat_start(self) -> None:
        pass

    def repeat_combat_start(self) -> None:
        """repeatCombatStart（Item.gd:3400-3403）：onPreCombatStart →
        onCombatStart → onPostCombatStart 重放（Echoing Battlecry 消费；
        重放不重置 cd）。"""
        self.on_pre_combat_start()
        self.on_combat_start()
        self.on_post_combat_start()

    def combat_end(self) -> None:
        """Item.combatEnd（Item.gd:3415-3422）。"""
        self.deactivate_cooldown()
        self.disconnect_combat()
        for gem in self.get_gems_no_null():
            gem.combat_end()
        self.on_combat_end()

    def on_combat_end(self) -> None:
        pass

    # ------------------------------------------------------------ 数值面
    def get_base_min_damage(self) -> int:
        return self.spec.min_dam

    def get_base_max_damage(self) -> int:
        return self.spec.max_dam

    def can_be_empowered(self) -> bool:
        """canBeEmpowered（Item.gd:3640-3641）：isWeapon() and canDamage()。
        返回 bool（旧实现返回 spec.types 列表——取值等价但类型错位）。"""
        return self.is_weapon() and self.can_damage()

    def can_damage(self) -> bool:
        return self.get_base_min_damage() > 0 or self.has_tag("Lifesteal")

    def get_typed_damage_factor(self, dam_source: DamageSource) -> float:
        """getTypedDamageFactor（Item.gd:3649-3659）：1 + Σ character
        typedDamageFactors[type]。"""
        typed = 1.0
        for t in dam_source.types:
            typed += self.character().typed_damage_factors[t]
        return typed

    def get_min_damage(self, dam_source: DamageSource | None = None) -> int:
        """getMinDamage（Item.gd:3660-3676）。"""
        if dam_source is None:
            dam_source = self.damage_source
        min_dam = math.ceil(self.spec.min_dam + self.bonus_min_dam)
        if self.has_character():
            if self.can_be_empowered():
                min_dam = min_dam + self.character().get_buff_damage_mod()
            min_dam *= self.get_typed_damage_factor(dam_source)
        min_dam = gd_round(min_dam * self.bonus_damage_factor)
        return max(min_dam, 0)

    def get_max_damage(self, dam_source: DamageSource | None = None) -> int:
        """getMaxDamage（Item.gd:3677-3692）。"""
        if dam_source is None:
            dam_source = self.damage_source
        max_dam = math.ceil(self.spec.max_dam + self.bonus_max_dam)
        if self.has_character():
            if self.can_be_empowered():
                max_dam = max_dam + self.character().get_buff_damage_mod()
            max_dam *= self.get_typed_damage_factor(dam_source)
        max_dam = gd_round(max_dam * self.bonus_damage_factor)
        return max(max_dam, 0)

    def get_speed(self) -> float:
        """getSpeed（Item.gd:3726-3742）+ getStackSpeedMods（3742-3744）。"""
        if self.has_character():
            speed_ = self.speed() + self.get_stack_speed_mods()
            if speed_ >= 0:
                modified_speed = 1.0 + speed_
            else:
                modified_speed = 1.0 / (1.0 - speed_)
            return max(0.1, min(10.0, modified_speed))
        return 1.0

    def get_stack_speed_mods(self) -> float:
        return (self.character().get_heat() - self.character().get_cold()) * 0.02

    def speed(self) -> float:
        return self.speed_scale

    def has_cooldown(self) -> bool:
        return self.spec.cd != 0

    def get_base_cooldown(self) -> float:
        return self.base_cooldown_override

    def get_base_cooldown_index(self, index: int) -> float:
        """getBaseCooldownIndex（Item.gd:3758-3762）：index 0=descriptor.cd，
        ≥1=descriptor.extraCds[index-1]（CSV cd 列逗号扩展；Wisp 12,5）。"""
        if index == 0:
            return self.spec.cd
        if 0 < index <= len(self.spec.extra_cds):
            return self.spec.extra_cds[index - 1]
        return self.spec.cd

    def set_base_cooldown(self, new_cd: float) -> None:
        """setBaseCooldown（Item.gd:4422-4425）：改 baseCooldownOverride。
        触发链每次 trigger 现算 get_cooldown()（adjust_cooldown 调用点），
        下一次冷却即刻用新值——与游戏 updateBaseCooldown 语义一致。"""
        self.base_cooldown_override = new_cd

    def get_cooldown(self) -> float:
        return self.base_cooldown_override

    def get_modified_cooldown(self) -> float:
        return self.get_cooldown() / self.get_speed()

    def adjust_cooldown(self) -> float:
        """adjustCooldown（Item.gd:3789-3797）。"""
        adjusted = self.get_cooldown()
        if (self.is_opponent_item() and self.ctx.below_master):
            adjusted *= self.ctx.rng.gen.randf_range(0.975, 1.05)
        else:
            adjusted *= self.ctx.rng.gen.randf_range(0.95, 1.05)
        return adjusted

    def get_base_accuracy(self) -> float:
        return self.spec.accuracy

    def get_accuracy(self) -> float:
        acc = self.get_base_accuracy()
        acc += self.bonus_accuracy
        if self.has_character():
            acc += self.character().get_buff_accuracy_mod()
        return acc

    def get_base_chance(self) -> float:
        return self.spec.chance

    def get_base_chance2(self) -> float:
        return self.spec.chance2

    def apply_bonus_chance(self, to_chance: float, index: int) -> float:
        """applyBonusChance（Item.gd:3845-3850）。"""
        if index == 1:
            return (to_chance + self.bonus_chance_percent_additive1) * (
                (100 + self.bonus_chance_percent_mult) / 100.0)
        return (to_chance + self.bonus_chance_percent_additive2) * (
            (100 + self.bonus_chance_percent_mult) / 100.0)

    def get_chance(self) -> float:
        return max(0.0, min(100.0, self.apply_bonus_chance(
            self.get_base_chance(), 1)))

    def get_chance2(self) -> float:
        return max(0.0, min(100.0, self.apply_bonus_chance(
            self.get_base_chance2(), 2)))

    def get_crit_chance_percent(self) -> float:
        return max(0.0, min(100.0, self.crit_chance_percent))

    def add_crit_chance_percent(self, amount: float) -> None:
        self.crit_chance_percent += amount

    def change_crit_chance_percent(self, amount: float) -> None:
        self.crit_chance_percent += amount

    def reduce_crit_chance_percent(self, amount: float) -> None:
        """reduceCritChancePercent（Item.gd:3989-3991）：暴击率直减。"""
        self.crit_chance_percent -= amount

    def get_crit_tokens(self) -> int:
        return self.crit_tokens

    def add_crit_tokens(self, amount: int) -> None:
        """addCritTokens（Item.gd:4001-4002）：形参未标类型、
        `critTokens:int` 字段 ⇒ 和向零截断（S5.650）。"""
        self.crit_tokens = gd_int(self.crit_tokens + amount)

    def use_crit_token(self) -> None:
        self.crit_tokens -= 1

    def add_crit_severity(self, amount: float) -> None:
        self.crit_severity += amount

    def get_crit_severity(self) -> float:
        return self.crit_severity

    def get_block(self) -> int:
        return self.spec.block

    def get_price(self) -> float:
        """getPrice（Item.gd:3938-3940）：`descriptor.getPrice()` →
        price 列（ItemDescriptor.gd:236-237；全源无覆写，非动态面）。
        Lucky Cat 受价值计数用。"""
        return self.spec.price

    def get_base_stamina_cost(self) -> float:
        return self.spec.stamina_cost

    def get_stamina_cost(self) -> float:
        return self.get_base_stamina_cost() * self.stamina_factor

    def get_stamina_per_second(self) -> float:
        return self.get_stamina_cost() / self.get_modified_cooldown()

    # ------------------------------------------------------------ 触发链
    def roll_chance(self, chance: float | None = None) -> bool:
        """rollChance（Item.gd:4391-4393）：chanceRng.rollPercent(applyBonus)。"""
        if chance is None:
            chance = self.get_base_chance()
        return self.chance_rng.roll_percent(self.apply_bonus_chance(chance, 1))

    def roll_chance2(self) -> bool:
        return self.chance_rng.roll_percent(
            self.apply_bonus_chance(self.get_base_chance2(), 2))

    def roll_double_attack_effect(self) -> int:
        return int(self.ctx.rng.flip(self.double_attack_effect_chance))

    def give_double_activation_chance(self, chance: float) -> None:
        self.double_activation_chance += chance / 100.0

    def give_double_attack_effect_chance(self, chance: float) -> None:
        self.double_attack_effect_chance += chance / 100.0

    def trigger(self) -> None:
        """Item.trigger()（Item.gd:4410-4418）。DES 语义：fire 事件到点时
        trigger_time≈0；doCooldownEffect 后由 fire 端 rearm（advance 链的
        while 循环语义保留在 advance_cooldown_seconds）。"""
        self.iteration_cooldown = self.adjust_cooldown()
        self.trigger_time += self.iteration_cooldown

        self.do_cooldown_effect()

        if self.double_activation_chance > 0 and self.ctx.rng.flip(
                self.double_activation_chance):
            self.do_cooldown_effect()

    def do_cooldown_effect(self) -> None:
        """多态入口：Weapon 覆写（耐力门控 attack）；M2 周期定时器物品覆写。"""
        pass

    # ------------------------------------------------------------ 冷却 DES 面
    def activate_cooldown(self) -> None:
        """activateCooldown（Item.gd:5308）：开 _physics_process → 注册首 fire。"""
        if not self.has_cooldown():
            return
        self.cd_active = True
        self._cd_since = self.ctx.loop.now
        self.rearm_cd(self.ctx.loop.now)

    def deactivate_cooldown(self) -> None:
        self.cd_active = False
        self._cancel_cd_handle()

    def on_after_effect_finished(self, consume: bool = True) -> None:
        """onAfterEffectFinished（Item.gd:5314-5318）：停 cd（不再是持续
        周期物）+ 默认 consume（一次性物品用尽态；Thornburst/Knife to
        Meet You/Everburning/Extra Angy 用）。"""
        self.deactivate_cooldown()
        if consume:
            self.consume()

    def is_cooldown_active(self) -> bool:
        return self.cd_active

    def _cancel_cd_handle(self) -> None:
        if self._cd_handle is not None:
            self.ctx.loop.cancel(self._cd_handle)
            self._cd_handle = None

    def _arm_cd_handle(self) -> None:
        """下一次到期事件的**唯一登记口**（登记前必撤旧句柄）。

        S5.356：旧实现中 rearm_cd / _fire_trigger / _arm_after_sync 三处
        各自 `register` 而互不撤销——trigger() 内 advanceCooldown* 的
        _arm_after_sync 登记与新句柄后，_fire_trigger 收尾又登记一个；
        旧句柄残留堆中，到期时 _on_cd_fire 强制 trigger_time=0 直接触发
        （冷却未走完即再触发）→ 触发频率指数放大（S5.354 发散第二因子）。"""
        self._cancel_cd_handle()
        if not self.cd_active or self.character().is_stunned():
            return
        if self.trigger_time > 1e-9:
            self._cd_handle = self.ctx.register(
                self.trigger_time / self.get_speed(), self._on_cd_fire)

    def rearm_cd(self, now: float) -> None:
        """速度/晕眩/激活态变化后的冷却重排（R3；等价帧积分的分段线性推进：
        自 _cd_since 到 now 的流逝以当前速度结算进 trigger_time，随后注册
        下一次到期事件）。晕眩冻结：stun 开始点把 _cd_since 拨到 now
        （Character.freeze_cd_base），故重排时无流逝可扣。

        S5.171：本物触发中（_firing）直接返回——效果内的 speed_dirty 重排
        由 _fire_trigger 收尾统一处理；旧实现重入时 elapsed 用旧基线
        （效果前）结算 → trigger_time 被多扣至 ≤0 → 同刻再触发 → 热/速
        正反馈指数级级联（真机重放实测单场 Chili Pepper 25938 次）。"""
        if self._firing:
            return
        self._cancel_cd_handle()
        if not self.cd_active:
            return
        if not self.character().is_stunned():
            elapsed = now - self._cd_since
            if elapsed > 0:
                self.trigger_time -= elapsed * self.get_speed()
        self._cd_since = now
        if self.trigger_time <= 1e-9:
            # 流逝/推进期间已到期：同步触发（保持“到期即触发、一次”帧语义）
            self._fire_trigger()
            return
        self._arm_cd_handle()

    def _fire_trigger(self) -> None:
        """到期触发（同步语义）：trigger_time 吸收负余量后 + 新 cd，执行
        doCooldownEffect（含 doubleActivation），随后自动重排。

        S5.171：效果前先拨 _cd_since=now 并置 _firing——效果内 speed_dirty
        重入 rearm_cd 时 elapsed=0 且不重排，避免同刻双发级联。"""
        if self.character().is_stunned():
            # 同刻竞态防御：晕眩中不触发（帧驱动中 stun 时不递减故不会到期）
            return
        self._cd_since = self.ctx.loop.now
        self._firing = True
        try:
            self.trigger()
        finally:
            self._firing = False
        if self.cd_active and not self.character().is_stunned():
            self._cd_since = self.ctx.loop.now
            self._arm_cd_handle()

    def _on_cd_fire(self) -> None:
        """帧驱动 _physics_process 到期分支（Item.gd:4437-4446）的 DES 等价：
        到期即触发一次并重排下一次。

        帧语义下到期时 triggerTime 已逐帧递减至 ≈0（负余量被 trigger()
        的 += 吸收），DES 等价 = 事件到点先归零再走 trigger()——否则残留
        完整 cd 导致注册间隔按 cd 等差递增（实测 1.4→2.8→4.2…，S5.158
        根因）。"""
        self._cd_handle = None
        if not self.cd_active:
            return
        # 注册到期=流逝完毕：剩余时间归零（帧驱动同刻 triggerTime≈0）
        self.trigger_time = 0.0
        # 注册到期=流逝完毕：剩余归零（帧驱动到期时 triggerTime∈(-δ,0]，
        # 语义同为“到期即触发”；负余量吸收进新 cd）
        self._cd_since = self.ctx.loop.now
        self._fire_trigger()

    def advance_cooldown_percent(self, amount: float) -> None:
        """advanceCooldownPercent（Item.gd:4470-4481 直译，1.1.9b 口径）：
        reduction = amount/100×iterationCooldown（推进量与 getSpeed 无关；
        源码 :4480 的显示标签才 ÷getSpeed，仅显示不影响机制；Seconds 口径的
        advance_cooldown_seconds 不受此影响）。"""
        if not self.is_cooldown_active():
            return
        reduction = amount / 100.0 * self.iteration_cooldown
        self._cancel_cd_handle()
        self._cd_since = self.ctx.loop.now
        self.trigger_time -= reduction

        while self.trigger_time <= 0:
            self._fire_trigger_locked()
            if not self.is_cooldown_active():
                return
        self._arm_after_sync()

    def advance_cooldown_seconds(self, amount: float) -> None:
        """advanceCooldownSeconds（Item.gd:4483-4494 直译；while 连环触发语义
        ——R3 明文要求保留）。"""
        if not self.is_cooldown_active():
            return
        self._cancel_cd_handle()
        self._cd_since = self.ctx.loop.now
        self.trigger_time -= amount * self.get_speed()

        while self.trigger_time <= 0:
            self._fire_trigger_locked()
            if not self.is_cooldown_active():
                return
        self._arm_after_sync()

    def _fire_trigger_locked(self) -> None:
        """同步 while 链内的单次触发（无自动重排，交给 _arm_after_sync）。

        S5.171：同 _fire_trigger——触发中置 _firing 防效果内重入重排。"""
        self._firing = True
        try:
            self.trigger()
        finally:
            self._firing = False

    def _arm_after_sync(self) -> None:
        """同步触发链结束后的重排（_cd_since 已在链入口置 now）。"""
        self._arm_cd_handle()

    # ------------------------------------------------------------ 耐力门控
    def use_stamina(self, amount: float | None = None):
        """Item.useStamina（Item.gd:4197-4209）：Insufficient → OutOfStamina
        事件+计数；Sufficient → used_stamina 信号+staminaChanged。

        **触发级整体断**（S5.831；L1 §7.1·一）：该件的 `<gid>.attack` 被断 ⇒
        本挥击**不出手** ⇒ 直接返回 Sufficient 且**不扣耐力、不发** used_stamina/
        OutOfStamina 信号与事件（否则「不出手却耗耐力/发回调」＝半刀态）。
        只拦**缺省成本**那条（＝挥击成本）；显式 `amount` 是别的效果点的成本面
        （如 14553 / 16209 的独立消耗），不受断刀影响。
        """
        if amount is None and attack_cut(self):
            return 0                      # StaminaResult.Sufficient（零消耗）
        if amount is None:
            amount = self.get_stamina_cost()
        res = self.character().use_stamina(amount)
        if res == 1:  # StaminaResult.Insufficient
            self.metrics["out_of_stamina"] += 1
            event = self.ctx.combat_log.create_event_out_of_stamina(
                self, self.character().player_id)
            self.ctx.event_bus.log_event(event)
        else:
            self.ctx.event_bus.emit_signal(self, "used_stamina", [amount])
            self.stamina_changed(amount, USED_PLAYER, True)
        return res

    def give_stamina(self, amount: float = 1.0, trigger_event=None) -> None:
        self.character().gain_stamina(amount, self, trigger_event)

    def fill_up_stamina(self) -> None:
        self.character().fill_up_stamina()

    # ------------------------------------------------------------ 效果参数面（M2）
    # 直译 Item.gd:3869-3934（getP/getP_m/getParamModified/modifyParam*）+
    # ItemDescriptor.gd:100-108（paramBases：带名参数的修改基=_ 前缀段）。
    # 注意 getP_m 仅对带名参数合法；裸调用（无该名）防御返回 0.0（游戏侧
    # 调用点均保证存在，此处防御错误路径不崩溃——坑 88 纪律）。
    def get_p(self, index: int) -> float:
        """getP(index)（Item.gd:3869）：descriptor.params 位置数组。"""
        ps = self.spec.desc_params
        if index < len(ps):
            return float(ps[index])
        return 0.0

    def get_p_m(self, name: str) -> float:
        """getP_m(paramName)（Item.gd:3906）：命名参数 + 乘加修改。"""
        base = self.spec.desc_named.get(name, 0.0)
        return self.get_param_modified(name, base)

    def get_param_modified(self, name: str, base_val: float) -> float:
        """getParamModified（Item.gd:3910-3916）：modify 键=效果基名
        （get_slice("_",0)——多词参数名共用一个基，如 dur_stun/dur_unhealing
        → dur）。"""
        base = name.split("_", 1)[0]
        return (base_val + self.param_add.get(base, 0.0)) * self.param_mult.get(
            base, 1.0)

    def modify_param(self, name: str, amount: float) -> None:
        """modifyParam（Item.gd:3917-3919）：paramMult[key] += amount（Util.dictAdd
        base=1.0 直译——乘数按增量叠加）。"""
        base = name.split("_", 1)[0]
        self.param_mult[base] = self.param_mult.get(base, 1.0) + amount

    def modify_param_add(self, name: str, amount: float) -> None:
        """modifyParam_add（Item.gd:3920-3922）：paramAdd[key] += amount。"""
        base = name.split("_", 1)[0]
        self.param_add[base] = self.param_add.get(base, 0.0) + amount

    def has_param(self, name: str) -> bool:
        """hasParam（ItemDescriptor.gd:144-145）：paramBases_inverted 查**基名**
        （get_slice("_",0)——dur_stun/dur_unhealing 均命中 "dur"，
        lifesteal_weapon/lifesteal_factor 均命中 "lifesteal"）。"""
        return any(k.split("_", 1)[0] == name for k in self.spec.desc_named)

    def has_inventory_duration(self) -> bool:
        """hasInventoryDuration（Item.gd:5675-5676）：descriptor.hasParam
        ("dur")；ElephantRune.gd:48-49 覆写 false。"""
        return self.has_param("dur")

    def has_attack_effect(self) -> bool:
        """hasAttackEffect（Item.gd:4127-4130）：三伤害钩子标志任一为真。

        vanilla 标志=has_method("onPreDealDamage_early"/"_late"/"onDealtDamage")
        （Item.gd:500-502）；sim 各攻击族在构造期置同名标志，故基类直读
        三标志；Bow and Arrow/Poison Bow/Thorn Bow 覆写恒真（各自 :6-7、
        ThornBow 另有实现）。消费方=Enchanted Weapons canAffect。"""
        return (self.has_pre_deal_damage_early_effect
                or self.has_pre_deal_damage_late_effect
                or self.has_dealt_damage_effect)

    def change_heal_amp(self, amount: float) -> None:
        """changeHealAmp（Item.gd:4869-4872）：heal/lifesteal 参数乘区。"""
        self.modify_param("heal", amount)
        self.modify_param("lifesteal", amount)

    # ------------------------------------------------------------ 效果函数面（M2）
    # 直译 Item.gd:4810-5164（heal/stun/giveBlock/giveStacks 系列/毒盲再生幸运
    # mana/热冷/empower/healthToBlock/stealLife/giveCritTokens…）。目标=族模板
    # 与物品覆写类可直读直写；表现/快照面裁剪。
    def heal(self, amount: float | None = None, trigger_event=None):
        """heal（Item.gd:4810-4812）：默认取命名参数 heal。"""
        if amount is None:
            amount = self.get_p_m("heal")
        return self.character().heal(amount, self, trigger_event)

    def stun(self, duration: float, trigger_event=None) -> None:
        """stun（Item.gd:4813-4815）：打向对手。"""
        self.opponent().stun(duration, self, trigger_event)

    def drain_stamina(self, amount: float, trigger_event=None):
        """drainStamina（Item.gd:4210-4212）：抽对手耐力。"""
        return self.opponent().drain_stamina(amount, self, trigger_event)

    def give_stacks(self, target, buff_type: int, amount: float,
                    trigger_event=None):
        """giveStacks（Item.gd:4942-4946）：buffPowers 乘算后上 stack。"""
        if amount > 0:
            power = self.buff_powers[buff_type]
            return target.gain_stacks(buff_type, gd_round(amount * power),
                                      self, trigger_event)
        return None

    def give_stacks_temporary(self, target, buff_type: int, amount: float,
                              duration: float, trigger_event=None):
        """giveStacksTemporary（Item.gd:4947-4951）。"""
        if amount > 0:
            power = self.buff_powers[buff_type]
            return target.gain_stacks_temporary(
                buff_type, gd_round(amount * power), duration, self,
                trigger_event)
        return None

    def steal_stack(self, buff_type: int, amount: int, trigger_event=None):
        """stealStack（Item.gd:4955-4963）：先卸对手再给自身。"""
        remove_event = self.opponent().lose_stacks(buff_type, amount, self,
                                                   trigger_event)
        return self.give_stacks(self.character(), buff_type, amount,
                                remove_event)

    def steal_random_buff(self, num_buffs: int, trigger_event=None,
                          possible_buffs: Sequence[int] | None = None,
                          priority_buff: int | None = None) -> None:
        """stealRandomBuff（Item.gd:5485-5497）：从对手现存层随机挑 num 层
        （pickRandomStacks）→ 逐型对手 lose + 自身 give。EventBus.Delayed
        日志队列=表现面（sim 无对应，直接顺序执行）。priorityBuff
        （Item.gd:5485 形参 → pickRandomStacks 5405-5427）：Heart of
        Darkness 传 Regeneration——先在对手层数内优先扣该型，余量再随机。"""
        avail = (tuple(range(EventType.Lucky, EventType.Heat + 1))
                 if possible_buffs is None else tuple(possible_buffs))
        for buff, count in self.pick_random_stacks(
                avail, num_buffs, self.opponent(),
                priority_stack=priority_buff).items():
            self.opponent().lose_stacks(buff, count, self, trigger_event)
            self.give_stacks(self.character(), buff, count, trigger_event)

    def get_stack_fraction(self, fraction: float, limit: int,
                           available: Sequence[int] | None = None,
                           target=None) -> dict[int, int] | None:
        """getStackFraction（Item.gd:5594-5635）直译：按 fraction 取
        对手各 buff 层数的小数积，总额四舍五入后封顶 limit；保证部分=向
        零截断，小数溢出部分按降序（Util.sortDict(dict,true)=洗牌后降序）
        逐个 +1 补齐。返回 {buff: 层数}（全 0 返回 None）。"""
        if target is None:
            target = self.opponent()
        if available is None:
            available = tuple(range(EventType.Lucky, EventType.Heat + 1))
        stacks_unlimited: dict[int, float] = {}
        total = 0.0
        for buff in available:
            value = target.get_stacks(buff) * fraction
            stacks_unlimited[buff] = value
            total += value
        sum_rounded = gd_round(total)
        if sum_rounded == 0:
            return None
        total_to_give = min(limit, sum_rounded)
        limit_factor = total_to_give / sum_rounded
        buffs_to_give: dict[int, int] = {}
        overflow: dict[int, float] = {}
        total_given = 0
        for buff, value in stacks_unlimited.items():
            limited = value * limit_factor
            guaranteed = int(limited)          # GDScript int() 向零截断
            buffs_to_give[buff] = guaranteed
            overflow[buff] = limited - guaranteed
            total_given += guaranteed
        overflow_buffs = total_to_give - total_given
        for buff in sorted(overflow, key=lambda k: -overflow[k]):
            if overflow_buffs <= 0:
                break
            buffs_to_give[buff] += 1
            overflow_buffs -= 1
        return buffs_to_give

    def remove_buffs_fraction(self, fraction: float, limit: int,
                              trigger_event=None) -> None:
        """removeBuffsFraction（Item.gd:5648-5657）：卸对手 buff 小数层。"""
        table = self.get_stack_fraction(fraction, limit)
        if table is None:
            return
        for buff, count in table.items():
            if count > 0:
                self.opponent().lose_stacks(buff, count, self, trigger_event)

    def steal_buffs_fraction(self, fraction: float, limit: int,
                             trigger_event=None) -> None:
        """stealBuffsFraction（Item.gd:5659-5668）：转对手 buff 小数层。"""
        table = self.get_stack_fraction(fraction, limit)
        if table is None:
            return
        for buff, count in table.items():
            if count > 0:
                self.steal_stack(buff, count, trigger_event)

    def give_block(self, amount: float | None = None, can_trigger_effects: bool = True,
                   trigger_event=None):
        """giveBlock（Item.gd:4920-4930）：默认量=自身 descriptor block；
        event 存在时发 gave_block 信号（受影响物监听面，如 MoonShield）。"""
        if amount is None:
            amount = self.get_block()
        if amount > 0:
            event = self.give_stacks(self.character(), EventType.Block, amount,
                                     trigger_event)
            if event is not None:
                if can_trigger_effects:
                    self.ctx.event_bus.emit_signal(self, "gave_block",
                                                   [event.get_param("amount"), event])
                else:
                    self.ctx.event_bus.log_event(event)
                return event
        return None

    def remove_block(self, amount: float, trigger_event=None) -> None:
        """removeBlock（Item.gd:4931-4935）：卸对手 block，卸除量记入
        Damage metric（countDamage(-event.getAmount())——事件 amount 为
        负值，取反得卸除量）。"""
        event = self.opponent().lose_block(amount, self, trigger_event)
        if event is not None:
            self.count_damage(-event.get_amount())

    def lose_block(self, amount: float, trigger_event=None) -> None:
        """loseBlock（Item.gd:4936-4938）：卸自身 block。"""
        self.character().lose_block(amount, self, trigger_event)

    def use_block(self, amount: float, trigger_event=None):
        """useBlock（Item.gd:4939-4941）：消耗自身 block（use 路径跳过保护）。"""
        return self.character().use_stacks(EventType.Block, amount, self,
                                           trigger_event)

    # ---- 尖刺/吸血
    def give_spikes(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Spikes, amount,
                                trigger_event)

    def remove_spikes(self, amount: float, trigger_event=None) -> None:
        self.opponent().lose_spikes(amount, self, trigger_event)

    def lose_spikes(self, amount: float, trigger_event=None) -> None:
        self.character().lose_spikes(amount, self, trigger_event)

    def use_spikes(self, amount: float, trigger_event=None):
        return self.character().use_stacks(EventType.Spikes, amount, self,
                                           trigger_event)

    def give_vampirism(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Vampirism, amount,
                                trigger_event)

    def remove_vampirism(self, amount: float, trigger_event=None) -> None:
        self.opponent().lose_vampirism(amount, self, trigger_event)

    def use_vampirism(self, amount: float, trigger_event=None):
        return self.character().use_stacks(EventType.Vampirism, amount, self,
                                           trigger_event)

    def lose_vampirism(self, amount: float, trigger_event=None) -> None:
        self.character().lose_vampirism(amount, self, trigger_event)

    # ---- 毒/盲
    def inflict_poison(self, amount: float, trigger_event=None):
        return self.give_stacks(self.opponent(), EventType.Poison, amount,
                                trigger_event)

    def self_inflict_poison(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Poison, amount,
                                trigger_event)

    def cleanse_poison(self, amount: int, trigger_event=None) -> int:
        """cleansePoison（Item.gd:4994-5002）。"""
        cur = self.character().get_poison()
        if cur == 0:
            return 0
        amount = min(cur, amount)
        self.character().lose_poison(amount, self, trigger_event)
        return amount

    # -------------------------------------------------- 随机选栈/随机 buff 面
    def pick_random_stacks(self, stack_types: Sequence[int], num_stacks: int,
                           target,
                           priority_stack: int | None = None
                           ) -> dict[int, int]:
        """pickRandomStacks（Item.gd:5406-5430）：从 target 现存>0 层中逐层
        随机扣除（同型可连续；type 耗尽即排除）。priorityStack 非空 → 先
        优先扣 min(numStacks, 该型层数)（Heart of Darkness 传
        Regeneration），余量再随机。随机源=Util.rng 全局流
        → ctx.rng（RngApi.pick_random_element 直译）。"""
        stacks = {t: target.get_stacks(t) for t in stack_types
                  if target.get_stacks(t) > 0}
        picked: dict[int, int] = {}
        if priority_stack is not None:
            n_prio = min(num_stacks, stacks.get(priority_stack, 0))
            if n_prio > 0:
                picked[priority_stack] = n_prio
                num_stacks -= n_prio
                stacks[priority_stack] -= n_prio
                if stacks[priority_stack] <= 0:
                    del stacks[priority_stack]
        keys = list(stacks)
        for _ in range(num_stacks):
            if not keys:
                break
            t = self.ctx.rng.pick_random_element(keys)
            picked[t] = picked.get(t, 0) + 1
            stacks[t] -= 1
            if stacks[t] <= 0:
                keys.remove(t)
        return picked

    def pick_random_stacks_to_give(self, stack_types: Sequence[int],
                                   num_stacks: int) -> dict[int, int]:
        """pickRandomStacksToGive（Item.gd:5431-5438）：从候选表逐次随机挑
        （允许重复型），返回 {type: count}。"""
        picked: dict[int, int] = {}
        for _ in range(num_stacks):
            t = self.ctx.rng.pick_random_element(stack_types)
            picked[t] = picked.get(t, 0) + 1
        return picked

    def give_random_buffs(self, num_buffs: int, trigger_event=None,
                          stack_types: Sequence[int] | None = None,
                          target=None) -> None:
        """giveRandomBuffs（Item.gd:5439-5447）：availableBuffs=Game.getBuffs()
        = range(Lucky, Heat+1)（Game.gd:4934-4936；Block 不在内）。
        stack_types 可选候选（ManaOrb 等源码 erase 后传入）；target 默认
        character()（Evil Hat 对对手施放传 opponent()）。"""
        tgt = self.character() if target is None else target
        avail = (tuple(range(EventType.Lucky, EventType.Heat + 1))
                 if stack_types is None else tuple(stack_types))
        for buff, count in self.pick_random_stacks_to_give(avail,
                                                           num_buffs).items():
            self.give_stacks(tgt, buff, count, trigger_event)

    def give_all_buffs(self, num_buffs: int = 1,
                       trigger_event=None) -> None:
        """giveAllBuffs（Item.gd:5448-5451）：7 buff 各 +numBuffs。源码
        逐型 giveStacks(character(),buff,numBuffs) **不传 triggerEvent**
        （Sloth 用；直译保留该口径）。"""
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.give_stacks(self.character(), buff, num_buffs)

    def use_random_buffs(self, num_buffs: int, trigger_event=None,
                         available_buffs: Sequence[int] | None = None):
        """useRandomBuffs（Item.gd:5453-5464）：从己方现存 buff 层中随机挑
        num 层消耗（pickRandomStacks）→ 逐型 character().useStacks；无可消耗
        → None，否则返回事件列表（Ghost 消费 events[0]）。"""
        avail = (tuple(range(EventType.Lucky, EventType.Heat + 1))
                 if available_buffs is None else tuple(available_buffs))
        picked = self.pick_random_stacks(avail, num_buffs, self.character())
        if not picked:
            return None
        events = []
        for buff, count in picked.items():
            events.append(self.character().use_stacks(buff, count, self,
                                                      trigger_event))
        return events

    def get_least_stacks(self, num_stacks: int, target,
                         available_stacks: Sequence[int]) -> dict[int, int]:
        """getLeastStacks（Item.gd:5514-5537）：逐层挑【现存最少】型（并列
        随机 pickRandomElement），挑中后该型计数 +1 参与下一轮比较。"""
        prior = {t: target.get_stacks(t) for t in available_stacks}
        picked: dict[int, int] = {}
        while num_stacks > 0:
            least_count = 10 ** 9
            least: list[int] = []
            for t in prior:                      # 源码迭代 Dictionary=插入序
                if prior[t] < least_count:
                    least_count = prior[t]
                    least = [t]
                elif prior[t] == least_count:
                    least.append(t)
            stack_type = self.ctx.rng.pick_random_element(least)
            picked[stack_type] = picked.get(stack_type, 0) + 1
            prior[stack_type] += 1
            num_stacks -= 1
        return picked

    def give_least_buffs(self, num_buffs: int, target=None, trigger_event=None,
                         available_buffs: Sequence[int] | None = None) -> None:
        """giveLeastBuffs（Item.gd:5539-5545）：给 target 现存最少的 buff
        各 1 层（默认 target=character()、候选=Game.getBuffs=Lucky..Heat）。
        Wand.gd:12 调用面=giveLeastBuffs(1,character(),null,buffs)。"""
        tgt = self.character() if target is None else target
        avail = (tuple(range(EventType.Lucky, EventType.Heat + 1))
                 if available_buffs is None else tuple(available_buffs))
        for buff, count in self.get_least_stacks(num_buffs, tgt,
                                                 avail).items():
            self.give_stacks(tgt, buff, count, trigger_event)

    def get_most_stacks(self, target,
                        available_stacks: Sequence[int]) -> list[int]:
        """getMostStacks（Item.gd:5547-5562）：现存最多型列表（并列全收；
        全 0 时首型入选=maxStacks 初值 0 的边界同源码）。"""
        max_buffs: list[int] = []
        max_stacks = 0
        for buff in available_stacks:
            n = target.get_stacks(buff)
            if n == max_stacks:
                max_buffs.append(buff)
            elif n > max_stacks:
                max_buffs = [buff]
                max_stacks = n
        return max_buffs

    def remove_most_buffs(self, num_buffs: int, trigger_event=None,
                          use: bool = False,
                          available_buffs: Sequence[int] | None = None):
        """removeMostBuffs（Item.gd:5570-5591）：移除 target 现存最多型
        num 层（并列随机）；use=True 走 character().useStacks（吃 buff 用于
        消耗），否则 opponent().loseStacks；可移除 0 层 → 返回 None。"""
        target = self.character() if use else self.opponent()
        avail = (tuple(range(EventType.Lucky, EventType.Heat + 1))
                 if available_buffs is None else tuple(available_buffs))
        max_buffs = self.get_most_stacks(target, avail)
        buff_to_remove = self.ctx.rng.pick_random_element(max_buffs)
        to_remove = min(num_buffs, target.get_stacks(buff_to_remove))
        if to_remove == 0:
            return None
        if use:
            return target.use_stacks(buff_to_remove, to_remove, self,
                                     trigger_event)
        return target.lose_stacks(buff_to_remove, to_remove, self,
                                  trigger_event)

    def cleanse_random_debuffs(self, num_debuffs: int,
                               trigger_event=None) -> None:
        """cleanseRandomDebuffs（Item.gd:5500-5513）：从己方现存 debuff
        （Poison/Blind/Cold，Game.getDebuffs=range(Poison, Cold+1)）逐层
        随机净除（按层随机挑型，耗尽即停）。"""
        debuffs = tuple(range(EventType.Poison, EventType.Cold + 1))
        for debuff, count in self.pick_random_stacks(debuffs, num_debuffs,
                                                     self.character()).items():
            self.character().lose_stacks(debuff, count, self, trigger_event)

    def inflict_random_debuffs(self, num_debuffs: int,
                               trigger_event=None) -> None:
        """inflictRandomDebuffs（Item.gd:5466-5477）：Game.getDebuffs
        （Poison/Blind/Cold range）随机挑 num 型（可重复）→ 全打向对手。
        （S5.160 B4：Lump of Coal doCooldownEffect 消费面）"""
        debuffs = tuple(range(EventType.Poison, EventType.Cold + 1))
        for debuff, count in self.pick_random_stacks_to_give(
                debuffs, num_debuffs).items():
            self.give_stacks(self.opponent(), debuff, count, trigger_event)

    def inflict_blind(self, amount: float, trigger_event=None):
        return self.give_stacks(self.opponent(), EventType.Blind, amount,
                                trigger_event)

    def self_inflict_blind(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Blind, amount,
                                trigger_event)

    def cleanse_blind(self, amount: int, trigger_event=None) -> int:
        cur = self.character().get_blind()
        if cur == 0:
            return 0
        amount = min(cur, amount)
        self.character().lose_blind(amount, self, trigger_event)
        return amount

    # ---- 再生/幸运
    def give_regeneration(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Regeneration,
                                amount, trigger_event)

    def remove_regeneration(self, amount: float, trigger_event=None) -> None:
        self.opponent().lose_regeneration(amount, self, trigger_event)

    def use_regeneration(self, amount: float, trigger_event=None):
        return self.character().use_stacks(EventType.Regeneration, amount,
                                           self, trigger_event)

    def give_lucky(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Lucky, amount,
                                trigger_event)

    def try_use_lucky(self, amount: int, trigger_event=None) -> bool:
        """tryUseLucky（Item.gd:5030-5036）。"""
        if self.character().get_lucky() >= amount:
            self.use_lucky(amount, trigger_event)
            return True
        return False

    def lose_lucky(self, amount: float, trigger_event=None) -> None:
        self.character().lose_lucky(amount, self, trigger_event)

    def remove_lucky(self, amount: float, trigger_event=None) -> None:
        self.opponent().lose_lucky(amount, self, trigger_event)

    def use_lucky(self, amount: int, trigger_event=None):
        return self.character().use_stacks(EventType.Lucky, amount, self,
                                           trigger_event)

    # ---- mana
    def give_mana(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Mana, amount,
                                trigger_event)

    def give_mana_capped(self, amount: float, maximum: float,
                         trigger_event=None) -> float:
        """giveMana_capped（Item.gd:5050-5060）：上限截断，返回溢出量。"""
        amount = gd_round(amount * self.buff_powers[EventType.Mana])
        cur = self.character().get_mana()
        if maximum > cur:
            missing = maximum - cur
            mana_given = min(amount, missing)
            self.character().gain_mana(mana_given, self, trigger_event)
            return amount - mana_given
        return amount

    def check_mana(self, amount: float) -> bool:
        return self.character().get_mana() >= amount

    def use_mana(self, amount: float, trigger_event=None):
        return self.character().use_mana(amount, self, trigger_event)

    def try_use_mana(self, amount: float, trigger_event=None):
        """tryUseMana（Item.gd:5068-5074）：不足返回 None。"""
        if self.character().get_mana() < amount:
            return None
        return self.use_mana(amount, trigger_event)

    def remove_mana(self, amount: float, trigger_event=None) -> None:
        self.opponent().lose_mana(amount, self, trigger_event)

    # ---- 热/冷
    def inflict_cold(self, amount: float, trigger_event=None):
        return self.give_stacks(self.opponent(), EventType.Cold, amount,
                                trigger_event)

    def cleanse_cold(self, amount: int, trigger_event=None) -> int:
        cur = self.character().get_cold()
        if cur == 0:
            return 0
        amount = min(cur, amount)
        self.character().lose_cold(amount, self, trigger_event)
        return amount

    def give_heat(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Heat, amount,
                                trigger_event)

    def lose_heat(self, amount: float, trigger_event=None) -> None:
        self.character().lose_heat(amount, self, trigger_event)

    def use_heat(self, amount: int, trigger_event=None):
        return self.character().use_stacks(EventType.Heat, amount, self,
                                           trigger_event)

    # ---- empower / 血面
    def give_empower(self, amount: float, trigger_event=None):
        return self.give_stacks(self.character(), EventType.Empower, amount,
                                trigger_event)

    def lose_empower(self, amount: float, trigger_event=None) -> None:
        self.character().lose_empower(amount, self, trigger_event)

    # ---- most-stacks 面（Amulet of Fortune；Item.gd:5547-5568 直译）
    def get_most_stacks(self, target, available) -> list:
        """getMostStacks（Item.gd:5547-5563）：现有 stacks 最高的 buff 型
        （并列全含），目标无层时=全部 0 层型。"""
        max_buffs: list = []
        max_stacks = 0
        for buff_type in available:
            stacks = target.get_stacks(buff_type)
            if stacks == max_stacks:
                max_buffs.append(buff_type)
            elif stacks > max_stacks:
                max_buffs = [buff_type]
                max_stacks = stacks
        return max_buffs

    def give_most_buffs(self, num_buffs: int, trigger_event=None) -> None:
        """giveMostBuffs（Item.gd:5564-5569）：从现有层数最高的 buff 型
        （并列 → ctx.rng 随机挑一）给 +numBuffs。"""
        buffs = list(range(EventType.Lucky, EventType.Heat + 1))
        max_buffs = self.get_most_stacks(self.character(), buffs)
        buff_to_give = self.ctx.rng.pick_random_element(max_buffs)
        self.give_stacks(self.character(), buff_to_give, num_buffs,
                         trigger_event)

    def give_max_health(self, amount: float | None = None,
                        trigger_event=None) -> None:
        """giveMaxHealth（Item.gd:4219-4225）：temporary max health 增益面
        （applyTemporaryMaxHealthGain 乘算后 changeMaxHealthTemporary）。"""
        if amount is None:
            amount = self.get_p_m("maxhealth")
        amount = self.character().apply_temporary_max_health_gain(amount)
        if amount > 0:
            self.character().change_max_health_temporary(amount, self,
                                                         trigger_event)

    def get_max_health(self) -> float:
        return self.character().get_max_health()

    def get_current_health(self) -> float:
        return self.character().get_current_health()

    def health_to_block(self, health: float, block: float,
                        trigger_event=None) -> None:
        """healthToBlock（Item.gd:5106-5113）：按比例用当前血换 block（保 1 血）。"""
        clamped = min(health, self.character().get_current_health() - 1)
        if clamped > 0:
            self.character().lose_health(clamped, self, trigger_event)
            block = math.ceil((clamped / health) * block)
            self.give_block(block, True, trigger_event)

    def get_modified_effect_damage(self, base_damage: float) -> float:
        """getModifiedEffectDamage（Item.gd:5114-5119）：effect 伤害面乘算
        （typedDamageFactors[Effect] + bonusDamageFactor）。"""
        mod = base_damage
        mod *= 1.0 + self.character().typed_damage_factors[
            DamageSource.Type["Effect"]]
        mod *= self.bonus_damage_factor
        return mod

    def steal_life(self, damage: float, lifesteal_factor: float = 1.0,
                   trigger_event=None):
        """stealLife（Item.gd:5120-5125）：全局 stealLifeDamageSource 直伤+
        自愈 damage*lifestealFactor。"""
        self.ctx.steal_life_damage_source.update_effect(self, damage)
        res = self.opponent().take_damage(self.ctx.steal_life_damage_source,
                                          trigger_event)
        self.heal(res.damage * lifesteal_factor, res.event)
        return res

    def give_crit_tokens(self, amount: int) -> None:
        """giveCritTokens（Item.gd:5126-5128）。"""
        self.character().gain_crit_tokens(amount)

    def give_reflect_stacks(self, amount: int) -> None:
        """giveReflectStacks（Item.gd:4890-4892）。"""
        self.character().change_debuff_reflect_stacks(amount)

    def get_relative_health(self) -> float:
        """getRelativeHealth（Item.gd:5323-5325）。"""
        return self.character().get_relative_health()

    def get_relative_opponent_health(self) -> float:
        return self.opponent().get_relative_health()

    def consume(self, damage_res=None) -> None:
        """consume（Item.gd:4799-4802）：activate(consume=true)+置 consumed
        （v0：战斗内无 consumed 门控——机械面由各族自行门控，见 Potion.isFull）。"""
        self.activate(damage_res, True, True)
        self.consumed = True

    # ------------------------------------------------------------ 受影响物面（M2 v0）
    # Item.gd:1161-1206 getAffectedItems*：棋盘 affected 格 + canAffect 过滤。
    # 受影响集合由装配层按星格几何算成**实例槽位集**（ItemSpec.affected，
    # S5.682），can_affect 过滤面由各族类覆写。
    def can_affect(self, item) -> bool:
        """canAffect（子类覆写；基类=全收）。"""
        return True

    def _exp_edge_blocked(self, other, kind: str) -> bool:
        """受控消融掩码（S5.441）：本物→other 的 kind 边是否被关闭。

        掩码由装配装置写入（ablation.SideMask → SimSetup.exp_mask →
        SimEngine._instantiate）；无掩码（常规路径）恒 False——默认路径
        零影响。索引=本侧 placements 序，两侧各自成域（查找限同侧）。
        """
        mask = getattr(self, "_exp_mask", None)
        if mask is None:
            return False
        i = getattr(self, "_exp_index", None)
        j = getattr(other, "_exp_index", None)
        if i is None or j is None:
            return False
        return (i, j, kind) in mask.edge_off

    def get_affected_items(self):
        """受影响的其它物品实例（spec.affected = **命中槽位集**，本侧 items 序）。

        vanilla getAffectedItems（Item.gd:1178-1185）=
        `getItemsInAffectedCells`（**逐格扫描得到的实例集**，:1155-1160）
        + canAffect 过滤；查询域=getOwnOrPlayerInventory()（**己方
        inventory**，Item.gd:1104-1108），两侧同名物品只命中本侧（S5.382）。
        S5.682：命中集按**实例槽位**匹配（`ItemBase._inst_index`）——同名
        第二件若不落在命中星格上不再计入（旧名字集口径的坑 S5679-1）。

        序（S5.459-A / S5.464）：候选源 = `character().items`（**本侧 items
        列表序**）——整局面 = 棋盘放置史序（= 真机 `Inventory.items` 序），
        批次装配面 = 规范序（`complete_graph.canonical_layout`）；取代旧
        「洗牌注册序」`ctx._all_items`（S5.459：真机受影响名单序 = 放置史
        （items 序）函数的 35/35 实证）。
        消融掩码（S5.441）：命中的实例若本侧边被关闭则剔除。
        distinct（Inventory.gd:320-333）：`isAffectingDistinct(color)` 为真的
        星主在格子扫描期即按 descriptor 去重（isDistinct，:347-351）→ 名单
        只含同名先见一件（sim `_dedup_distinct`；覆写件：GirlPower/
        HeavyDrinking/MercuryElemental/SpiritBells 主名单 + RainbowPotion
        次/三级）。
        """
        out = []
        wanted = set(self.spec.affected)
        if not wanted:
            return out
        for item in self.character().items:
            if item is self or not item.is_same_side(self):
                continue
            if item._inst_index in wanted and self.can_affect(item):
                if self._exp_edge_blocked(item, "primary"):
                    continue
                out.append(item)
        if self.is_affecting_distinct(0):
            out = self._dedup_distinct(out)
        return out

    def get_affected_items_raw(self):
        """星孔命中物原集（getItemsInAffectedCells_cached 等价）：仅按
        spec.affected **槽位**匹配（本侧 items 序），**不过 can_affect**。Card.
        getNextCard 等按几何取第一项的场景用（Item.gd:1207-1214 走棋盘命中
        集不过 canAffect）。

        序同 `get_affected_items`（S5.459-A：本侧 items 列表序）。
        """
        out = []
        wanted = set(self.spec.affected)
        if not wanted:
            return out
        for item in self.character().items:
            if item is self or not item.is_same_side(self):
                continue
            if item._inst_index in wanted:
                if self._exp_edge_blocked(item, "primary"):
                    continue
                out.append(item)
        return out

    def can_affect_secondary(self, item) -> bool:
        """canAffect_secondary（Item.gd:3531-3532 基类恒 false；子类覆写，
        如 Twine.gd:8-9=isNeutral）。"""
        return False

    def on_affected_item_added(self, item: ItemBase, color: int = 0) -> None:
        """onAffectedItemAdded（Item.gd:1524-1526）：受影响物加入回调——
        放置期由装配层逐受影响边调用（combat.SimEngine._bind_affected_hooks），
        Corrupted Armor/Sun Armor 在此写动态类型。"""
        pass

    def on_affected_item_removed(self, item: ItemBase, color: int = 0) -> None:
        """onAffectedItemRemoved（Item.gd:1529-1531）：受影响物移除回调。"""
        pass

    def react_to_item_type_change(self, item: ItemBase) -> bool:
        """reactToItemTypeChange（Item.gd:1530-1531 基类恒 true）：受影响
        物类型变化时重估受影响关系；false=终止重估（Corrupted Armor/
        Sun Armor 的撤出态）。"""
        return True

    def is_affecting_distinct(self, color: int = 0) -> bool:
        """isAffectingDistinct（Item.gd:3550-3551 基类恒 false；Rainbow
        Potion.gd:22-23 = color∈{Secondary(2), Tertiary(4)}）。true → 受影响
        名单按 descriptor 去重（Inventory.gd:326/347-351）。"""
        return False

    @staticmethod
    def _dedup_distinct(items: list) -> list:
        """isDistinct（Inventory.gd:347-351）等价：同名 descriptor 先见者
        入选（cell 遍历序；候选源 = 本侧 items 列表序，S5.459-A）。"""
        seen: set[str] = set()
        out: list = []
        for item in items:
            name = item.get_name()
            if name in seen:
                continue
            seen.add(name)
            out.append(item)
        return out

    def _affected_items_by_slots(self, slots, predicate, kind: str):
        """槽位集 ∩ 本侧 items 列表序 ∩ predicate；旁序=items 序。

        S5.207：供次级/三级名单（几何槽位或主名单回退）共用。
        S5.382：查询域限同侧（vanilla getAffectedItems(color) 同走
        getOwnOrPlayerInventory()，Item.gd:1104-1108/1178-1185）。
        S5.459-A / S5.464：候选源 = `character().items`（本侧 **items 列表
        序**）——批次装配面=规范序；取代旧洗牌注册序 `ctx._all_items`。
        S5.682：匹配键 = 实例槽位（`_inst_index`），不是名字。
        kind：消融掩码的边类型标签（secondary/tertiary；与名单源无关）。
        """
        out = []
        wanted = set(slots or ())
        if not wanted:
            return out
        for item in self.character().items:
            if item is self or not item.is_same_side(self):
                continue
            if item._inst_index in wanted and predicate(item):
                if self._exp_edge_blocked(item, kind):
                    continue
                out.append(item)
        return out

    def _secondary_query_slots(self):
        """次级名单源（S5.207）：几何槽位（非 None）优先，否则=主名单。"""
        if self.spec.affected_secondary is None:
            return self.spec.affected
        return self.spec.affected_secondary

    def _tertiary_query_slots(self):
        """三级名单源（S5.207，同次级）。"""
        if self.spec.affected_tertiary is None:
            return self.spec.affected
        return self.spec.affected_tertiary

    def get_affected_items_secondary(self):
        """Affected.Secondary 名单（getAffectedItems(color)；S5.207：名单源=
        次级星几何（tscn tile6 / f9 值 3，board_parse.assemble 注入槽位）；
        spec.affected_secondary is None（无棋盘几何）时回退主名单。"""
        out = self._affected_items_by_slots(self._secondary_query_slots(),
                                            self.can_affect_secondary,
                                            "secondary")
        if self.is_affecting_distinct(2):
            out = self._dedup_distinct(out)
        return out

    def get_num_affected_items_secondary(self) -> int:
        return len(self.get_affected_items_secondary())

    def can_affect_tertiary(self, item) -> bool:
        """canAffect_tertiary（Item.gd:3533-3534 基类恒 false；子类覆写，
        如 Mage Hat 按稀有度分档）。"""
        return False

    def get_affected_items_tertiary(self):
        """Affected.Tertiary 名单（getAffectedItems(color)；S5.207：名单源=
        三级星几何（tscn tile10 / f9 值 4）；None → 回退主名单）。"""
        out = self._affected_items_by_slots(self._tertiary_query_slots(),
                                            self.can_affect_tertiary,
                                            "tertiary")
        if self.is_affecting_distinct(4):
            out = self._dedup_distinct(out)
        return out

    def get_num_affected_items_tertiary(self) -> int:
        return len(self.get_affected_items_tertiary())

    def can_affect_lightning(self, item: ItemBase) -> bool:
        """canAffect_lightning（Item.gd:3537-3538 基类恒 false；发射器/受
        影响源类覆写，如 Battery/ConTrapTron/ThunderDrake）。"""
        return False

    def _item_by_charge_id(self, charge_id: int):
        """charge 归属 id → 实例（inventory.getItemInCell 等价；反查表由
        combat_prepare._attach_charge_specs 装配期写入）。

        S5.382：查询域=己方 character().items（vanilla getOwnOrPlayerInventory
        ——与 families.charge_item_at 同口径；两侧 base 不同但按侧查更稳）。"""
        for item in self.character().items:
            if getattr(item, "_charge_id", None) == charge_id:
                return item
        return None

    def get_affected_items_lightning(self) -> list:
        """getAffectedItems(Affected.Lightning)（Item.gd:1166-1173）：tile 11
        命中格上物品（装配期 desc_named["lightning_affects"]）经
        canAffect_lightning 过滤。"""
        out: list = []
        for cid, _mult in self.spec.desc_named.get("lightning_affects", ()):
            item = self._item_by_charge_id(cid)
            if item is not None and item is not self and \
                    self.can_affect_lightning(item):
                if self._exp_edge_blocked(item, "lightning"):
                    continue
                out.append(item)
        return out

    def count_items_in_affected_cells_lightning(self) -> dict:
        """countItemsInAffectedCells_cached(Affected.Lightning)（Item.gd:
        1158-1159）：{物品: 占闪电格数}（同物多格重复计数；无 canAffect
        过滤——vanilla countItemsInCells 不过滤）。"""
        out: dict = {}
        for cid, mult in self.spec.desc_named.get("lightning_affects", ()):
            item = self._item_by_charge_id(cid)
            if item is not None:
                if self._exp_edge_blocked(item, "lightning"):
                    continue
                out[item] = int(mult)
        return out

    def get_num_affected_items(self) -> int:
        return len(self.get_affected_items())

    def get_type_multiplicity(self, type_name: str) -> int:
        """getTypeMultiplicity（Item.gd:3584-3585）：1 if hasType else 0。

        vanilla hasType 覆盖全部 Type 词（伤害 flags + 物类词）；sim 两分
        词面：spec.types（Melee/Ranged/Effect）与 spec.item_types（type+
        extraTypes 词）——两者任一命中即 1。子类可覆写（Phoenix2 对 Fire
        返回 fire 参数）。"""
        return 1 if (self.has_item_type(type_name)
                     or self.has_type(type_name)) else 0

    def get_num_affected_type(self, type_name: str) -> int:
        """getNumAffected_type（Item.gd:1205-1209）：受影响物 multiplicity
        之和（v0 单名单 = Primary；Secondary 面族类自行另建名单）。"""
        return sum(item.get_type_multiplicity(type_name)
                   for item in self.get_affected_items())

    def get_first_affected_item(self, color: int = 0):
        """getFirstAffectedItem（Item.gd:1198-1202）：color=Affected.Primary
        (0) / Secondary (2) 名单首件（Wrench 主/次级双名单消费）。"""
        items = (self.get_affected_items() if color == 0
                 else self.get_affected_items_secondary())
        return items[0] if items else None

    def affects_empty(self, color: int = 0) -> bool:
        """affectsEmpty（Item.gd:3524-3525）：基类恒 false；Spear 覆写 true
        （UI 空受影响格标定面——空格计数由 get_num_empty_affected_cells
        独立提供）。"""
        return False

    def get_num_empty_affected_cells(self, color: int = 0) -> int:
        """getNumEmptyAffectedCells（Item.gd:1193-1194）：受影响格中
        「容器格且未占据」数（Inventory.getEmptyCellsInCells，Inventory.gd:
        716-726）。容器格集/占据集为布局装配期几何输入（ItemSpec.
        empty_affected_cells / empty_affected_cells_secondary，
        board_parse.assemble 计算；S5.207 起 color 分派）。"""
        if color == 2:      # Affected.Secondary（Item.gd:189-194）
            return self.spec.empty_affected_cells_secondary
        return self.spec.empty_affected_cells

    # ------------------------------------------------------------ 查询面
    def gains_stack(self, stack_name: str) -> bool:
        """gainsStack（Item.gd:5366-5368）：descriptor.gainedStacks 位。"""
        return bool(self.spec.gain_bits & _STACK_BITS[stack_name])

    def removes_stack(self, stack_name: str) -> bool:
        """removesStack（Item.gd:5369-5370）。"""
        return bool(self.spec.remove_bits & _STACK_BITS[stack_name])

    def uses_stack(self, stack_name: str) -> bool:
        """usesStack（Item.gd:5372-5373）。"""
        return bool(self.spec.use_bits & _STACK_BITS[stack_name])

    def has_item_type(self, type_name: str) -> bool:
        """hasType（Item.gd:3578-3579：descriptor.types ∨ dynamicTypes——
        静态 type 词（含 extraTypes）或本场的动态类型登记）。"""
        return (type_name in self.spec.item_types
                or type_name in self.dynamic_types)

    # ------------------------------------------------------- 动态类型（S5.212）
    def add_dynamic_type(self, type_name: str, by_item: ItemBase) -> None:
        """addDynamicType（Item.gd:3587-3596）：静态类型已含 → 不写；否则
        按来源物 instance_id 登记（同来源幂等；首来源=类型新增触发面）。"""
        if type_name in self.spec.item_types:
            return
        self.dynamic_types.setdefault(type_name, set()).add(id(by_item))

    def remove_dynamic_type(self, type_name: str, by_item: ItemBase) -> None:
        """removeDynamicType（Item.gd:3598-3604）：仅撤该来源登记；无来源
        剩留 → 键删除（hasType 随之失效）。"""
        owners = self.dynamic_types.get(type_name)
        if owners is None or id(by_item) not in owners:
            return
        owners.discard(id(by_item))
        if not owners:
            del self.dynamic_types[type_name]

    def has_dynamic_type(self, type_name: str, from_item: ItemBase) -> bool:
        """hasDynamicType（Item.gd:3606-3611）：该类型由 fromItem 登记。"""
        return id(from_item) in self.dynamic_types.get(type_name, ())

    def clear_dynamic_types(self) -> None:
        """clearDynamicTypes（Item.gd:3613-3614）。"""
        self.dynamic_types.clear()

    def is_activated(self) -> bool:
        """星位激活态（输入=star_activation 计数>0；跨回合计数维护在整局面
        M6；v0 布局输入直给）。"""
        return self.spec.star_activation > 0

    def add_bonus_damage_removable(self, damage: float) -> None:
        """addBonusDamage 便捷（removable=True，Broom 消耗面同源）。"""
        self.add_bonus_damage(damage, True)

    def reduce_bonus_damage(self, damage: float, removable: bool = False) -> None:
        """reduceBonusDamage（Broom.gd 等：清一次性的 bonusDam）。"""
        self.bonus_min_dam -= damage
        self.bonus_max_dam -= damage
        if removable:
            self.removable_dam -= damage

    # ------------------------------------------------------------ 攻击面
    def deal_damage(self, trigger_event=None):
        """Item.dealDamage（Item.gd:4116-4121）：damageSource.updateItem(accuracy
        同步) + character.dealDamage（打对手）+ emit attacked。

        **攻击的构造面**＝本函数：`ds.update_item(self)` 之后，一次攻击的全部可
        观测产物（命中/暴击掷骰、随机数消耗、DealDamage/MissedAttack 事件、
        `pre_deal_damage*`/`dealt_damage`/尖刺/吸血等派生回调）都在其下游。
        `<gid>.attack` 被断 ⇒ 见 :func:`sim.effect_switch.attack_swing`：
        返回带 `attack_cut=True` 的空结果（调用方照常走同体其他载荷面，`activate()`
        据此不宣告出手）。
        """
        if attack_swing(self):
            res = DamageResult()
            res.damage_source = self.damage_source
            res.attack_cut = True
            return res
        ds = self.damage_source
        if ds is None:
            raise RuntimeError(f"{self.name} 无 damageSource")
        ds.update_item(self)
        damage_res = self.character().deal_damage(ds, trigger_event)
        self.ctx.event_bus.emit_signal(self, "attacked", [damage_res])
        return damage_res

    def deal_effect_damage(self, damage: int, trigger_event=None,
                           damage_source=None):
        """Item.dealEffectDamage（Item.gd:4122-4126）：效果伤害面。

        _damageSource.updateEffect(self,damage)（origin=item + getModified
        EffectDamage 数值 + crit 同步）→ opponent().takeDamage(源,event)。
        """
        if damage_source is None:
            damage_source = self.damage_source
        if damage_source is None:
            damage_source = DamageSource()
            damage_source.set_item(self)
        damage_source.update_effect(self, damage)
        return self.opponent().take_damage(damage_source, trigger_event)

    # ------------------------------------------------------------ 伤害钩子
    def pre_deal_damage_early(self, damage_res) -> None:
        """preDealDamage_early（Item.gd:4133-4144）：emit pre_deal_damage_early
        （防具/受影响物钩子挂载面）。"""
        self.ctx.event_bus.emit_signal(self, "pre_deal_damage_early",
                                       [damage_res])

    def pre_deal_damage_late(self, damage_res) -> None:
        self.ctx.event_bus.emit_signal(self, "pre_deal_damage_late",
                                       [damage_res])

    def on_pre_deal_damage_early(self, damage_res) -> None:
        pass

    def on_pre_deal_damage_late(self, damage_res) -> None:
        pass

    def dealt_damage(self, damage_res) -> None:
        """dealtDamage（Item.gd:4152-4160）：命中→damage metric；未命中→miss。"""
        if damage_res.has_hit():
            self.count_damage(damage_res.damage)
        else:
            self.metrics["misses"] += 1

    def count_damage(self, damage: float) -> None:
        """countDamage（Item.gd:4155-4156）：Damage metric 累加（dealtDamage
        命中面 + removeBlock 卸格挡面共用）。"""
        self.metrics["damage"] += damage

    def on_dealt_damage(self, damage_res) -> None:
        pass

    # ------------------------------------------------------------ 激活面
    def activate(self, damage_res=None, play_combat_ani: bool = True,
                 consume: bool = False):
        """Item.activate（Item.gd:4670-4723 逻辑面直译；表现动画/声音裁剪）。

        保留语义：拖拽/移动中返回；**每逻辑帧激活上限 3**（源码
        activationsThisFrame 绑 Util.time——`Util.gd:152` 每物理帧
        time+=delta，帧内常量、跨帧严格递增 → 同帧所有连锁共享计数，
        Item.gd:4681-4686；S5.356 起用 EventLoop.frame 逻辑帧号作判据）；
        fightEnded 后不产生事件；非 bag 才有 Activation 事件+Activations
        metric。

        **出手宣告面**（S5.831）：`damage_res.attack_cut` 为真 ⇒ 这次 activate
        是被断的攻击派生的 ⇒ **直接返回**（无 Activation 事件/计数，也没有
        `on_item_activated` 一类「出手了才该发生」的派生回调）。不带结果的
        `activate()`（开局/结算等同体其他载荷面）不受影响。
        """
        if damage_res is not None and getattr(damage_res, "attack_cut", False):
            return None
        # v0 无拖拽/移动状态 → 前两守卫恒过（保留占位注释）
        frame = self.ctx.loop.frame
        if frame > self.last_activation_frame:
            self.activations_this_frame = 1
            self.last_activation_frame = frame
        else:
            self.activations_this_frame += 1
            if self.activations_this_frame > 3:
                return None

        event = None
        if not self.ctx.fight_ended and not self.is_bag():
            event = self.ctx.combat_log.create_event_activation(self)
            self.ctx.event_bus.emit_event(self, "activated", event, [event])
            self.metrics["activations"] += 1

        if damage_res is not None:
            # playAnimation/playActivateAnimation 表现面裁剪
            pass

        if consume:
            self.consumed = True
        return event

    def on_item_activated(self, event=None) -> None:
        """onItemActivated（各物品自定义回调；基类空）。SlimeTime.gd:13-15
        doCooldownEffect 对所有 Goobert 直接调用此入口（不等 activated
        信号）；Goobert 族覆写计数。"""
        return None

    # ------------------------------------------------------------ 连接面
    def connect_for_combat(self, emitter, signal_name: str,
                           method_name: str) -> None:
        """connectForCombat（Item.gd:5678-5680）：EventBus 自建总线连接。"""
        handler = getattr(self, method_name, None)
        if handler is not None:
            self.ctx.event_bus.connect_event(emitter, signal_name, handler)

    def connect_to_character_buffs(self, method_name: str) -> None:
        """connectToCharacterBuffs（Item.gd:5389-5391）：连己方 7 buff 信号。"""
        ch = self.character()
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.connect_for_combat(ch, ch.buffs[buff].signal_name,
                                    method_name)

    def connect_to_character_debuffs(self, method_name: str) -> None:
        """connectToCharacterDebuffs（Item.gd:5393-5395）：连己方 3 debuff
        信号（Poison/Blind/Cold；Evil Hat 用）。"""
        ch = self.character()
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.connect_for_combat(ch, ch.buffs[debuff].signal_name,
                                    method_name)

    def connect_to_opponent_buffs(self, method_name: str) -> None:
        """connectToOpponentBuffs（Item.gd:5401-5403）：连对手 7 buff 信号
        （Evil Hat onOpponentBuffsChanged 用）。"""
        opp = self.opponent()
        for buff in range(EventType.Lucky, EventType.Heat + 1):
            self.connect_for_combat(opp, opp.buffs[buff].signal_name,
                                    method_name)

    def connect_to_opponent_debuffs(self, method_name: str) -> None:
        """connectToOpponentDebuffs（Item.gd:5397-5399）：连对手 3 debuff
        信号。"""
        opp = self.opponent()
        for debuff in range(EventType.Poison, EventType.Cold + 1):
            self.connect_for_combat(opp, opp.buffs[debuff].signal_name,
                                    method_name)

    def disconnect_combat(self) -> None:
        """disconnectCombat（Item.gd:5686-5691）：combatConnections 面清空。
        （EventBus 全局清空由 Game.combatEndDeferred→EventBus.disconnectAll
        执行，见 combat.py。）"""
        self._combat_connections.clear()

    # ------------------------------------------------------------ stack 回调
    def stack_changed(self, stack_type: int, amount: int, on_player: bool,
                      used: bool = False) -> None:
        """Item.stackChanged（Item.gd:4893-4913）：记录/提示面 + M2 钩子。
        v0：仅 heat/cold 变化需触发 speed dirty 重排（在 Buff 层统一处理），
        此处默认空——子类（gem/计数器物品）M2 覆写。"""

    def stamina_changed(self, amount: float, change_type: int,
                        with_next_event: bool = False) -> None:
        pass

    # ------------------------------------------------------------ 增益修改面
    def add_speed(self, amount: float) -> None:
        """addSpeed（Item.gd:4856-4860）：修改 speedScale 后必须重排冷却
        （契约：ctx.speed_dirty(character)，见 spec）。"""
        self.speed_scale += amount
        self.ctx.speed_dirty(self.owner_character)

    def reduce_speed(self, amount: float) -> None:
        self.speed_scale -= amount
        self.ctx.speed_dirty(self.owner_character)

    def add_bonus_damage(self, damage: float, removable: bool = True) -> None:
        if damage != 0:
            self.bonus_min_dam += damage
            self.bonus_max_dam += damage
            if removable:
                self.removable_dam += damage

    def change_varying_damage(self, damage: float) -> None:
        self.add_bonus_damage(damage, False)

    def add_bonus_damage_factor(self, factor: float) -> None:
        self.bonus_damage_factor += factor

    def reduce_bonus_damage_factor(self, factor: float) -> None:
        self.bonus_damage_factor -= factor

    def change_stamina_factor(self, amount: float) -> None:
        self.stamina_factor += amount / 100.0
        self.stamina_factor = max(0.0, self.stamina_factor)

    def add_max_damage(self, damage: float) -> None:
        """addMaxDamage（Item.gd:4056-4058）：只加 max 面（Hungry Blade
        onVampirismChanged 面；与 addBonusDamage 双面加法区分）。"""
        self.bonus_max_dam += damage

    def purge_damage(self, damage: float) -> None:
        """purgeDamage（Item.gd:4071-4080）：只清可移除 bonus 伤害
        （removableDam 上限内双面扣减；Rib Saw Blade 削对手武器用）。"""
        purgable = min(damage, self.removable_dam)
        if purgable > 0:
            self.removable_dam -= purgable
            self.bonus_min_dam -= purgable
            self.bonus_max_dam -= purgable

    def add_accuracy(self, amount: float) -> None:
        self.bonus_accuracy += amount

    def add_bonus_chance(self, amount: float) -> None:
        self.bonus_chance_percent_mult += amount

    def add_bonus_chance_additive(self, amount1: float,
                                  amount2: float | None = None) -> None:
        self.bonus_chance_percent_additive1 += amount1
        if amount2 is None:
            self.bonus_chance_percent_additive2 += amount1
        else:
            self.bonus_chance_percent_additive2 += amount2

    def give_buff_power(self, buff_type: int, power: float) -> None:
        self.buff_powers[buff_type] += power

    def get_amplification_chance_percent(self, buff_type: int) -> float:
        return self.buff_amplification_chances[buff_type]

    def change_amplification_chance_percent(self, buff_type: int,
                                            chance: float) -> None:
        self.buff_amplification_chances[buff_type] += chance

    def change_amplification_chance_percent_all_buffs(self,
                                                      chance: float) -> None:
        """changeAmplificiationChancePercent_allBuffs（Item.gd:4879-4882）：
        7 buff 全增益放大几率（Twine Badge 用）。"""
        for buff_type in range(EventType.Lucky, EventType.Heat + 1):
            self.change_amplification_chance_percent(buff_type, chance)

    def change_amplification_chance_percent_all_debuffs(self,
                                                        chance: float) -> None:
        """changeAmplificiationChancePercent_allDebuffs（Item.gd:4883-4885）：
        3 debuff（Poison/Blind/Cold）放大几率（King of the Bling 用）。"""
        for buff_type in range(EventType.Poison, EventType.Cold + 1):
            self.change_amplification_chance_percent(buff_type, chance)

    def change_buff_amplification_all_items(self, buff_type: int,
                                            amount: float) -> None:
        """changeBuffAmplification_allItems（Inventory.gd:1064-1068）：己方
        库存全部物品（含 socket 宝石）增益放大几率 +amount（Solaris
        onPrepare 用；inventory=棋盘装配集 character().items）。"""
        for item in self.character().items:
            item.change_amplification_chance_percent(buff_type, amount)
            for gem in item.socket_gems:
                gem.change_amplification_chance_percent(buff_type, amount)

    def change_all_items_crit_rate(self, amount: float) -> None:
        """changeAllItemsCritRate（Item.gd:5670-5673）：己方库存全体
        canBeEmpowered 物 changeCritChancePercent（Black Rook 被吃用）。"""
        for item in self.character().items:
            if item.can_be_empowered():
                item.change_crit_chance_percent(amount)

    # ------------------------------------------------------------ 查询面
    def get_trigger_priority(self) -> int:
        """getTriggerPriority（Item.gd:987-989）：默认 Normal=0（子类覆写）。"""
        return 0

    def has_tag(self, tag: str) -> bool:
        """hasTag（Item.gd:5354-5356 → ItemDescriptor.gd:305 tags
        bitfield；sim=CSV tags 列词表等价）。"""
        return tag in (self.spec.tags or ())

    def set_bag_of_stones(self) -> None:
        """setBagOfStones（Stone.gd:14：ammunition=9000 无限弹药）。
        Stone 弹药族（tags~Stone 武器：Stone/Artifact Stone*）注册前无
        弹药面（回退 Weapon 无限攻击 ≈ 9000 态）；Stone 弹药族注册批
        实装 1 发/场基态后覆写。"""
        return None

    def is_battle_rage_item(self) -> bool:
        return self.has_tag("BattleRage")

    def has_type(self, t: str) -> bool:
        return t in self.spec.types

    def can_use_stamina(self) -> bool:
        return self.spec.stamina_cost > 0

    def can_block(self) -> bool:
        """canBlock（Item.gd:3646-3648）：block>0 判定（挡格物面，供
        Amulet of Steel 等 canAffect 用）。"""
        return self.get_block() > 0

    def can_modify_chance(self) -> bool:
        """canModifyChance（Item.gd:3866-3868）：base chance>0（有触发率
        物品面，供 Amulet of Fortune canAffect 用）。"""
        return self.get_base_chance() > 0

    def mini_activate(self) -> None:
        """miniActivate（Item.gd:4495-4501）：激活小动画表现面 → v0 剪
        （真游戏亦无逻辑副作用——不产 activated 事件/activations 计数）。"""
        return None

    # ------------------------------------------------------------ 状态面
    def set_state(self, new_state, with_next_event: bool = False,
                  event=None) -> None:
        """Item.setState（Item.gd:4803-4805）：snapshotItemState（战斗日志
        快照/表现面裁剪）→ onStateChanged(newState)。"""
        self.on_state_changed(new_state)

    def on_state_changed(self, new_state) -> None:
        pass

    def add_metric(self, key: str, amount) -> None:
        """Item.addMetric（Item.gd:4170-4172 等价）：metrics 累加。"""
        self.metrics[key] = self.metrics.get(key, 0) + amount

    def check_trigger_count(self, limit: int) -> bool:
        """checkTriggerCount（Item.gd:4400-4409 直译）：判据
        `Util.time > triggersThisFrame`——Util.time=会话累计秒值
        （会话进入战斗时 ≫ 计数）⇒ 恒走重置分支（计数回 1）；权威
        战斗时序 §一 checkTriggerCount 行。时钟=loop.session_time（会话
        时钟下界近似；S5.433 O-04，旧实现用战斗事件钟 now）。"""
        t = self.ctx.loop.session_time
        if t > self.triggers_this_frame:
            self.triggers_this_frame = 1
            self.last_trigger_time = t
        else:
            self.triggers_this_frame += 1
            if self.triggers_this_frame > limit:
                return False
        return True

    def inflict_fatigue_damage(self, fatigue_increase: float = 1.0) -> None:
        """inflictFatigueDamage（Item.gd:4166-4168）：给对手加疲劳增伤 +
        立即结算一次疲劳伤害（Character.takeFatigueDamage）。"""
        opp = self.opponent()
        opp.add_fatigue_damage(fatigue_increase)
        opp.take_fatigue_damage(self)

    def get_metric(self, key: str) -> int:
        return self.metrics[key]

    def is_weapon(self) -> bool:
        """isWeapon（ItemDescriptor.gd:308-309）：Type.Weapon ∈ descriptor.
        types —— CSV 主类型词 Weapon/Melee Weapon/Ranged Weapon。"""
        return any(w in _WEAPON_MAIN_TYPES for w in self.spec.item_types)

    def is_melee_weapon(self) -> bool:
        """isMeleeWeapon（ItemDescriptor.gd:311-312）：Melee ∈ types ∧
        isWeapon。CSV 三段式主类型词 "Melee Weapon" 即 types[Weapon,Melee]
        （extraTypes 无 Melee/Ranged，全表核对）。"""
        return "Melee Weapon" in self.spec.item_types and self.is_weapon()

    def is_ranged_weapon(self) -> bool:
        """isRangedWeapon（ItemDescriptor.gd:314-315）：Ranged ∈ types 且
        isWeapon（Markswoman canAffect 用）。"""
        return self.is_weapon() and self.has_type("Ranged")

    def is_class_item(self) -> bool:
        """isClassItem（Item.gd:973-976 → ItemDescriptor.gd:163-165）：
        classes 非 Neutral(127) 且非 None(0)（Girl Power canAffect 用；
        职业位表=shop._classes_of，与商店同源）。"""
        from .shop import item_classes_bit
        return item_classes_bit(self.spec.name) not in (0, 127)

    def is_class_item_of(self, class_name: str) -> bool:
        """isClassItem(classIndex)（Item.gd:973-976 → ItemDescriptor.gd:
        153-158 isAvailableFor= bool(classes & classId)）：职业物且职业位
        命中（Laboratory canAffect Engineer 面用）。"""
        from .shop import _CLASS_BIT, item_classes_bit
        bit = _CLASS_BIT.get(class_name, 0)
        if bit == 0:
            return False
        return self.is_class_item() and bool(
            item_classes_bit(self.spec.name) & bit)

    def can_heal_or_lifesteal(self) -> bool:
        """canHealOrLifesteal（Item.gd:5363-5364）：descriptor 带名参数
        heal/lifesteal 任一存在（Inner Power canAffect 用）。"""
        return self.has_param("heal") or self.has_param("lifesteal")

    def uses_buffs(self) -> bool:
        """usesBuffs（Item.gd:5379-5380：usedStacks & Stack.Buff=254）。"""
        return bool(self.spec.use_bits & _STACK_BITS["Buff"])

    def get_rarity(self) -> str:
        """getRarity（Item.gd:3626-3627）：sim=CSV rarity 词
        （Uniquely Unique canAffect_secondary 用）。"""
        return self.spec.rarity

    def get_types(self) -> list[str]:
        """getTypes（Item.gd:3572-3573）：dynamicTypes.keys() + descriptor.types
        （sim=spec.item_types 物类词 + spec.types 伤害 flags；Bewitchment
        countTypes 用）。"""
        return (list(self.dynamic_types.keys()) + list(self.spec.item_types)
                + list(self.spec.types))

    def get_num_static_types(self) -> int:
        """getNumStaticTypes（Item.gd:3581-3582）：descriptor.getTypes()
        .size() —— 静态物类词数（不含动态类型/伤害 flags）。"""
        return len(self.spec.item_types)

    def get_num_distinct_affected_items(self, color: int = 0) -> int:
        """getNumDistinctAffectedItems（Item.gd:3565-3569）：受影响物按
        descriptor（sim=identifier）去重计数（Girl Power / Rainbow Potion
        Secondary·Tertiary 用）。color=0 Primary / 2 Secondary / 4 Tertiary。"""
        if color == 2:
            items = self.get_affected_items_secondary()
        elif color == 4:
            items = self.get_affected_items_tertiary()
        else:
            items = self.get_affected_items()
        seen: set[str] = set()
        for item in items:
            seen.add(item.get_name())
        return len(seen)
