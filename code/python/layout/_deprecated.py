# -*- coding: utf-8 -*-
"""S5.531：layout v1 弃用守卫（DeprecatedComponentError + 公开入口 guard）。

layout v1（手写评分体系：`score_v1` 五成分权重 / `greedy_v1` 贪心·束搜索·LNS /
`land_v1` 三阶段落地 / `cpsat_v1` 求解入口）**冻结弃用 2026-09-29**，
替代者 = layout v2（待建；目标 = 只用现行评分 θ/φ/I）。

语义（用户 2026-09-29 指令：标记弃用 + 归档 + 调用即报错）：
  * **import 不报错**——四模块仍可 import（历史装置可读元数据/白名单工具）；
  * **公开入口调用即抛 DeprecatedComponentError**——显式失败，禁止静默回退
    （工程原则 2：链路断了要红，不许悄悄换旧路）；
  * 白名单（纯机制/几何/建模工具，如 `score_v1.placement_cells`、
    `cpsat_v1.build_model`/`add_target_terms`、`greedy_v1.local_search`
    （须显式 objective_fn））**不在守卫面**，供 v2 复用。

去向：冻结快照（无守卫、可运行）在 `825/work/archive/layout_v1_20260929/`；
调用面与去向清单见 `825/报告/S5.530-5.539/S5.531-落地管线v1退役.md` §三。
"""

from __future__ import annotations

__all__ = [
    "DeprecatedComponentError",
    "guard",
    "FROZEN_AT",
    "SUPERSEDED_BY",
    "ARCHIVE_DIR",
    "REPORT_PATH",
]

FROZEN_AT = "2026-09-29"
SUPERSEDED_BY = "layout v2（待建）"
ARCHIVE_DIR = "825/work/archive/layout_v1_20260929"
REPORT_PATH = "825/报告/S5.530-5.539/S5.531-落地管线v1退役.md"


class DeprecatedComponentError(RuntimeError):
    """layout v1 公开入口被调用（组件已弃用，禁止新管线使用）。"""


def guard(component: str, entry: str) -> None:
    """公开入口首行调用：抛 DeprecatedComponentError（含组件名/版本/冻结日期/替代者/指引）。

    参数：component = 模块名（如 "score_v1"）；entry = 公开入口名（如 "score"）。
    """
    raise DeprecatedComponentError(
        "%s.%s 属 layout v1（手写评分体系）——已弃用（版本 v1，冻结日期 %s，替代者 %s）。"
        "禁止新管线调用；历史复现请用冻结快照 %s/%s.py；"
        "v2 接线范围与白名单见 %s §三/§五。"
        % (component, entry, FROZEN_AT, SUPERSEDED_BY, ARCHIVE_DIR, component, REPORT_PATH)
    )
