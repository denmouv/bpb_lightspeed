"""sim.weapon —— Weapon 直译（S5.144 M1；Items/Weapon.gd 13 行全）。

Weapon.doCooldownEffect：useStamina 门控 → attack（dealDamage → opponent
takeDamage → activate(damageRes)）。伤害源在构造时经 DamageSource.setItem
确定（melee/ranged/effect flags 面，DamageSource.gd:44-73）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .damage import DamageSource
from .item import ItemBase

if TYPE_CHECKING:
    pass


class Weapon(ItemBase):
    """战斗内主动攻击武器（源码 Weapon 唯一通用子类）。"""

    def _make_damage_source(self) -> None:
        """Weapon._ready（Weapon.gd:3-5）：DamageSource().setItem(self)。"""
        ds = DamageSource()
        self.damage_source = ds
        ds.set_item(self)

    def is_weapon(self) -> bool:
        return True

    def attack(self, trigger_event=None):
        """attack（Weapon.gd:7-9）：dealDamage → activate(res)。"""
        res = self.deal_damage(trigger_event)
        self.activate(res)
        return res

    def do_cooldown_effect(self):
        """doCooldownEffect（Weapon.gd:11-13）。"""
        if self.use_stamina() == 0:  # StaminaResult.Sufficient
            self.attack()
