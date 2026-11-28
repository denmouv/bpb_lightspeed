"""sim.gdmath —— GDScript 数值语义帮助（R1 直译错误高危面）。

GDScript（Godot 3.x）与 Python 数值语义差异逐项处理：
  - round(x)：Godot 3 round = half away from zero（round(2.5)=3, round(-2.5)=-3）；
    Python round = 银行家舍入 → 必须自实现
  - ceil/floor：一致（Python math 同义，负方向一致）
  - clamp(x, min, max)：一致（Python 用 min/max 组合）
  - int(x) 截断向零
用法：伤害/治疗面所有 round() 直译点必须走 gd_round（Character.gd:574 抗性、
heal、applySpikes/applyVampirism、getMinDamage/getMaxDamage 等）。
"""

from __future__ import annotations

import math


def gd_round(x: float) -> int:
    """Godot 3 round()：half away from zero。"""
    return int(math.floor(x + 0.5)) if x >= 0 else int(math.ceil(x - 0.5))


def gd_clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def gd_int(x: float) -> int:
    """GDScript int()：向零截断。"""
    return int(x)
