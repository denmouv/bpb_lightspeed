# -*- coding: utf-8 -*-
"""sim.versioning —— 批次 sim 版本戳（S5.432；训练批/读数批产物 meta 强制记录）。

口径（用户 2026-09-19 批准立项；来源 S5.430 §五 P0「版本治理」）：

  * 训练批与读数批（`crossset.py` / `matchup_matrix.py` / `scoring_table.py` / `l3_selfplay.py` /
    `eval/validity_audit.py`）产物 meta 必含 `sim_version`：{commit, dirty,
    version, generated_at}——回答「这份产物出自哪版 sim 代码、哪版机制
    口径」，防「训完又发现机制变了」的返工；
  * `commit` = 检出短哈希（`git rev-parse --short HEAD`）；
  * `dirty` = 工作区存在未提交改动（`git status --porcelain` 非空——含未跟踪
    文件；.gitignore 覆盖的运行时产物不计入）；
  * `version` = 显式 sim 版本（S5.486）：`version_for_commit()` 按锚点表区间
    归属；`"unknown"` = 无法归属（不猜）；
  * `generated_at` = 本地时区 ISO8601（`%Y-%m-%dT%H:%M:%S%z`，与各产物既有
    `created_at` 同格式）；
  * 非 git 环境 / git 不可用 / 查询超时 → `commit="unknown"`、`dirty=None`、
    `version="unknown"`（不硬崩；消费端按 unknown 处理，不猜、不回落）。

显式 sim 版本（S5.486；用户 2026-09-24 裁定「版本号不用 hash」）：

  * `SIM_VERSIONS` = 版本→commit 锚点表（含 released_at/说明；按发布顺序）——
    `1.0` = 冻结基线 `b467aa60`（2026-09-20，S5.432 冻结宣告）；`1.1` =
    `c5140b23`（2026-09-24，S5.486 阶段 2：G19-G22/D1 + Cursed 对齐；锚点=阶段 2
    首个机制变更 commit，发布由后一 commit 登记——自引用规避，见条目 detail）；
    `1.2` = `db7e6a7a`（2026-10-17，S5.653 收口：S5.643 DamChange 产出点平移 +
    S5.650 18 个 int 截断点 + S5.651 heal/overheal 接线；S5.652 零改动不登记）；
    `1.3` = 中间封存（2026-10-18，S5.655 层·秒积分首版；**无锚点**——同任务内追加
    T8 净化归因 ⇒ 冻结面再变，正式落地版=1.4；`commit=None` 防区间误命中）；
    `1.4` = `0f84ff55`（2026-10-18，S5.655：毒层归因改层·秒积分为主口径〔三口径并列〕
    + T8 净化归因〔命运三分〕——评估装置面，战斗语义零改动；**锚点=本版基线 commit**
    〔包门禁要求同 commit 发版 ⇒ 无法自指本 commit，偏差单点登记见 detail〕）；
    `1.5` = `8b2b2411`（2026-10-18，S5.656：观测窗口由单 `t_cap` 扩为**双 cap**
    `(t_cap, damage_cap)`、按回合查表（`sim/data/round_caps.json`，定档＝该档分布
    q90）＋右删失复用——仍是评估装置面，战斗语义零改动；锚点同样取本版基线 commit）；
  * `version_for_commit(commit)` = 区间归属：commit 为某锚点（短/全长前缀互匹）
    或其**后代** → 该版本（多锚点命中取表中最新）；早于全部锚点 / 与锚点无
    祖先关系 / 无法解析 → `("unknown", [错误])`；命中的版本为 pending，或
    commit 位于最新已发布版本之后的开放区间 → 附提示（不静默冒充已发布语义）；
  * `check_version(expect)` = 批次前置检查（`--expect-version`）：pending 版本、
    未知版本、检出归属 ≠ 期望 → 报错；提示（notes）非致命；
  * 记录层口径（S5.486；数据侧引用规范，供 S5.488 等消费方引用）——
    `version` 是**口径标签**（跨批可比、人可读），`commit`/`dirty` 是**构建锚**
    （定位产出代码与未提交改动），两者并存、缺一不可：
      ① 跨 `version` 的读数**不得静默合并**（本机制存在的理由）；
      ② pending 版本（`released_at=None`）**不得作为批/冻结基准**
         （`check_version` 硬拒绝——未发布语义不承担基准责任）；
      ③ 机制变更合入 mainline 时**须同步登记对应版本的 commit 锚点**
         （`released_at` 可暂空）——登记前，变更的后代 commit 仍按上一版本
         区间归属（本机制无法自动识别未登记的变更；冻结期批若需严格排除，
         用 `--expect <冻结基线>` 精确核对）；
      ④ 无 `version` 字段的存量产物 = 未标记（按 unknown 对待，不回填、不猜；
         补登流程见 S5.488）。

批产物 VERSION 卡（S5.449；`write_batch_version`）：

  * 跑批工具在**产物根**落 `VERSION.json` = {schema, tool, sim_version,
    corpus_sha256, plan_sha256, spec_sha256, generated_at}——一条命令定位
    「批 → 代码/语料/计划/规格」各锚；三锚恒存在（该工具无此概念时值 = null，
    不回填、不猜），给了非 64 位小写 hex → 硬报错（防把路径当哈希）。
  * 落点（S5.449 接入）：`eval/ablation_batch.py run`（corpus=plan 语料 /
    plan=plan.json / spec=plan params）、`sim/matchup_ir.py build`（corpus=corpus
    全库 hash / plan=null / spec=build config）、`eval/layout_term.py rebuild`
    （corpus=null / plan=输入 retained 组表 / spec=重建 config）与 `layout_term.py
    eval`（spec=特征面清单 / data 锚进 extra）。
  * **允许的字段变体**：先定稿后跑批的产物（如消融批 `rows.meta.json`）meta 用
    `sim_version`（跑批时戳，产出该产物的代码）+ `sim_version_plan`（定稿时戳）
    成对出现；标准 `sim_version` 键恒为「产出该产物的代码」时戳。

哈希口径（S5.621；资产版本卡 sha 单点）：

  * `sha256_file` = **原始字节** sha256（流式）——批产物 VERSION 卡锚点 /
    **评分表数据面**（表在运行时数据面、不入 git、无 EOL 风险；属显式登记的
    口径例外，见 `825/权威/设施版本与可追溯性.md`）；
  * `canonical_bytes` / `canonical_sha256` / `canonical_sha256_file` =
    **CRLF→LF 规范化**内容 sha256（**设施资产卡唯一口径**）——`eval.kma` /
    `layout.solver_facility` / `layout.protocol_version` 共用本单点实现
    （S5.621 收敛；三家无本地副本），跨 Windows/autocrlf/gitattributes/checkout
    稳定；裸 `sha256sum` 仅在 LF 检出下与之等同；
  * 两者并存、不互相替代：raw 面向运行时数据面，canonical 面向随 git 入库的
    资产/源码面。

用法::

    from sim.versioning import (sha256_json, sim_version, write_batch_version,
                                write_sim_version)

    doc["sim_version"] = sim_version()              # 写进产物 meta
    write_sim_version(os.path.join(out_dir, "sim_version.json"))   # 批次落盘
    write_batch_version(out_dir, corpus_sha256=sha, plan_sha256=sha2,
                        spec_sha256=sha256_json(params),
                        tool="eval/foo.py run")     # 产物根 VERSION.json 卡

CLI（机制冻结窗口批次启动前置检查；rc≠0 即不得启动批）::

    python -m sim.versioning                                     # 打印当前版本戳
    python -m sim.versioning --expect-version 1.0 --require-clean  # 版本口径（S5.486）
    python -m sim.versioning --expect <冻结基线> --require-clean     # 精确 hash（S5.432）

自检：`sim/test_s5432_versioning.py`。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

# git 子进程超时（秒）：网络盘/大仓库下 rev-parse/status 偶慢 → 超时按不可用记账
GIT_TIMEOUT_S = 10.0

# 非 git 环境 / git 不可用 / 无法归属版本时的占位（dirty=None；不猜）
UNKNOWN_COMMIT = "unknown"
UNKNOWN_VERSION = "unknown"

# ---------------------------------------------------------------------------
# 显式 sim 版本锚点表（S5.486；用户 2026-09-24「版本号不用 hash」）
#
# 字段：version（显式版本串）/ commit（该版本语义生效点；None=锚点未登记）/
# released_at（正式发布日期；None=pending）/ summary（一句话）/ detail（说明）。
# 表按发布顺序排列，`version_for_commit` 取「命中锚点中表中最后一个」。
# 变更纪律：机制语义变更合入 mainline 时必须登记新版本的 commit 锚点
# （released_at 可暂空）——见模块 docstring「记录层口径」③。
# ---------------------------------------------------------------------------
SIM_VERSIONS: tuple[dict[str, Any], ...] = (
    {
        "version": "1.0",
        "commit": "b467aa60",
        "released_at": "2026-09-20",
        "summary": "机制冻结基线（S5.432 冻结宣告；S5.433 保真 P2 收口）",
        "detail": (
            "b467aa60 时点的战斗/商店/整局机制面（全量 pytest 3308 passed）。"
            "冻结期内登记的语义中性例外（S5.438 商店面修复；S5.441/S5.479/"
            "S5.484 评估装置扩展）仍属 1.0 系。"
        ),
    },
    {
        "version": "1.1",
        "commit": "c5140b23",
        "released_at": "2026-09-24",
        "summary": (
            "G19（Cheese/Mananana Food 速度网）+ Poison Bow 弓族注册修复 + "
            "G21/G22（Poison Dagger/Thunder Drake 继承链）+ D1 主名单 distinct "
            "去重 + Cursed Dagger 对齐 + 1.0 后语义中性例外"
        ),
        "detail": (
            "锚点 c5140b23（S5.486 阶段 2 修复提交，released_at 由后续 commit "
            "登记——自引用规避，版本语义在后代 commit 上生效）。合入内容："
            "① G19：Cheese(203)/Mananana(465) 继承 FoodFamilyItem"
            "（Food.gd:4-9 速度网）；② Poison Bow 弓族注册修复（Bow.gd:9-16"
            "onWeaponAttacked 累积受影响武器命中）；③ G21 Poison Dagger → "
            "DaggerItem（Dagger.gd:4-9 眩晕额外攻击）；④ G22 Thunder Drake → "
            "Weapon（ThunderDrake.gd:1 damageSource/doCooldownEffect）；"
            "⑤ D1 主名单 distinct 去重（Inventory.gd:320-333/347-351；"
            "HeavyDrinking/SpiritBells/GirlPower/MercuryElemental）；"
            "⑥ Cursed Dagger 继承链对齐（行为等价非缺口）；⑦ 1.0 后登记的"
            "语义中性例外（S5.438/441/452/464/479/484 等）。"
            "发布证据：全量 pytest 3632 passed/5 skipped；S5.484 2a/2b 受影响"
            "夹具重跑 + 对照逐位 + S5.378 边 203→5 A/B（S5.486 报告 §四/§五）。"
        ),
    },
    {
        "version": "1.2",
        "commit": "db7e6a7a",
        "released_at": "2026-10-17",
        "summary": (
            "1.1 后的三项 sim 语义变更：S5.643 `DamChange` 事件产出点平移 + "
            "S5.650 18 个 int 截断点按 vanilla 对齐 + S5.651 `Item.metrics` "
            "heal/overheal 接线（S5.652 末刻事件面核查=零改动，不登记）"
        ),
        "detail": (
            "锚点 db7e6a7a（S5.651 的 merge 点＝本轮 sim 语义最后一个生效点；"
            "released_at 由后续 commit 登记——自引用规避，版本语义在后代 commit "
            "上生效）。合入三项"
            "① S5.643（2026-10-16，`ae25e83b`）：`DamIncrease(18)`/"
            "`DamReduction(17)` 事件产出点按 vanilla 平移——新增 "
            "`CombatLogSim.create_event_dam_change`，`Character."
            "change_damage_resistance` 补 `item is not None` 守卫；vanilla 该产出点"
            "运行时不可达（`Core/Character.gd:1371-1379`，全源 28 处调用点无一传 "
            "item），故 sim 事件流不变；同批记录面语义对齐（amount 取反 / "
            "isPercent 恒写 / duration·type 仅非 None 写 / 无 setTarget）。"
            "② S5.650（`2f46122a`）：18 个 int 截断点（5 文件 `sim/damage.py`/"
            "`sim/character.py`/`sim/item.py`/`sim/buff.py`/`sim/families.py`）按 "
            "GDScript 3.6「int 收 float ⇒ 向零截断」语义对齐，唯一截断算子 "
            "`gdmath.gd_int`；含字段写入面 9 组 + 形参面 2 处，刻意未动的面见报告 "
            "§二·3；288+504 场 A/B（胜负/时长/事件流 sha1）逐位零差异——现行盘面"
            "这些落点实参全为整值。"
            "③ S5.651（`db7e6a7a` 锚点本身）：`Item.metrics` heal/overheal 按 "
            "vanilla 接线（`Core/Character.gd:752-763` 常规治疗 + `:788-789` 复活"
            "出口；非 Item origin 走 `CombatLog.snapshotMetric` 角色级内存时间轴 ⇒ "
            "不写物品 metrics）；96 场 A/B 事件流五面逐位相同，仅新增 metrics 两键"
            "（闭合 heal 752/752+752/752+784/784 差 0）。"
            "④ S5.652（末刻事件面）＝**判定零改动、语义中性，不计入本版内容**。"
            "**诚实声明**：1.1→1.2 窗口（2026-09-24 → 2026-10-17）内产生的数据集/"
            "读数带的是 commit 级戳（`sim_version.commit`）而非版本级戳——该窗口内"
            "的 `sim_version.version` 仍归属 1.1（未登记锚点期间，本机制无法自动"
            "识别未登记变更）；跨该窗口比对必须以 commit 戳为准，不得按版本标签"
            "当同语义。发布证据：全量 pytest 4353 passed/120 skipped/6 failed"
            "（6 例＝坑 S5634-4 环境性，与基线同集）；三项各自的零差异 A/B 与"
            "数据面见 S5.643/S5.650/S5.651 报告与 S5.653 报告 §三 影响面清单。"
        ),
    },
    {
        "version": "1.3",
        "commit": None,
        "released_at": "2026-10-18",
        "summary": (
            "S5.655 中间封存（被 1.4 取代，无锚点）：毒层归因层·秒积分首版"
            "（同任务内追加 T8 净化归因 ⇒ 冻结面再变，正式落地版=1.4）"
        ),
        "detail": (
            "**本版未进入任何产出**：S5.655 先落地『层·秒积分』主口径并封存（账本 seq=44，"
            "sha fca393f6…），随后用户 2026-10-18 追加 T8『净化归因显式记账』要求 ⇒ "
            "`sim/sandbag.py` 冻结面再次变化 ⇒ 按冻结语义（改了就发新版本）封为 1.4。"
            "为防区间归属误命中，本版 `commit=None`（无锚点 ⇒ `version_for_commit` 不会"
            "把它派给任何 commit；正式语义看 1.4）。教训登记（S5655-2）：包门禁下 "
            "`record` 应作为**收尾最后一步**，否则中间封存必然多一版。"
        ),
    },
    {
        "version": "1.4",
        "commit": "0f84ff55",
        "released_at": "2026-10-18",
        "summary": (
            "S5.655：毒层归因改「层·秒积分」+ T8 净化归因（`sandbag.py` 三口径并列 + "
            "命运三分）——评估装置/读数面语义变更（用户 2026-10-17 裁决 S5.649-D1 + "
            "2026-10-18 追加 T8），战斗与事件流零改动"
        ),
        "detail": (
            "锚点 0f84ff55 = 本任务 worktree 基线 commit（S5.663 收口后的 mainline "
            "tip）。**锚点选择与已知偏差（诚实登记）**：包门禁"
            "（`facility-package-gate`）要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，"
            "而 `version_for_commit` 的锚点必须是**已存在**的 commit（自引用规避，"
            "与 1.1/1.2『锚点=先前机制变更点、released_at 由后代 commit 登记』同族）。"
            "两者叠加 ⇒ 本版无法把自身 commit 写成锚点，退取「基线 commit」为区间起点。"
            "由此**唯一的归属偏差**：在 0f84ff55 这一单点上 `version_for_commit` 归属 "
            "1.4，而该 commit 的 `sandbag.py` 仍是 1.2 面（其后代 commit 归属正确）——"
            "登记于此，读该 commit 的产物须以 commit 戳为准。"
            "版本内容（唯一改动面 `825/code/python/sim/sandbag.py`）："
            "① 毒层归因主口径由『tick 时点按当时生效层数的来源份额分摊』改为**层·秒积分** "
            "`毒伤 = ∫k·层数(t)dt`、按来源拆 `∫k·层数ᵢ(t)dt`（时间加权：区间内层·秒"
            "份额分配，且只在该 tick 时点仍在场的来源之间分）；原分摊口径保留为**对照列** "
            "`by_source_proportional`、last-writer 保留为**诊断列** `by_source_last_writer`"
            "（字段只增不改）。"
            "② T8 净化归因：在场层·秒按**命运三分**——存活／被净化／临时层超时到期"
            "（`by_source_{survived,cleansed,expired}_stack_seconds`），恒等式 "
            "`∫层数ᵢdt = 存活ᵢ + 净化ᵢ + 超时ᵢ`；扣层按扣层时刻在场层数份额摊到来源"
            "（`Buff.gd` 只报总量、随机净化不可观测 ⇒ **口径假设**，非可归因事实）；"
            "**被净化层·秒不折算伤害**（只作诊断列与评分层读取口）。"
            "守恒：`Σ来源层·秒 = ∫层数dt`、`Σ来源毒伤 + 未归属 = Σ tick 毒伤`"
            "（缺口逐场登记，禁归一化）。战斗/商店/整局语义与事件流**零改动**"
            "（`sim/sandbag.py` 只读 `SimEngine.run()` 输出，全仓无生产路径 import 它）；"
            "测试面 `sim/test_*.py` 不入冻结面（S5.659 D3）。"
        ),
    },
    {
        "version": "1.5",
        "commit": "8b2b2411",
        "released_at": "2026-10-18",
        "summary": (
            "S5.656：观测窗口从单 `t_cap` 扩为双 cap `(t_cap, damage_cap)`、两者"
            "按回合定档（定档由 sim 同回合盘分布 q90 给出，禁倒推）＋右删失复用"
            "——`sandbag.py` 读数面语义变更（用户 2026-10-17 裁决 S5.649-D3），"
            "战斗/事件流零改动"
        ),
        "detail": (
            "锚点 8b2b2411 = 本任务 worktree 基线 commit（S5.655 收口后的 mainline "
            "tip）。**锚点偏差（同 1.4 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ "
            "同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**"
            "的 commit（自引用规避）⇒ 取基线 commit 为区间起点；由此唯一偏差＝在 "
            "8b2b2411 这一单点上归属 1.5 而它的 `sandbag.py` 仍是 1.4 面（其后代 "
            "commit 归属正确）。"
            "版本内容（改动面＝`825/code/python/sim/sandbag.py` + 新增数据文件 "
            "`825/code/python/sim/data/round_caps.json`）："
            "① 双 cap 窗口：`t_eff = min(t_cap, t_at(累计伤害≥damage_cap), t_end)`，"
            "累计伤害＝双侧命中类事件 `damage` 之和（只读事件时刻，禁反推/插值）；"
            "② 定档表 `bpb.round_caps.v1`：18 回合档，`t_cap`/`damage_cap` 取该档 "
            "sim 同回合盘分布（冻结 cache 真实排位阵容 `rating≥300`、每档 48 对×2 seed）"
            "的 q90（最近秩朝上取整 ⇒ 覆盖率≥0.9），覆盖率 0.917–0.979（单维）、"
            "共覆盖 0.833–0.917 如实登记；③ 产物形状：`windows` 新增 "
            "`r<回合>:<t_cap>/<damage_cap>` 键（`caps` 内含两 cap + 覆盖率 + n），"
            "**时间维单 cap 键与全部既有字段逐位不变**（「只增不改」实测 data_sha256 "
            "相同）；`meta.round_caps`/`round_caps`/`run_summary.dual_windows` 新增；"
            "④ 右删失复用既有 `right_censored` 语义（`t_eff<t_end` 且窗口末层>0），"
            "**禁补全/外推**；两 cap 同刻（`|Δt|≤0.25s`）都到 ⇒ `both_simultaneous`，"
            "逐场 `cap_delta_s` 记录谁先到。战斗/商店/整局语义与事件流**零改动**"
            "（全仓无生产路径 import `sim.sandbag`）；测试面 `sim/test_*.py` 不入冻结面。"
        ),
    },
    {
        "version": "1.6",
        "commit": "cd3b3d06",
        "released_at": "2026-10-19",
        "summary": (
            "S5.666：扣层来源按 `origin` 拆四列（净化／兑换／衰减／超时）＋逐件扣层"
            "台账——`sandbag.py` 读数面只增不改（用户 2026-10-19 裁决：**禁加事件字段**），"
            "战斗/事件流零改动"
        ),
        "detail": (
            "锚点 cd3b3d06 = 本任务 worktree 基线 commit（S5.656 收口后的 mainline "
            "tip）。**锚点偏差（同 1.4/1.5 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ "
            "同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**"
            "的 commit（自引用规避）⇒ 取基线 commit 为区间起点；由此唯一偏差＝在 "
            "cd3b3d06 这一单点上归属 1.6 而它的 `sandbag.py` 仍是 1.5 面（其后代 "
            "commit 归属正确）。"
            "版本内容（改动面＝`825/code/python/sim/sandbag.py`）："
            "① 四列 `LOSS_CAUSES = (cleansed, exchanged, decayed, expired)`——分类"
            "**只在读数层**按 Stack 事件的 `origin` + 既有 param 做（原版 "
            "`CombatLog.gd:722-750 createEvent_Stack` 的 param 只有 "
            "`amount`/`used`/`reflected`，无独立『净化』事件：净化＝负 amount 事件 + "
            "origin=净化物品；vanilla 事件面**一个字段都不加**）；"
            "② 登记表 `POISON_LOSS_SOURCES`＝vanilla 1.1.9b `Items/**` 全量扫描 + "
            "`extends` 继承闭包（528 脚本 → 27 命中 → 32 物品名），单测每次重扫核对"
            "集合相等；`timeout` param ⇒ `expired`（优先级最高）；origin 未知/非物品 ⇒ "
            "`decayed`（兜底，禁摊进净化）；"
            "③ 产物只增不改：新增 `by_source_loss_cause_stack_seconds`/"
            "`loss_cause_stack_seconds_total`/`loss_causes_by_cause`/`loss_by_origin`"
            "（逐件扣层台账）/`loss_events`/`loss_cause_residual`/"
            "`fate_residual_four`/`attribution.loss_cause_registry` 与窗口面同名字段；"
            "**既有字段逐位不变**（`by_source_cleansed_stack_seconds` 仍是广义扣层"
            "＝净化+兑换+兜底；剔除新增字段后 data_sha256 与 1.5 产物相同，实测"
            " d12_real 与 D0 两盘）；"
            "④ 恒等式 `∫层数ᵢdt = 存活ᵢ + 净化ᵢ + 兑换ᵢ + 衰减ᵢ + 超时ᵢ` 逐场残差"
            "≤3.4e-13（浮点结合律，相对 2e-17）+ `cleansed(broad)=三列和` 残差≤1.4e-14。"
            "战斗/商店/整局语义与事件流**零改动**（全仓无生产路径 import "
            "`sim.sandbag`）；测试面 `sim/test_*.py` 不入冻结面（S5.659 D3）。"
        ),
    },
    {
        "version": "1.7",
        "commit": "d9e42736",
        "released_at": "2026-10-19",
        "summary": (
            "S5.667：木桩装置扩成三类（无限血桩／每回合平均桩／专项桩）——**桩侧不摆"
            "物品**，桩方自由度与激励由白盒驱动器注入；新增桩档表 "
            "`sim/data/dummy_tiers.json` 与「上毒速率×净化速率×窗口」三维表读数面"
        ),
        "detail": (
            "锚点 d9e42736 = 本任务 worktree 基线 commit（S5.665 合并后的 mainline "
            "tip）。**锚点偏差（同 1.4/1.5/1.6 族，诚实登记）**：包门禁要求"
            "『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的"
            "锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点；"
            "唯一偏差＝在 d9e42736 这一单点上归属 1.7 而它的 `sandbag.py` 仍是 1.6 面"
            "（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/sandbag.py`＋新增 `sim/data/dummy_tiers.json`）："
            "① 板面 `bpb.sandbag.board.v1` 的 board 允许可选 `dummy` 块"
            "（`tier` + 参数向量；未知键/未知档/`dummy_health`≠档位 health ⇒ 硬报错，"
            "无默认档回落）；无 `dummy` 块时行为与 1.6 逐位一致；"
            "② 白盒驱动 `WhiteboxDriver`（`ItemBase` 子类，**不是游戏物品**：无 gid、"
            "无摆放、无 catalog 行）把参数翻译成 vanilla 机制调用——回血"
            "`gain_regeneration`（env 102 时钟）、护甲 `gain_block`（初始+每秒补充）、"
            "净化 `lose_poison`（与 `cleansePoison` 同一条底层路径）、出伤"
            "`take_damage(chip)`、上毒 `gain_poison`；周期＝`ctx.register` 自链，"
            "相位偏移可配（`*_offset_s`）；"
            "③ `wb:` 前缀 origin 从**物品面**剔除（roster/features/closure 闭合判据），"
            "事件仍全量留在 `effects`；`wb:cleanse` 登记为 `cleansed` 并标 "
            "`loss_by_origin[*].whitebox=true`（vanilla 32 项登记表**不动**）；"
            "④ 桩档表 `bpb.dummy_tiers.v1`（25 档）：血上限取真实语料 "
            "`rounds[r].health`（确定性值，非均值）；回血/护甲/出伤/净化缺真实字段 ⇒ "
            "**红项置 0**（坑 S5656-1），不编造真实平均；专项档（cleanse_lo/mid/hi、"
            "regen_hi、armor_hi、strike_hi）是装置参数档；"
            "⑤ 产物只增不改：新增 `boards[].dummy`/`fights[].whitebox`/"
            "`fights[].dummy`/`meta.dummy_tiers`/`meta.whitebox` 与 "
            "`loss_by_origin[*].whitebox`；剔除新增字段后 data_sha256 与 1.6 产物相同"
            "（实测 d12_real 与 D0 两盘，identical=True）；"
            "⑥ 恒等式逐场 `max|fate_residual_four| ≤ 2.3e-13`（浮点结合律）。"
            "战斗/商店/整局语义与事件流**零改动**；测试面 `sim/test_*.py` 不入冻结面。"
        ),
    },
    {
        "version": "1.8",
        "commit": "ddcd147a",
        "released_at": "2026-10-18",
        "summary": (
            "S5.677：读数窗口键加**装置（device）维度**（`<device>|<窗口后缀>`）——"
            "木桩读数与真实对局读数在结构上不可误混；`bpb.readout.v1`→`v2`"
            "（breaking：窗口键命名空间变更，数值口径不变）"
        ),
        "detail": (
            "锚点 ddcd147a = 本任务 worktree 基线 commit（S5.674 收口后的 mainline "
            "tip）。**锚点偏差（同 1.4/1.5/1.6/1.7 族，诚实登记）**：包门禁要求"
            "『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的"
            "锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点；"
            "唯一偏差＝在 ddcd147a 这一单点上归属 1.8 而它的 `sandbag.py` 仍是 1.7 面"
            "（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/sandbag.py`；数据文件**零改动**——桩档表与定档表"
            "都不动）："
            "① 窗口键＝`<device>|<后缀>`，装置是第一维且**恒存在**：`real`（真实对局："
            "无 `dummy` 块且 `o_rows` 非空）／`inf`（`tier.kind=infinite`）／`avg`"
            "（`kind=round_average`，回合仍在后缀 `r<n>`）／`spec:<档名>`"
            "（`kind=special`）／`spec:d0`（无 `dummy` 块且无对手的白板桩，**不冒充** "
            "`real`）；判定是全函数（`resolve_device()`），`dummy` 块与 `o_rows` 同时"
            "出现 ⇒ 硬报错；后缀沿用旧形（时间维 `format(cap,'g')`／`inf`；双 cap "
            "`r<n>:<t_cap>/<damage_cap>`）；"
            "② 窗口**先按装置分组**再生（`aggregate_fights`）：同一盘同一 cap 在两台"
            "装置下键不同、场次不互相覆盖（旧形状下 `windows['30']` 会把木桩与真实"
            "对局的场次聚到一起）；"
            "③ 产物：`schema bpb.readout.v1→v2`、新增 `meta.devices`（装置清单："
            "板/场数）、`meta.device_caps`（cap 口径：不随装置换值）、"
            "`boards[].device`、`fights[].device`、`windows[*].device`、"
            "`round_caps.devices`/`caps_provenance`、`axis.window.dual_cap.device_sep/"
            "devices/caps_provenance`；`validate_readout()` 新增装置硬校验"
            "（无装置前缀的窗口键＝结构错误）；"
            "④ 审计面：新增 `device_rollback_view()`（**只增不改判据用**的回滚投影，"
            "多装置产物撞键即报错；不是读写兼容层——生产路径只认新形状）；"
            "⑤ 只增不改：剔除装置维度与新增字段后 data_sha256 与 1.6/1.7 产物逐位相同"
            "（实测 d12_real〔real〕与 D0〔spec:d0〕两盘 identical=True），两跑同 sha。"
            "战斗/商店/整局语义与事件流**零改动**（全仓无生产路径 import "
            "`sim.sandbag`）；测试面 `sim/test_*.py` 不入冻结面。"
        ),
    },
    {
        "version": "1.9",
        "commit": "27b65b42",
        "released_at": "2026-10-19",
        "summary": (
            "S5.687：新增 `sim/stimulus_pool.py`（激励基池 v1 构建/加载/校验工具："
            "回合 1–18 × 7 职业 × rating 分档分层抽样 + 台账原子→12 机制族映射 + "
            "自包含池 schema/manifest 冻结）。**纯新增工具模块**，不触碰任何"
            "战斗/商店/整局/评分语义实现"
        ),
        "detail": (
            "锚点 27b65b42 = 本任务分支首个 commit（含 `sim/stimulus_pool.py` 与"
            "`sim/test_s5687_stimulus_pool.py`；后者不在冻结面）。**锚点偏差"
            "（同 1.4/1.5/1.6/1.7/1.8 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ "
            "同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**"
            "的 commit（自引用规避）⇒ 取本任务 commit 为区间起点，唯一偏差＝该单点"
            "归属 1.9 而其 `versioning.py` 自身仍是 1.8 文本（其后代 commit 归属正确）。"
            "版本内容：`sim/stimulus_pool.py`（2,000+ 行）："
            "① 语料只读 + 冻结副本构建（pre/post `corpus_sha256` 记录，采集链写入不影响池）；"
            "② 分层：回合 1..18 × 7 职业 × 档 A300-399/B400-479/C480-549/D>=550（E 200-299 对照单独目录）；"
            "③ run 键唯一 + 盘面 IR 身份去重（`graph_key+side_ctx`）；"
            "④ 台账原子（`eval/capability/tables/atoms.jsonl`）→ 12 机制族声明式映射"
            "（2,813/2,888 覆盖；未映射 75 条按原因登记）；"
            "⑤ manifest 自包含（rows/sockets/pd 写全）+ VERSION/coverage/plan/README；"
            "⑥ CLI `build/scan/verify/verify-rows/coverage/resign`，路径走参数或 `BPB_ROOT`。"
            "**战斗/商店/整局语义与事件流零改动**（无生产路径 import 本模块；"
            "测试面 `sim/test_*.py` 不入冻结面）。"
        ),
    },
    {
        "version": "1.11",
        "commit": "f3c1cba7",
        "released_at": "2026-10-19",
        "summary": (
            "S5.682（1.11 = 并入 mainline 后重封，含 S5.687 `sim/stimulus_pool.py`）：受影响名单口径从「星格命中**名字集** ∩ 本侧同名全部实例」改为"
            "「逐格命中的**实例槽位集**」（vanilla `getItemsInAffectedCells` 语义）。"
            "breaking：同名多件盘面的受影响作用域变化（真实语料 r1-4 主池 45.2% 盘面有差异）"
        ),
        "detail": (
            "锚点 f3c1cba7 = 本任务 worktree 基线 commit。**锚点偏差（同 1.4-1.9 族，诚实登记）**："
            "包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` "
            "的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点。"
            "版本内容："
            "① `board_parse.affected_names*` → `affected_slots*`（返回 placements 下标，**不做同名去重**）；"
            "② `ItemSpec.affected/affected_secondary/tertiary` 收**实例槽位（int）**，传 str 即硬报错；"
            "`ItemBase._inst_index` = 本侧构造序（= placements 序 = `character.items` 序），"
            "`SimEngine._instantiate` 尾自检序一致性；"
            "③ `get_affected_items`/`_raw`/`_secondary`/`_tertiary` 全部按槽位匹配；"
            "④ 下游同步：`complete_graph`/`layout_ir`/`activation_graph` 边按实例建、"
            "`graph_translate.full_keys` 去掉 name2i 末实例投影、`ablation.cmd_edges` 输出槽位键、"
            "`edge_lab.cut_slots_in_spec`/`set_affected_in_spec`（名字→槽位在工具边界一次性换算）、"
            "`layout/gate_eval` 改实例集口径（坑 S5679-1 关闭）；"
            "⑤ 读数/回归面：duel3 事件流 golden 与 s5656 基线按新口径重登记"
            "（旧件归档 `.pre-s5682`）"
        ),
    },
    {
        "version": "1.12",
        "commit": "5c0de17a",
        "released_at": "2026-10-20",
        "summary": (
            "S5.701：白盒桩 strike 出伤通道由「恒 0」改为「等于配置速率」＋ sandbag "
            "板面文档接受 `sockets` 并透传 `ablation.build_side`（逐行对齐硬校验）。"
            "**战斗语义与事件流零改动**（非该通道读数逐位不变）"
        ),
        "detail": (
            "锚点 5c0de17a = 本任务 worktree 同步后的基线 commit。**锚点偏差"
            "（同 1.4-1.11 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit"
            "（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.12 "
            "而其 `versioning.py` 自身仍是 1.11 文本（其后代 commit 归属正确）。"
            "版本内容（全部在 `sim/sandbag.py`，评估装置面）："
            "① **白盒 strike 出伤恒 0 修复**——根因＝`Character._rand_damage` 对 "
            "`is_attack()` 且 `origin` 为 `ItemBase` 的伤害源按 `ItemSpec.min_dam/"
            "max_dam` **重算**（`item.get_min_damage`），而 `_wb_spec` 造的白盒 spec "
            "无伤害面（默认 0）⇒ 配置发量被覆盖成 0；修法＝`WhiteboxDriver` 增 "
            "`_pulse_damage`（本脉冲配置发量）并覆写 `get_min_damage()/"
            "get_max_damage()` 返回它，即把配置发量作 **min==max 零宽区间**出口"
            "（`rand_int_range` 掷骰不改值，**RNG 消耗与修前同形** ⇒ 无随机面漂移），"
            "`_pulse` 的 WB_STRIKE 分支先写 `_pulse_damage` 再 `set_damage`，"
            "余量累积口径（`_acc`）不变；通道意义＝护盾 `damage_blocked`、"
            "吸血/尖刺等「被出伤激励」的读数从结构性不可判变可观测"
            "（实测：桩侧 5 dmg/s、26 脉冲 ⇒ `amount_applied=130.0`；"
            "Wooden Buckler `damage_blocked=45.0`，修前恒 0）；"
            "② **sockets 入板面文档**——新增 `_as_sockets`（逐行对齐硬校验：长度=="
            "该侧 rows 数、每行 `null` 或非空宝石名列表，形状错即 `SandbagError`，"
            "不静默补 `null`/不截断）；`validate_board_doc` 硬校验 `p_sockets/"
            "o_sockets`；`normalize_board` 仅在给出时显式化（缺省不落键 ⇒ 既有产物"
            "形状逐位不变）；`build_sides` 透传 `sockets=` 到 `ablation.build_side`"
            "（S5.699 §三·7 官方装配面）。"
            "**红线遵守**：A-2（在 `sim/damage.py:apply_damage_reduction` 发 "
            "`DamReduction` 事件）经第一源核对判为口径冲突（vanilla 该函数零事件产出；"
            "17 号是 `createEvent_DamChange` 的『伤害修正变更』语义）⇒ **未改一行代码**，"
            "待用户裁（D0226）；`sim/test_*.py` 不入冻结面（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.13",
        "commit": "5019e8bf",
        "released_at": "2026-10-20",
        "summary": (
            "S5.697：激励基池 **v1.0→v1.1** 工具面（`sim/stimulus_pool.py`）——覆盖统计由"
            "「只数 `rows`」改为「`rows(gid) ∪ sockets(宝石名→CSV gid)`」，`coverage.json` 增"
            " `gems` 分块（34 颗逐颗计数/含宝石盘率/未知名硬报错），盘面级 12 机制族标签并入"
            "镶嵌宝石族；**战斗/商店/整局/评分语义与事件流零改动**（池是派生数据工具，"
            "不在任何生产战斗路径上）"
        ),
        "detail": (
            "锚点 5019e8bf = 本任务 worktree **同步后的**基线 commit（首次基线 17863634；"
            "S5.702 收口后 `init_task` sync 至 5019e8bf，取最新基线以保证区间起点正确）。"
            "**锚点偏差（同 1.4-1.12 族，诚实登记）**："
            "包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` "
            "的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，"
            "唯一偏差＝该单点归属 1.13 而其 `versioning.py` 自身仍是 1.12 文本（其后代 commit 归属正确）。"
            "版本内容（全部在 `sim/stimulus_pool.py`，池工具面）："
            "① **覆盖口径修正**——v1.0 只统计 `manifest.rows`（顶层物品 gid），漏了镶嵌宝石；"
            "实测池内 1,681/2,689 盘至少带一颗宝石、Perfect Sapphire 出现 62 次却被登记成"
            "「未见」；修法＝`gem_name_to_gid()`（34 颗硬校验：`DescriptorDB.gem_by_index` 名 ↔ "
            "CSV `type==Gem` 行序 gid，逐颗双向核对，任一不符 `PoolError`）+ `gem_gids_of_board()`"
            "（未知名硬报错，禁静默丢宝石）⇒ `coverage.items` 的 ≥1/≥5/门控三指标按"
            "「rows ∪ sockets」重算；"
            "② **`gems` 分块**（`coverage.json`，schema `bpb.stimulus.coverage.v1`→**v2**）："
            "逐宝石 count/n_boards、含宝石盘数与占比、未见宝石清单、`family_labels` 状态"
            "（台账含全部 34 颗 gid ⇒ `present`；缺失则逐颗登记，禁当 0）；"
            "③ **族标签并入宝石族**——`families_of_board()` = 顶层物品族 ∪ 镶嵌宝石族；"
            "旧清单（漏算宝石族）不再被静默沿用：`coverage.families.label_mismatch` 逐盘登记差异；"
            "④ **增量发版命令 `relabel`**——不读语料、只重算族标签与覆盖，成员/盘面 "
            "`rows,sockets,pd`/逐盘 sha/`plan.json` **逐位不变**，旧池目录零改写，新目录 "
            "`VERSION.json` 记 `derived_from`（源版本/源 manifest sha/变更盘数）；"
            "⑤ `verify_pool` 增 sockets 结构校验（None 或字符串列表）与宝石名白名单校验"
            "（未知名报红）；"
            "**边界**：`sim/test_*.py` 不入冻结面（用户 2026-10-17 裁决 D3）；"
            "盘面本体（rows/sockets/pd）一字未动 ⇒ 既有池 v1.0 仍按 `bpb.stimulus.board.v1` 校验通过。"
        ),
    },
    {
        "version": "1.14",
        "commit": "eae3fd20",
        "released_at": "2026-10-20",
        "summary": (
            "S5.704：平移 vanilla `CombatStatLogger` **快照面**（观测面②）——新增 "
            "`sim/combat_stat_logger.py`（`StatHistory` 41 行全文 + 22 项 "
            "`Character.Stat` / 11 项 `Game.getStacks()` 历史 + opt-in item metric 时间线），"
            "并在 `sim/combat_log.py` 接 vanilla 的三处挂钩（`onPrepare:174-192` 开局全量、"
            "`:672-673`/`:698-699` 攻/伤结算记受击方 Health+Block、`:246-248` 每事件双侧 "
            "Stamina）。**战斗结算与事件流零改动**（400 盘 records sha/winner/duration/"
            "n_events 逐位不变；容差 0）"
        ),
        "detail": (
            "锚点 eae3fd20 = 本任务 worktree **同步后**的基线 commit（S5.702/S5.703 收口后 "
            "merge mainline）。**锚点偏差（同 1.4-1.13 族，诚实登记）**：包门禁要求"
            "『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须"
            "是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点"
            "归属 1.14 而其 `versioning.py` 自身仍是 1.13 文本（其后代 commit 归属正确）。"
            "版本内容："
            "① **`sim/combat_stat_logger.py`（新模块）**——`StatHistory` 全文直译"
            "（`addValue` 值变才追加 / `getValueAt` 分段常数 / `addValueAcc` / "
            "`getLastEntryBefore`）＋`CombatStatLogger`（22 项 `Stat` × 11 项 stack 历史；"
            "`prepareItem`/`logItemMetric`/`getItemMetricAt`）；"
            "② **逐位保真的三条语义**——`Util.equals` 是 **typeof 严格比较** ⇒ int 30 与 "
            "float 30.0 不相等（Python 裸 `!=` 会多吞条目，故落 `_equals`）；`getValueAt` 的 "
            "`bsearch(x,false)-1` = 「最后一个 <= x」（Python `bisect_right-1`）；"
            "`getLastEntryBefore` 的 `idx<0` 是 GDScript 负下标取尾（逐字直译）。"
            "空历史读取 → 硬报错（vanilla 此处越界，禁回落成 0）；"
            "③ **`Character.Stat` 枚举 + `Character.get_stat`（Character.gd:1652-1702）**"
            "——22 项直译（含 `MaxHealth` 返回 temporaryMaxHealth 的源码原义、"
            "`Invulnerable`/`BattleRage` 为 bool、`*DmgFactor`/`Unhealing`/`StaminaRegen`"
            "为 float 的类型面）；"
            "④ **三处挂钩（vanilla 行号逐条对照）**——`onPrepare`（`eventNum=-1`，"
            "vanilla 由 `Game.gd:2652 emit shop_closed` 在 `prepareItems` 之前触发 ⇒ "
            "`SimEngine.run` 在 `prepare()` 前调 `combat_log.on_prepare()`）；"
            "`createEvent_Attack` 命中分支记受击方（`SelfDamage` ⇒ 自身，`:668-671`）、"
            "未命中不记；`createEvent_Damage` 记施放方对手；`createEvent` 每事件记**双侧** "
            "Stamina（`:246-248` 顺序：事件号 +1 后、效果落地前）；"
            "⑤ **opt-in item metric 时间线（默认关）**——vanilla `snapshotItemMetric` "
            "（`:476-484`）在 1.1.9b **零调用点** ⇒ 开关＝装置替它调 logger；关时零记录"
            "零影响（判据 2 对拍即关态口径）；开时逐 metric 对双方全部物品（含 socket "
            "宝石，`Inventory.getItemsAndGems` 口径）在攻/伤事件采样，"
            "`damage_blocked` 闭合差 0（Σ 逐事件增量 == 终值 metric，口径 = "
            "`damage.py:271-275` 实扣量 `min(amount,left_over)`，非配置 damblock）；"
            "⑥ **读数出口** `combat_stat_logger.curves(result)`：`block_curve` / "
            "`block_gain` / `block_lost`（曲线派生量，公式写进 docstring）/ "
            "`health_curve` / `stamina_curve` / `damage_blocked[eventNum]`；"
            "⑦ **未平移面显式登记（禁当 0）**——`itemTooltip/itemState/metricHistories`"
            "（Damage/Heal/Overheal 累计型）与 `GlobalStat` 面；vanilla 其余 "
            "`snapshotCharacterStat`/`snapshotStack` 调用点（`CombatLog.gd:710` heal、"
            "`:719` loseHealth、`:731` createEvent_Stack，及 `Character.gd` 20+ 处）"
            "不在本卡三挂钩范围 ⇒ Block 曲线在「物品驱动增减」与「受击消耗」之间为"
            "**采样格点**（实测 130 盘：可见增益 2,762 / 事件账本增益 4,469 ⇒ 38% 增益"
            "两端被消耗掉；该差额随 `:731` 补齐可消）——缺口已登记，非静默；"
            "⑧ **判据落地**——判据 1：130 盘 × 211,220 项检查逐点一致（容差 0；"
            "Block/Health 在快照格点、Stamina 在全部事件号、外加独立 `StatHistory` "
            "参考实现对全部事件号回放对拍）；判据 2：400 盘（两支语料 200+200）"
            "`records_sha`/`winner`/`duration`/`n_events`/`n_records` 逐位不变；"
            "判据 3：`damage_blocked` 闭合差 0；判据 4：新增 "
            "`sim/test_s5704_statlogger.py`（15 例）+ 局部回归 218 例全绿。"
            "**测试面 `sim/test_*.py` 不入冻结面**（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.15",
        "commit": "0e2c4f4d",
        "released_at": "2026-10-20",
        "summary": (
            "S5.702：补全 vanilla **快照采样格点**——`sim/combat_log.py` 接 "
            "`CombatLog.gd:710`（heal 记 Health）/`:719`（loseHealth 记 Health）/`:731`"
            "（createEvent_Stack 记 stack）三处挂钩；130 盘「事件账本 vs 曲线」不可见 "
            "Block 增益比 **38.2% → 0.0%**。新增 `sim/shield_readout.py` 护盾**两层**读数"
            "（`block_layer` 层数 / `shield_absorb` 伤害量，禁相加）。**战斗结算与事件流"
            "零改动**（400 盘 records sha/winner/duration/n_events/n_records 逐位不变；容差 0）"
        ),
        "detail": (
            "锚点 0e2c4f4d = 本任务 worktree **同步后**的基线 commit（`git merge "
            "agent/mainline` 取到 S5.704 的 sim 1.14 合并点）。**锚点偏差（同 1.4-1.14 族，"
            "诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 "
            "`version_for_commit` 的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 "
            "commit 为区间起点，唯一偏差＝该单点归属 1.15 而其 `versioning.py` 自身仍是 "
            "1.14 文本（其后代 commit 归属正确）。版本内容："
            "① **三处挂钩（vanilla 行号逐条对照，均为既有调用点、未新增事件型）**——"
            "`createEvent_Heal`（`CombatLog.gd:704-711`，尾 `:710`）"
            "`snapshotCharacterStat(getCharacterFromId(playerId), Character.Stat.Health)`，"
            "sim 落 `create_event_heal`、位置 = `setTarget` 之后与源码同序（此时 "
            "`cur_health` 已加过：`Character.heal` 先改值再建事件）；`createEvent_LoseHealth`"
            "（`:713-720`，尾 `:719`）同型（`loseHealth(item=null)` 在 vanilla **不建事件** "
            "⇒ 无格点，同构保留）；`createEvent_Stack`（`:722-750`，尾 `:731`）"
            "`snapshotStack(getCharacterFromId(playerId), type)`——`StackTemporary`/"
            "`StackTimeout`/`StackResistOrNullify`/`StackProtect` 在 vanilla 全部走本函数 "
            "⇒ 只挂一处；此刻 `Buff.current` 已变（`Buff.gd` 先改值再建事件）。源码 "
            "`:733-748` 的 `snapshotItemTooltipStat`（Empower/Heat/Cold/Lucky/Blind 的 "
            "tooltip 面）**未平移**（`itemTooltipHistories` 缺口，显式登记）；"
            "② **格点补全的量化效果（130 盘，语料与 case 规则同 S5.704 "
            "`evidence/s5704/parity_curves.py`，前后同一批）**——事件账本可见 Block 增益 "
            "4,469（不变）；曲线可见增益 2,762 → **4,469**；不可见增益 1,707（**38.2%**）→ "
            "**0（0.0%）**；曲线可见损耗 2,743 → 4,412（受击消耗 `lose_block(item=None)` "
            "在 vanilla 仍零事件，靠相邻格点差分；物品驱动扣除现在有落点）；健康曲线格点 "
            "5,127 → 7,252（2,507 条 heal/loseHealth 事件上有落点；`StatHistory.addValue` "
            "值不变不追加 = vanilla 同构）；"
            "③ **`sim/shield_readout.py`（新模块，读数面）**——schema "
            "`bpb.shield_layers.v1`：层① `block_layer`（unit=stacks，② 快照面）／层② "
            "`shield_absorb`（unit=damage，③ 累计 metric 的逐事件时间线）；**两层禁相加**"
            "（`additive: False` + `assert_not_additive` schema 自检 + `add_layers` 恒抛 "
            "`ShieldLayerMixError`，L1 `机制基与曲线评分` §五·14④）；窗口边界差分 "
            "`shield_absorbed[window]` 用半开窗口 `[t0,t1)` + 逐窗递推（严格可加："
            "`Σ 窗口差分 == 末窗右端值 − 首窗左端前值`，末窗口含 `duration` 当刻事件）；"
            "闭合 `Σ 逐事件增量 == 终值 metric`（容差 0）＋装置层 `DamageBlockProbe` "
            "采挡格实例算两种闭式：`Σ min(damblock, left_over)`（实扣量口径，S5.644）"
            "与 `挡格次数 × damblock`（请求量口径）——130 盘实测 2,518 vs 3,547 ⇒ "
            "**截断 1,029**（把 S5.644 的『禁按 damblock 计』量化为数字）；"
            "④ **穿盾/破盾判别**——三量（`d_block` / `damage` / `health_damage`，"
            "外加 `block_before` 以区分「有盾却没被挡」与「本来没盾」）纯函数 "
            "`classify_shield_event`：PIERCE（Spectral 穿盾）/ BLOCK_BREAK（loseBlock 破盾）"
            "/ BLOCKED（Block 格挡）/ REDUCED_NOT_BLOCK（**非 Block 面**减伤=层② 格挡）"
            "/ HIT_NO_BLOCK（无盾普通命中）/ DIRECT_HEALTH_LOSS（直接扣血）；"
            "端到端用例各 ≥1（Spectral Dagger+Mana Orb 穿盾、Stone `removeBlock(4)` 破盾、"
            "Leather Armor 格挡、疲劳无盾命中）；"
            "⑤ **判据落地**——判据 1：不可见增益比 38.2% → 0.0%（130 盘）；判据 2：层① "
            "`gain − lost == 末 − 首` 130 盘 **0 盘不自洽**、层② 闭合与窗口和 "
            "max|diff| = 0、闭式 max|diff| = 0（130 盘）；判据 3：schema 断言 + 负例测试；"
            "判据 4：400 盘（`cache_runs_sample` 200 + `fightlib/lineups` 200）"
            "`records_sha`/`winner`/`duration`/`n_events`/`n_records` 逐位不变（对**本卡"
            "补丁前基线**与 **S5.704 的 1.13 基线**两条基线各 0 不一致）；判据 5：新增 "
            "`sim/test_s5702_shield_readout.py`（18 例）+ 局部回归 "
            "`test_s5649_sandbag`/`test_s5701_instrument`/`test_s5704_statlogger` 全绿"
            "（43 + 15 passed）。**测试面 `sim/test_*.py` 不入冻结面**"
            "（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.16",
        "commit": "2943b270",
        "released_at": "2026-10-20",
        "summary": (
            "S5.709 行为面缺口对账：`sim/trade.py` **平移** vanilla 交易**环随机效果（pd）面**"
            "（展示面三掷〔want `_ready`／give `_ready`／give `randEffects(false)`〕+ 接受时 "
            "`copyFrom` 覆盖落库 pd）；另两项判定**非缺口**（批 A 购买后槽替换＝S5.182 已实装，"
            "仅陈旧注释修正；批 C 绑定者胜＝Singular 使同侧 ≥2 棋盘不可达）。"
            "**战斗结算零改动**；语义面唯一改动=交易 give 为环时的 item pd（真机交易 0.091%）"
        ),
        "detail": (
            "锚点 2943b270 = 本任务 worktree 基线 commit。**锚点偏差（同 1.4-1.15 族，诚实登记）**："
            "包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点"
            "必须是**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点"
            "归属 1.16 而其 `versioning.py` 自身仍是 1.15 文本（其后代 commit 归属正确）。"
            "版本内容（卡 S5.709 三批 = 行为面缺口对账，机制真相第一源 vanilla 1.1.9b 源码）："
            "① **批 B 平移（唯一语义改动面 `sim/trade.py`）**——vanilla `ChestnutTrade.startTrade`"
            "（`Interface/ChestnutTrade.gd:57-127`）展示面逐件 `initItem`（`:134-147`："
            "`instantiate_pooled`+`ownerType=BuildViewerIcon`+`add_child`）→ `MagicRing._ready`"
            "（`Items/Exclusive/MagicRing.gd:167-178`）→ `randEffects()`（`:180-194`，"
            "`clearIfOnlyDisplay` 默认 true 且 BuildViewerIcon 属 `isOnlyForDisplay` ⇒ **掷后清空**、"
            "只消费 `Util.rng`）：序＝wantItem（若环）→ giveItem（若环，清空）→ `:121-122` "
            "`giveItem.randEffects(false)`（**保留**，`getTradeGiveData()` `:161-167` 即导出该串）；"
            "每掷 2×numEffects 次（`randi_range(0,3)` + `randi_range(Lucky,Cold)`；numEffects=CSV "
            "`p*` 的 `N:effects`：Magic Ring 2／Superior Ring 3）。接受路径 `Sellbox.sellItem`"
            "（`Interface/Sellbox.gd:211-231`）：`:220` `generateAndStorageItem` → `add_child` → "
            "`MagicRing._ready` **再掷一次**（ownerType=Shop 不属 display ⇒ 值保留）→ `:223-224` "
            "`copyFrom(tradeNode.giveItem)` → `setData`（`MagicRing.gd:265-278`）**覆盖**效果值"
            "（不消费 rng）⇒ 落库 pd **必须**取展示面数据、而接受时刻仍须掷一次（流位置一致）。"
            "sim 落地：`TradeEngine._roll_display_ring_data`（roll 命中后按 ①②③ 掷，③ 保留为 "
            "`state.give_data`）+ `_store_give`（环：掷一次后以 `pd=give_data` 入 storage）＋"
            "`_check_ring_give_invariant`（环缺 give_data → `TradeError` 硬错，且**先于** want 移除，"
            "禁静默重掷假装正确）。非环零消费（`ItemBook.isRing` 只认两只环）。"
            "② **批 A 判定非缺口（`sim/shop.py` 仅模块 docstring 修正，语义零改动）**——`Shop."
            "onItemBought` 八链（`Core/Shop.gd:836-925`）与 sim `get_replace_descriptor`（`shop.py:"
            "1347-1412`）逐链复核 8/8 一致：Deck of Cards（`:860-863`+`DeckofCards.gd:82-104`，"
            "Rare/Godly 走 `showExclusiveContent() and flip` **短路**）／Food（`:865-870`+"
            "`ItemBook.getFoodOfRarity:1422-1429`）／Bag（`:871-882`+`Puzzlebox.gd:20-21`）／"
            "Twine（`:883-892`，门槛=Sewing Case → Adventurer 徽章 Twine Badge〔CSV id 411〕）／"
            "Spell scroll（`:894-899`+`ArcaneIntellect.gd:13-14`）／Book（`:901-906`）／"
            "Coil（`:908-909`）／Accessory（`:911-916`+`KingoftheBling.gd:52-66/73-84`）；"
            "落地序 `ShopOffer.buy:307-340`（spendGold→`item.onBought`→…→`Shop.onItemBought`）"
            "与槽状态 `ShopOffer.setItem:69-144`/`calcPrice:223-245` ↔ `shop.py:1265-1300`/"
            "`1798-1837`。旧 docstring「裁剪面：购买后槽替换面」= **陈旧描述**（S5.182 G1 已实装）"
            "→ 已改；影响面：真机 2,000 run/26,903 轮中含门槛物（Amulet of Feasting／Puzzlebox／"
            "Puzzle Badge／Sewing Case／Arcane Intellect／King of the Bling／Twine Badge）的轮 20.5%"
            "（run 25.3%），sim buy-first 776 次购买触发替换 11 次（1.42%，目标全为 Deck of Cards 链）。"
            "③ **批 C 判定非缺口（零改动）**——`ChessPiece.board` 的『后绑定者胜』（L1 `权威/棋盘与"
            "物品机制.md §十一`；`ChessBoard.gd:41/51` setBoard 覆写）确实有机制消费"
            "（`WhiteKnight.gd:6-9` 吃子 `board.addSpeed`、`WhiteKing/BlackKing.gd:7-8` 只听**该**板"
            "的 `piece_captured`〔`ChessBoard.gd:154-160`〕），但只在同侧 ≥2 棋盘时可见，而 "
            "`Chess Board` CSV `tags=Singular`（id 312）、无配方、`ChestnutTrade.gd:17-20` 交易排除、"
            "商店 `canBeGenerated` 的 `canOnlyExistOnce` 分支（`ItemBook.gd:1603-1605`）+ "
            "`randomItemOfRarity` 剔除（`:491-520`）三路全封死；棋子 `gateItem='Chess Board'` ⇒ "
            "也不构成第二块板来路。**真机语料实测：2,000 run/26,903 轮同侧 ≥2 板 = 0**（含 1 板 "
            "139 轮/0.52%、21 run/1.05%）。sim 保留 S5.328 的 `ChessGeometryError` 硬错不变式"
            "（禁静默支持多板语义）。"
            "④ **顺带判定（只判不移）**——`families.py:1129 statDisplayOverrides`：vanilla 唯一写点="
            "`CombatLog.replayLogLineEvent`（`Core/CombatLog.gd:590-612` 回放拖动时间轴），活体战斗"
            "零写入 ⇒ 不可达，现行『不实现』判定正确；`backend.py:331 accept_trade`：真机动作面 "
            "v2.0 已移除 accept_trade/reject_trade（`825/code/gd/AIBridgeTrain.gd:407-415/2138-2139`"
            "，**并入 sell 链**），sim `run_engine.sell`（`:1910-1940`）已走交易分支 ⇒ 非缺口；"
            "`obs.py:29`：cells 用实体占用格（真机 occupiedCells 含星）＝观察编码口径注记，非机制面"
            "（sim 内部自洽：board/mask 均按实体占用），仍由 obs 面任务统一复核。"
            "⑤ **RNG 消费序变更声明（诚实登记）**——交易展示面在 give/want 为环时新增 2~3 次 "
            "`randEffects` 掷点（无环盘面零变化）⇒ 与 1.15 及以前版本的 seeded 读数在『交易含环』"
            "盘面上**不再逐位可比**（同 S5.324 批 4『RNG 序变更』族；分布上不受影响，因各掷独立）。"
            "纯表现层掷点（如 `Game.onItemBought` 的音频 `Util.rng.randf()`，`Game.gd:4249-4252`）"
            "仍按 `sim/rng.py` 纪律剔除（禁混入机制流）。"
            "⑥ **判据落地**——判据 1（语义逐行直译 + 掷点次数逐源对拍）：新增 "
            "`sim/test_s5709_behavior_gaps.py`（10 例：批 A 短路 RNG 序 2 例／批 B 掷点计数·端到端"
            " give_data→落库 pd·环缺数据硬错·非环零掷点·pd 编解码 5 例／批 C 三条获取路封死 3 例"
            "），**测试面 `sim/test_*.py` 不入冻结面**（用户 2026-10-17 裁决 D3）；相邻回归 "
            "`test_s5177f_trade`/`test_s5182_g1_g2`/`test_s5328_singular_chess`/`test_m6_run_engine`/"
            "`test_s5229_snapshot`/`test_s5230_traj_lite` ＝ 122 passed/1 skipped；"
            "判据 2（全量）：4658 passed/118 skipped/6 failed（6F＝既有环境债 S5634-4 同集；"
            "+8P＝新增 10 例 −2 例因 worktree 缺 `825/work/eval/s5570|s5574` 读数转 skip＝环境性，"
            "非语义差异）。判据 3（影响面，读数产物 `825/work/tasks/s5709-behavior-gaps/evidence/"
            "s5709_impact.json`）：真机 400 个持交易卡盘面 × 6 trial × 轮 1-18 ＝ 43,200 roll → "
            "7,705 交易激活（17.8%）；**give 为环 7 次（0.091%，Magic Ring 5/Superior Ring 2）**、"
            "want 为环 29 次（0.376%）。"
        ),
    },
    {
        "version": "1.17",
        "commit": "8bb15e68",
        "released_at": "2026-10-20",
        "summary": (
            "S5.712 sim 曲线/读数出口一体化：新增官方单场读数出口 "
            "`sim/fight_readout.py`（`bpb.fight_readout.v1`＝曲线 12 键 + 护盾两层 + "
            "测量态/版本锚）＋ `sandbag.run_fight` 增**可选** `return_result`/"
            "`item_metrics`；`shield_readout.shield_layer` 层② 改**逐侧三态**正式口径"
            "（computed / not_computable 原因码 / 开关关）＝桩侧空图档结构性不可算不再"
            "抛异常而是显式登记；`web/curves.py` 删净本地装配改走官方出口。"
            "**默认路径零语义**（同盘同 seed 产物剔除版本戳后 data_sha256 逐位相同；"
            "12 键曲线 14/14 场逐点相等；开关两档事件流逐位不变）"
        ),
        "detail": (
            "锚点 8bb15e68 = 本任务 worktree 基线 commit（S5.715 收口后的 mainline tip）。"
            "**锚点偏差（同 1.4-1.16 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit"
            "（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.17 而其 "
            "`versioning.py` 自身仍是 1.16 文本（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/sandbag.py`＋`sim/shield_readout.py`＋新增 "
            "`sim/fight_readout.py`＋`web/curves.py` 消费方；数据文件零改动）："
            "① **官方唯一出口** `sim/fight_readout.py`——一次调用给 `fight`（`run_fight` "
            "投影）/`curves`（12 键）/`shields`（两层，`additive=False`）/`roster`/"
            "`event_index`/`sides`/`meta`；`meta.curves.enabled=True` + 版本锚"
            "（`sim_version`）+ 测量态（装置/回合/双 cap/种子/引擎开关/`window_s`）。"
            "动机＝S5.673 批 A 前端曾自串 `build_sides`+`SimEngine(item_metrics=True)`+"
            "`curves()`+`shield_layer()`（第一份重复装配）；本版把该链收成唯一一处，"
            "消费方只许调用（`web/curves.py` 的装配段整段删除，回归用例按 AST 导入面硬拦）。"
            "② **`run_fight(..., return_result=False, item_metrics=None)`**——默认"
            "**不向 `SimEngine` 传 `item_metrics`**（沿用引擎默认关 ⇒ 零记录、零行为影响）、"
            "只回投影 dict（键集钉死）；`return_result=True` 回 `(fight, CombatResult)`。"
            "③ **层② 逐侧三态（正式口径）**——`status=computed`（有 item metric 历史，含"
            "「可证明的全程零吸收」⇒ `total=0.0` 是**测得零**）／`status=not_computable`＋"
            '`{reason_code:"no_item_metric_history", condition, device_hint, forbidden, '
            "detail}`（该侧一件物品都没有 ⇒ 结构性不可算；装置档 `inf`/`avg` 的空图桩侧即"
            "此档；量值一律 `None`）／`enabled=False`（`item_metric_timeline_off`，整场不判）；"
            "**原 `_zero_baseline_series` 硬抛改为该侧登记 not_computable**（口径一致化："
            "异常不是口径，读数才是）；`Σ逐事件增量==终值 metric` 的严格闭合只在可算侧判。"
            "④ **判据落地**——改前/改后对拍（`825/work/tasks/s5712-sim-curve-exit/retain/`，"
            "改前代码取自基线 commit 的独立检出）：7 盘 × 2 seed ＝ 14 场；`bpb.readout.v2` "
            "产物剔除**版本戳与检出路径**后 `data_sha256` 7/7 盘逐位相同（原始 sha 只差 "
            "`meta.sim_version`/`meta.*.path` 两项环境面字段）；12 键曲线（5 条曲线 + "
            "`damage_blocked` 7 子键）改前现场装配 vs 改后官方出口 **14/14 场逐点相等**"
            "（容差 0）；`item_metrics` 开/关两档 `records` sha / `winner` / `duration` / "
            "`n_events` / `n_records` **逐位相同**；新增 `sim/test_s5712_fight_export.py`"
            "（14 例）＋ `web/test_s5673_web.py` 增「禁本地装配」用例。"
            "**战斗结算/事件流/商店/整局语义零改动**（本版只加读数出口与派生口径，"
            "不改任何机制实现）；测试面 `sim/test_*.py` 不入冻结面（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.18",
        "commit": "eed9cd3d",
        "released_at": "2026-10-21",
        "summary": (
            "S5.735 效果边（组）断刀面：新增 `sim/effect_switch.py`（M_effect 原子操作＋"
            "6 件门控件 18 个开关组注册表）＋ `sim/ablation.py` 增可选 "
            "`effect_off`/`effect_counters`（默认 None/False）＋ `sim/families.py` 6 件"
            "门控件载荷点接上守卫。**默认路径零语义**（无掩码/无诊断 ⇒ `off()` 恒 False、"
            "计数零写入；同 seed 同盘面对拍逐位一致）"
        ),
        "detail": (
            "锚点 eed9cd3d = 本任务 worktree 基线 commit（S5.737 收口后的 mainline tip）；"
            "**锚点偏差（同 1.4-1.17 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit"
            "（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.18 而其 "
            "`versioning.py` 自身仍是 1.17 文本（其后代 commit 归属正确）。"
            "版本内容（改动面＝新增 `sim/effect_switch.py`＋`sim/ablation.py`＋"
            "`sim/families.py` 六件门控件载荷点；数据文件零改动）："
            "① **M_effect（效果边/开关组消融）**——与既有 M_self（本体）／M_edge（几何边）"
            "并列的第三种受控消融原子操作；粒度＝「开关组」＝vanilla 一处同源同开关的效果"
            "施放代码点（例：招财猫 `gold>40` 的全池加速是一个 `onPrepare` 循环 ⇒ 只能整组"
            "断，禁造不可实现的中间态）。阶段 A 的主指标仍是断边测试 ΔWR，故必须能断"
            "「效果边」本身（几何边成立 ≠ 效果成立：天平/招财猫/法师帽/披风/彩虹药水/Joker）。"
            "② **默认关闭 + 显式开启**——`_ACTIVE is None` ⇒ `off()` 一次属性判断后 False、"
            "`note_applied()` 立即返回；带掩码/计数跑臂必须 `exp_mode=True`（否则 "
            "`AblationError`）；`run_arm(effect_off=None, effect_counters=False)` 与改前"
            "**逐位一致**（`sim/test_s5735_effect_switch.py::test_default_path_bitwise`）。"
            "③ **行数中性接线**（工程约束）——`families.py` 六件门控件的守卫接线做到"
            "**净 0 行变化**（29 插入/29 删除、每个 hunk old==new），因此 Θ/scope/ledger 台账"
            "与 L1/坑库里全部 `sim/families.py:<行>` 锚点**不漂移**（禁「改机制顺手让锚点"
            "集体失效」）；锁死方式＝锚点测试（`test_s5699_minchain`/`test_s5718_scope_count`/"
            "`test_s5683_ledger`）全绿。"
            "④ **命中计数面**（诊断）——`activate_counters(True)` 只计数不切断，用于测"
            "「该效果在语料盘面兑现了多少次」；默认关、零写入，`run_arm` 结束复位。"
            "机制语义零改动：不改任何物品数值/几何/节奏/随机数消耗（守卫点只决定"
            "『施放 or 不施放』，实参照常求值）。测试面 `sim/test_*.py` 不入冻结面"
            "（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.19",
        "commit": "d140ab16",
        "released_at": "2026-10-22",
        "summary": (
            "S5.753 真机数据根探测：`sim/real_pool.py` 区分「存在但空」与「不存在」——"
            "空候选（无 corpus/shards、无 cache_freeze/*.cache、无 real4+ 批次）**跳过并"
            "继续向上找**，全部落空才返回 None + 可读原因（`probe_data_root()`）。"
            "**默认路径零语义**（有数据时命中同一个根；不触物品/战斗/商店/整局/评分）"
        ),
        "detail": (
            "锚点 d140ab16 = 本任务 worktree 基线 commit（S5.763 之后的 mainline tip）；"
            "**锚点偏差（同 1.4-1.18 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit"
            "（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.19 而其 "
            "`versioning.py` 自身仍是 1.18 文本（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/real_pool.py` 单文件；数据文件零改动）："
            "① **缺陷（坑 S5743-2）**——旧 `_data_root()` 向上找 `825/work/real_data` 时"
            "撞到第一个 `is_dir()` 就返回；worktree 首跑有测试往 `<repo>/825/work/real_data` "
            "落日志 ⇒ 该目录「存在但无批次」⇒ 次跑起真数据用例（"
            "`sim/test_s5461_seed_corpus.py`）改读空目录而**静默 skip**（41s→0s，只多一条 "
            "skipped）⇒ 墙钟与分片权重同时失真（同一份代码 155.78s vs 185s）。"
            "② **修法**——新增 `_data_markers()`（现行数据证据：`corpus/shards` / "
            "`cache_freeze/runs_steam_*.cache` / `real<N>-*`（N≥4）批次）、`_walk_data_root()`"
            "（唯一探测实现，候选去重、`state ∈ {data, empty}`）、`probe_data_root()`"
            "（→ `{root, reason, candidates}`，reason **恒非空**）与 `missing_reason()`；"
            "`_data_root()` 空候选**跳过继续向上找**、全落空返回 `None`；"
            "`real_data_root() -> Path | None`（调用方 `batch_dirs()` 空根安全，禁静默回落"
            "归档件）；`_current_batches()` 从 `batch_dirs()` 抽出共用（判空证据与列批次"
            "同一处）。**向后不兼容但按工程原则 1 直改**：`real_data_root()` 不再伪造一个"
            "不存在的默认路径，缺数据 = `None` + 原因。"
            "③ **影响面**——只影响「找数据根」这一判定：本机（有 `corpus/shards` + "
            "`cache_freeze/runs_steam_119_b8082fa6.cache`）命中同一个根"
            "（`825/work/real_data`，与改前逐字节相同），故所有依赖真机数据的读数口径不变；"
            "物品数值/几何/战斗结算/事件流/商店/整局/评分语义**零改动**（本文件不被它们导入"
            "之外的使用面改变）。④ **配套（非 sim 冻结面）**——测试面 "
            "`sim/test_s5461_seed_corpus.py` 改显式 skip 原因 + `bpb_skip` 结构化字段；"
            "验收档 `825/tools/test_shard.py` 增 `summary.json:skips` 清单"
            "（nodeid + 原因 + 数据根 + `skipped_by_data`）与 `data_roots` 快照，"
            "`skips` 与 `counts.skipped` 逐条自洽（不一致 ⇒ rc≠0）。"
        ),
    },
    {
        "version": "1.20",
        "commit": "31a76476",
        "released_at": "2026-10-22",
        "summary": (
            "S5.740 过时 docstring 改注（**纯注释面**）：`LuckyCatItem` 的"
            "「销售/ paws 表现剪」→「销售面见 `sim/shop.py`」——商店促销面早已由"
            "`sim/shop.py:SHOP_HOOKS`（`SaleRule`）实现，旧表述会让人误判为缺口。"
            "**语义零变化**（行数中性、无代码改动）"
        ),
        "detail": (
            "锚点 31a76476 = 本任务 worktree 基线 commit（S5.766 收口后的 mainline "
            "tip）；**锚点偏差（同 1.4-1.19 族，诚实登记）**：包门禁要求『冻结面 sha "
            "变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是"
            "**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝"
            "该单点归属 1.20 而其 `versioning.py` 自身仍是 1.19 文本（其后代 commit "
            "归属正确）。版本内容（改动面＝`sim/families.py` 单文件、Lucky Cat 类 "
            "docstring 四行；数据文件零改动）：① **为什么改**——S5.735 §三·5 已核实"
            "「销售/ paws 表现剪」是**过时表述**（战斗族本就不该实现商店面；商店促销面"
            "在 `sim/shop.py` 的 `SHOP_HOOKS`，含 `Lucky Cat` 的 sale 钩），当时明令"
            "『本卡不改：禁顺手改』⇒ S5.740 承接改注。② **怎么改（行数中性）**——"
            "docstring 仍是 4 行、字符数变化不影响任何行号：`Θ/scope/ledger` 台账与 "
            "L1/坑库里全部 `sim/families.py:<行>` 锚点**不漂移**（S5.735 §3.3 同一约束），"
            "锁死方式＝锚点测试（`test_s5699_minchain`/`test_s5718_scope_count`/"
            "`test_s5683_ledger`）全绿。③ **零语义**——无代码行改动、无参数/几何/节奏/"
            "随机数消耗变化；`LuckyCatItem` 的战斗行为与 `sim/shop.py` 的促销钩均不动。"
            "测试面 `sim/test_*.py` 不入冻结面（用户 2026-10-17 裁决 D3）。"
        ),
    },
    {
        "version": "1.21",
        "commit": "6a849756",
        "released_at": "2026-10-22",
        "summary": (
            "S5.771 断刀注册面同步（**纯登记面，零行为变化**）："
            "`effect_switch.py` 的 `atom_ids` 随 Θ 台账全量重扫（capability 2.2→2.3、"
            "原子 2,888→2,903）改写 6 处，并补上两个原缺口组（`273.crit_res`/"
            "`245.crit_res_pairs`）的原子 id"
        ),
        "detail": (
            "锚点 6a849756 = 本任务 worktree 基线 commit（S5.758 收口后的 mainline "
            "tip）；**锚点偏差（同 1.4-1.20 族，诚实登记）**：包门禁要求『冻结面 sha "
            "变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是"
            "**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝"
            "该单点归属 1.21 而其 `versioning.py` 自身仍是 1.20 文本（其后代 commit "
            "归属正确）。改动面＝`sim/effect_switch.py` 单文件、6 处 `atom_ids` 字面量"
            "（+2 处空元组补值）与对应 notes：① `273.godly_speed` `/2`→`/3`、"
            "`273.crit_res` `()`→`/2`；② `245.chain_stamina` `/6`→`/7`、"
            "`245.quad_reveals` `/7`→`/8`、`245.crit_res_pairs` `()`→`/6`；"
            "③ `245.rnd_buffs` 不变。**为什么**：capability 台账全量重扫在 15 件里"
            "插入了 15 条 crit 面原子（词表 S5.740 已补），同件内序号后移 ⇒ 旧 "
            "`atom_id` 会**静默错指**（12 个 id 被新原子占用）；`atom_ids` 是 "
            "`eval/mech` 的 `effect_switch_map` 唯一机器可读来源，错指会让断边表"
            "把 crit 面载荷记到耐力/重放面上。**行为零变化**：`atom_ids` 只作登记与"
            "台账 join，不参与 `guard/targets/off` 的默认路径与掩码判定；本文件"
            "**无任何代码行改动**（仅元组字面量与注释）⇒ 战斗/商店/事件流/随机数"
            "消耗逐位不变，`sim/test_s5735_effect_switch.py::test_default_path_"
            "bitwise` 逐位对拍仍绿。测试面 `sim/test_*.py` 不入冻结面（D3）。"
        ),
    },
    {
        "version": "1.22",
        "commit": "9380870b",
        "released_at": "2026-10-24",
        "summary": (
            "S5.807 过期 docstring 口径清扫（**纯注释面**）：食物族受影响集的表述由"
            "「邻 Food」改为「**星格命中**」（`FoodFamilyItem`/`ChiliPepperItem`/"
            "`ManananaItem`/`CheeseItem`/`DoomCapItem` 五处 docstring）——"
            "`getNumAffectedItems` 的真实语义是「自身 affected 格内实例 ∩ canAffect」"
            "（`Item.gd:1196-1197 → 1161-1173 → 1155-1156`），**既不是相邻也不是全盘"
            "同族**；20 件食物里 19 件的星格集恰好等于 4 邻域环，唯独 Bowl of Treats"
            "（gid 162）多 2 颗斜角格（坑 S5806-1）。**代码行零改动**"
        ),
        "detail": (
            "锚点 9380870b = 本任务 worktree 基线 commit（S5.798 收口后的 mainline "
            "tip）；**锚点偏差（同 1.4-1.21 族，诚实登记）**：包门禁要求『冻结面 sha "
            "变 ⇒ 同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是"
            "**已存在**的 commit（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝"
            "该单点归属 1.22 而其 `versioning.py` 自身仍是 1.21 文本（其后代 commit "
            "归属正确）。改动面＝`sim/families.py` **仅 5 处 docstring**（-9/+9 行，"
            "**行数中性** ⇒ `families.py:<行>` 全部锚点不漂移，"
            "`test_s5699_minchain`/`test_s5718_scope_count`/`test_s5683_ledger` 与 "
            "v2 表的 `sim_anchor` 全部照旧）。**判据（不只口头）**："
            "`eval/mech/test_s5797_effect_points.py::_sim_code_changes` 用「剥掉 "
            "docstring 后的 AST 与 HEAD 逐文件相同」硬判 ⇒ 若有人在这批里混进代码改动"
            "，该用例直接判红。**语义零变化**：无代码行改动 ⇒ 战斗/商店/整局/事件流/"
            "随机数消耗逐位不变；`sim/test_m2_families_food_net.py`/"
            "`test_m2_families_p16_chili.py` 的注释同步改（测试面不入冻结面，D3）。"
        ),
    },
    {
        "version": "1.23",
        "commit": "7f4304be",
        "released_at": "2026-10-25",
        "summary": (
            "S5.823「单件效果点接线」首例——磨刀石（gid 10）：`effect_switch` 注册"
            "第 19 组 `10.apply_start_of_battle`，`WhetstoneItem.apply_start_of_battle`"
            " 的受影响集过 `targets()` 施放守卫。**默认路径逐位不变**（无掩码/空掩码 ⇒ "
            "`targets()` 原样返回目标列表、`note_applied` 零写入）"
        ),
        "detail": (
            "锚点 7f4304be = 本任务 worktree 基线 commit；**锚点偏差（同 1.4-1.22 族，"
            "诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 "
            "`version_for_commit` 的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 "
            "commit 为区间起点，唯一偏差＝该单点归属 1.23 而其 `versioning.py` 自身仍是 "
            "1.22 文本（其后代 commit 归属正确）。改动面两个文件：① `sim/effect_switch.py` "
            "**纯登记**——`_register()` 追加一条 `SwitchGroup`（gid=10 / group=apply_start_of_battle / scope=primary / load_class=channel / "
            'geometry_role=scope / atom_ids=("10/WhetstoneItem/apply_start_of_battle/1",)），'
            "不参与 `off()/guard()/targets()` 的默认路径判定；② `sim/families.py` "
            "`WhetstoneItem.apply_start_of_battle` 的 `for` 首行由 "
            '`self.get_affected_items()` 改为 `targets(self, "apply_start_of_battle", '
            "self.get_affected_items())`——**行数中性**（-1/+1 行，改写同一行）⇒ "
            "`families.py:<行>` 全部锚点（v2 点表 `sim_anchor`、`test_s5699_minchain`/"
            "`test_s5718_scope_count`）不漂移。**语义零变化**：`targets()` 在无掩码/空掩码时"
            "返回 `list(items)`（同一序、同一实例），`note_applied()` 在 `_ACTIVE is None and "
            "not _COUNT_ONLY` 时立即返回（零写入），`get_affected_items()` 仍在守卫前求值"
            "（vanilla 同序 ⇒ 随机数消耗次序不变）；被断时只跳过载荷施放，`self.activate()` "
            "照常（节奏面保留）。回归面 `sim/test_s5735_effect_switch.py`（默认路径逐位对拍 "
            "+ 切断真生效 + 分侧隔离）。**同族边界（重要）**：`Whetstone2Item`(501) / "
            "`Whetstone3Item`(502) `extends WhetstoneItem`，共用这段代码点，但本组按 "
            "`item.name` 命中 ⇒ **只断 gid 10**；501/502 需各自注册（本卡不做，见报告"
            "「推广成本」）。测试面 `sim/test_*.py` 不入冻结面（D3）。"
        ),
    },
    {
        "version": "1.24",
        "commit": "8901e1c2",
        "released_at": "2026-10-25",
        "summary": (
            "S5.828「攻击效果点」——`effect_switch` 新增**攻击族**"
            "（`<gid>.attack`，109 组，CSV 数据驱动）。断刀面＝**伤害结算处置零**"
            "（载荷守卫 `attack_payload`，**S5.831 已删除该形态**），出手动作/命中判定/"
            "命中事件链照常，**零参数面**（6 谓词零翻转）。**默认路径逐位不变**（无掩码 ⇒ "
            "原量返回、零写入；伤害 roll 照常消耗 rng ⇒ 断刀臂与基线 rng 流逐位对齐）"
        ),
        "detail": (
            "锚点 8901e1c2 = 本任务 worktree 基线 commit；**锚点偏差（同 1.4-1.23 族，"
            "诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 "
            "`version_for_commit` 的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 "
            "commit 为区间起点，唯一偏差＝该单点归属 1.24 而其 `versioning.py` 自身仍是 "
            "1.23 文本（其后代 commit 归属正确）。改动面三个文件：① `sim/effect_switch.py` "
            "**登记 + 新守卫**——`SwitchGroup` 增 `binding` 字段（`atom` / 载荷守卫两形；"
            "后者禁带 `atom_ids`，S5.831 已把该形改为 `trigger`）、按 `attack_roster()`"
            "（ItemData_e.csv 直读：`type` 含 Weapon ∧（minDam>0 ∨ Tag.Lifesteal）＝109 件）"
            "注册 `<gid>.attack` 组、新增 `attack_payload(damage_source, amount)`（被断 ⇒ "
            "返回 "
            "0、否则原样；只作用于 `is_attack()`；**S5.831 已删除**）与**谓词前置自检**"
            "（`PREDICATE_FACE`/`predicate_snapshot`/`assert_no_predicate_flip`/"
            "`predicate_watch`，翻转即 `EffectSwitchError` 硬报错）；"
            "② `sim/character.py::Character.take_damage` 的伤害结算行"
            "（`damage_res.damage += ...`）改为过 `attack_payload()`——**+1 行**"
            "（函数内局部 import，见下）；③ 本条版本登记。**语义零变化（默认路径）**："
            "`_ACTIVE is None` ⇒ `off()` 恒 False ⇒ 原量返回、`note_applied()` 零写入；"
            "`_rand_damage()` 仍是实参（先求值）⇒ 随机数消耗次序与基线**逐位相同**。"
            "**行号锚面**：`character.py` 的插入点在 311 行（`take_damage` 体内），"
            "被表锚引用的 `character.py` 行（228/229/231 on_tick 面）全在其上方 ⇒ "
            "`la_pulse.json`/`lb_ops.json` 锚零漂移；`families.py` **零改动** ⇒ "
            "点表 1333 条 `sim/families.py:<行>` 锚零漂移（S5.823 同纪律）。"
            "**同族边界（重要）**：只按 `item.name` 命中注册组 ⇒ 未注册同族子类"
            "（`extends` 共用代码点）走 `APPLIED_UNREGISTERED`，不污染点级读数。"
            "回归面 `sim/test_s5828_attack_point.py`（19 用例：注册面/单挥击事件序列/"
            "分侧隔离/阴性对照逐位不变/谓词零翻转+翻转硬报错/幂等可逆/表链一致）。"
        ),
    },
    {
        "version": "1.25",
        "commit": "56813b03",
        "released_at": "2026-10-25",
        "summary": (
            "S5.831「攻击断刀改触发级整体断」——`effect_switch` 攻击族绑定形态由"
            "「只把结算伤害处置零」（S5.828，**已删除**）改为 `binding=trigger`："
            "该件本次攻击**整体不发生**（不耗耐力/不出手/不产命中事件/不触发 "
            "`onWeaponAttacked`/`on_dealt_damage`/`pre_deal_damage*`/尖刺/吸血等"
            "派生回调）。**零参数面**（6 谓词零翻转）"
        ),
        "detail": (
            "锚点 56813b03 = 本任务 worktree 基线 commit；**锚点偏差（同 1.4-1.24 族，"
            "诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 + 变更卡』，而 "
            "`version_for_commit` 的锚点必须是**已存在**的 commit（自引用规避）⇒ 取基线 "
            "commit 为区间起点，唯一偏差＝该单点归属 1.25 而其 `versioning.py` 自身仍是 "
            "1.24 文本（其后代 commit 归属正确）。改动面四个文件：① `sim/effect_switch.py`"
            "——删除 `attack_payload()` 与 `binding` 的旧形态（**无双路径**），新增 "
            "`attack_cut(item)`（唯一判定）+ `attack_swing(item)`（`deal_damage` 接线，"
            "不切断时按诊断口径记账）；`BINDINGS = (atom, trigger)`；② `sim/item.py`"
            "——**三处接线同一个判定**：`use_stamina`（**缺省成本**那条＝挥击成本 ⇒ "
            "被断则不扣耐力、不发 `used_stamina`/`OutOfStamina`）、`deal_damage`（攻击"
            "的**构造面**：被断 ⇒ 返回带 `attack_cut=True` 的空结果，不掷命中/暴击、不"
            "消耗随机数、不产 DealDamage/MissedAttack 事件、不触发 `pre_deal_damage*`/"
            "`dealt_damage`/尖刺/吸血）、`activate`（出手宣告面：`attack_cut` 结果为真 ⇒ "
            "不产 Activation 事件/计数）；③ `sim/character.py` 的 S5.828 载荷守卫行"
            "**回退为原直译行**（`damage_res.damage += self._rand_damage(...)`，净 −2 行）；"
            "④ `sim/damage.py::DamageResult` 增装置标记 `attack_cut`（非 vanilla 字段，"
            "不参与战斗计算、不进事件流）+ 本条版本登记。**同体其他载荷点保留**（不是断整件）："
            "同一 `do_cooldown_effect` 体里的非攻击语句（毒/弹药/状态/自伤等＝别的效果点）"
            "照常发生 ⇒ 只断「攻击动作」。**语义零变化（默认路径）**：`_ACTIVE is None` ⇒ "
            "`attack_cut()` 一次属性读后 False、`note_applied()` 零写入、`activate()` 早退"
            "条件不成立 ⇒ 无掩码臂与改前**逐位相同**。**断刀臂不再与基线逐位一致**"
            "（随机数流本就该变，那是测量装置的副作用；逐位一致属表达能力侧 A6，"
            "`sim/test_s5831_attack_whole_cut.py` 单列）。**行号锚面**：`item.py` 三处"
            "插入（841/1846/1923）⇒ 其后 `sim/item.py:<行>` 类锚点漂移，表链四命令已"
            "重生成；`character.py` 回到基线行号（311）；`families.py` **零改动** ⇒ 点表 "
            "1333 条 `sim/families.py:<行>` 锚零漂移。回归面 "
            "`sim/test_s5831_attack_whole_cut.py`（整体断语义 + 谓词零翻转 + `.none` 盘"
            "逐位不变 + A6 表达侧单列用例）。"
        ),
    },
    {
        "version": "1.26",
        "commit": "56813b03",
        "released_at": "2026-10-27",
        "summary": (
            "术语清理（用户 2026-10-27 口径：禁用比喻性说法、用完整现代中文表述）："
            "把 `sim/effect_switch.py` 的 notes 文案、`sim/item.py` / `sim/damage.py` 的"
            "注释与 `sim/versioning.py` 本条说明里的比喻性词替换为「同体其他载荷点／面」。"
            "**仅文本变化，代码行零改动**（判据＝剥注释与字符串后 AST 与 1.25 逐文件相同）；"
            "战斗/商店/整局/评分语义零改动；默认路径逐位不变。"
            "连带影响：该文案进入开关映射表 notes ⇒ 表链四命令已重生成（计数零变化："
            "点 1460 / 映射 129-8-1323 / 覆盖 334-541-585）。S5.831"
        ),
    },
    {
        "version": "1.27",
        "commit": "3f3ce1ced",
        "released_at": "2026-11-04",
        "summary": (
            "受影响集去掉 canActivate 全局过滤（S5.973）：几何层只排自身与"
            "背包类物品，可受影响只由逐星主 can_affect 判定"
        ),
        "detail": (
            "锚点 3f3ce1ced（S5.973 分叉点；自引用规避，语义自本任务提交起生效）。"
            "`sim/board_parse._affected_slots_for_cells` 删除 `not b.can_activate` "
            "跳过条件，主/次/三级星格同口径；`ItemSpec.affected*` 与 "
            "`sim/complete_graph` 的 primary/secondary/tertiary 边随之扩大，"
            "战斗内 `get_affected_items` 与教师图 `truth_of_edge` 各按逐星主谓词"
            "过滤（vanilla `Item.gd:1182-1184` isItemAffected 只排背包，"
            "`Item.gd:3528-3529` canAffect 基类恒 false，canActivate 面由 15 处覆写"
            "自管）。量化（light，400 板评分样本 + 144 板宝石统一盘面）：几何新增"
            "受影响对 826/595，complete_graph 边同步 +826/+595；教师图真值保留 "
            "occupy 边 +131（76 板，19.0%）/+109（45 板）；同种子对打翻转 "
            "163/1600 = 10.19% 与 33/576 = 5.73%，胜负分布无系统偏移"
            "（420/1180 → 415/1185）。同口径实现面同步：`train/l2_struct_pairs."
            "realized_edges`（400 板与教师图逐条相等，0 不一致）、"
            "`sim/ablation.geometric_edges`、`eval/mech/mech_boards._hits`、"
            "`layout/gate_eval._hit_pieces`、`layout/gate_atoms._hit_names` 与作用域"
            "件集、`layout/activation_graph` 覆盖格表与两份审计脚本。"
            "**未同步面**：`layout/graph_translate.full_keys` 的星格候选过滤"
            "（该文件在 place-protocol 冻结源清单内，协议 bump 会触发 6 个下游包"
            "的重声明级联；交调度器裁定）。回归面：`sim/test_m4_board_parse.py`、"
            "`sim/test_s5222_micro_gaps.py` 按新口径改写断言，定向 15 个测试文件"
            "全绿（协议卡 4.3 不变）。"
        ),
    },
    {
        "version": "1.28",
        "commit": "ff0cb08e3",
        "released_at": "2026-11-07",
        "summary": (
            "求解器交付面编码入口新增（S5.1024）：`sim/fightlib.socket_items`"
            "（布局 ＋ 镶入面 → `encode_round` 条目）与 "
            "`sim/matchup_matrix.gem_index_of_gids`（`DescriptorDB.gem_by_index` 求逆）"
        ),
        "detail": (
            "锚点 ff0cb08e3（S5.1024 分叉点；自引用规避，语义自本任务提交起生效）。"
            "`sim/fightlib.socket_items(placements, socket_at, gids, *, num_sockets,"
            " empty_socket_id, pd=None)` 逐占格件出 `{gid,x,y,f}`、逐宿主按插槽数写 "
            "`g` 面（空槽填哨兵、按 `socket_at` 落位），硬报错覆盖「同一宝石同时在占格与"
            "镶入两处／同槽两颗／宿主未入盘／槽位越界／gemIndex 无映射」；"
            "`sim/matchup_matrix.gem_index_of_gids(gids)` 给 gid → gemIndex 的映射"
            "（与 `gem_names_of_indices` 同一来源，未知 gid 硬报错）。两个函数都是"
            "新增加法入口：既有调用面（互打/整局/采集/评分）不读它们，产物字段与行 "
            "schema 零改动，战斗/商店/合成/整局/评分语义零改动，既有 sim 读数无需重跑。"
            "接入面在 `layout/l2_flow.py` 的宝石镶嵌候选（求解器输出 `socket_at`）、"
            "三支历史注入脚本与 `tools/think_place/server.plan_layout` 的 `gems` 面。"
            "回归面：`layout/test_s51024_gem_socket.py`（8 条判据）、"
            "`sim/test_s5327_fightlib.py`、`sim/test_s5372_matchup_matrix.py` 全绿。"
        ),
    },
    {
        "version": "1.29",
        "commit": "01531cc2",
        "released_at": "2026-11-16",
        "summary": (
            "数值面 1.1.10 对齐（S5.1106）：物品表换 1.1.10 明文（45 行 50 格）＋ "
            "Chess Master 商店权重常量按源码修正（兵权 2→1、车 roundsPassed>5、"
            "王后 roundsPassed≥13）"
        ),
        "detail": (
            "数据面：`data/catalogs/ItemData_e.csv` 换 1.1.10 明文，伤害/冷却/权重/"
            "描述参数等 45 行 50 格随表生效（Holy Spear 6/11、Sun Shield 22、"
            "Heart Shield 25、Frog Prince cd 2.3、Chain Whip heal 20 等）。"
            "实现面：`sim/families.py` 的 `ChessMasterShopHook` 按 1.1.10 源码改正"
            "权重（兵 1／车 `(rp-5)*2`／王后 `rp>=13`），与 1.1.9 起源码一致，"
            "属上一轮对账漏同步项的补齐。战斗解析链、事件流、商店抽样顺序与整局语义"
            "零改动；暴击令牌互斥分支归 S5.1107。回归面：`sim/test_s5344_sync_119.py`、"
            "`sim/test_s5176b_shop_entered.py`、`layout/test_item_data_csv.py` 按新值改写"
            "后全绿；机制台账 `eval/mech/tables/*` 与 `eval/capability/tables/*` 同批重生成。"
            "锚点 01531cc2（S5.1107 提交，本版行首次出现处；S5.1208 更正原占位串「S5.1106」）。"
        ),
    },
    {
        "version": "1.30",
        "commit": "4dd0099f8",
        "released_at": "2026-11-16",
        "summary": (
            "暴击令牌消耗同步原版 1.1.10（S5.1107）：`Character.take_damage` 暴击段"
            "三支 `if` 改三支 elif 链，角色令牌分支加 `damage_source."
            "is_attack_or_effect()` 门"
        ),
        "detail": (
            "锚点 4dd0099f8（S5.1107 分叉点；自引用规避，语义自本任务提交起生效）。"
            "本版冻结面 sha 同时覆盖两处改动：S5.1107 的 `sim/character.py` 暴击段与 "
            "S5.1106 的 `sim/families.py`（Chess Master 权重，其语义记在 1.29）。"
            "原版 1.1.9b 为三段独立 `if`，两支令牌分支的判据是 `damageRes.critical`"
            "（该字段此刻恒 false，全库只由 `DamageResult.makeCritical` 置真）⇒ 随机暴击"
            "同事件仍各烧一枚令牌；1.1.10 改为 `critical` 局部量判据并串成 elif 链，"
            "同一次伤害事件最多命中一支。sim 侧 `critical` 局部量判据与互斥语义本已"
            "一致（`not critical` 前置卫），本版只补齐末支来源门：毒（`poisonDamageSource`）"
            "与尖刺（`spikeDamageSource`）的 chip 旗标带 `CanCrit` 但类型不满足 "
            "`isAttackOrEffect()`（`DamageSource.gd:153-154`）⇒ chip 跳不再消耗令牌。"
            "战斗语义变更，`crit_tokens` 计数与后续攻击的暴击结果随此变化。"
            "探针实测（72 局注入令牌对拍）：改动前 chip 来源消耗 73 次（Poison 44／"
            "Spikes 29／Melee 4），改动后 0 次（仅 Melee 4）；35/72 局结果行变化，"
            "未注入令牌的对照对 0/24 局逐位相同。回归面："
            "`sim/test_s51107_crit_token.py`（4 条判据，旧实现下 chip 用例失败）。"
        ),
    },
    {
        "version": "1.31",
        "commit": "db0523989",
        "released_at": "2026-11-16",
        "summary": (
            "注释行锚随 1.1.10 源平移（S5.1111）：`sim/*.py` 内 `Scale.gd:<行>`／"
            "`Character.gd:<行>` 出处锚按源树换代偏移改正"
        ),
        "detail": (
            "锚点 db0523989（S5.1111 分叉点；自引用规避，语义自本任务提交起生效）。"
            "偏移实测：`Items/Exclusive/Scale.gd` 在 1.1.10 的第 20 行侧新增 "
            '`Game.undoStack.connect("state_changed",self,"updateCounterPositions")` '
            "1 行 ⇒ 旧行号 ≥20 者 +1；`Core/Character.gd` 的 `takeDamage` 暴击链第二处 "
            "`if` 改 `elif` 并加 `damageSource.isAttackOrEffect()` 门、其后留空行"
            "（起于旧第 553 行）⇒ 旧行号 ≥554 者 +2，旧 553 行对应新 553-555。"
            "改动面＝注释、docstring 与出处处名字段（`effect_switch` 注册表 / `sandbag` "
            "notes / `r_constraints` 说明串）；判定条件与数值零改动，战斗/商店/整局/"
            "评分语义与事件流零改动。连带面：`eval/mech/tables/*`（mech-compiler 1.33）"
            "与 `eval/capability/tables/*`（capability 2.7）同批重生成。"
        ),
    },
    {
        "version": "1.32",
        "commit": "17b83ab33",
        "released_at": "2026-11-16",
        "summary": (
            "三段动作面（对象→操作→位姿）与商店变体掩码（S5.1122）：新增 "
            "`sim/action_face.py`，`SimBackend` 增 face_obs／face_masks／"
            "face_step／face_reset，`RunEngine.freeze` 补 chooseOneShop 门控"
        ),
        "detail": (
            "锚点 17b83ab33（S5.1122 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面三处：①新增 `sim/action_face.py`——动作三元组 (对象, 操作, 位姿) "
            "的三段掩码（对象段／操作段／位姿段）与执行编译，全部由 raw obs 这一份公开"
            "状态算出（与观测编码同源），位姿段按形状几何位掩码枚举（`layout.item_master` "
            "＋ `PlayerBoard.can_place` 判据：普通物品每格须在容器格并集且不撞物品层、"
            "背包类物品容器层互斥）；②`SimBackend` 增 `face_obs`／`face_masks`／"
            "`face_step`（返回观测／奖励／终止／掩码四件：终局步 reward＝rating 增量，"
            "战斗步 aux_reward＝回合胜负 ±1，开战同步整场直接返下一轮商店态）／"
            "`face_reset`；③`RunEngine.freeze` 补 `chooseOneShop` 门控——技能轮／子类轮"
            "（选一商店）冻结与解冻一律拒绝，与 `ShopOffer.canPlayerReserve`"
            "（`Interface/ShopOffer.gd:449-452`）一致（旧实现无门控，选一期可冻结）。"
            "同时落地旧面缺失语义：解冻成为独立操作（原只 freeze toggle）、盘面件一步直卖、"
            "储物箱取回、锁定幂等 toggle。"
            "位姿段对拍：3 个种子 × 多局面逐位姿（252 位姿／件）与新引擎同判据比对 "
            "48888 项零差异；旧协议词面与新面同局面逐动作状态指纹一致（抽样 90 条）。"
            "回归 `sim/test_s51122_action_face.py`（10 例）。"
        ),
    },
    {
        "version": "1.33",
        "commit": "a5ea15227",
        "released_at": "2026-11-16",
        "summary": (
            "商店抽取面三处按 vanilla 1.1.10 校正（S5.1125）：记忆 ×1.4 补 "
            "`thresholdWeight>=1.0` 前置、技能轮 `setItem` 掷序改 "
            "[0][4][2][1][3]、`_roll_unique` 空池返池首项"
        ),
        "detail": (
            "锚点 a5ea15227（S5.1125 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面三处，逐处以 vanilla 1.1.10 源码行号为判据：①`_item_weight` 的"
            "记忆因子由无条件 `last>5 → ×1.4` 改为源码 elif 链的 "
            "`elif lastEncounter>5 and thresholdWeight>=1.0`（`Sheets/ItemBook.gd:531-537`；"
            "阈值档取值 `Items/ItemDescriptor.gd:278-291`），受影响面＝持有数达阈值的 "
            "48 件显式阈值物品（CSV threshold 1–8）：旧实现把这些物品的权重抬高 1.4 倍；"
            "②技能轮逐槽 `setItem` 掷序由 `[1][3][0][4][2]` 改为源码 `[0][4][2][1][3]`"
            "（`Core/Shop.gd:333-342`），槽位内容映射与 `saleMode=Roll` 不变，改动落在 "
            "sale 掷序与 `saleAcc` 的跨槽次序；③`_roll_unique` 候选为空时旧实现退化到 "
            "Legendary 普通池，改为源码行为：全池逐项给权重（排除项 0），全零权经 "
            "`WeightedBag.rollOnce`（`Utility/WeightedBag.gd:21-28`，`weightSums."
            "bsearch(0)`）返回 `uniqueItems[0]`（`Sheets/ItemBook.gd:599-618`）。"
            "量化（同种子配对抽样，抽样单位＝一次商店刷新；见 "
            "`825/报告/S5.1120-5.1129/S5.1125-sim商店面三处与源码不符的修正.md`）："
            "空盘面 112,000 次刷新（560,000 槽位）逐槽物品计数逐项相同、阈值物品份额 "
            "45.86% 不变；持阈值件面 112,000 次刷新阈值物品份额 38.91%→36.21%"
            "（33 件显著下降），逐槽背包率 14.19–14.68%→14.69–14.99%；同状态权重向量 "
            "14 件阈值物品 0.56→0.40（比值 0.7143＝1/1.4）；技能轮 100,800 次刷新掷序"
            "全为 [0][4][2][1][3]、逐槽物品分布 TV=0、逐槽 sale 率变化 ≤0.21pp；"
            "unique 空池 100,000 次抽取由 11 件 Legendary 池变为恒定 `Rainbow Badge`。"
            "回归 `sim/test_s51125_shop_src_fixes.py`（11 例）；"
            "`sim/test_s5186_b4g9.py`／`sim/test_s5344_sync_119.py` 的候选枚举面按"
            "权重向量改写。"
        ),
    },
    {
        "version": "1.34",
        "commit": "d53f91ef8",
        "released_at": "2026-11-16",
        "summary": (
            "观测编码（S5.1123）：新增 `sim/obs_encode.py`（token 表／几何相对位置"
            "偏置／L2 关系通道偏置与增量维护）、`attrs` 补合成派生四键、储物箱段"
            "全量导出与截断记账"
        ),
        "detail": (
            "锚点 d53f91ef8（S5.1123 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面四处：①新增 `sim/obs_encode.py`（token 表／编码入口／L2 增量编码器）与 "
            "`sim/obs_tensor.py`（张量装配与参考前向）——端到端策略的观测编码：盘面每件／"
            "储物箱每件／商店每槽各一个 token ＋盘面位图 token ＋全局 token（回合、血量、"
            "金币、职业 one-hot、胜场、tries、choose_one_shop 与商店账本），"
            "`feat_names` 55 维定长数值面；token 间几何相对位置偏置（相对位置码 "
            "1..221＋4-邻接阵）与 L2 关系通道偏置（occupy／contain／socket／empty_space，"
            "`l2_channels` 开关，关档不产该张量）；对象段 token 与 `sim/action_face.py` 的"
            "对象表**同序同一表**（`action_face.objects(raw)` 是唯一对象表来源，`encode` "
            "逐条校验，掩码与编码不同源即 `ObsEncodeError`）；L2 图由 "
            "`layout/l2_graph.py::layout_l2_graph` 单源给出，`L2Cache` 只把配对循环的"
            "作用域收窄到受行集变化影响的源件（受影响集＝变化件 ∪ 星格面／充能步格集"
            "与触碰格集相交件 ∪ 含触碰格的背包 ∪ 镶嵌状态变化的宝石），逐板与全量建图"
            "对拍 0 差异，L2 建图耗时 0.256 ms→0.023 ms（11.4×）。"
            "②`sim/obs.py::_item_attrs_json` 补四个合成派生键（`cur_recipe` 配方串／"
            "`recipe_progress` [已绑料数, 配方料数]／`ready_to_fuse`／"
            "`available_for_crafting`）——取导出而非反推：bond 图贪心绑定依赖放置序，"
            "Recombobulator 无 CSV 配方却可 readyToFuse。"
            "③`sim/obs.py::storage_obs` 由 `[:16]` 改**全量导出**（真机 "
            "`AIBridgeTrain.gd:4828-4856` 逐件入段、无条数上限），`limit` 才截断且逐条"
            "记入 `STORAGE_EXPORT_TRUNCATED`；`meta.storage_total`／`storage_exported` "
            "成对登记（截断即缺口）。实测 2,880 个决策态：储物箱件数均值 9.8、最大 35，"
            "**13.3% 的状态有 >16 件**（旧实现每步平均静默丢 0.83 件）。"
            "④`meta.shop_ledger`（bagPityCounter／saleAcc／uniqueAcc／rollsThisRun／"
            "逐件记忆游标）入公开状态，供编码的全局 token 与商店槽特征消费。"
            "战斗/商店抽取/合成/整局/评分语义与事件流零改动（改动落在观测投影面与新增"
            "编码模块）；回归 `sim/test_s51123_obs_encode.py`（8 例，含 1,000+ 件 attrs "
            "逐项比对、同盘面不同历史的合成标志判别、L2 增量≡全量对拍）。"
        ),
    },
    {
        "version": "1.35",
        "commit": "f3b6490bd",
        "released_at": "2026-11-17",
        "summary": (
            "标准阵容表示与宝石锚点约定（S5.1134）：新增 `sim/lineup_std.py`"
            "（六列记录／规范序／引擎与桥接双向翻译）、宝石位姿集与执行编译按宿主"
            "锚点判据（`layout/gem_anchor.py` 单源）"
        ),
        "detail": (
            "锚点 f3b6490bd（S5.1134 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面三处：①新增 `sim/lineup_std.py`——标准阵容＝盘面实例多重集，一条记录"
            "一件 `(gid, x, y, rot, locked, pd)`，规范序「背包类物品 → 一般物品 → 宝石」"
            "类内 `(gid, y, x, rot, locked, pd)` 升序；宝石与一般物品同形、镶嵌态宝石占"
            "自己一行 `(宿主锚点, rot=0)`；双向翻译 `from_engine`／`to_engine`（落位后按 "
            "gid 升序 `place_socket` 指派槽位）、`from_parallel`／`to_parallel`（语料与"
            "真机 `gems` 名表面）、`from_obs`（raw obs 面），同一输入两次翻译逐字节相同。"
            "②`sim/action_face.py`：宝石位姿集＝平铺空位 ∪ 自由镶嵌锚点（宿主锚点＝宿主"
            "占格按 `(x, y)` 字典序的最小格，自由＝插槽数−已镶数），位姿落在锚点执行 "
            "`place_socket`、落在平铺空位执行 `place_item`，不设专门的镶嵌操作。"
            "③`sim/obs_encode.py`：镶嵌宿主重算由「占格与一般物品重合」改锚点相等＋容量"
            "（判据单源 `layout/gem_anchor.py::hosts_of`），`board_rows` 折算改走 "
            "`lineup_std.board_rows_of_obs`（镶入态宝石条目取宿主锚点，不再落 (0,0)）。"
            "语料核对：2,000 个含宝石盘面、6,329 颗宝石行「标准 → 引擎 → 标准」往返逐"
            "字节相同（0 差异）；1,200 盘面抽样另 1 例因语料侧环实例无持久位被硬拒"
            "（`pd` 数据面缺口，非翻译缺陷）。战斗／商店抽取／合成／整局／评分语义与事件"
            "流零改动（改动落在表示与判据面）；回归 `sim/test_s51134_lineup_std.py`"
            "（19 例）、`sim/test_s51122_action_face.py`、`sim/test_s51123_obs_encode.py`。"
        ),
    },
    {
        "version": "1.36",
        "commit": "f3b6490bd",
        "released_at": "2026-11-17",
        "summary": ("1.35 内容 ＋ 新增文件经 ruff 格式规范化后重封印，语义零改动（S5.1134）"),
        "detail": (
            "1.35 封存后 `layout/gem_anchor.py`、`sim/lineup_std.py`、"
            "`sim/test_s51134_lineup_std.py` 经 ruff 格式化，字节变化导致冻结面 sha "
            "与本版不符，按「冻结面 sha 一变只能发新版本」重发。运行语义、判据与"
            "对外接口与 1.35 逐条相同。"
        ),
    },
    {
        "version": "1.37",
        "commit": "515e1d083",
        "released_at": "2026-11-17",
        "summary": (
            "一阶段联合动作面（S5.1135）：新增 `sim/joint_face.py`（当前决策点全量合法"
            "原子动作枚举、类型条件因子化三层索引、联合对数概率组装与归一化校验）；"
            "`sim/action_face.py` 新增 `place_dispatch`／`gem_anchor_slot`／`pose_ids` "
            "与 `FaceMasks.pose_indices`（摆放编译目标与位姿序号单源）"
        ),
        "detail": (
            "锚点 515e1d083（S5.1135 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面两处：①新增 `sim/joint_face.py`——`enumerate_atoms(masks)` 把"
            " `FaceMasks` 展开成当前决策点的全部合法原子动作，原子序为"
            "「(操作, 对象, 位姿) 嵌套升序、摆放段落在前缀」；给出三层索引"
            "（操作层 `op_ids`／`op_start`／`op_stop`、对象层 `obj_ids`／`pose_start`／"
            "`pose_stop`、位姿层 `pose_ids`）与逐条取数位（`op_axis`／`obj_slot`／"
            "`pose_slot`），`level_logp` 组内归一化、`joint_logp`／`joint_prob` 组装"
            "「操作 ＋ 对象|操作 ＋ 位姿|操作,对象」、`normalized_deviation` 求和校验，"
            "`target`／`socket_slot` 给出摆放原子的引擎编译目标。"
            "②`sim/action_face.py` 新增三个单源辅助：`place_dispatch`（摆放原子按"
            "「位姿是否落在宿主锚点」分派 `place_socket`／`place_item`，`apply()` 改走"
            "该函数，分派结果与改动前逐条相同）、`gem_anchor_slot`（槽位号包装 "
            "`layout.gem_anchor.slot_index`）、`pose_ids`／`FaceMasks.pose_indices`"
            "（合法位姿序号数组，按 (形状号, 空位掩码) 缓存，`poses()`／`pose_list()` "
            "改由它派生，位姿集逐位相同）。三段面判据、掩码与执行语义零改动；回归 "
            "`sim/test_s51135_joint_face.py`（10 例）、`sim/test_s51122_action_face.py`、"
            "`sim/test_s51134_lineup_std.py`。实测：随机臂 58,148 决策态抽样 19,383 个"
            "动作集与三段面逐条相同（不一致 0）、三层归一化偏差 ≤7.77e-16、枚举 p50 "
            "0.0526 毫秒为掩码构建的 1.92 倍；囤积臂 73,806 决策态上原子中位 796 条、"
            "上界 4,069 条，枚举 p50 0.2142 毫秒为掩码构建的 1.36 倍。"
        ),
    },
    {
        "version": "1.38",
        "commit": "2e92d89fc",
        "released_at": "2026-11-17",
        "summary": (
            "已镶宝石实例化（S5.1136）：`place_socket` 保留宝石实例（`board.items` 内、"
            "uid 不变、`socket_host`／`socket_slot` 定型、不占格），新增 `RunEngine.unsocket`"
            "（取下回储物箱）与按宝石 uid 出售面，`_push_gems_to_storage` 改同对象迁移；"
            "动作面新增第十类操作 `OP_UNSOCKET`；对象序收成单源 "
            "`lineup_std.board_entry_order`（已镶宝石取宿主锚点）"
        ),
        "detail": (
            "锚点 2e92d89fc（S5.1136 分叉点；自引用规避，语义自本任务提交起生效）。"
            "改动面五处：①`sim/crafting.py::BoardItem` 增 `socket_host`／`socket_slot` 与 "
            "`is_socketed`——镶嵌态宝石是宿主子实例，仍在条目表内、uid 镶嵌前后不变；"
            "②`sim/run_engine.py`：`place_socket` 不再删条目（改定型子实例 + 名表按槽插入 + "
            "尾槽重编号）、新增 `unsocket`（取下回储物箱，宿主名表腾位 + 逐槽重编号）与 "
            "`_detach_socket` 单点、`sell` 支持按宝石 uid 出售（金币 = ceil(price*0.5)，"
            "先摘槽再走普通卖出）、`_push_gems_to_storage` 改**同对象迁移**（uid／实例态全保留）、"
            "`PlayerBoard.placed_items`／`storage_items` 分流镶嵌态、新增 "
            "`socketed_items`／`socketed_items_on_board`／`socket_gems_of`／"
            "`check_socket_consistency`（名表与实例表不一致硬报错 `SocketConsistencyError`）、"
            "`remove_item` 销毁宿主子实例、`place_item` 拒绝镶嵌态条目；"
            "③`sim/obs.py`：盘面段增镶嵌态宝石条目（`cells=[]`、位置取宿主锚点、"
            "`attrs.gem_host` 取宿主 instance_id），`filled` 不计宝石；"
            "④`sim/action_face.py`：对象段新增 `FaceObject.socketed`，操作段新增第十类 "
            "`OP_UNSOCKET`（已镶宝石合法操作 = 取下 + 出售，无位姿段），`apply` 编译到 "
            "`RunEngine.unsocket`；对象序改走单源 `lineup_std.board_entry_order`；"
            "⑤`sim/lineup_std.py`：`from_engine` 的宝石行改由**实例**槽位序生成（名表与实例"
            "表不一致硬报错），新增 `board_entry_order`（盘面条目排序单源，已镶宝石取宿主"
            "锚点）并接入 `action_face.objects`／`obs_encode.board_entries`（对象序、观测 "
            "token 序、桥接盘面条目三处同源）。战斗／商店抽取／合成／整局／评分语义与事件流"
            "零改动。回归 `sim/test_s51136_gem_instance.py`（16 例，含 1,000 盘往返逐字节"
            "相同与三处同源逐条比对）、`sim/test_s51134_lineup_std.py`、"
            "`sim/test_s51122_action_face.py`、`sim/test_s51123_obs_encode.py`、"
            "`sim/test_s5428_gems_wire.py`、`sim/test_s5433_fidelity_p2.py`。"
        ),
    },
    {
        "version": "1.39",
        "commit": "2e92d89fc",
        "released_at": "2026-11-17",
        "summary": (
            "1.38 内容 ＋ 收尾接口面三处重封印（S5.1136）：持有物计数面"
            "（`ShopEnterContext.owned_counts`／`owned_count`）、商店条目遍历"
            "（`Shop._iter_board_items`）与 `run_outcome.board_view` 显式排除镶嵌态宝石，"
            "保持宝石实例入 `board.items` 之前的取值面"
        ),
        "detail": (
            "锚点 2e92d89fc（S5.1136 分叉点）。1.38 封存后本卡收尾把三处直接遍历条目表的"
            "取值面显式排除镶嵌态宝石——宝石实例入 `board.items` 后若不排除，"
            "`owned`／`storage` 计数与 `board_view` 都会多出宝石条目，进而改变商店权重与 "
            "Unique 生成；排除后取值面与 1.37 逐位相同（vanilla `ownedItems` 把 Socket "
            "所有物计入，sim 该面仍不含——既存缺口，扩围需单独立卡）。"
            "1.38 主语义面（宝石子实例／`unsocket`／按 uid 出售／`OP_UNSOCKET`／对象序单源）"
            "与 1.38 逐条相同；回归同 1.38。"
        ),
    },
    {
        "version": "1.40",
        "commit": "8f946bdc0",
        "released_at": "2026-11-18",
        "summary": (
            "数据根探测加临时面天花板（S5.1145）：`real_pool._walk_data_root` 遇到 "
            "`.bpb_tmp_ceiling` 标记即停止向上探测"
        ),
        "detail": (
            "锚点 8f946bdc0（S5.1145 分叉点）。临时面根收到 `<主仓根>/tmp` 之后，"
            "pytest `tmp_path` 落在主仓工作树内，`real_pool` 从临时目录向上找 "
            "`825/work/real_data` 会探到主仓真数据根（`sim/test_s5753_data_root.py` 两例"
            "由绿转红）。本版加天花板标记 `.bpb_tmp_ceiling`（`bpb_tmp.bpb_tmp_root()` 建）："
            "探测循环遇到该标记即停，起点在临时面根之下时返回 `None`。"
            "主仓与 worktree 的正常探测路径（起点为 `sim/` 源码路径）零变化；"
            "战斗、商店、合成、整局、评分语义与事件流零改动。"
        ),
    },
    {
        "version": "1.41",
        "commit": "f45aa38f9",
        "released_at": "2026-11-18",
        "summary": (
            "观测契约三件（S5.1147）：盘面多位图张量（`(槽, 通道, 7, 9)`＋存在位＋摘要槽）、"
            "点级特征位（每件每效果点一行：n／阈值／差值／k／base ＋ 存在位与点 id）、"
            "`pd` 承载位"
        ),
        "detail": (
            "锚点 f45aa38f9（S5.1147 分叉点；自任务提交起生效）。三处语义改动："
            "①`sim/obs_tensor.py` 新增 `bitmap_tensor`／`bitmap_channels`／`shared_conv_forward`："
            "每件一组多通道平面、卷积权重在件之间共享、件数不进通道；批内按容量 "
            "`BITMAP_CAPACITY`（语料实例数 p95＝48）padding＋存在位，超出部分折进摘要槽"
            "（逐通道按位或）并记 `n_folded` 与折叠实例号；通道序＝实体格／容器格／四类星格／"
            "镶嵌位／空格值面／类别 one-hot／锁定／可移除（29 路，类别词表取 CSV `type` 列去重字典序）。"
            "②`sim/obs_encode.py` 新增点级特征位（`POINT_SCHEMA`／`PointRow`／`PointTable`／"
            "`point_table`）：每件每效果点一行，装 `n`（盘面选择器计数）、`threshold`（CSV `threshold` 列）、"
            "`n − threshold`、`k`、`base`，逐列存在位与点 id；未闭合点按批三分类表的 "
            "`runtime`／`gap` 标缺失原因，缺值走显式缺失位；数据面取点表载荷量出口与批一批二出口，"
            "缺失行不补零。`ObsEncoding` 增 `points` 面，`dims()`／`fingerprint()`／`meta` 同步；"
            "逐 token 数值面增 `pd_bits_n`。③`pd` 承载位：`Token` 增 `pd` 字段（盘面条目原样携带），"
            "`train/build_pool_corpus.py` 与 `train/opp_pool.py` 的盘面件字段面收 `pd`"
            "（池 schema v2，`item_field_extra` 不再因 pd 触发），盘面去重签名计入 `pd`。"
            "战斗、商店、合成、整局、评分语义与事件流零改动；两条观测链里摆放线（`sim/obs.py`）键序不变，"
            "端到端线（`sim/obs_encode.py`）世代由 obs v6 升到 v7。"
        ),
    },
    {
        "version": "1.42",
        "commit": "f45aa38f9",
        "released_at": "2026-11-18",
        "summary": (
            "编码增量维护（S5.1147 第四件）：`ObsEncoder` 逐行缓存复用 token 与数值面、"
            "几何与 L2 通道矩阵向量化、点级 `n` 由行集现算"
        ),
        "detail": (
            "锚点 f45aa38f9（S5.1147 分叉点；自任务提交起生效）。改动面三处："
            "①`sim/obs_encode.py` 的 `ObsEncoder` 加逐行缓存（变更检测键 → token 与数值面），"
            "件未变时只换行号与段位序号、不重建标签；变更签名（盘面条目、储物箱段、商店段、"
            "盘面占格数、`meta`）不变时直接复用上一次编码结果，`meta.l2_step.reused` 标记该路径；"
            "②`sim/obs_tensor.py` 的 `geom_matrices` 与 `l2_counts_matrix` 改向量化（相对位置码一次算、"
            "4-邻接走格索引面、通道偏置走 `np.maximum.at`），新增 `l2_rows_matrix` 供按源行重算；"
            "③点级特征位的 `n` 改由 L2 缓存的行集现算（判据同 `board_parse._affected_slots_for_cells`："
            "其它非背包实例占格与星格集相交，再按真值表三值过滤），去掉逐盘 IR 构图；全量与增量两条"
            "路径共用同一实现，指纹逐步对拍 521 次 0 差异。战斗、商店、合成、整局、评分语义与事件流零改动。"
        ),
    },
    {
        "version": "1.43",
        "commit": "f45aa38f9",
        "released_at": "2026-11-18",
        "summary": (
            "编码增量维护收口（S5.1147）：数值面逐 token 对齐修正后的最终封印"
            "（1.41 观测契约三件 ＋ 1.42 增量维护）"
        ),
        "detail": (
            "锚点 f45aa38f9（S5.1147 分叉点；自任务提交起生效）。本版只含一处数值面修正："
            "数值面构造按 token 表全长对齐（全局 token 与盘面位图 token 无逐行缓存，行键补空位），"
            "修掉逐行缓存引入的数值面行数少两行；观测契约三件（位图支多通道张量、点级特征位、"
            "pd 承载位）与增量维护（逐行缓存、几何与 L2 矩阵向量化、点级 n 由行集现算）语义同 1.41／1.42。"
            "战斗、商店、合成、整局、评分语义与事件流零改动。"
        ),
    },
    {
        "version": "1.44",
        "commit": "f45aa38f9",
        "released_at": "2026-11-18",
        "summary": "格式化收口封印（S5.1147）：新增测试与改动文件经 ruff 格式化，语义同 1.41—1.43",
        "detail": (
            "锚点 f45aa38f9（S5.1147 分叉点；自任务提交起生效）。本版只含格式化："
            "本卡改动的 sim 文件与新增回归经 ruff format 规范化，语句与取值零改动；"
            "观测契约三件、编码增量维护与数值面对齐语义同 1.41—1.43。"
        ),
    },
    {
        "version": "1.45",
        "commit": "b02bf87f1",
        "released_at": "2026-11-18",
        "summary": (
            "观测面 v8（S5.1149）：分段 token 面、合成面五字段（含 craft_options 纯函数）、"
            "交易面两行表、位图支收窄为几何 8 路"
        ),
        "detail": (
            "锚点 b02bf87f1（S5.1149 分叉点；自任务提交起生效）。改动面四处："
            "①`sim/obs_encode.py` 的数值面改**分段布局**——盘面（A1–A15）／储物箱（B1–B6）／"
            "商店槽（C1–C8）／全局（G1–G17）／空对象（E1）各一张字段表（`SEGMENT_FIELDS`），"
            "全表特征名带段前缀、token 只写自己那一段（318 列）；`x`／`y` 输出整数、`rot` 改四向 "
            "one-hot、自定义「层」三向 one-hot（一般／背包类／镶嵌态宝石）；盘面位图 token 与 "
            "`board_bag_cells`／`board_item_cells`／`board_filled` 三个摘要特征删除（位图支自带摘要槽）。"
            "②A12 合成面五字段落位：前四项直读实例属性（`recipe_id` 由配方串映射表号），"
            "`craft_options` 新增纯函数（`craft_options_of`／`_craft_neighbors`，判据 "
            "`canStartNewRecipe` ∧ `isPlaced` ∧ 多集减法缺失料命中，逐配方去重、逐邻件计数）。"
            "③交易面三段：`sim/obs.py` 增 `meta.trade_face`（当期解析概率与加成、A 件所在处、B 件环数据），"
            "编码侧 `trade_table` 产出 T2／T3 两行表（存在位同取 `active`，无交易时两行全零）；"
            "`trade_chance` 取解析值，不取 `Sellbox.tradeChance` 缓存。"
            "④`sim/obs_tensor.py` 位图支只留几何面（实体格／容器格／四类星格／镶嵌位／空格值面，共 8 路），"
            "删类别 one-hot／锁定／可移除三组通道（schema `bpb.obs.bitmap.v2`）；"
            "`sim/obs.py` 增全局解析量（血量上限、耐力上限与消耗速率、下回合金币、rating、"
            "商店稀有度分布）与商店账本派生两项。战斗、商店抽取、合成绑定、整局、评分语义与事件流零改动。"
        ),
    },
    {
        "version": "1.46",
        "commit": "fee0eabb9",
        "released_at": "2026-11-18",
        "summary": (
            "镶槽宝石作合成料 ＋ 断链同轮重检 ＋ 熔炼按 CraftingPriority 排序（S5.1150）："
            "`place_socket` 发 item_added 且不改 placed，候选面改 `can_combine`（placed ∨ 镶嵌态）双支"
        ),
        "detail": (
            "锚点 fee0eabb9（S5.1150 分叉点；自任务提交起生效）。本版在 1.45（S5.1149 观测面 v8）"
            "之上叠加合成面三项改动，改动面三处："
            "①合成候选面：`BoardItem.is_available_for_crafting` 去掉附加的 placed 过滤（源码三条"
            "判据不含 placed），新增 `can_combine`（= placed；宝石覆写为镶嵌态恒真）承接 "
            "CraftingManager.gd:67 的 `placed or (isGem and socket!=null)` 双支，placed 前置移到"
            "调用点（自身作 base 贪心与 checkNeighbor 另补 `_is_placed`，镶嵌态宝石读宿主）；"
            "②候选邻居面：`_neighbor_items_and_gems` 按 getNeighborItemsAndGems（Item.gd:5801-5807）"
            "并入自身与各邻件的 socket 宝石，镶嵌态宝石按 Gem.getNeighborItemsAndGems"
            "（Gem.gd:379-391）取宿主 ＋ 宿主同面邻件；`place_socket` 发 `CraftingManager.itemAdded`"
            "（Gem.gd:238-239），`_detach_socket` / `remove_item` / `_unplace_uid_same_object` 按 "
            "removeFromInventory 补宝石侧 itemRemoved；"
            "③断链同轮重检：`CraftingManager._update` 把被解绑件与所属 base 推回同一批 pending"
            "（CraftingManager.gd:36-68），`set_locked` 不再由调用方补料；熔炼按 getCraftingPriority "
            "降序结算（Util.gd:1603-1609、1649-1650），`Recipe.fuse` 的 socket 宝石料摘槽与宝石"
            "催化剂回储物箱分支补齐。29 条以宝石为成分的配方由整段缺失转为可绑定；4,311 盘语料"
            "对拍零回归（292 盘只增、0 盘丢失、0 盘改换）。观测面 v8（1.45）语义不变。"
        ),
    },
    {
        "version": "1.47",
        "commit": "de4c453db",
        "released_at": "2026-11-18",
        "summary": (
            "观测面两文件按职责拆分（S5.1151）：`sim/obs_encode.py` 2,693 行拆成入口 ＋ 十件、"
            "`sim/obs.py` 1,262 行拆成入口 ＋ 四件，每件 ≤400 行；字段、取值、判据零改动"
        ),
        "detail": (
            "锚点 de4c453db（S5.1151 分叉点；自任务提交起生效）。本版只移动代码与模块边界，"
            "字段、取值、判据与对外签名零改动，改动面四处："
            "①`sim/obs_encode.py` 保留对外入口 `encode`，按职责拆出 `obs_encode_schema`（字段表与契约："
            "`FEAT_NAMES`／段切片／交易两行字段表／点级 schema 常量）、`obs_encode_rows`（raw obs 取面、"
            "储物箱截断记账、商店账本）、`obs_encode_tokens`（token 面与编码产物）、`obs_encode_craft`"
            "（合成派生面）、`obs_encode_geom`（单实例几何与全量建图）、`obs_encode_l2`（L2 图增量维护）、"
            "`obs_encode_feats`（逐段数值面）、`obs_encode_trade`（交易面与动作面对位判据）、"
            "`obs_encode_points`（点级特征位）、`obs_encode_incremental`（逐步编码器 `ObsEncoder`）；"
            "②`sim/obs.py` 保留 meta 与三条投影入口（`project_shop_obs`／`project_battle_obs`／"
            "`project_run_over_obs`），按职责拆出 `obs_layout`（布局 JSON 编解码、实例装配、引用体检）、"
            "`obs_board`（盘面／储物箱／商店／可放置域／掩码／血量）、`obs_opponent`（对手可见面）、"
            "`obs_global`（全局面与交易面解析量）；③判据：冻结刺激池 1,200 盘真实盘面（含镶嵌宝石 916 盘、"
            "占格数 ≥50 的 1,101 盘）＋随机对局 240 个决策态（全量与增量两条路径）共 1,680 项，"
            "拆分前后指纹、数组字节、token 面、点级行、交易两行与 `meta` 逐字段相同、0 差异；"
            "`sim/test_s51149_obs_v8.py`（设计稿字段表比对与动作面同源）、`sim/test_s51123_obs_encode.py`"
            "（编码确定性、L2 增量≡全量、储物箱记账）、`sim/test_m6_obs_env.py`（raw obs 逐键同构）等 "
            "191 例全绿；④新增 `sim/test_s51151_obs_split.py` 4 例（入口契约面完整、单源同一性、"
            "编码入口单点）。观测面语义与读数覆盖口径不变。"
        ),
    },
    {
        "version": "1.48",
        "commit": "de4c453db",
        "released_at": "2026-11-18",
        "summary": (
            "拆分后契约面补齐（S5.1151）：`sim.obs` 再导出 `gid_of` 与 `_uid_int`（导入面，编码逐字节不变）"
        ),
        "detail": (
            "锚点 de4c453db（S5.1151 分叉点；自任务提交起生效）。本版在 1.47（观测面两文件按职责拆分）"
            "之上补一处导入面：`sim/obs.py` 的契约面补 `gid_of`（原由模块顶层从 `sim/run_engine` 导入而"
            "成为 `sim.obs.gid_of`）与 `_uid_int`（拆到 `sim/obs_layout.py` 后按模块属性取用），"
            "消费方 `train/api/place_actions.py` 的两处 `from sim.obs import …` 恢复可取值。"
            "改动面只有 `sim/obs.py` 的两行导入与 `sim/test_s51151_obs_split.py` 的契约面清单；"
            "字段、取值、判据与对外签名零改动，1,680 项状态对拍仍逐字段相同（对拍产物文件 sha256 "
            "`0AE3453A…F2139F` 前后一致）。全量分片验收档 6,668 passed／107 skipped／6 failed"
            "（六条全在 `spec/known_failures.txt`，清单外 0）。"
        ),
    },
    {
        "version": "1.49",
        "commit": "787f5f38d",
        "released_at": "2026-11-18",
        "summary": (
            "中间封存（工作区取面）：动作—状态读写面表 `sim/action_rw.py` ＋ 耐力消耗取值改点，"
            "提交面封印见 1.50"
        ),
        "detail": (
            "锚点 787f5f38d（本任务分叉点；自任务提交起生效）。本版新增一个只读表模块："
            "`sim/action_rw.py` 登记公共状态（raw obs）的源字段（盘面／储物箱／商店槽／meta／"
            "trade／hp）、每类原子动作的写面（`ActionRW.writes`）与读面（决策层共用 "
            "`DECISION_READS` ＋ 执行层 `ActionRW.reads`），并提供 `state_face`／`diff_face`／"
            "`changed_rows` 三个纯函数。该模块不被任何生产路径导入（引擎、观测投影、编码器、"
            "动作面均未引用），故战斗、商店抽取、合成、整局、观测与评分语义与事件流零改动。"
            "核对（`retain/verify_action_rw.py`，语料 2,550 个真实决策步、五条对局臂覆盖满盘／"
            "宝石／合成／交易态）：写面逐步无未声明改写（2,550／2,550），声明的 4 个字段在语料"
            "里未触发（熔炼结算的 bond 三件与独特槽保底累加器，条件路径）；决策层读面逐态无"
            "未声明读取且声明字段全覆盖；执行层读面 10 类动作逐字段反事实零差异。回归 "
            "`sim/test_s51154_action_rw.py` 3 例。"
        ),
    },
    {
        "version": "1.50",
        "commit": "787f5f38d",
        "released_at": "2026-11-18",
        "summary": ("提交面封印（S5.1154 ①）：动作—状态读写面表 `sim/action_rw.py` 落库"),
        "detail": (
            "锚点 787f5f38d（本任务分叉点；自任务提交起生效）。本版把 1.49 的中间封存内容按"
            "**提交面**重新封印（1.49 的 sha 按工作区取面，含任务第三件的取值改点；1.50 起 sha "
            "只覆盖已提交内容）。内容＝新增只读表模块 `sim/action_rw.py`：公共状态（raw obs）的"
            "源字段表（盘面／储物箱／商店槽／meta／trade／hp）、每类原子动作的写面"
            "（`ActionRW.writes`）与读面（决策层共用 `DECISION_READS` ＋ 执行层 `ActionRW.reads`）、"
            "`state_face`／`diff_face`／`changed_rows` 三个纯函数。该模块不被任何生产路径导入，故"
            "战斗、商店抽取、合成、整局、观测与评分语义与事件流零改动。核对（`retain/"
            "verify_action_rw.py`，语料 2,550 个真实决策步、五条对局臂覆盖满盘／宝石／合成／"
            "交易态）：写面逐步无未声明改写（越界 0），声明的 4 个字段在语料里未触发（熔炼结算的"
            "bond 三件与独特槽保底累加器，条件路径）；决策层读面逐态零越界且 22 个声明字段全"
            "覆盖；执行层读面 10 类动作逐字段反事实零差异。回归 `sim/test_s51154_action_rw.py` 3 例。"
        ),
    },
    {
        "version": "1.51",
        "commit": "787f5f38d",
        "released_at": "2026-11-18",
        "summary": (
            "提交面封印（S5.1154 ①）：动作—状态读写面表 `sim/action_rw.py` 落库"
            "（格式化后按提交面取 sha）"
        ),
        "detail": (
            "锚点 787f5f38d（本任务分叉点；自任务提交起生效）。本版＝1.49／1.50 两次中间封存"
            "（工作区取面与格式化前取面）的提交面重封印：sha 只覆盖已提交内容。内容＝新增只读表"
            "模块 `sim/action_rw.py`：公共状态（raw obs）的源字段表（盘面／储物箱／商店槽／meta／"
            "trade／hp）、每类原子动作的写面（`ActionRW.writes`）与读面（决策层共用 "
            "`DECISION_READS` ＋ 执行层 `ActionRW.reads`）、`state_face`／`diff_face`／"
            "`changed_rows` 三个纯函数。该模块不被任何生产路径导入，故战斗、商店抽取、合成、整局、"
            "观测与评分语义与事件流零改动。核对（`retain/verify_action_rw.py`，语料 2,550 个真实"
            "决策步、五条对局臂覆盖满盘／宝石／合成／交易态）：写面逐步无未声明改写（越界 0），"
            "声明的 4 个字段在语料里未触发（熔炼结算的 bond 三件与独特槽保底累加器，条件路径）；"
            "决策层读面逐态零越界且声明的 22 个字段全覆盖；执行层读面 10 类动作逐字段反事实零"
            "差异。回归 `sim/test_s51154_action_rw.py` 3 例。"
        ),
    },
    {
        "version": "1.52",
        "commit": "787f5f38d",
        "released_at": "2026-11-18",
        "summary": (
            "增量回传与掩码提速（S5.1154 ②③）：`face_step` 回传本步增量、编码器按增量判据、"
            "`mask.place` 走 `place_scan`、耐力消耗取值改走 `catalog.ItemSpec`"
        ),
        "detail": (
            "锚点 787f5f38d（本任务分叉点；自任务提交起生效）。①`sim/face_delta.py` 新增"
            "`FaceDelta`：段级（写面字段取自 `action_rw.write_fields`）＋ 条目级（盘面／储物箱"
            "新增与移除、商店槽、meta 键、交易面、整面变动标记）增量，`SimBackend.face_step` 的"
            "`FaceStep` 增 `delta` 字段；②`ObsEncoder.encode(raw, delta=…)` 按增量判复用，取消"
            "逐件属性面比对（`_signature`）；③`PlayerBoard._place_ok` 抽出 `can_place` 判据本体并"
            "新增 `place_scan`（形状旋转与两层占格集提到循环外），`sim/obs_board.mask_obs` 的 "
            "`place` 取值面改走它，313 态与逐格 `can_place` 对拍零差异；④`stamina_usage_of` 由 "
            "CSV 原始列直读改为走 `catalog.item_spec` 的 `ItemSpec`（主 cd ＋ `extra_cds`，与 "
            "`get_base_cooldown_index` 同源），四件多值 cd 物品（454／482／490／495）不再抛错，"
            "515 件单值 cd 新旧口径合计零差异。对拍：增量与全量两路径 923 态（满盘 419 态）指纹"
            "零差异、增量声明写面逐步零越界。吞吐：满盘态单次步进 0.48–0.84 毫秒（掩码面优化前"
            "约 1.0），单次编码 1.06–2.13 毫秒、单次模拟 1.54–2.97 毫秒 ⇒ **编码与模拟吞吐判据"
            "未达**（判据 0.1／1.1 毫秒），余量集中在合成面与点级行的全表重算。回归 "
            "`sim/test_s51154_action_rw.py` 3 例 ＋ `sim/test_s51154_stamina.py` 4 例。"
        ),
    },
    {
        "version": "1.53",
        "commit": "15edd4d76",
        "released_at": "2026-11-18",
        "summary": (
            "编码增量补丁器（S5.1157）：按 `FaceDelta` 只重算受影响件；token 与点行去位置化、"
            "合成面静态缓存、L2 行集按变更键补丁"
        ),
        "detail": (
            "锚点 15edd4d76（S5.1157 分叉点；自任务提交起生效）。"
            "①新增 `sim/obs_encode_patch.py`（`ObsPatch` 增量补丁器）与 "
            "`sim/obs_encode_patch_face.py`（逐段装配件）：盘面件按 `FaceDelta` 报出的实例号与"
            "属性面变更签名定位受影响件，其余行按序位重排复用；合成面只重算本件与候选邻件集"
            "可能变化的件，静态部分（配方料表／类型词／背包类判据／「本件能否作某配方的料」）"
            "按名与配方缓存；点级行按件缓存，只重算星格与受影响件占格相交的件；L2 图走 "
            "`L2Cache.patch_rows` 只给变更行与移除键。②token 与点行去位置化：`Token` 删冗余 "
            "`index`／`kind_index`（位次即身份）、`PointRow` 改实例键 ＋ `PointTable.tokens` "
            "平行位置表，故插入一件只改数组行排列；`Token.attrs` 存原始映射，规范化只在指纹"
            "与比对时现算。③`ObsEncoder` 改为 `ObsPatch` 的对外薄壳，`encode()` 删逐行缓存"
            "参数（双路径收成一条全量基准 ＋ 一条增量）。对拍：增量与全量两路径 1,513 态"
            "（满盘 754／含镶宝石 56／含合成 189／交易活跃 41）指纹零差异。吞吐：满盘态单次"
            "编码 0.40 毫秒（全量路径 1.51）、单次步进 0.60、单次模拟 0.99 毫秒 ⇒ **单次模拟"
            "判据（≤1.1）达标、单次编码判据（≤0.1）未达**，余量在 L2 出边重算与逐件 token "
            "重建。回归 `sim/test_s51157_patch.py` 5 例。"
        ),
    },
    {
        "version": "1.54",
        "commit": "15edd4d76",
        "released_at": "2026-11-18",
        "summary": "提交面重新封印（S5.1157）：1.53 内容 ＋ 新增模块经 ruff 格式化，语句与取值零改动",
        "detail": (
            "锚点 15edd4d76（S5.1157 分叉点；自任务提交起生效）。本版＝1.53 内容的**提交面**"
            "重封印：`sim/obs_encode_patch.py`、`sim/obs_encode_patch_face.py`、"
            "`sim/test_s51157_patch.py` 三个新增文件经 `ruff format` 规范化（换行与缩进调整，"
            "语句、取值与判据零改动），并与主线 S5.1158 的 `point_gaps` 拆分合并后重取封印 sha。"
            "对拍与吞吐数字同 1.53（1,513 态零差异；满盘态单次编码 0.40 毫秒、单次模拟 0.99 毫秒）。"
        ),
    },
    {
        "version": "1.55",
        "commit": "3dfa28891",
        "released_at": "2026-11-19",
        "summary": "状态面超集与重建入口（S5.1159）：177 字段登记、raw obs 并入三段、随机流 (种子, 消费序)",
        "detail": (
            "锚点 3dfa28891（S5.1159 分叉点；自任务提交起生效）。新增 `sim/state_face.py`："
            "引擎可达字段登记表 177 条（已在 raw obs 48／需并入 40／随机流 8／只读 56／派生 7／"
            "历史 10／死面 8），机械遍历 `__dict__`／`__slots__` 双向核对零遗漏。raw obs 并入："
            "`meta.rng_state`（种子＋消费序，流的全部可变状态）、`meta.run_state`（losses／"
            "survival_mode／round_results／stamina／uid 计数／钩子计数／背包连带／对局参数／"
            "离板镶嵌宝石／对手游标）、`meta.shop_state`（sold_before／首店折扣槽／技能轮暂存／"
            "钩子保底／identify 池／槽 sale_mode＋bought_name＋pd／交易加成）、逐条目 "
            "`runtime`（位姿／placed／跨轮持久位 state／镶嵌槽位号）；观测编码三键与 runtime 一律"
            "不读（420 态编码指纹与改造前逐字节相同）。随机流改为 `(seed, consumed)` 两个整数并"
            "随状态面往返，`RngApi.seek` 从种子重放到该消费序；`build_engine` 是正式重建入口。"
            "判据：204 步动作序列（17 场战斗，含合成／交易／宝石镶嵌）逐步 raw obs 零差异，"
            "四检查点重建零差异；单次重建 0.50 毫秒（消费序 ≤698），raw obs 字节 +31%。"
            "回归 `sim/test_s51159_state_face.py` 3 例、`sim/test_s51159_rebuild.py` 7 例。"
        ),
    },
    {
        "version": "1.56",
        "commit": "3dfa28891",
        "released_at": "2026-11-19",
        "summary": "状态面内部面分区与导出面清单（S5.1159）：meta._internal ＋ 逐条目 _internal，编码不读内部字段",
        "detail": (
            "锚点 3dfa28891（S5.1159 分叉点；自任务提交起生效）。1.55 的并入段收敛成**显式分区**："
            "引擎级内部字段统一归 `meta._internal`（`rng_state`／`run_state`／`shop_state`），条目级归"
            "逐条目 `_internal`（位姿／placed／跨轮持久位 state／镶嵌槽位号）；原 `runtime` 键名与三个"
            "平铺 meta 键一并删除（无兼容层）。`state_face.EXPORT_FACE` 逐路径给出「是否导出」"
            "（导出 103／内部 41），是观测编码取面的单源依据；`INTERNAL_ONLY_KEYS` 与"
            "`INTERNAL_PREFIXES` 供回归与模型侧接线判定。新增 `sim/test_s51159_export_face.py` 12 例："
            "编码面 14 个模块的源码字符串常量不得出现内部面独有键名（静态面），真实 raw obs 经访问"
            "追踪代理跑 `encode()` 不得读到任何内部路径（动态面），并核对导出面清单对样本路径的分类"
            "完整性。判据：420 态编码指纹与改造前逐字节相同（含内部面改名前后）；204 步重建等价不变；"
            "`--fast` 验收档清单外失败 0。"
        ),
    },
    {
        "version": "1.57",
        "commit": "5a031a72c",
        "released_at": "2026-11-19",
        "summary": "合成差异收尾（S5.1153）：产物 socket 承接（C9）＋槽内宝石作基底熔炼（C10）",
        "detail": (
            "锚点 5a031a72c（S5.1153 分叉点；自任务提交起生效）。C9（`Recipe.gd:244-266`）："
            "base 销毁时槽内宝石按「base 槽位序 → 非催化料槽位序」迁入产物插槽，产物槽满后余量回"
            "储物箱，零槽产物与背包类物品产物全部回储物箱，催化剂自带槽内宝石不参与承接；承接宝石"
            "各发一次离场事件、入产物槽时再发一次入候选事件。C10（`Recipe.gd:216-229`）：熔炼扫描面"
            "扩为「在盘件 ＋ 在盘宿主槽内宝石」（`PlayerBoard.fusable_items`），槽内宝石基底结算时"
            "产物替换该槽内实例（宿主与槽位号不变、旧实例销毁）。新增 `sim/test_s51153_socket_fuse.py`"
            " 11 例（C9 槽满／槽位重编号／宝石侧离场事件／背包类产物／催化剂面，C10 三档升级／槽位"
            "保持／结算序，obs 盘面段与 `lineup_std` 往返）。判据：既有绑定面 2,000 盘指纹与改造前"
            "逐字节相同（sha f08fd09b…：11,736 件／2,347 宝石／4,911 bond／3,826 就绪）；"
            "`--fast` 验收档清单外失败 0。"
        ),
    },
    {
        "version": "1.58",
        "commit": "2587f0acf",
        "released_at": "2026-11-19",
        "summary": "星格四通道解析化（S5.1162）：关系判定搬进 sim/analytic/rel_star.py",
        "detail": (
            "锚点 2587f0acf（S5.1162 分叉点；自任务提交起生效）。新增 "
            "`sim/analytic/rel_star.py`（入口 E1＋E3）：行集＋真值表句柄 → 星格四通道关系"
            "记录集 `(源实例, 通道, 目标实例, count, phase)`，通道取源码枚举符号、`count` 为星格"
            "与目标占格交集格数、去重键 `(源, 通道, 目标)`、规范排序键 `(源位次, 通道表序, 目标"
            "位次)`；去重按 `isAffectingDistinct` 在同通道内按格扫描序（先 y 后 x）只收同名首个件。"
            "`sim/obs_encode_l2.py::_edges_of` 的星格四通道段改调该模块，旧内联实现在同名方法内删除；"
            "其余边类（包含、镶嵌、空包格、充能步、卡链）不变。判据：520 个引擎盘面（随机臂 260／"
            "囤积臂 260，四档件数、含 75 个含宝石盘面）星格边 327 条逐边差集 0；合成星格密集臂 120 盘"
            "（890 条边）差集 0；合成去重臂 40 盘差集 40 条且逐条等于去重语义。星格段单次调用中位 "
            "1.30→1.07 微秒（同盘面对照，比 0.80）；端到端单次编码中位 0.395 毫秒（同状态旧实现 "
            "0.389–0.395 毫秒，差在噪声内）。观测编码字段与列序不变。"
        ),
    },
    {
        "version": "1.59",
        "commit": "2587f0acf",
        "released_at": "2026-11-19",
        "summary": "提交面重新封印（S5.1162）：1.58 内容经 ruff format 规范化，语句与取值零改动",
        "detail": (
            "锚点 2587f0acf（S5.1162 分叉点；自任务提交起生效）。1.58 的 `sim/analytic/"
            "rel_star.py` 与 `sim/analytic/__init__.py` 经 `ruff format` 规范化后重封印，新增"
            "语句与取值零改动；`sim/obs_encode_l2.py` 的星格段切换与其余边类保持 1.58 状态。"
        ),
    },
    {
        "version": "1.60",
        "commit": "1056d5f2a",
        "released_at": "2026-11-19",
        "summary": "几何面统一与星格关系面收敛（S5.1164）：行集几何收进 layout/row_geom，星格关系面一份实现",
        "detail": (
            "锚点 1056d5f2a（S5.1164 分叉点；自任务提交起生效）。①行集 → 几何的唯一实现搬到 "
            "`layout/row_geom.py`（`row_geoms`：形状旋转、星格旋转与平移、动态 affected 偏移、"
            "闪电站 cells、Acorn Ace 受影扩展），`sim/board_parse.parse_layout` 改为薄壳、对外"
            "输出与 problems 报文逐字节不变；`sim/obs_encode_geom.make_rec` 改吃行几何，`L2Cache` "
            "增整盘受影扩展开关（在场状态一变则全部行几何重估，星格面在 `_Rec.stars` 层并扩展），"
            "Acorn Ace 盘面的编码器星格边与整盘解析同口径（800 盘逐边差集 0，其中 38 个 Acorn "
            "盘面比改动前多出受影扩展边）。②星格四通道关系面迁到 `layout/rel_star.py`（判据 E1＋"
            "E3 单源），`layout_l2_graph` 的星位边构造改调该模块、自建分支删除，E3 去重随之生效"
            "（40 个去重盘面各少 1 条同名描述符边，与纯函数面逐边相同）；`sim/analytic/` 包删除，"
            "`rel_star` 对 `sim.board_parse` 的惰性依赖去掉（顶层只依赖 layout 设施）。观测编码"
            "字段与列序不变：620 个真实决策态 encode 逐字节相同（含点表与账本面）。"
        ),
    },
    {
        "version": "1.61",
        "commit": "887b04c4c",
        "released_at": "2026-11-19",
        "summary": "解析化第二段（S5.1166）：内容物、镶嵌、充能接收三类关系抽成 layout 层纯函数",
        "detail": (
            "锚点 887b04c4c（S5.1166 分叉点；自任务提交起生效）。①新增三个纯函数模块："
            "`layout/rel_inside.py`（`inside_relations`：判据只留 `Bag.canApplyEffect`，通道取源码"
            "枚举 `AffectedTile.AffectsInside`，`count=1`、`phase=摆放时`；交付面 `edge_model` 按边"
            "记标记，不进关系定义）、`layout/rel_embed.py`（`embed_relations`：`GemMode` 四值全留，"
            "插槽号作结构字段 `socket_index`）、`layout/rel_charge_recv.py`（`charge_received_relations`："
            "接收入口 `chargeReceived`／`chargeLeft` 判据 `reactsToCharges`，弹道路与 Thunder Drake "
            "星格直连两路并列，`count=1`、不带步号、`phase=战斗期`；格主裁决与步格集同处单源）。"
            "②两处消费方切换并删内联循环：`sim/obs_encode_l2.py::L2Cache._edges_of` 的背包与镶嵌分支、"
            "`layout/l2_graph.py::layout_l2_graph` 的对应循环；`L2Cache` 的格主裁决删自造实现改走"
            "`rel_charge_recv.owner_of`。③观测编码 L2 边表按新通道与新记录输出：边类 `contains` 改名 "
            "`AffectsInside`（D0306）、`embedded` 的 `gem_mode` 改四值符号并新增 `socket_index`、新增"
            "边类 `charge_received`（D0307）；Thunder Drake 的 Lightning 星格不再产 lightning 通道关系。"
        ),
    },
    {
        "version": "1.62",
        "commit": "887b04c4c",
        "released_at": "2026-11-20",
        "summary": "机会节点接口（S5.1167）：四类随机源的结果集与概率、后状态、按分布采样，回放 v2 标识",
        "detail": (
            "锚点 887b04c4c（S5.1167 分叉点；自任务提交起生效）。新增 `sim/chance.py`："
            "`chance_node`／`chance_children`／`sample_outcome`／`settle_branch`／`advance_to_decision`；"
            "判决点探针把商店逐槽抽取链、购买触发、熔炼变体与开战二元暴露成「结果集＋概率」，"
            "路径概率＝逐步乘积；发牌与进店按源码同序抽样，购买触发与熔炼按强制前缀 DFS 枚举并按"
            "后状态去重；开战节点后状态＝`combat_prepare` 的输出、概率槽留空，两分支差集只有 "
            "`wins`／`losses`／`tries`／`round_results`（结算段的回满血／回合号推进／轮结账／终局判定"
            "为确定性共用过渡）。`RunEngine.fight` 拆 `combat_prepare`／`combat_execute`／"
            "`settle_combat`（`open_next_round` 可停在结算态），`_open_round` 拆 "
            "`start_round_bookkeeping`／`open_round_roll`；`sim/shop.py` 与 `sim/families.py` 的抽取链"
            "加判决点标签（无探针时恒等）。回放升 `bpb.e2e.replay.v2`：`chance` 段增 `node_id`／"
            "`outcome_id`，跨行重算校验，无兼容层。机制取值零改动：既有整局推进、战斗结算与商店抽取"
            "逐位不变（判据见 `825/报告/S5.1160-5.1169/S5.1167-机会节点接口.md`）。本条目为合并树重封"
            "的终态（封印 sha 按 `3055722f4` 上的合并树计算）。"
        ),
    },
    {
        "version": "1.63",
        "commit": "d9e19ac30",
        "released_at": "2026-11-20",
        "summary": (
            "合成 C11 不生成产物分支（S5.1161）：Piggybank 砸开配方且盘面持 Piggy Pinata 时"
            "不生成产物，判据三函数与源码同名同义单源"
        ),
        "detail": (
            "锚点 d9e19ac30（S5.1161 分叉点；自任务提交起生效）。`Recipe.fuse` 的「其余 → "
            "base 原位」支前加 `allowGeneratingFusionItem` 分流（`Recipe.gd:231-278`）："
            "`sim/crafting.py` 新增 `is_smash_recipe`（首料 Hammer 或 Thors Hammer，"
            "`Piggybank.gd:31-34`）、`has_pinata`（`ItemBook.isItemInInventory:326-335`："
            "盘面或 socket，储物箱不计）、`allow_generating_fusion_item`（`Item.gd:6450-6451` "
            "基类恒真；`Piggybank.gd:40-43` 覆写，Lucky Piggy 继承）。判据为假时按 "
            "`Recipe.gd:271-278` 结算：非催化料与基底槽内宝石回储物箱、基底移除、催化剂保留"
            "并清 bond、不实例化产物、不调 `Game.onItemCrafted`（不触 Anvil）。取值零改动面："
            "2,000 盘不含 Piñata 的逐盘结算指纹与改造前逐字节相同（sha256 956a251d…，"
            "1,032 盘触发熔炼、1,594 条事件）；800 盘含 Piñata 集合中 141 盘差异恰好等于"
            "「砸开链就绪 ∧ 盘面持 Piñata」全集，其余 659 盘逐盘相同、无意外差异。凡以熔炼"
            "结果或以含 Piggybank 盘面作输入的读数按本版重取。依据 "
            "`825/报告/S5.1160-5.1169/S5.1161-合成C11不生成产物分支.md`。"
        ),
    },
    {
        "version": "1.64",
        "commit": "116d89309",
        "released_at": "2026-11-20",
        "summary": (
            "L1 权威篇锚点与出处刷新（S5.1168）：goldGain 补第 20 项、源码行锚与数据表出处串改指现行单源"
        ),
        "detail": (
            "锚点 116d89309（S5.1168 分叉点；自任务提交起生效）。①`sim/run_rules.py` 的 `GOLD_GAIN` "
            "由 19 项补到 20 项（末项 16），与 `Core/Game.gd:194-198` 字面表逐项相等；`get_gold_gain` "
            "原本按 `min(len-1, round-1)` 夹取，取值面零变化（r19／r20 均取 16）。②`sim/run_rules.py`、"
            "`sim/run_engine.py`、`sim/crafting.py`、`sim/matchmaking.py` 的源码行锚按 1.1.10 源改正"
            "（getGoldGain 917-927／getHealthGain 936-946／startRound 3606-3701／startFreshRun 2358／"
            "runOver 3029-3044／handicap 2609-2623／sort_BagOrder 5387-5388 等）。③`layout/star_truth_table.py` "
            "与 `eval/mech/item_edges.py` 的几何出处串改指 `layout/row_geom`（`LIGHTNING_CELLS`／"
            "`dynamic_affected_offsets`），真值表与 item_edges 表重生成，真值面逐字段与改前相同。"
            "判定与取值零改动：推进路径不读注释与出处字段，`item_edges build --check` 与真值表重跑"
            "逐字节一致。依据 `825/报告/S5.1160-5.1169/S5.1168-权威篇锚点与出处刷新.md`。"
        ),
    },
    {
        "version": "1.65",
        "commit": "0100a2072",
        "released_at": "2026-11-20",
        "summary": (
            "动作面与位姿轴换代（S5.1172）：对象三类、操作七名、位姿 253、离板即摘宝石、回放 v3"
        ),
        "detail": (
            "锚点 0100a2072（S5.1172 分叉点；自任务提交起生效）。①`sim/action_face.py` 对象表收成"
            "三类（已拥有物品／商店槽／空对象；`FaceObject.where` 给所在处与段内序，镶嵌态由 "
            "`socketed` 派生）；操作段收成七名（`place`／`lock`／`sell`／`freeze`／`unfreeze`／"
            "`reroll`／`combat`），购买并入商店槽的 `place`（落板／入箱／锚点镶嵌三条路径），"
            "收回储物箱与宝石取下并入已拥有物品的 `place` ＋ 储物箱位姿。②位姿轴 253 项"
            "（0–251 盘面位姿 ＝ `(y*9+x)*4 + rot 序`，252 ＝ 储物箱位姿）；新增代表朝向单源 "
            "`shape_rot_classes`／`shape_rep_rots`／`shape_rep_rot`（按形状旋转等价类给 1／2／4 "
            "类），掩码只留代表朝向，落位执行把朝向规范到代表朝向；摆放掩码排除当前位姿"
            "（盘面件按占格等价类、储物箱件按储物箱位姿、镶嵌态宝石按宿主锚点格）；`_legal_tl` "
            "的合法 top-left 判据由「top-left 本身须空」改为「每个实体格须空」（凹形件的 "
            "top-left 可落在被占格上）。③`sim/joint_face.py` 轴序改「对象→操作→位姿」嵌套升序，"
            "三层组内归一化改为对象优先（对象层单组、操作层按对象分组、位姿层按对象-操作分组）。"
            "④`sim/run_engine.py` 的离板过渡收进 `_unplace_uid_same_object` 单点：条目离开盘面时"
            "槽内宝石先摘槽回落储物箱（台账 PD-013），`_push_floating_to_storage` 与 "
            "`accept_trade` 在该点接入，`sell` 原样覆盖；「镶嵌态宝石＋宿主不在盘面」在环境里"
            "不可达。⑤`sim/action_rw.py` 读写面表按七名重写（`place` 合并落板／入箱／镶嵌与购买，"
            "写面取并集），`DECISION_READS` 增 `board.rot`。⑥`sim/obs_encode.py` 按 `where`／"
            "`entry_index` 取条目（分段布局与字段表不变）。⑦回放升 `bpb.e2e.replay.v3`（对象行字段"
            "带 `where`／`entry_index`／`socketed`／`host_uid`；储物箱位姿记 `index=252`、"
            "`x`／`y`／`rot` 记 -1；机会结果按「商店槽的摆放 ＋ 刷新 ＋ 开战」判定），旧格式读入"
            "硬报错；`train/e2e_selfplay.py` 按两层轴序分层采样，`train/e2e_joint_face_probe.py` 与 "
            "`train/e2e_budget_probe.py` 同步。量测（"
            "`825/报告/S5.1170-5.1179/evidence/s51172/joint_face_probe.json`）：随机臂 40 局 "
            "12,084 决策态上联合面动作集与三段面掩码逐条相同（不一致 0）、三层归一化最大偏差 "
            "6.66e-16、原子数中位 105／p95 219／最大 366；掩码构建 p50 0.109 毫秒、枚举 p50 "
            "0.105 毫秒。依据 `825/报告/S5.1170-5.1179/S5.1172-动作面与位姿轴换代.md`。"
        ),
    },
    {
        "version": "1.66",
        "commit": "db18d540e",
        "released_at": "2026-11-20",
        "summary": (
            "砸开熔炼的爆炸生成面（S5.1174）：进店炸开与砸开熔炼共用同一生成面、"
            "进店掷骰源改正为 Piñata 的 shopChance、池口径单源"
        ),
        "detail": (
            "锚点 db18d540e（S5.1174 分叉点；自任务提交起生效）。①生成面单源：`sim/families.py` "
            "新增 `explode_pool`（池面）与 `explode_generate`（引擎流洗牌 ＋ 售价 top-heavy 抽到 "
            "累计售价 7 ＋ 逐件入储物箱），`PiggybankShopHook._explode` 与 "
            "`RunEngine._fuse_all_ready` 的无产物分支共用一份实现（`Piggybank.gd:44-80`）。砸开"
            "路径接在熔炼结算之前取池（对应 `finishFusing()` 先调 `explode()`、后调 Item 基类"
            "结算），基底移除与料件／宝石去向往 C11 分支不变，熔炼事件增 `exploded` 字段。"
            "②进店炸开掷骰源改正：`explodeRandomly`（`Piggybank.gd:16`）掷的是 "
            "`piggyPinataDescriptor.shopChance`=30，原实现取 Piggybank 自身 shopChance=0 → 该"
            "路径自实现起从未触发；改正后按 30% 掷骰。③池口径：池＝本轮可生成的全部物品（除"
            "基底自身），两个过滤器位只放宽 crafted 宝石与 gated 护符，不限制类型"
            "（`ItemBook.gd:1540-1612`）；`sim/data/gold_mechanics.json` 三条描述串同步。"
            "④机会节点面：池序洗牌经 `rng_shuffle(site=...)` 登记 `explode.pool_order` 为不可"
            "解析判决点，抽物登记 `explode.item`／`.top_heavy`／`.quantile`；`_ItemPool` 增 "
            "`site` 字段（缺省 `lootbox.item`，既有调用方取值零变化）；`chance_node` 的「首步"
            "不可解析」支按动作键给节点种类（卖出链归 `fuse`，原固定 `on_bought`）。⑤取值面："
            "进店路径 2,000 盘（不持 Piñata）逐盘指纹与改前逐字节相同（聚合 sha256 "
            "46eb7d46…）；持 Piñata 的 2,000 盘中差异 227 盘恰为「Piggybank 在盘 ∧ Piñata 在盘 "
            "∧ 30% 掷中」，其余 1,773 盘逐盘相同；熔炼面 800 盘（不持 Piñata）逐盘相同（聚合 "
            "sha256 717ba1fd…），持 Piñata 的 800 盘中差异 689 盘恰为「砸开链就绪 ∧ 持 Piñata」。"
            "⑥池面：240 局面池面与 `can_be_generated` 逐项一致（失配 0）；阈值门 400 抽样中持有"
            "阈值＋1 件时入池率 0.230（Wilson 95% [0.191, 0.274]，解析 0.2）。凡以 Piggybank "
            "炸开面或以含 Piñata 盘面的熔炼结果为输入的读数按本版重取。依据 "
            "`825/报告/S5.1170-5.1179/S5.1174-砸开熔炼爆炸生成面.md`。"
        ),
    },
    {
        "version": "1.67",
        "commit": "db18d540e",
        "released_at": "2026-11-20",
        "summary": (
            "观测面 v9（S5.1173）：五段 token 并成四段（已拥有物品段含所在处）、"
            "位图件轴改已拥有物品实例轴与回写位、容量按实测重定为 52"
        ),
        "detail": (
            "锚点 db18d540e（S5.1173 分叉点；自任务提交起生效）。①`sim/obs_encode_schema.py` 段表"
            "由五段并成四段（已拥有物品／商店槽／空对象／全局）：已拥有物品段＝A1–A15 ＋ 所在处 A16"
            "（`place_board`／`place_storage` 两维），储物箱件位姿与合成面按零值填、静态段中的占格数"
            "改由几何表 `layout.row_geom.master_shape` 取（盘面件与储物箱件同值）；段容量重定"
            "`SEGMENT_CAPACITY=(52, 5, 1, 1)`，旧五段名 `K_BOARD`／`K_STORAGE` 与旧容量 48 删除。"
            "②`sim/obs_encode_tokens.py` 的 `Token` 增 `where`（所在处）并按对象类归段："
            "`is_item` 判 `K_OWNED`，新增 `on_board`；`obs_encode_feats.py` 的盘面／储物箱两张数值面"
            "合成 `_owned_feats`（所在处两维、位姿与合成面只在盘面填）。③`sim/obs_tensor.py` 位图"
            "件轴改已拥有物品实例轴（盘面件在前、储物箱件在后，与 token 轴逐件同序），容量 "
            "`BITMAP_CAPACITY=52`，新增 `writeback` 回写位（摘要槽恒假＝折叠件不回写 FiLM），账本记 "
            "`n_items_board`／`n_items_storage`／`instance_ids`／`n_folded`，schema 升 "
            "`bpb.obs.bitmap.v3`；`geom_matrices` 只吃在盘面的已拥有物品件。④增量面同步："
            "`obs_encode_patch.py` 的 token 段号与 `meta` 段计数按四段重写（`n_owned`／"
            "`n_owned_board`／`n_owned_storage`／`n_folded`），`obs_encode_patch_face.py::meta_of` 收"
            "所在处拆分计数，`obs_encode_trade.py::check_action_face` 按对象类映射段身份并另比所在处。"
            "⑤容量依据：已拥有物品总数逐臂等权 p95＝51（语料盘面臂 134,177 态 p95 48／p99 55，"
            "正常自弈臂 2,550 态 p95 55／p99 80，囤积臂 3,123 态 p95 82／最大 110），容量取 52；"
            "该容量下逐态折叠率＝语料 1.88%／正常自弈 6.20%／囤积 39.55%。量测（"
            "`825/报告/S5.1170-5.1179/evidence/s51173/obs_v9.json`）：全表 227 列（111／81／1／34）、"
            "每盘 124,860 字节、编码中位 0.6559 毫秒；件轴与 token 轴逐件同序对拍 2,003 态差异 0"
            "（含折叠态 2）、增量与全量对拍 420 态差异 0。战斗、商店抽取、合成绑定、整局、评分语义"
            "与事件流零改动。依据 `825/报告/S5.1170-5.1179/S5.1173-观测面v9段合并与容量重定.md`。"
        ),
    },
    {
        "version": "1.68",
        "commit": "45e0ef015",
        "released_at": "2026-11-21",
        "summary": (
            "观测面 v10（S5.1179）：对象序改获得序、段容量定档 72、交易两行进 token 表、"
            "点级特征位进 token 列、位图去摘要槽"
        ),
        "detail": (
            "锚点 45e0ef015（S5.1179 分叉点；自任务提交起生效）。①对象序："
            "`sim/lineup_std.py` 新增 `owned_entries`（盘面条目与储物箱条目合并、按 "
            "`instance_id` 升序＝获得序）与 `board_entries_of`（只盘面、同序），"
            "`board_entry_order` 改回合并获得序并删 `_socket_anchors`（镶嵌态宝石按自身实例号"
            "排序，不再借宿主锚点）；`sim/action_face.py::objects` 按该序混排、`build_masks` "
            "按实例号取盘面条目；`sim/obs_encode_rows.py::board_entries` 改只盘面。"
            "②段表：`sim/obs_encode_schema.py` 六段（已拥有物品／商店／空对象／交易 A／交易 B／"
            "全局），列区间仍四处（交易两行复用已拥有物品段区间），全表 227→279 列"
            "（160／81／1／37）：A13 点级列 49 列（8 槽 × 6 列＋溢出点数）、G18 `n_folded`、"
            "G19 交易两标量；段容量 `SEGMENT_CAPACITY=(72, 5, 1, 1, 1, 1)`、`MAX_TOKENS=81`。"
            "③容量定档：候选 56／64／72 实测取 72（`OWNED_CAPACITY` 单源，"
            "`BITMAP_CAPACITY` 同值）——72 是三档里唯一同时满足语料盘面臂逐件 ≤0.1% 与"
            "正常自弈臂逐件 ≤1% 的一档；囤积臂逐态 8% 在三档内无解（实测 13.54%，需约 78～80）。"
            "④截断：超容量件不进 token、不进位图件轴、不进点表，件数记 `meta.n_folded` 与全局 "
            "G18；`sim/obs_tensor.py` 去摘要槽、形状 `(72, 8, 7, 9)`、`writeback` 逐件恒真、账本去 "
            "`folded`／`summary_slot_present`，schema 升 `bpb.obs.bitmap.v4`。⑤交易面："
            "`sim/obs_encode_trade.py` 两行写已拥有物品列区间（`value` 列承载描述符价），"
            "新增 `trade_tokens` 出两行 token，T1 两标量改由全局 token G19 承载。"
            "⑥增量面：`obs_encode_patch.py` 序位改合并轴、点行重算件连带重建 token 数值行、"
            "`_sig_of` 增条目身份面（descriptor／name／price／reserved／bought／on_sale）、"
            "`rows_of_keys` 收 token 位次与空旧表兜底；`obs_encode_geom.py::cache_edges_as_tokens` "
            "端点改合并位次并跳过超容量件。⑦用例：`sim/test_s51173_obs_v9.py` 改名为 "
            "`sim/test_s51179_obs_v10.py`（15 例），另改 test_s51123／test_s51136／test_s51147／"
            "test_s51172 四处的顺序与段表断言。战斗、商店抽取、合成绑定、整局、评分语义与事件流"
            "零改动。依据 `825/报告/S5.1170-5.1179/S5.1179-获得序与观测面v10.md`。"
        ),
    },
    {
        "version": "1.69",
        "commit": "0ada4403d",
        "released_at": "2026-11-21",
        "summary": (
            "观测面 v10 容量改 64（用户裁定）：段容量 (64,5,1,1,1,1)、token 行上限 73、"
            "位图 (64,8,7,9)；观测世代仍为 v10"
        ),
        "detail": (
            "锚点 0ada4403d（S5.1179 首个提交；自本追加提交起生效）。用户裁定容量由 72 改 64："
            "高件数的盘面大概率阵容质量低（摆放空间有限，后期靠稀有度与物品配合），硬截断可以"
            "先验地控制规模。改动面：`sim/obs_encode_schema.OWNED_CAPACITY` 72→64"
            "（`SEGMENT_CAPACITY[K_OWNED]` 与 `sim/obs_tensor.BITMAP_CAPACITY` 同源随动），"
            "`MAX_TOKENS` 81→73、位图件数 72→64（每盘位图 129,024 字节）。三档实测（56／64／72）"
            "如实登记：语料盘面臂 134,177 态逐件 0.0049%、正常自弈臂 2,550 态逐件 1.4136%、"
            "囤积臂 3,123 态逐态 23.89%（64 档；囤积臂截断率为已知取舍）。段表、列宽（279 列）、"
            "对象序、交易两行与点级列均未变；观测世代号仍为 obs v10。战斗、商店抽取、合成绑定、"
            "整局、评分语义与事件流零改动。量测（"
            "`825/报告/S5.1170-5.1179/evidence/s51179/obs_v10.json`）：编码中位 0.7941 毫秒、"
            "位图装配中位 0.2254 毫秒、增量与全量 198 态差异 0。"
        ),
    },
    {
        "version": "1.70",
        "commit": "8e2878033",
        "released_at": "2026-11-21",
        "summary": (
            "关系面通道重做（S5.1180）：观测编码的关系张量由四类折叠改为 "
            "`bpb.obs.rel.v1` 的 20 个子通道，结构面另给五段记录行"
        ),
        "detail": (
            "锚点 8e2878033（S5.1179 容量提交；本版由 S5.1180 的提交发版，包门禁要求同 commit "
            "发版 ⇒ 无法自指本 commit，偏差同 1.4 的历史登记口径）。改动面："
            "`sim/obs_encode_schema.REL_CHANNELS`（20 列：星格四通道／空格／内容物／镶嵌存在位与 "
            "`GemMode` 四值 one-hot／卡链存在位与链位归一／全盘作用／合成绑定存在位与进度归一／"
            "充能弹道两列／充能接收／交易要约）、`sim/rel_channels.py`（取值面与结构面唯一装配口、"
            "四类聚合规则、定点归一 `REL_SCALE`=1000）、`sim/obs_encode_tokens.L2Edge` 去掉四类 "
            "`relation` 字段并增归一分母 `scale`、`sim/obs_encode_trade`（`trade_a` 改代表描述符"
            "类别并去所在处、`trade_b` 代表实例、全局列 `trade_bonus`→`trade_active`）。新增三路"
            "关系：合成绑定取 raw `attrs.cur_recipe`／`bonded`／`recipe_progress`；全盘作用走新模块 "
            "`layout/rel_global.py`（vanilla 谓词引擎）；交易要约判据同 `sim/trade.py::matches`。"
            "旧四类（`REL_NAMES`／`_RELATION_OF_KIND`／`L2Edge.relation`）直接删除，加载旧物硬报错。"
            "交易行与全局列宽不变（全局仍 37 列、全表 279 列）、token 段与位图零改动。量测（"
            "`825/work/tasks/s51180-relation/retain/s51180_rel_measure.json`，200 态同 v10 口径）："
            "关系张量 `(N,N,20)` 字节中位 29,160／最大 38,440，全量编码中位 1.1891 毫秒（v10 "
            "0.7941，关系面由 4 列扩到 20 列的代价约 +0.40 毫秒），位图 0.3438 毫秒，增量路径中位 "
            "1.3052 毫秒，增量与全量 200 态差异 0。"
        ),
    },
    {
        "version": "1.71",
        "commit": "8e2878033",
        "released_at": "2026-11-21",
        "summary": (
            "关系面通道重做的格式化收口封印（S5.1180）：本卡新增与改动的 sim 文件经 ruff 格式化，"
            "语句与取值零改动"
        ),
        "detail": (
            "锚点同 1.70（8e2878033；同任务内追加封存，偏差口径同 1.3／1.44／1.54／1.59）。"
            "本版只做 `ruff format` 规范化：`sim/rel_channels.py`（新文件）、`sim/obs_encode*.py` 与 "
            "`sim/obs_tensor.py` 的换行与缩进；关系通道表、通道取值、聚合规则、定点归一、"
            "结构面记录行、交易行语义与 `meta.rel_ledger` 全部逐值不变（`--fast` 702 passed／0 failed，"
            "`sim/test_s51180_rel_channels.py` 7 例、`sim/test_s51123_obs_encode.py` 8 例全绿）。"
        ),
    },
    {
        "version": "1.72",
        "commit": "99e0569a9",
        "released_at": "2026-11-21",
        "summary": (
            "动作面拆分交换操作名（S5.1181）：「接受交易」独立为第 8 名操作 `exchange`，"
            "掩码与「出售」二选一、执行编译到 `accept_trade`，回放升 v4 公开状态含交易段"
        ),
        "detail": (
            "锚点 99e0569a9（前置分支 S5.1180 的头；本版由 S5.1181 的提交发版，包门禁要求"
            "同 commit 发版 ⇒ 无法自指本 commit，偏差同 1.4／1.70 的历史登记口径）。改动面："
            "①`sim/action_face.py`：`OP_NAMES` 追加 `exchange`（序号 7，`N_OP` 7→8，0–6 逐名"
            "不变）、`OPS_BY_KIND[OBJ_ITEM]` 增交换、`build_masks` 读 raw `trade` 段的 `active` 与"
            "`want_item` 并在已拥有物品上给出「出售／交换」二选一（名字命中 `want_item` ⇒ 出售关、"
            "交换开；商店槽与空对象交换恒关）、`apply` 增交换分支直调 `accept_trade`；"
            "②`sim/run_engine.py`：`sell()` 的交易分支整段删除（出售对任意实例一律按普通卖出结算），"
            "`accept_trade()` 对 want 自身是镶嵌态宝石时先 `_detach_socket` 摘槽（旧路径由出售分支"
            "前置摘槽，改直连后补同一单点，宿主名表与实例表逐槽一致）；"
            "③`sim/action_rw.py`：读写面表增 `exchange` 行（读 `trade.active`／`want_item`／"
            "`give_item`，写条目表／坐标类字段／储物箱段／交易段五项，金币不写）、`sell` 行去掉"
            "交易读面与交易写面并补坐标类字段（`board.x`／`y`／`rot`／`cells`／`gem_host`）、"
            "`DECISION_READS` 增 `trade.active` 与 `trade.want_item`；"
            "④`sim/replay_viz.py`：交易场景改用 `exchange` 动作；"
            "⑤`train/e2e_replay.py`：回放 schema 升 `bpb.e2e.replay.v4`，公开状态增 `trade` 段"
            "（`active`／`want_item`）与结构校验（未激活却带被换出名字即报错）——v3 的公开状态不含"
            "交易态，含交换行的回放无法重算掩码。量测（`825/work/tasks/s51181-exchange/retain/"
            "verify_exchange.json`）：真实对局 900 决策态（301 态交易激活、301 个 want 实例样本）"
            "掩码互斥违规 0、商店槽与空对象交换开 0、联合面归一最大偏差 6.661e-16（容差 1e-12）；"
            "读写面反事实 8 探针（读 3／不读 5）与写面差分对拍零越界；自博弈 seed=13 局含 1 个交换行"
            "与 10 个交易态行，行内重建与引擎重放各 0 问题。"
        ),
    },
    {
        "version": "1.73",
        "commit": "f8f30153e",
        "released_at": "2026-11-21",
        "summary": (
            "镶嵌关系进公开面（S5.1185）：条目导出 `socketed`／`socket_host`／`gems` 三键，"
            "掩码重算不再靠坐标反推宿主，回放升 v5"
        ),
        "detail": (
            "锚点 f8f30153e（前置分支 S5.1183 的头；本版由 S5.1185 的提交发版，包门禁要求同 commit "
            "发版 ⇒ 无法自指本 commit，偏差同 1.4／1.70／1.72 的历史登记口径）。改动面："
            "①`sim/obs_board.py`：盘面（普通件与镶嵌态宝石）与储物箱条目各带顶层三键"
            "（`_item_socket_json`：是否镶嵌态、宿主实例键 `i{instance_id}`、宿主侧槽内名表），"
            "`_item_runtime` 注释写明镶嵌关系属公开面、内部面只留槽位下标；"
            "②`sim/lineup_std.py`：三键取数单点化（`socketed_of`／`socket_host_id_of`／"
            "`gem_names_of`，真机 obs 无三键时退到 `attrs.gem_host`／`attrs.gems`／几何判据），"
            "`host_anchors`、`from_obs`、`board_rows_of_obs` 改走这三个函数，删 `_is_socketed_gem`；"
            "③`sim/action_face.py`：对象表的 `socketed`／`host_uid` 改调 lineup_std 三函数；"
            "④`sim/obs_encode_rows.py`、`sim/obs_encode_patch.py`：改调 `LS.socketed_of`／"
            "`LS.socket_host_id_of`。量测：200 个种子的自博弈扫描里 7 局出现镶嵌态，旧投影"
            "（条目只留 locked）重算掩码摘要 7／7 不一致（差异字段 objects_sha256），新投影 7／7 一致；"
            "含镶嵌盘面（Hammer + Corrupted Crystal）公开状态重算与引擎侧对象表逐条相等。"
            "凡按公开状态重算掩码或读回放镶嵌关系的读数按本版重取。"
        ),
    },
    {
        "version": "1.74",
        "commit": "901b32a9e",
        "released_at": "2026-11-21",
        "summary": (
            "解析分层第一段（S5.1186）：新增纯数据状态 `sim/player_state.py` 与纯函数解析视图 "
            "`sim/analytic_view.py`；既有编码、动作面、回放与事件流零改动"
        ),
        "detail": (
            "锚点 901b32a9e（前置分支 S5.1185 的头；本版由 S5.1186 的提交发版，包门禁要求同 commit "
            "发版 ⇒ 无法自指本 commit，偏差同 1.4／1.70／1.72／1.73 的历史登记口径）。新增两模块"
            "不被任何生产路径导入（生产调用面零改动）：①`sim/player_state.py`——`PlayerState` 只装 "
            "raw obs 公开面（`sim/obs.py::project_shop_obs` 去掉 `_internal` 状态面内部面），"
            "`from_raw`／`to_raw` 双向逐字段可逆，件表／商店槽／全局资源／商店账本／交易要约分段"
            "落成冻结记录；②`sim/analytic_view.py`——`AnalyticView.of(state)` 输出实例级关系集"
            "（20 通道五段与结构字段）、逐件逐效果点行（`n`／阈值／差值／`k`／`base`）、合成可达"
            "（配方号／进度／两布尔／两个计数）、价格（件价值／商店槽价与打折价）与概率（稀有度"
            "分布／保底余量／下一槽打折／交易概率），判据一律调用既有单源模块（`L2Cache`／"
            "`rel_channels.extra_edges`／`point_table`／`craft_options_of`／`static_face`），不复制"
            "判定。量测（本卡用例）：240 个真实决策态（含镶嵌态、合成态、交易激活态、满盘态与"
            "超容量件态）往返公开面逐字段相等、关系记录／点表／合成面／价格／概率与 "
            "`sim/obs_encode.encode` 逐项零差异；纯函数性静态检查（不 import `run_engine`／"
            "`backend`／`shop`）＋同输入两次调用逐位相同＋预热后闭掉 `open` 复跑不触文件读写。"
            "版本面判定：只新增模块、不改既有语义 ⇒ 发 minor 版并登记变更卡。"
        ),
    },
    {
        "version": "1.75",
        "commit": "901b32a9e",
        "released_at": "2026-11-21",
        "summary": (
            "导出面清单补镶嵌三键（S5.1185 补丁）：条目级 socketed／socket_host／gems 登记为导出，"
            "内部面路径覆盖用例转绿"
        ),
        "detail": (
            "锚点 901b32a9e（本卡前一提交；本版由其后的补丁提交发版，包门禁要求同 commit 发版 ⇒ "
            "无法自指本 commit，偏差同 1.4／1.70／1.72／1.73 的历史登记口径）。1.74 由 S5.1186 "
            "（解析分层第一段）占号，本版在其上顺延。改动面：`sim/state_face.py` 的 "
            "`_EXPORTED_ENTRY` 与 `_EXPORTED_STORAGE` 各补 `socketed`／`socket_host`／`gems` 三条"
            "路径，模块 docstring 第 3 条写明镶嵌三键属公开面。取值面零改动：导出面清单只用于"
            "「内部面路径必须被导出面覆盖」的回归与编码取面判定，raw obs 与编码产物逐字节不变。"
            "此前 1.73 给条目顶层加了三键却没在清单声明，"
            "`sim/test_s51159_export_face.py::test_export_face_map_covers_internal_paths` 报出"
            "`storage[].gems` 等三条未分类路径。量测：该用例 12 例全绿；`sim/test_s51159_rebuild.py`"
            "与 `train/test_s51185_*` 31 例全绿。"
        ),
    },
    {
        "version": "1.76",
        "commit": "44b1944bc",
        "released_at": "2026-11-21",
        "summary": (
            "多支合并收口（S5.1187）：观测面 v10、关系面 20 通道、交换动作与回放 v5、"
            "纯数据状态与解析视图合为一体；冻结面取合并后内容"
        ),
        "detail": (
            "锚点 44b1944bc（S5.1186 合并进会话分支的提交；本版由合并收口提交发版，包门禁要求 "
            "同 commit 发版 ⇒ 无法自指本 commit，偏差同 1.4／1.70／1.72／1.73／1.74 的历史登记"
            "口径）。1.73／1.74／1.75 分别由 S5.1185、S5.1186 与 S5.1185 补丁在各自分支封存，"
            "三条冻结面互不相同；合并后内容为三者并集，故顺延封 1.76。改动面＝前述三支的合计："
            "①公开面条目带镶嵌三键（`socketed`／`socket_host`／`gems`）且已进导出面清单；"
            "②新增 `sim/player_state.py` 与 `sim/analytic_view.py`（生产调用面零改动）；"
            "③`socket` 关系取数收成 `lineup_std` 三函数。量测：合并后 `facility check --strict` "
            "20 包全 ok、依赖落后 0；跨十四张卡的定向用例联跑全绿。凡按公开状态重算掩码、"
            "读回放镶嵌关系或读解析视图派生量的读数按本版重取。"
        ),
    },
    {
        "version": "1.77",
        "commit": "74e01b62f",
        "released_at": "2026-11-21",
        "summary": (
            "售价判据搬出引擎（S5.1195）：新增纯静态单源 `sim/prices.py`，"
            "五处消费者切换，解析视图 `PriceRow` 增逐件售价"
        ),
        "detail": (
            "锚点 74e01b62f（本卡分支基点；本版由本卡提交发版，包门禁要求同 commit 发版 ⇒ "
            "无法自指本 commit，偏差同 1.4／1.70／1.72／1.73／1.74／1.76 的历史登记口径）。"
            "改动面：①新增 `sim/prices.py`——售价与价格的单源，`sell_price(price)`"
            "＝`math.ceil(price*0.5)`、`price_of(identifier)`（CSV `price` 列）、"
            "`sell_price_of(identifier)`（覆写表优先，否则半价向上取整）、覆写表 "
            "`_SELL_PRICE_OVERRIDE = {Cog: 0.0}` 与 `COG` 常量；模块只 import "
            "`layout.item_data_csv`，不 import `run_engine`／`backend`／`shop`／`crafting`。"
            "②`sim/run_engine.py` 删 `price_of`／`sell_price_of` 与覆写表定义，改从单源导入"
            "（卖出结算、起始库存计价、Cog 钩子取值面不变）。③`sim/shop.py` 删 `sell_price` "
            "公式定义，改从单源导入并在打折价处使用（同一函数对象，无双实现）。"
            "④`sim/families.py`（砸开熔炼池内售价）与 `sim/replay_viz.py`（四处可视化）"
            "改指单源。⑤`sim/analytic_view.py` 的 `PriceRow` 增 `sell` 字段（逐件售价，"
            "gid→identifier 走 `layout.item_data_csv.identifier_of`，禁用面纪律不变）。"
            "取值面零改动：售价判据逐件与改前相同——全 519 行 descriptor 逐件 "
            "`sell_price_of == ceil(price*0.5)`（Cog 除外，恒 0），240 个决策态（含 Cog 670 件次、"
            "镶嵌态宝石 14 件次）上解析视图售价与 `run_engine.sell_price_of` 逐件差异 0；"
            "战斗结算、商店抽取与折扣、合成绑定、整局与事件流语义零改动；商店折扣与抽样判据、"
            "物品数据面（`item_master.json`）均未改。"
        ),
    },
    {
        "version": "1.78",
        "commit": "5efa7e390",
        "released_at": "2026-11-21",
        "summary": (
            "旧训练线退役（S5.1197）：sim 冻结面只改注释与 docstring，机制语句与取值零改动；"
            "旧线 env/rl_trainer/run_train/search_*/bc_*/v_*/train/api 删除"
        ),
        "detail": (
            "锚点 5efa7e390〔S5.1197 分叉点；自任务提交起生效〕。本版冻结面变化的成因是旧训练线"
            "退役后的引用清扫，不是机制变更：①八处 sim 模块只改注释与 docstring——"
            "`sim/backend.py`（协议面描述去掉已删的 `BPBEnv`／`IPCServer` 措辞）、"
            "`sim/combat_stats.py`（聚合键面出处改指自身）、`sim/l3_selfplay.py`（战报来源与"
            "策略口径措辞）、`sim/obs.py`（状态载体描述与终局 obs 消费方措辞）、"
            "`sim/obs_layout.py`（实例装配入口单源措辞）、`sim/r_state.py`（几何面单源措辞）、"
            "`sim/shop_dev_recon.py`（数据面与 descriptor 分母措辞）、`sim/traj_shop.py`"
            "（轨迹来源与特征常量出处措辞）；②`sim/bench_episodes.py` 删 P3 剖面"
            "（`SimBackend`+`BPBEnv` 全栈吞吐）与 `env` 导入，P1／P2／P4 三剖面保留，"
            "输出面少一行读数；③`sim/versioning.py` 本表新增本条。"
            "判据：`sim` 非测试 `.py` 的语句与取值逐文件人工核对，战斗／商店抽取／合成／整局／"
            "观测／评分语义与事件流零改动；`spec/retired_tests.txt` 与 `spec/fast_smoke.txt` "
            "同步删除已删用例条目。凡引 P3 全栈吞吐读数者按本版停用该行。"
        ),
    },
    {
        "version": "1.79",
        "commit": "8871dbb44",
        "released_at": "2026-11-21",
        "summary": (
            "解析转移第二卡（S5.1206）：商店生成拆到非引擎单源（sim/shop_data.py ＋ "
            "sim/shop_sampler.py，ShopEngine 继承抽样器）、三项概率由公开面重算、"
            "钩子计数与卖出记忆进公开面"
        ),
        "detail": (
            "锚点 8871dbb44（S5.1206 提交：本版语义面与该版本行同在此提交 ⇒ 版本号随该提交发版；"
            "同一提交内的格式化收口记为 1.80，两版锚点相同）。"
            "改动面：①新增 `sim/shop_data.py`——商店池与规则的纯数据面（`RARITY_ODDS`／"
            "`rarity_odds_for_round`／`shift_rarity_odds`、`ShopItem`／`ShopPool` 与 CSV 池表、"
            "`SHOP_HOOKS` 三规则表、`counter_key`／`counter_value`、`ShopMemory`／"
            "`ShopOffer`／`ShopRollError`），只 import `layout.item_data_csv` 与 `sim/prices`；"
            "并新增三项概率的纯函数面 `sale_bonus_of`／`sale_chance_of`／`trade_chance_of` 与"
            "`TRADE_CHANCE_ITEMS`／`TRADE_BONUS_ITEMS`（原在 `sim/trade.py`）。"
            "②新增 `sim/shop_sampler.py::ShopSampler`——5 槽刷新生成、逐槽打折判定、unique 槽、"
            "持有物钩子、账本累计与 `refresh()`／`reset_all()`；`from_state` 以公开面装载量"
            "（持有件、账本、钩子计数、`(seed, consumed)`）构造；不 import "
            "`run_engine`／`backend`／`shop`。"
            "③`sim/shop.py` 收成状态机外壳：`ShopEngine(ShopSampler)` 只留进店分支、购买后"
            "八链替换、技能/子类轮、冻结暂存；生成逻辑单一实现。"
            "④`sim/trade.py` 的 `TRADE_CHANCE_ITEMS`／`TRADE_BONUS_ITEMS` 改从 `sim/shop_data` "
            "导入（同一对象，无双实现）。"
            "⑤`sim/obs.py` 的 `meta` 新增 `hook_counters`（run 级钩子计数，sim 侧扩展键、"
            "编码不读）；`sim/obs_global._shop_ledger` 新增 `sold_before` 八项、并在取值前"
            "刷新持有缓存（派生量按当前持有面定，买卖后不再取陈旧缓存）。"
            "⑥`sim/player_state.py` 装载两处新键（`meta.hook_counters`、"
            "`shop_ledger.sold_before`）。"
            "⑦`sim/analytic_view.py` 的 `chance_view` 改成三项重算（稀有度表、打折概率、交易"
            "概率全走 `sim/shop_data` 纯函数），并给 `owned_scan`／what-if 形参"
            "（`inventory`／`storage`／`load_exclusive`）。"
            "取值面：386 个决策态上三项概率与引擎派生值逐位相等（差异 0）、193 次「换一件持有物」"
            "what-if 零差异；同 `(seed, consumed)` 流位置上抽样器 `refresh()` 与引擎 "
            "`ShopEngine.refresh()` 的槽件／打折位／环持久位／`sale_acc`／`unique_acc`／记忆游标"
            "逐位相同；战斗、合成、整局与事件流语义零改动。"
            "凡读 `raw obs.meta` 键面者按本版补 `hook_counters`，读 `shop_ledger` 键面者补 "
            "`sold_before`。"
        ),
    },
    {
        "version": "1.80",
        "commit": "8871dbb44",
        "released_at": "2026-11-21",
        "summary": (
            "解析转移第二卡格式化收口封印（S5.1206）：三个新增文件经 `ruff format` 规范化，"
            "语句与取值零改动"
        ),
        "detail": (
            "锚点 8871dbb44（S5.1206 提交：格式化收口与本版行同在该提交，1.79 的语义面与本版的"
            "格式化收口在同一次提交内 ⇒ 两条锚点相同）。本版冻结面变化的成因是新增文件提交前的"
            "格式化门禁（`ruff-format-new`）：`sim/shop_data.py`／`sim/shop_sampler.py` 按 "
            "`ruff format` 规范化，机制语句、常量取值、判据与对外签名零改动；1.79 的语义面逐条"
            "仍成立（商店生成单一实现、三项概率重算、公开面两处新键）。"
        ),
    },
    {
        "version": "1.81",
        "commit": "9f356fbd0",
        "released_at": "2026-11-21",
        "summary": (
            "盘面状态面搬出（S5.1207）：新增 `sim/board_state.py` 承载 `PlayerBoard` 与几何／"
            "放置判定，`RunEngine` 继承之（`eng.board` 为引擎自身）"
        ),
        "detail": (
            "锚点 9f356fbd0（S5.1207 提交：本版语义面与该版本行同在此提交；S5.1208 更正原占位串"
            "「S5.1207 任务提交」）。本版冻结面变化：新增 "
            "`sim/board_state.py`（`PlayerBoard`：占格两层、容器层互斥、物品层支撑、朝向旋转取格、"
            "储物箱挂载、镶嵌槽位查询与名表一致性校验、破坏性移除；几何入口 `occ_of`／"
            "`occ_of_gid`／`gid_of`／`_master_shape_of`／`_is_bag_identifier`／"
            "`_is_gem_identifier`；`EditMode` 与 `SocketConsistencyError` 同迁）；"
            "`sim/run_engine.py` 删去上述实现并改为继承（`RunEngine(PlayerBoard)`），"
            "`eng.board` 是引擎自身的盘面视图；`sim/obs*.py`／`sim/state_face.py`／"
            "`sim/replay_viz.py`／`sim/l3_selfplay.py`／`sim/room_league.py`／"
            "`sim/bench_episodes.py`／`sim/board_parse.py` 的几何入口改指该模块。"
            "取值面零改动：1,050 个决策态逐条对拍（占格两层、条目查询序、内容物、悬空、"
            "can_place 四朝向 × 63 格共 1,404,648 次比较、place_scan、find_place、"
            "储物箱新建、破坏性移除、镶嵌槽位）差异 0；同种子 20 局整局 `finish()` 逐字段相等。"
            "凡按 `sim.run_engine` 取 `PlayerBoard`／`EditMode`／`gid_of`／`occ_of` 的消费方按"
            "本版改指 `sim/board_state.py`（`run_engine` 仍持有这些名字供引擎自身使用）。"
        ),
    },
    {
        "version": "1.82",
        "commit": "61e6b9cb0",
        "released_at": "2026-11-21",
        "summary": (
            "版本锚点更正与回放版本注释同步（S5.1208）：1.29／1.79／1.80／1.81 四条占位锚点改真实"
            "提交 sha，`sim/obs_board.py` 的回放版本注释由 v5 改 v6；机制语句与取值零改动"
        ),
        "detail": (
            "锚点 61e6b9cb0 = 本任务 worktree 同步后的基线 commit（S5.1207 收口后的 mainline "
            "tip）。**锚点偏差（同 1.4-1.81 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ "
            "同 commit 发版 + 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit"
            "（自引用规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.82 而其 "
            "`versioning.py` 自身仍是 1.81 文本（其后代 commit 归属正确）。版本内容"
            "（改动面＝`sim/versioning.py` ＋ `sim/obs_board.py` 的 docstring；数据文件零改动）："
            "① 锚点更正——1.79／1.80 的 commit 由占位串「S5.1206 任务提交」改为 `8871dbb44`"
            "（核实＝`git log -S'\"version\": \"1.79\"' -- 825/code/python/sim/versioning.py` 与 "
            "`git show 8871dbb44:825/code/python/sim/versioning.py`：两条版本行与该卡语义面同在"
            "该提交 ⇒ 两版锚点相同）；1.81 由「S5.1207 任务提交」改为 `9f356fbd0`；1.29 由"
            "「S5.1106」改为 `01531cc2`（同一核实方法，该版行首次出现于 S5.1107 提交）；"
            "② `sim/obs_board.py` 的回放 schema 由 `bpb.e2e.replay.v5` 改为 "
            "`bpb.e2e.replay.v6`（现行格式见 `train/e2e_replay.SCHEMA`，S5.1205 升版）。"
            "**取值面零改动**：四条锚点只参与版本归属判定（`version_for_commit` 的区间起点），"
            "机制语句、常量取值、判据与对外签名不动；注释改动不触任何运行路径，"
            "战斗／商店抽取／合成／交易／整局／观测编码／评分语义与事件流零改动。"
            "判据见 `825/报告/S5.1200-5.1209/S5.1208-版本追溯与读数收口.md`。"
        ),
    },
    {
        "version": "1.83",
        "commit": "6a710650c",
        "released_at": "2026-11-21",
        "summary": (
            "物品操作语义搬出（S5.1209）：买／卖／落板／入箱／镶嵌／熔炼与其调用链搬到 "
            "`sim/item_actions.py`（`ItemActions` ＋ `ItemHost` 协议），`RunEngine` 继承之；"
            "2,849 个动作对拍逐字段差异 0"
        ),
        "detail": (
            "锚点 6a710650c = 本任务 worktree 的基线 commit（S5.1208 收口后的 mainline tip）。"
            "**锚点偏差（同 1.4-1.82 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 ＋ 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit（自引用"
            "规避）⇒ 取基线 commit 为区间起点，唯一偏差＝该单点归属 1.83 而其 "
            "`versioning.py` 自身仍是 1.82 文本（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/item_actions.py`（新）＋ `sim/run_engine.py` ＋ "
            "`sim/obs_layout.py` ＋ 若干用例的导入面）："
            "① 新增 `sim/item_actions.py`——`ItemActions` 承载 27 个物品操作语义成员"
            "（`buy`／`sell`／`place_item`／`place_item_auto`／`unplace_item`／`place_socket`／"
            "`unsocket`／`_fuse_all_ready` 及其调用链：落物替换五型、内容物与槽内宝石回流、"
            "名表与槽位单点 `_bind_gem_slot`／`_detach_socket`、熔炼三分支与宝石承接、"
            "砸开爆炸、Recombobulator、环 pd 继承），宿主面以 `ItemHost` 协议表达"
            "（`board`／`shop`／`crafting`／`rng`／`counters`／`log` 六成员，"
            "`counters` 为 `ItemCounters`：金币／编辑模式／背包连带登记／自动找位开关）；"
            "`RunEngine` 改 `RunEngine(PlayerBoard, ItemActions)`，`counters` 与 `board` 同为"
            "引擎自身视图，事件流单点 `_log` 更名 `log`（`_log_note` 并入 `log(type_, data=…)`，"
            "事件字典逐字节相同）；"
            "② `sim/run_engine.py` 删去上述实现与环 pd 辅助（`RingPdError`／"
            "`_ring_num_effects`／`_ring_effects_of`／`_inherit_ring_pd` 同迁本模块），"
            "原调用面 `eng.buy`／`eng.sell`／`eng.place_item` 等经继承保持可用；"
            "③ 消费方导入改指新模块：`sim/obs_layout.py` 取 `_ring_num_effects`，用例侧"
            "`occ_of` 改指 `sim/board_state`、`sell_price_of` 改指 `sim/prices`、"
            "`RingPdError` 改指 `sim/item_actions`；"
            "取值面零改动：迁移前实现（基线 `6a710650c` 的 `run_engine.py`）与现行实现同种子"
            "同动作序列对拍 2,849 个动作（12 局 × 240 步随机臂：买 192／卖 327／落板 350／"
            "入箱 339／镶嵌成功 64／取下 36／熔炼结算 22／轮推进 167）＋ 15 组定向场景"
            "（镶嵌槽位与重编号、宿主出售回流、承接超额、零槽产物、槽位重编号承接、背包产物"
            "入箱、催化保留、槽内宝石作基底、无产物砸开＋爆炸、两位重组器、环 pd 继承、"
            "卖 Cog 触发、落物替换五型两路），逐字段面（公共状态全字段／条目表全字段／run 级"
            "标量／`(seed, consumed)`／合成候选面／商店状态机与账本／交易状态／回合事件流）"
            "共 2,927 次比较差异 0；判据见 "
            "`825/报告/S5.1200-5.1209/S5.1209-物品操作语义搬出.md`。"
        ),
    },
    {
        "version": "1.84",
        "commit": "996fbc214",
        "released_at": "2026-11-21",
        "summary": (
            "观测编码的增量装配补齐（S5.1246）：交易两行的身份列随本态重建、"
            "位图张量新增逐态增量装配 `BitmapPatch`；观测面字段与语义零改动"
        ),
        "detail": (
            "锚点 996fbc214 = 本任务 worktree 的基线 commit。**锚点偏差（同 1.4-1.83 族，诚实"
            "登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit 发版 ＋ 变更卡』，而 "
            "`version_for_commit` 的锚点必须是已存在的 commit（自引用规避）⇒ 取基线 commit 为"
            "区间起点，唯一偏差＝该单点归属 1.84 而其 `versioning.py` 自身仍是 1.83 文本"
            "（其后代 commit 归属正确）。"
            "改动面（`sim/obs_encode_patch.py` ＋ `sim/obs_encode_incremental.py` ＋ "
            "`sim/obs_tensor.py`）："
            "① **修增量编码缺环**：`ObsPatch.step` 里表尾三段（空对象／交易 A／交易 B／全局）"
            "的身份列 `kind`／`gid`／`instance_id` 只由上一态置换沿用，交易开／关的转换步因此"
            "停在旧值（打开交易时交易两行 token 有 gid 而数组仍为 −1）⇒ 本版按本态取值覆盖，"
            "与全量路径逐字节一致；"
            "② `sim/obs_tensor.py` 抽出 `_fill_slot_planes`（逐槽几何面标记，全量与增量同一份"
            "标记逻辑）与 `_bitmap_ledger`（位图账本字段面），新增 `BitmapPatch`——按逐槽布局行"
            "比对定受影响件，行变的槽与新增槽整槽重画，容器格集变的步只重量容器通道、占格集变"
            "的步只重量相交槽的空格值面通道，其余槽走一次索引搬运；每步返回新 `planes` 数组；"
            "`BitmapTensor` 面（形状／通道序／账本字段／`BITMAP_SCHEMA`）零改动；"
            "③ `ObsEncoder` 增 `masks` 构造参数与 `encoding` 属性（种子态即带掩码校验、产出可直取），"
            "`ObsPatch` 增 `encoding`（最近产出）；编码判据与增量条件不变。"
            "取值面零改动：4,000 个决策态逐步对拍（满盘 2,291／镶嵌 157／合成 813／交易活跃 425／"
            "选一店 194）编码指纹差异 0、位图平面与账本差异 0；观测面字段表、段容量与位图 schema "
            "逐字不变。判据见 `825/报告/S5.1240-5.1249/S5.1246-增量编码接线.md`。"
        ),
    },
    {
        "version": "1.85",
        "commit": "2d16f127a",
        "released_at": "2026-11-21",
        "summary": (
            "战斗装配面搬出（S5.1247）：`combat_prepare` 与四个规格注入辅助（环 pd／充能／"
            "卡链／镶嵌）搬到 `sim/combat_prepare.py`（`CombatPrepare` ＋ `CombatHost` 协议），"
            "`RunEngine` 继承之；2,375 个决策态装配面逐字段对拍差异 0"
        ),
        "detail": (
            "锚点 2d16f127a = 本任务注入前的 mainline tip（S5.1246 收口；本卡基线 996fbc214 "
            "的直系后代，1.84 由 S5.1246 占号 ⇒ 本卡顺延 1.85）。"
            "**锚点偏差（同 1.4-1.84 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 ＋ 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit（自引用"
            "规避）⇒ 取注入前 tip 为区间起点，唯一偏差＝2d16f127a 自身归属 1.85 而其 "
            "`versioning.py` 文本仍是 1.84（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/combat_prepare.py`（新）＋ `sim/run_engine.py` ＋ "
            "`sim/versioning.py` ＋ 消费方导入面 ＋ 新增与跟改用例）："
            "① 新增 `sim/combat_prepare.py`——`CombatPrepare` 承载装配入口 `combat_prepare`"
            "（对手抽取与重抽、编辑模式回 Default、交易面复位、switchToCombat 钩子、玩家侧与"
            "对手侧装配、战斗种子一掷）与四个规格注入辅助 `_attach_pd_specs`／"
            "`_attach_charge_specs`／`_attach_card_chain_specs`／`_attach_socket_specs`，"
            "连同它们的装配单点 `_socket_specs`／`card_chain_walk`／`_parse_keep`／`_pd_face`"
            "与两侧 charge／卡链基址常量；宿主面以 `CombatHost` 十五成员加 `OpponentProvider`／"
            "`OpponentRound` 两个结构协议表达（对手源与轮数据实现仍在 `sim/run_engine.py`）；"
            "② `sim/run_engine.py` 删去上述实现，改 `RunEngine(PlayerBoard, ItemActions, "
            "CombatPrepare)`；`_switch_to_combat_all` 更名 `switch_to_combat_all`（升为协议"
            "成员，开战信号语义不变）；`combat_execute`／`settle_combat`／`fight` 与 "
            "`card_chain_positions` 留引擎，战斗本体仍是 `sim/combat.SimEngine`；"
            "③ 消费方导入改指新模块：`sim/ablation.py`／`complete_graph.py`／`duel_batch.py`／"
            "`event_recon.py`／`layout_ir.py`／`matchup_matrix.py`／`obs_encode_l2.py`／"
            "`room_league.py`／`r_duel.py`、`layout/activation_graph.py`／`gate_eval.py`／"
            "`l2_graph.py`／`u_classify.py`、`eval/ablation_batch.py`／`mech/mech_boards.py`／"
            "`mech/resolver_sim.py`、`train/s5364_sim_deadlock.py` 与七件用例；"
            "取值面零改动：迁移前实现（基线 996fbc214 的 `run_engine.py`）与现行实现同种子同"
            "动作序列在 2,375 个决策态上，按同一盘面与同一随机流位置各取快照跑 "
            "`combat_prepare` 逐字段对拍——装配面（`SimSetup` 全字段／装配表 `BuildSetup` 全"
            "字段／problems 与几何重试计数／引擎种子与开关／返回键集）共 4,008,590 个字段差异 0，"
            "装配后宿主面 8,895 次比较差异 0；17 个定向场景（空盘面／满盘容器格／镶嵌两槽／"
            "充能三件／卡链三件／环 pd 两件／满盘混装／储物箱五件／显式与派生战斗种子／对手"
            "重抽两次／对手 gems·pd 面／反射免检／几何重试／剔行对齐／编辑模式两态／交易活跃）"
            "差异 0；20 局整局真实 `fight()` 打到终局 `finish()` 逐字段相等（360 场真实战斗）；"
            "判据见 `825/报告/S5.1240-5.1249/S5.1247-战斗装配面搬出.md`。"
        ),
    },    {
        "version": "1.86",
        "commit": "886d45bf6",
        "released_at": "2026-11-21",
        "summary": (
            "生成面搬出（S5.1250）：新增 `sim/run_host.py`（`RunHost` 七成员协议）与 "
            "`sim/generate*.py`（四类生成面单源），`families`／`shop`／`trade`／"
            "`item_actions` 只经宿主持有生成；四类各 1,000 抽样与基线副本逐位相同"
        ),
        "detail": (
            "锚点 886d45bf6 = 本任务 worktree 同步后的 mainline tip（S5.1252 收口提交）。"
            "**锚点偏差（同 1.4-1.85 族，诚实登记）**：包门禁要求『冻结面 sha 变 ⇒ 同 commit "
            "发版 ＋ 变更卡』，而 `version_for_commit` 的锚点必须是**已存在**的 commit（自引用"
            "规避）⇒ 取同步后的 mainline tip 为区间起点，唯一偏差＝该单点归属 1.86 而其 "
            "`versioning.py` 自身仍是 1.85 文本（其后代 commit 归属正确）。"
            "版本内容（改动面＝`sim/run_host.py`（新）＋ `sim/generate.py` 与五个子模块（新）＋ "
            "`sim/families.py` ＋ `sim/shop.py` ＋ `sim/shop_sampler.py` ＋ `sim/trade.py` ＋ "
            "`sim/item_actions.py` ＋ `sim/run_engine.py` ＋ `sim/state_face.py` ＋ "
            "`sim/chance.py` ＋ 用例导入面）："
            "① 新增 `sim/run_host.py`——`RunHost` 七成员协议（board／shop／crafting／rng／"
            "counters／log／cfg）＋ `RunCounters`（gold／round／class_name／edit_mode／"
            "bag_carry／auto_place）＋ `RunConfigFace`（class_name／load_exclusive）＋ "
            "宿主读面单源（`scan_owned`／`gold`／`round`／`class_bit`／`roll_*` 掷点）＋ "
            "具体载体 `HostState`；"
            "② 新增 `sim/generate*.py`——生成表（`GenDescriptor`／`_gen_table`／"
            "`can_be_generated`）、生成池 `ItemPool`、进店钩子上下文 `ShopEnterContext`"
            "（改持宿主，槽位面 `host`／`craft`／`round`／`rng`／`board`），四类生成面："
            "熔炼产物（`explode_generate`／`recombobulator_generate`／`anvil_generate`／"
            "`explode_on_shop_entered`）、买后生成（`on_bought_products`／"
            "`replace_descriptor` 八链）、交易生成（`trade_want_*`／`trade_give_pool`／"
            "`trade_display_pd`）、五型替换池（`replacement_products`）；"
            "③ 调用面改指：`families` 的进店钩子经 `ShopEnterContext(host)` 读环境、"
            "炸开生成改调 `generate.explode_on_shop_entered`；`ShopEngine` 增 `host` 成员，"
            "G9／八链改调 `generate`；`TradeEngine` 改 `TradeEngine(host, pool)` 并把"
            "生成面逐段交给 `generate`；`item_actions` 的砸开爆炸／Recombobulator／Anvil／"
            "五型替换改调 `generate`；`ShopSampler` 的 `_flip`／`_pick_random_idx`／"
            "`_weighted_index`／`_shuffle` 与 `_refresh_owned_cache` 改为宿主面单源的委托；"
            "`_hook_state` 更名 `chance_accumulators`（公开面键同步）；"
            "④ 随机面：`trade.want_pool_order`／`random_loadout.pool_order` 两个池序洗牌点"
            "新增 `site_nonenumerable` 打点，台账 PD-003 拆成 PD-003·1～·7 逐点条目＋对照表；"
            "取值面零改动：迁移前实现（基线 `886d45bf6` 的 sim 包副本改名 `sim_legacy`）与"
            "现行实现同种子对拍四类各 1,000 抽样（熔炼炸开池与产物、Recombobulator、八链、"
            "G9、交易 want／give 池与掷骰、五型替换各 200）＋ 整局 60 局，候选集与权重逐项"
            "相等、产物序列与 `(seed, consumed)` 逐位相同，差异 0；判据见 "
            "`825/报告/S5.1250-5.1259/S5.1250-生成面搬出.md`。"
        ),
    },
    {
        "version": "1.87",
        "commit": "886d45bf6",
        "released_at": "2026-11-21",
        "summary": (
            "生成面拆分与格式化收口封印（S5.1250）：`generate` 按职责拆成六个模块"
            "（每个生产文件 ≤400 行）＋对外门面；机制语句、常量取值、判据与对外签名零改动"
        ),
        "detail": (
            "锚点同 1.86（886d45bf6）；**锚点偏差同 1.86 族**（自引用规避）。"
            "本版内容＝1.86 的生成面拆成 `sim/generate_pool.py`（生成表＋判据＋`ItemPool`）／"
            "`sim/generate_context.py`（进店钩子宿主上下文）／`sim/generate_craft.py`"
            "（熔炼产物＋五型替换池）／`sim/generate_buy.py`（G9＋八链）／"
            "`sim/generate_trade.py`（交易生成）／`sim/generate_sites.py`（判决点名）＋ "
            "`sim/generate.py` 收成对外门面（重导出同一批对象，`sim.generate.X` 调用面不变）；"
            "全部新增文件经 `ruff format` 规范化，逐文件行数＝门面 112／sites 36／"
            "pool 405／context 246／craft 272／buy 183／trade 356。"
            "**取值面零改动**：拆分前后同一批用例全过，四类生成面与基线副本 `sim_legacy` "
            "的对拍结论逐条不变（差异 0）；判据见同一报告。"
        ),
    },
    {
        "version": "1.89",
        "commit": "HEAD",
        "released_at": "2026-11-21",
        "summary": (
            "1.88 语义面（解析推进 4b：`MutableState` 承载可写公开面、`advance` 推出下一公开面与"
            "`(seed, consumed)`、写面映射表落表、投影面去引擎；与引擎推进 1,989 决策态逐字段对拍"
            "差异 0）＋ 格式封印（新增与改动文件经 `ruff format`，语句与取值零改动）"
        ),
        "detail": (
            "① 新增 `sim/mutable_state.py`（可写状态面本体，401 行）＋按职责拆分五模块："
            "`sim/run_config.py`（`RunConfig` 与 RandomLoadoutBag 两表／起始价）、"
            "`sim/run_loadout.py`（首店 RandomLoadoutBag 链）、`sim/run_round.py`（轮记账与进店链路）、"
            "`sim/run_turn.py`（开战执行与结算）、`sim/run_state_io.py`（状态面字典 ↔ 运行态装载单点）；"
            "`sim/run_engine.py` 的 `RunEngine` 改为 `MutableState` 子类，只留对手源、快照与终局面；"
            "② 新增 `sim/advance.py`：写面映射表 `WRITE_FACE`（逐操作读面／写面／编译原语，"
            "字段 id 单源 `sim/action_rw`，表外硬报错）、`FlowState`（`(seed, consumed)`）、"
            "形参登记 `RUN_PARAMS`（`load_exclusive` 在内）与 `PRIVATE_FACE_FIELDS`；"
            "③ 投影面去引擎：新增 `sim/run_face.py`（状态面并入段与 `build_state` 装载），"
            "`obs`／`obs_board`／`obs_global`／`obs_opponent`／`obs_layout` 的引擎导入改类型面，"
            "`card_chain_positions` 迁入 `sim/combat_prepare.py`；"
            "④ 公开面补两项：`meta.sale_slots`（首店强制打折槽）与 `shop[].pd`（槽位环持久位），"
            "观测编码不读（导出面清单同步）；`state_face` 登记项 2 条由 MERGE 改 OBS；"
            "⑤ 判据：`advance` 与引擎在同一初始态与动作序列下逐字段相等（整份 raw obs 扣"
            "`run_state.opponent`、`PlayerState` 全字段、`(seed, consumed)`），1,989 决策态差异 0，"
            "分族覆盖买 503／卖 26／镶嵌 284／取下 119／合成 16／砸开 2／买后生成链 16／"
            "交易态 12／选一店 87／满盘 1,677；判据见 `825/报告/S5.1250-5.1259/S5.1251-advance解析推进.md`。"
        ),
    },
    {
        "version": "1.90",
        "commit": "30b934812",
        "released_at": "2026-11-21",
        "summary": (
            "权威篇章号指针改指（S5.1237）：`sim` 内两处 docstring 的篇章节号按现行篇改正，"
            "机制语句、常量取值与判据零改动"
        ),
        "detail": (
            "锚点 30b934812〔S5.1237 分叉点；自任务提交起生效〕。本版冻结面只改注释与 "
            "docstring：`sim/action_face.py` 的宝石面口径与 `sim/lineup_std.py` 的标准阵容口径"
            "改指「坐标与形状口径」现行 §八（拆篇后主体标准阵容段章号前移）；`sim/test_*.py` "
            "两处同批改写不在冻结面。判据见 "
            "`825/报告/S5.1230-5.1239/S5.1237-坐标篇章号代码注释改指.md`：全仓旧章号指针检索"
            "残留 0、`test_shard.py run --fast` 零失败。战斗／商店抽取／合成／整局／观测／"
            "评分语义与事件流零改动。"
        ),
    },
    {
        "version": "1.91",
        "commit": "HEAD",
        "released_at": "2026-11-21",
        "summary": (
            "解析推进 4c：PPO 采集器改走 `advance`（`MutableState` ＋ `advance_step`），采集路径"
            "上整局引擎不可达（AST 逐节点 ＋ 运行期绊线双断言）；公开面锁字段改取条目真值、"
            "条目身份序列单源化；同一 `(seed, policy_seed, 配方)` 下新旧两条采集路径的样本摘要"
            "逐字节相同（两课程档各 4,000 步）"
        ),
        "detail": (
            "① 新增 `sim.advance.AdvanceStep`／`advance_step`：一步推进的结果面给「下一公开面 ＋"
            " 流位置 ＋ 公开面字典 ＋ 当事对象 ＋ 执行事件」，`advance` 与它共用同一实现 `_step`"
            "（掩码只建一次、转移语义逐位相同），采集器因此不必重建对象表回推实例身份；"
            "② `sim/face_delta.py` 新增 `uids_of`（公开面条目身份序列），`sim/backend.py` 的"
            " `_uid_rows` 改为委派，增量定位单源；"
            "③ `sim/run_face.py` 新增 `lock_face`（锁面取条目真值 `BoardItem.locked`），"
            "`MutableState.to_raw` 用它投影公开面 `locked` 字段——此前引擎侧由后端锁字典投影，"
            "两处在可达状态上等价，现由状态面单源；`sim/test_s51251_advance.py` 的引擎侧投影"
            "同步取同一函数；"
            "④ 判据：同一 `(seed, policy_seed, 配方)` 下旧（`SimBackend.face_step` 步进）与新"
            "（`advance_step`）两条采集路径的逐条样本摘要逐字节相同（全局档 4,000 步／8 个终止局，"
            "首回合档 4,000 步／174 个终止局，sha256 全等，交替 A／B 各两遍复现）；`advance` 与"
            "引擎的逐字段对拍仍为 1,989 决策态差异 0；"
            "⑤ 采集吞吐：同进程交替 A／B 每臂两遍，每步墙钟 8.73→8.92 毫秒（两臂逐遍跨度"
            " 33.6–36.9 秒，差异与噪声同量级 ⇒ 判为无可见收益）；单进程分段读数显示推进段"
            " 1.72→1.87 毫秒（多出一次公开面整面投影，掩码输入用），编码 0.86→0.84／位图"
            " 0.26→0.26／原子表 0.21→0.21 毫秒；缺口＝掩码输入的整面投影应收窄为掩码所需子集"
            "（计划 §五·一「编码退化为取子集」）。判据见"
            " `825/报告/S5.1250-5.1259/S5.1258-采集器改走advance.md`。"
        ),
    },
    {
        "version": "1.92",
        "commit": "HEAD",
        "released_at": "2026-11-21",
        "summary": (
            "对手池标识进状态面内部面（S5.1261）：`meta._internal.run_state.opponent` "
            "增两层池版本、当前抽取来源、抽取种子、匹配流位置与上战场次表，`from_raw`／`to_raw` "
            "双向承载并在装载时按池版本核对"
        ),
        "detail": (
            "① `sim/run_face.opponent_state` 对匹配源写出 `pool_version`（复合串「语料段｜快照段」）"
            "／`corpus_pool_version`／`snapshot_pool_version`／`draw_source`／`seed`／`rng`（匹配流"
            " seed ＋ consumed）／`recent`（上战场次〔名, 职业序号〕），非匹配源仍只写 `kind`（＋轮询"
            "游标）；匹配源缺任一池标识属性即硬错；"
            "② 新增 `sim/run_face.check_opponent_face`（状态面标识与注入源逐项核对）与 "
            "`restore_opponent_face`（回填匹配流位置、上战场次表、`last_round`／`last_handicap`／"
            "`draw_source`）；`sim/run_state_io.load_state` 与 `sim/state_face._restore_opponent` 同源走"
            "这两个函数，池版本不符即硬错（同一份公开面对应同一批候选盘面）；"
            "③ `sim/state_face` 字段登记同步：`OpponentSource` 增五项池标识（MERGE）、"
            "`Matchmaker.rng`／`shuffle_rng` 改指 `meta._internal.run_state.opponent.rng`、"
            "`recent_*` 两项由 STATIC 改 MERGE；`sim/advance.PRIVATE_FACE_FIELDS` 的对手源条目改为"
            "「池标识与抽取面」；"
            "④ 判据：同一份 raw obs（含池版本与匹配流位置）＋ 同一动作，经 "
            "`MutableState.from_raw(raw, opponent=源)` 重建后推进，对手抽样与战斗种子逐位相同；"
            "池版本不符即硬错。判据见 `825/报告/S5.1260-5.1269/S5.1261-训练课程池接线.md`。"
        ),
    },
    {
        "version": "1.93",
        "commit": "HEAD",
        "released_at": "2026-11-22",
        "summary": (
            "回合决策步预算（S5.1283）：新增 `RunConfig.round_step_budget`（0＝关）与公开面 "
            "`meta.round_step_budget`／`meta.round_steps_used`；预算耗尽时合法面收窄到只剩空对象上的"
            "「开始战斗」，计数与收窄都在推进面单片实现"
        ),
        "detail": (
            "① `sim/action_face.apply` 拆成「记账包装＋执行体」：预算开时非开战动作把 "
            "`round_steps_used` 加一、开战动作执行后归零，预算为 0 时不动该计数（缺省关＝行为不变）；"
            "推进面 `sim/advance.py` 与后端步进面 `sim/backend.py::SimBackend.face_step` 都经此函数，"
            "计数只有一份实现；"
            "② `sim/action_face.build_masks` 在 `round_step_budget>0 且 round_steps_used>=` 预算时把"
            "对象层收窄到空对象、操作层收窄到开战、位姿段清空，三层联合概率在该单动作面上重新归一；"
            "③ 两个量进公开面（`sim/obs.meta_obs`）与状态面（`sim/run_face`／`sim/run_state_io` 双向"
            "承载；`sim/state_face` 字段登记：`RunEngine.round_steps_used` 记 OBS、"
            "`RunConfig.round_step_budget` 记 MERGE），`sim/player_state.PlayerMeta` 同步两键；"
            "④ 判据：预算关时同种子两跑样本摘要逐字节相同、动作／对数概率／奖励逐值相同；预算开时"
            "每个耗满回合的开战步三层联合概率之和为 1、动作恒为开战；回放 v9（身份组加预算键，"
            "逐行复核已用步数递进与耗满面）。判据见 "
            "`825/报告/S5.1280-5.1289/S5.1283-回合决策步预算与强制开战.md`。"
        ),
    },
    {
        "version": "1.94",
        "commit": "HEAD",
        "released_at": "2026-11-22",
        "summary": (
            "开战步五段计时钩子（S5.1271）：新增 `sim/combat_split.py::CombatSplit` 与状态面成员 "
            "`combat_split`（缺省 None＝关），打开时把开战步拆成对手抽样／开战装配／战斗本体／结算／"
            "进店开店五段"
        ),
        "detail": (
            "① 新增 `sim/combat_split.py`：段名表 `SEGMENTS`（`opponent`／`prepare`／`combat`／"
            "`settle`／`open_round`）与 `CombatSplit`（`begin`／`book`／`add`／`finish`／`reset`），"
            "`finish(step_seconds)` 一次给出五段、本步总墙钟与残差；"
            "② 计时点单源：`sim/combat_prepare.combat_prepare` 的对手抽样抽成 "
            "`_sample_round_data`（记 `opponent`，含叶评估重抽），`sim/run_turn.fight` 依次记 "
            "`prepare`（装配墙钟减去本步已记的 `opponent`）／`combat`／`settle`／`open_round`；"
            "状态面成员 `MutableState.combat_split` 缺省 None，关时开战链路只多一次属性判断、"
            "非开战步零开销；"
            "③ 语义与随机流零改动：钩子不新增状态、不消费随机数、不改事件面；钩子关／开在同种子"
            "同动作序列下逐步样本摘要与末态公开面逐字节相同；"
            "④ 判据：采集侧配方（4 进程 × 16 环境 × 512 步）下五段之和与开战步墙钟之差即步封套"
            "（动作面掩码构建与公开面投影），逐动作族与回合的耗时表见 "
            "`825/报告/S5.1270-5.1279/S5.1271-开战步五段细分.md`。"
        ),
    },
    {
        "version": "1.95",
        "commit": "HEAD",
        "released_at": "2026-11-22",
        "summary": (
            "对手抽样按回合缓存（S5.1295）：新增 `sim/matchmaking.py::CandidateIndex`／"
            "`CandidateCache`／`shared_cache` 与 `Matchmaker.sort_opponents_cached`；"
            "`MatchmakingSource` 增 `cache` 成员，未命中走旧算法、命中按档位索引合成十三项并"
            "取最低分集一员"
        ),
        "detail": (
            "① 档位键 =（池版本 × 回合 × 段位档 × 模式门控），物化面只含逐次开战不变的量"
            "（候选集合 `getNumRounds() >= 回合` 的池序、逐局 `get_wins_at_round(回合-1)`、职业、"
            "rating、是否 unranked、模式隔离与 10 胜隔离两个固定分项、名称与玩家标识索引），"
            "全程不消费随机数；"
            "② 命中路径 `sort_opponents_cached` 按当前状态合成十三项：自身／同名、rematch 四档、"
            "职业四项（连撞 +22 为嵌套条件）、胜差、10 胜隔离、rating 影射、噪声；噪声项改为按"
            "「近邻集大小定出的噪声可达幅度内一次等概率抽取」（近邻集＝总分距最小值不超过噪声带宽"
            "0.05 的候选，幅度＝带宽×平方根(2/(近邻数+1))）；随机消费序为 inspectClasses flip → "
            "targetWins randf → 一次 `randi_range`，洗牌序与逐候选噪声两路不再消费；"
            "③ 未命中时该键首次开战仍由 `sort_opponents` 逐位复现（候选序与选中项与无缓存源逐项"
            "相同），命中与失效（`hit`／`miss`／`new_round`／`new_tier`／`new_gate`）都入 "
            "`CandidateCache.stats`；`sim/state_face` 登记 `OpponentSource.cache`（STATIC）；"
            "④ 判据：物化面与十三项合成面逐条对拍（对象序与取值），2 万次开战按回合 × 段位档分层"
            "的对手／胜场／职业分布与最低分集构成对拍，采集配方（4 进程 × 16 环境 × 512 步）下"
            "开战步 p50 由 73.54 毫秒降到 4.51 毫秒。判据见 "
            "`825/报告/S5.1290-5.1299/S5.1295-对手抽样按回合缓存.md`。"
        ),
    },
    {
        "version": "1.96",
        "commit": "HEAD",
        "released_at": "2026-11-23",
        "summary": (
            "注释面节号校准（S5.1239）：`sim/effect_switch.py` 的篇名与章号指针按现行承载篇改指"
            "（路线图 §五·十一 → `825/历史-交接/路线决策-202610.md`；效果点评分口径 §7.1·一／"
            "§七·2 → `效果点机制口径` §二·二／§二·三；失效的 §5.6 指针删除）"
        ),
        "detail": (
            "① 改动面只含 `sim/effect_switch.py` 的注释、docstring 与错误文案里的篇名／章号指针；"
            "模块逻辑、常量取值、开关组表、绑定形态与判据零改动；"
            "② 语义面逐位不变：同种子同动作序列的战斗序列、事件面与随机消费面与本版一致；"
            "③ 判据：`python 825/tools/facility.py check --strict` 绿、"
            "`python 825/tools/test_shard.py run --fast` 零失败。"
        ),
    },
    {
        "version": "1.97",
        "commit": "HEAD",
        "released_at": "2026-11-23",
        "summary": (
            "动作面加五个宏动作与观测面 v11（S5.1319）：新增对象类「全部盘面物品」"
            "（`unplace_all`／`shift_up`／`shift_down`／`shift_left`／`shift_right` 五名，"
            "操作表面 8→13 名）；观测 token 段六段→七段（`board` 段容量 1、字段沿用空对象段），"
            "全表 279→280 列、token 上限 73→74"
        ),
        "detail": (
            "① 动作面（`sim/action_face.py`）：对象表尾加一条 `OBJ_BOARD`「全部盘面物品」，"
            "`OPS_BY_KIND[OBJ_BOARD]`＝五名宏动作；掩码「全部收起＝盘面非空」「四向平移＝盘面非空且"
            "整盘平移一格后合法（越界／物品层互斥／背包类互斥／容器层支撑，判据单源 `shift_legal`）」；"
            "执行按实例序展开到既有原语（逐件 `unplace_item(carry_bag_contents=False)`，再逐件"
            "`place_item(x+dx, y+dy, rot)`，背包类先落、内容物后落），末态与逐件手摆逐位相同；"
            "宿主离板时槽内宝石按 PD-013 回落储物箱。"
            "② 观测面 v11（`sim/obs_encode_schema.py` 等）：`K_BOARD` 插在 `K_EMPTY` 之后，段容量"
            "(64,5,1,1,1,1,1)、`MAX_TOKENS=74`、`FEAT_DIM=280`、`BOARD_FIELDS=EMPTY_FIELDS`；"
            "编码 meta schema 升 `bpb.obs.encode.v4`；增量编码尾段行序（空对象 69／盘面 70／"
            "交易 71–72／全局 73）同步。"
            "③ 面外同步：`sim/action_rw.py` 五条读写面、`sim/advance.py` 五条原语、"
            "`train/e2e_model.py`（`ROW_BOARD=70`／`ROW_GLOBAL=73`／`N_OBJECT_ROWS=71`）、"
            "`train/e2e_heads.py`、`train/e2e_replay.py`（schema v10 与 `op_share` 读数面）、"
            "`train/e2e_ppo_round.py`（轮读数 `actions` 段）。"
            "④ 判据：宏动作掩码在 ≥2,000 决策态上与独立重算逐向一致；四向与全部收起的末态与逐件手摆"
            "逐字节相同（`sim/test_s51319_macro_actions.py` 11 例）；观测 v11 与模型对象行"
            "（`train/test_s51319_macro_obs.py` 6 例）；`python 825/tools/test_shard.py run --fast` "
            "CPU 面 750 passed／4 skipped／0 failed、torch 面 132 passed／0 failed。"
        ),
    },
    {
        "version": "1.98",
        "commit": "HEAD",
        "released_at": "2026-11-23",
        "summary": (
            "恢复 1.97 版本条目追加时误删的 `BATCH_VERSION_FILE` 常量（S5.1319 修正）："
            "`write_batch_version` 因 `NameError` 不可用，本版只补回该常量、`SIM_VERSIONS` 与其余语义零改动"
        ),
        "detail": (
            "1.97 追加条目时把 `BATCH_VERSION_FILE = \"VERSION.json\"` 一行吃掉，批产物 VERSION 卡写入面因此抛 "
            "`NameError`（合并入口全量快验首错，`sim/versioning.py:3329`）。本版只恢复该常量；"
            "判据：`sim/test_s5432_versioning.py`／`sim/test_s5454_duel_align.py`／"
            "`eval/test_s5443_ablation_batch.py`／`eval/test_s5452_ablation_t2.py` 共 60 passed，"
            "`python 825/tools/test_shard.py run --fast` 184 passed／4 skipped／0 failed、torch 面 3 passed／0 failed。"
        ),
    },
    {
        "version": "1.99",
        "commit": "HEAD",
        "released_at": "2026-11-23",
        "summary": (
            "熔炼与替身产物落点统一入储物箱（S5.1355）：sim 不走 vanilla 的原位试探与合成位移"
            "（登记为解析差异 PD-014）；行式盘面判据按 `layout/gem_anchor` 折镶嵌态宝石行"
        ),
        "detail": (
            "缺陷（坑 S51350-4）：`sim/item_actions.py::_fuse_all_ready` 把产物直接 "
            "`add_item(fused_name, base.x, base.y, base.rot)`——无 `can_place`、无落点试探，"
            "产物尺寸大于基底时即与邻件同格或落到容器格之外。触发形状：`Pan`（L 形 2×2、"
            "自留空格）＋料件 → 满格产物（Pot／Generator／Eggscalibur／Pandamonium）落回基底"
            "原位压住空格里的件；单料配方产物更大时同理（`Rope←Twine`、"
            "`Sandbag←Bag of Stones+Pocket Sand`、`Prismatic Sword←Wooden Sword+Rainbow Orb`）。"
            "实测污染（折镶嵌判据，修复前）：100 轮快照池 83 行／51,292 行（散在 36 轮，起于"
            "第 20 轮），第 100 轮评估档案 7 行／964 行。"
            "① `sim/item_actions.py`：新增落点单点 `_place_replacement`——熔炼产物与 identify "
            "替身（`_replace_dropped`）两支共用，**一律 `to_storage=True` 入储物箱**；槽内宝石"
            "作基底那支仍落原槽位（`Recipe.gd:216-229`）。sim 因此不做 vanilla "
            "`Inventory.replaceItem`（`Core/Inventory.gd:803-827`）的原位 ＋ `getCraftingOffset` "
            "位移 ＋ `aroundOffsets` 九序试探，属**登记的解析差异 PD-014**（口径与影响面见 "
            "`825/权威/解析差异台账.md`）。"
            "② `sim/board_parse.py`：新增 `fold_socket_rows(rows)`／`socket_gem_names(gids)`——"
            "按 `layout/gem_anchor.hosts_of` 把镶嵌态宝石行折回宿主并给槽位序 gid 表（判据单源）。"
            "③ `sim/matchup_matrix.build_side`：`sockets is None` 时先折镶嵌再判几何，折出的"
            "槽内名字表直接作 `sockets` 参战——行式（一件一行含宝石行，`eval.gate_duel` 候选"
            "盘面口径）与「宿主行＋槽位名表」两种载体判据同源；折后仍撞格/出容器格照旧硬报错。"
            "判据：`sim/test_s51355_geom_dup.py` 10 例（产物入箱三形态／identify 替身入箱／"
            "折镶嵌行／真非法仍报错／宝石压无孔件仍报错／平移逐件落回／掩码与执行同源／"
            "整局随机推进不变式）；62,658 步随机合法动作对拍零非法盘面（"
            "宿主可在储物箱：产物槽内承接宝石随产物留箱，判据单源 `check_socket_consistency`）；"
            "`python 825/tools/test_shard.py run --fast` 绿。"
            "战斗/商店/评估语义零改动，产物 schema 零改动；盘面分布随落点变化，1.98 面读数"
            "不得与本版逐位合并。"
        ),
    },
    {
        "version": "1.991",
        "commit": "HEAD",
        "released_at": "2026-11-24",
        "summary": (
            "动作面摆放掩码与引擎放置判定同源（S5.1309）：盘面件重摆的让位面改按条目取，"
            "不再按格位相减；两件同格的非法盘面上不再放出引擎必拒的位姿（坑 S51135-1）"
        ),
        "detail": (
            "缺陷（坑 S51135-1，S5.1135 发现）：`sim/action_face.py::build_masks` 的盘面件"
            "重摆把自身占格从物品层位图里按格相减（`item_bits & ~own`）——若另一件与该格"
            "重叠（两件同格的非法盘面），相减把他件在该格的占用一并让出，掩码因此放出 "
            "`PlayerBoard.can_place` 必拒的位姿，重摆原子抛 `place_fail place`（现场："
            "`place_fail place（item#3 Shelly）`／`（item#16 Shelly）`）。"
            "① `sim/action_face.py`：新增 `board_entry_rows`（逐条目两层位）、"
            "`_layer_bits_of`、`_layers_without_entry`（按条目让位：跳过自身条目；背包类物品"
            "连带内容物条目整体让出，内容物判据同 `PlayerBoard.bag_contents` ＝ vanilla "
            "`Bag.getItemsInside` → `Inventory.getItemsInCells`）；`board_cell_bits` 改由逐条目"
            "累计；`build_masks` 的盘面件重摆改走该单点。判据与 vanilla 拾取后局面一致："
            "`Items/Item.gd:2540` 拾取先逐件 `inventory.removeItem`（清格 "
            "`Core/Inventory.gd:629-638`）、`:2565-2574` Default+Grabbed 背包类物品连带内容物；"
            "落位判据 `Core/Inventory.gd:203-219`（`canAddItem`）与 `:192-201`＋`:389-393`"
            "（`canAddBag`）。属把 sim 修到与 vanilla 一致的修复，不新增解析差异条目。"
            "② 行为面：合法盘面上盘面件位姿集逐位不变（480 决策态旧/新位姿集差集 0）；只有"
            "两件同格的非法盘面收窄（污染注入 600 态里 15 态收窄，全部为删去引擎必拒位姿）。"
            "③ 判据：`sim/test_s51309_place_same_source.py` 5 例（最小同格盘面重摆位姿／"
            "S5.1350 第 8 轮 21 件现场盘面逐件对拍／背包内容物跨袋／随机推进逐态对拍／"
            "非法盘面上掩码位姿逐条执行成功）；随机合法动作 2 万步逐态逐件对拍零分歧；"
            "污染注入 4 局修复前 4/4 复现 `place_fail place`、修复后 0；"
            "`python 825/tools/test_shard.py run --fast` 绿。"
            "战斗/商店/合成/装配/评分语义与事件流零改动；合法盘面动作面逐位不变，1.99 面"
            "读数继续覆盖。版本号说明：登记面铸值正则 `^(\\d+\\.\\d+)` 只吃两段，1.100 不可"
            "表达；取 1.991 而不取主号递增（X.0），因为合法盘面动作面逐位不变、1.99 面读数"
            "继续覆盖，不构成口径/读数破坏。"
        ),
    },
    {
        "version": "1.992",
        "commit": "HEAD",
        "released_at": "2026-11-24",
        "summary": (
            "观测面 v12（S5.1363）：新增配方 token 段与关系面配方四通道；商店段删 has_item、"
            "稀有度改序数、补 pd 位展开／bought／restock_from_gid；公开面商店槽导出补货触发件"
        ),
        "detail": (
            "① 改动面：`sim/obs_encode*.py`（schema／craft／tokens／feats／patch／patch_face）、"
            "`sim/rel_channels.py`、`sim/obs_board.py`、`sim/shop.py`、`sim/shop_data.py`、"
            "`sim/shop_sampler.py`、`sim/run_face.py`、`sim/run_state_io.py`、`sim/player_state.py`、"
            "`sim/state_face.py`。② 观测面口径：八段（已拥有／商店／空对象／盘面／交易 A／交易 B／"
            "配方／全局），段容量 64／5／1／1／1／1／24／1，token 上限 98，特征 294 列，"
            "关系张量 24 通道（新增 craft_base／craft_ingredient／craft_active／craft_bound）。"
            "配方 token 携带配方号（id 通道）、产物 gid、最多 4 个原料槽 gid、逐槽到位位与缺料位；"
            "已拥有段只留 craft_available；商店段删 has_item、稀有度 6 维 one-hot 改 1 维序数、"
            "补 pd 位展开与 bought／restock_from_gid。配方段容量 24 的取值依据：300 态随机盘面"
            "实测候选峰值 18 条、容量 16 下单态溢出 1 条，按峰值留 6 条余量取 24，同批复测溢出 0。"
            "③ 公开面：`shop[].restock_from_gid` 进 shop_data／shop／obs_board／run_face／"
            "run_state_io／state_face／player_state；真机 AIBridge 面尚未下发该键，按 PD-016 登记。"
            "④ 判据：`sim/test_s51363_obs_v12.py` 判据 a（300 态配方 token 逐值对拍）／b"
            "（增量≡全量，3 局×45 步、商店 pd 变化触发重算）／c（空槽、已买未补、购买补货三态可分）；"
            "`python 825/tools/test_shard.py run --fast` 绿（3558 passed／7 skipped）。"
            "⑤ 破坏面：v11 检查点不可比（token 行表 74→98 行、特征 278→294 列、关系 20→24 通道、"
            "段序多一段），1.99 面读数不得与新面逐位合并，下一轮训练从零起跑。"
            "版本号说明：登记面铸值正则 `^(\\d+\\.\\d+)` 只吃两段，取 1.992 沿用 1.991 的记账形态。"
        ),
    },
    {
        "version": "1.993",
        "commit": "HEAD",
        "released_at": "2026-11-24",
        "summary": (
            "指针批（S5.1358 承接）：sim 内失效篇名与章号指针按现行承载篇改指，"
            "append-only 变更史条目保持原样；模块逻辑、常量与判据零改动"
        ),
        "detail": (
            "① 改动面：`sim/ablation.py`、`sim/audit_library.py`、`sim/board_parse.py`、"
            "`sim/cache_runs.py`、`sim/duel_stats.py`、`sim/duel_table.py`、`sim/edge_lab.py`、"
            "`sim/events.py`、`sim/families.py`、`sim/l3_selfplay.py`、`sim/league.py`、`sim/obs.py`、"
            "`sim/sandbag.py`、`sim/scoring_table.py`、`sim/setstrength.py`、`sim/stimulus_pool.py`、"
            "`sim/synth_capture.py`、`sim/traj_shop.py`、`sim/whole_recon.py` 的注释与 docstring，"
            "以及 `sim/test_*.py` 同批测试文件的注释。"
            "② 改指口径：已归档篇写 `825/历史-设计/`、`825/历史-交接/`、`825/历史-黑箱期/报告/` "
            "全路径；报告节号写报告全路径 + 节号；`spec` 章号按承载篇分指旧 spec 篇 "
            "`825/历史-设计/sim-spec-legacy-20260908.md` 与运行面 spec 篇 "
            "`825/code/python/sim/spec/spec.md`（§21.2 真机数据源评估与成本表所在篇）；"
            "原文里裸章号（`§十四`、`§2.7`、`§4.8`、`§5.6`、`§21.2` 等）全部补篇名或改写成篇名同行形式。"
            "③ 豁免：`sim/versioning.py` 的变更史文本（1.94／1.96／1.99 等条目的 summary 与 "
            "detail 内引用）属 append-only 记录，改写会让当时发版依据失真，按 S5.1265 §三·3 "
            "第 3／7 项先例保持原样并登记豁免（4 行、5 处引用）。"
            "④ 判据：指针扫描器复扫 `825/code/python/sim/` 面确定失效 0、豁免 5 处；"
            "`python 825/tools/test_shard.py run --fast` 绿。"
            "⑤ 语义面：模块逻辑、常量取值、函数签名、随机流消费与判据零改动；同种子同动作序列"
            "的战斗序列、事件面与观测编码与本版 1.992 逐位相同，1.992 面读数继续覆盖。"
        ),
    },
    {
        "version": "1.994",
        "commit": "db93c739d",
        "released_at": "2026-11-25",
        "summary": (
            "观测位图通道导出 dtype 改 uint8（S5.1376）：`sim/obs_tensor_bitmap.BITMAP_PLANES_DTYPE` "
            "单源声明、`sim/obs_tensor` 再导出同步；模型前向入口升回 float32"
        ),
        "detail": (
            "① 改动面：`sim/obs_tensor_bitmap.py`（新增声明 `BITMAP_PLANES_DTYPE = np.uint8`，"
            "全量装配 `bitmap_tensor`、增量种子副本与逐态新数组、置格与两处清零同步）、"
            "`sim/obs_tensor.py`（按原名再导出该声明）。"
            "② 口径：位图平面通道取值只有 0／1，按 uint8 导出；通道序（实体格／容器格／"
            "四类星格／镶嵌位／空格值面，共 8 路）与 schema `bpb.obs.bitmap.v4` 不变。"
            "批装配 `train/e2e_model.BATCH_TENSOR_SPECS` 的位图行取该声明（`feats` 行独立声明）、"
            "`collate` 建数组与 `dense_fields` 定宽面同步，`e2e_ppo_packet`／`e2e_ppo_cross` "
            "两条载荷字段表同取该声明；模型侧 `FilmRound.forward` 进共享卷积前 `.float()` 升回 float32。"
            "③ 判据：位图项（容量 64）129,024→32,256 字节（单步减 96,768）；同批 8 态单步观测"
            "字节中位 180,772→84,004；8 样本批张量字节 734,526→654,390；同一批模型前向 "
            "`tokens`／`spatial`／`spatial_present` 逐位相同（容差 0）；"
            "`python 825/tools/test_shard.py run --fast` 绿（286 passed／5 skipped／0 failed）。"
            "④ 语义面：观测取值集合仍 {0,1}，增量装配与全量装配逐态逐字节相等；动作面、"
            "`e2e_ppo_collect.py` 缓冲生命周期与战斗／商店／合成语义零改动。"
            "⑤ 影响：观测张量位图通道 dtype 变更，跨版本读数按本版本重取（位图项字节随 dtype 变化）。"
            "锚点 db93c739d＝本任务 worktree 同步后的基线 commit（自引用规避，语义自本任务提交起生效）。"
        ),
    },
    {
        "version": "1.995",
        "commit": "2d1f4df9d",
        "released_at": "2026-11-25",
        "summary": (
            "观测 token 特征面导出 dtype 改 float16（S5.1377）："
            "`sim.obs_encode_schema.FEAT_DTYPE` 单源声明、`sim.obs_tensor` 再导出同步；"
            "模型前向入口升回 float32"
        ),
        "detail": (
            "① 改动面：`sim/obs_encode_schema.py`（新增声明 `FEAT_DTYPE = np.float16`，"
            "`_zero_feats` 与列名表同处取它）、`sim/obs_encode.py`（`encode` 的特征面装配取该声明）、"
            "`sim/obs_tensor.py`（按原名再导出该声明）。"
            "② 口径：token 特征面 294 列的名称、列序与八段切片不变；取值面以计数、比例与阈值为主，"
            "跨 880 态长程扫描逐列 |值| 最大 679（`global.memory_sum`，次为 `global.hp_max` 350／"
            "`global.gold` 212），落在 float16 整数精确表示域（2048）与表示上限（65504）之内。"
            "批装配 `train/e2e_model.BATCH_TENSOR_SPECS` 的 feats 行取该声明（位图行仍取 "
            "`BITMAP_PLANES_DTYPE`）、`collate` 建数组与 `dense_fields` 定宽还原同步，"
            "`e2e_ppo_packet`／`e2e_ppo_cross` 两条载荷字段表同取该声明；模型侧 "
            "`Trunk.forward` 入口 `feats.float()` 升回 float32。"
            "③ 判据：同一批 feats 未折算 float32 与折算 float16 两份前向相对差 `tokens` 6.0e-05／"
            "`spatial` 3.2e-05（判据 1e-3）；特征面单态字节减半（同批 8 态 21,168–37,632 → "
            "10,584–18,816，长程最大态 109,368→54,684）；同批 8 样本批张量 654,390→550,314；"
            "20 轮 4×8 同种子两跑动作序列 20／20 轮相同，逐轮 `policy_loss`／`value_loss`／"
            "`value_dist_loss` 差 ≤1e-06；`python 825/tools/test_shard.py run --fast` 绿。"
            "④ 语义面：列定义与列序零改动，增量装配与全量装配逐态指纹相等；动作面、"
            "`e2e_ppo_collect.py` 缓冲生命周期与战斗／商店／合成语义零改动。"
            "⑤ 影响：token 特征面 dtype 变更，跨版本读数按本版本重取（特征面字节与批张量字节随 "
            "dtype 变化）。锚点 2d1f4df9d＝本任务 worktree 同步后的基线 commit（自引用规避，"
            "语义自本任务提交起生效）。"
        ),
    },
)
BATCH_VERSION_FILE = "VERSION.json"
BATCH_VERSION_SCHEMA = "bpb.batch.version.v1"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

# ---------------------------------------------------------------------------
# duel 链语义版本（S5.454；用户 2026-09-20 指示「duel 版本号迭代——新旧数据
# 一目了然」）。
#
# 与 `sim_version`（代码 commit 戳）的分工：sim_version 回答「哪个 commit 产出」，
# duel_version 回答「duel 互打链的**装配语义口径**是哪一版」——sim 代码里主链
# （M6 整局 run_engine）与 duel 链（互打/批处理）可有不同的装配面默认值，
# 数据侧消费必须能一眼判定新旧口径，不得静默合并两版读数。
#
# 变更规则：凡改动 duel 链战斗装配语义默认值（charge/宝石/pd/卡链/行序…）
# → 版本号 +1 + 追加变更日志条目；纯工程重构（结果逐位不变）不升版本。
# ---------------------------------------------------------------------------
DUEL_VERSION = "duel-3"
DUEL_VERSION_LEGACY = "duel-1"  # 未记录 duel_version 的存量产物（无 charge/卡链/背包类物品序面）
DUEL_CHANGELOG: tuple[dict[str, Any], ...] = (
    {
        "version": "duel-1",
        "date": "2026-09-20",
        "summary": "历史口径：duel 链不装配 charge 面",
        "detail": (
            "matchup_matrix.build_side / duel_batch.sim_pair / ablation 互打链"
            "未调用 _attach_charge_specs（该面仅主链 run_engine 整局面装配）；"
            "含 charge 物锚（T2 实测 15.8%）的读数为无 charge 语义口径。"
        ),
    },
    {
        "version": "duel-2",
        "date": "2026-09-20",
        "summary": "charge 面默认装配（对齐主链 M6）",
        "detail": (
            "duel 链默认调用 _attach_charge_specs（侧内 base；player=0 / "
            "opponent=1<<20 同主链惯例）——lightning 边/充能机制入战斗；"
            "T2 对拍：含 charge 锚逐场翻转 10.55% / mean ΔWR +3.24pp；"
            "其余面（卡链/背包类物品先序/pd 数据面）差异见 S5.454 报告 §一。"
        ),
    },
    {
        "version": "duel-3",
        "date": "2026-09-21",
        "summary": "卡链实例键 + 对手侧背包类物品先序默认装配（对齐主链 M6）",
        "detail": (
            "duel 链默认同时装配：① 卡链实例键 `_attach_card_chain_specs`"
            "（Deck of Cards 链几何 → card_key/card_chain_next/card_chain；"
            "此前靠 Card.getNextCard 名匹配回退）；② 对手侧背包类物品先序"
            "`board_parse.bag_first_order`（主链对应 Game.gd:2792/2844 对"
            "roundData items 调 ItemSort.sort_BagOrder，:5387-5388 比较器）"
            "——duel 链约定：一对中的 away/second 侧（matrix/IR 的 j、"
            "duel_batch/ablation 的 o、room_league 的 b 侧）充当对手位，"
            "装配期背包类物品先序；home/player 侧保序（不排序）。S5.454 审计实测："
            "卡链 deck 锚逐场翻转 9.0% / mean ΔWR −6.80pp（113/488 非零）；"
            "背包类物品先序三类锚 mean ΔWR −0.41~−0.92pp（事件级 7543/7680 不同）。"
            "显式 `card=False`/`bag_first=False` 仅用于对拍/历史复现。"
        ),
    },
)

__all__ = [
    "BATCH_VERSION_FILE",
    "BATCH_VERSION_SCHEMA",
    "DUEL_CHANGELOG",
    "DUEL_VERSION",
    "DUEL_VERSION_LEGACY",
    "GIT_TIMEOUT_S",
    "SIM_VERSIONS",
    "UNKNOWN_COMMIT",
    "UNKNOWN_VERSION",
    "batch_version_doc",
    "check_stamp",
    "check_version",
    "duel_version",
    "duel_version_of",
    "git_state",
    "sha256_file",
    "sha256_json",
    "sim_version",
    "sim_versions",
    "version_entry",
    "version_for_commit",
    "version_status",
    "write_batch_version",
    "write_sim_version",
]


def duel_version() -> str:
    """当前 duel 链语义版本串（写入产物 meta `duel_version` 字段）。"""
    return DUEL_VERSION


def duel_version_of(meta: Any) -> tuple[str, list[str]]:
    """数据侧口径判定：meta（或裸值）→ (版本串, 问题列表)。

    - 记录在案且等于已知版本（当前/历史）→ 原样返回，无问题；
    - 未记录（None/空）→ (DUEL_VERSION_LEGACY, [note])：存量产物按 duel-1
      口径对待（事实推定：S5.454 前的 duel 产品全部无 charge 面）——**不是
      静默回落**，消费端须把 note 计入审计；
    - 未知版本串 → (原样, [error])：禁猜口径（防御未来误标/手改）。
    """
    raw = meta
    if isinstance(meta, Mapping):
        raw = meta.get("duel_version")
    problems: list[str] = []
    if raw is None or str(raw).strip() == "":
        problems.append(
            "duel_version 未记录——按 %s（charge/卡链/对手背包类物品序面缺失口径）"
            "处理；"
            "新批次必须记录 duel_version（sim.versioning → 产物 meta）" % DUEL_VERSION_LEGACY
        )
        return DUEL_VERSION_LEGACY, problems
    val = str(raw)
    known = {str(e["version"]) for e in DUEL_CHANGELOG}
    if val not in known:
        problems.append(
            "未知 duel_version %r（已知: %s）——禁止猜测口径，"
            "请核对产物来源" % (val, "/".join(sorted(known)))
        )
    return val, problems


def _default_repo_dir() -> str:
    """默认查询起点 = 本模块所在目录（git 自身上溯定位仓库/工作树根）。"""
    return os.path.dirname(os.path.abspath(__file__))


def _no_window_flags() -> int:
    """git 子进程创建标志：Windows 下 CREATE_NO_WINDOW，其余平台 0。

    detached 无控制台的父进程（如无窗口启动的全量 pytest）spawn 控制台程序
    时，Windows 默认会为其新建控制台窗口（表现为「git 窗口一直闪」）；
    CREATE_NO_WINDOW 抑制之。`subprocess.CREATE_NO_WINDOW` 仅 Windows 定义。
    """
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _git(cwd: str, *args: str) -> str | None:
    """`git -C cwd <args>` → stdout（strip 后）；缺失/失败/超时 → None。"""
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_S,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace").strip()


def git_state(repo_dir: str | None = None) -> tuple[str, bool | None]:
    """ "(commit 短哈希, dirty)；非 git 环境/git 不可用 → (UNKNOWN_COMMIT, None)。

    dirty 判定 = `git status --porcelain` 输出非空（含未跟踪文件；ignored 不计）。
    仓库不存在/HEAD 未诞生（init 后无 commit）→ unknown（不硬崩）。
    """
    cwd = os.path.abspath(str(repo_dir)) if repo_dir else _default_repo_dir()
    commit = _git(cwd, "rev-parse", "--short", "HEAD")
    if not commit:
        return UNKNOWN_COMMIT, None
    status = _git(cwd, "status", "--porcelain")
    if status is None:
        return commit, None
    return commit, bool(status)


# --------------------------------------------------------- 显式版本（S5.486）
def sim_versions() -> list[dict[str, Any]]:
    """版本锚点表副本（按发布顺序；S5.486）。"""
    return [dict(e) for e in SIM_VERSIONS]


def version_entry(version: str) -> dict[str, Any] | None:
    """显式版本串 → 表条目副本；未知版本 → None（不猜）。"""
    v = str(version)
    for e in SIM_VERSIONS:
        if str(e["version"]) == v:
            return dict(e)
    return None


def version_status(version: str) -> str:
    """显式版本串 → "released" / "pending" / "unknown"（S5.486）。"""
    entry = version_entry(version)
    if entry is None:
        return "unknown"
    return "released" if entry.get("released_at") else "pending"


def _is_ancestor(repo_dir: str, ancestor: str, commit: str) -> bool | None:
    """`git merge-base --is-ancestor ancestor commit` → True/False；查询失败 → None。

    commit 无法解析（不在本仓库历史）/ git 不可用 → None（调用方按「不猜」处理）。
    """
    try:
        proc = subprocess.run(
            ["git", "-C", repo_dir, "merge-base", "--is-ancestor", str(ancestor), str(commit)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_S,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def version_for_commit(
    commit: str, repo_dir: str | None = None, *, versions: Sequence[Mapping[str, Any]] | None = None
) -> tuple[str, list[str]]:
    """commit → (显式版本串, 提示/问题列表)——区间归属（S5.486）。

    归属规则（锚点表按发布顺序；锚点 = 该版本语义生效点）：
      * commit == 某锚点（短/全长前缀互匹）或其 **后代** → 该版本；多锚点命中
        时取表中**最后一个**（最新）命中；
      * commit 早于全部锚点 / 与锚点无祖先关系 / 无法解析 →
        `("unknown", [错误])`——不猜、不静默归入首个版本；
      * 命中版本 `released_at=None`（pending）→ 附提示；
      * 命中最新已发布版本、且表中存在更新的 pending 版本 → 附提示（该
        commit 位于开放区间，不能保证与已发布版本逐位同语义）。

    repo_dir 缺省 = 本模块目录（git 自身上溯定位仓库/工作树）。`versions`
    供测试注入（缺省=模块表 `SIM_VERSIONS`）。
    """
    c = str(commit or "").strip()
    if not c or c == UNKNOWN_COMMIT:
        return UNKNOWN_VERSION, ["commit 为空/unknown——无法归属显式版本（非 git 环境不猜）"]
    table = tuple(versions) if versions is not None else SIM_VERSIONS
    cwd = os.path.abspath(str(repo_dir)) if repo_dir else _default_repo_dir()
    matched_idx: int | None = None
    matched_exact = False
    for idx, entry in enumerate(table):
        anchor = entry.get("commit")
        if not anchor:
            continue
        a = str(anchor)
        if c == a or c.startswith(a) or a.startswith(c):
            matched_idx, matched_exact = idx, True
            continue
        if _is_ancestor(cwd, a, c):
            matched_idx, matched_exact = idx, False
    if matched_idx is None:
        return UNKNOWN_VERSION, [
            "commit=%s 无法归属任何版本锚点（早于首个锚点/不在本仓库历史/git 不可用）——不猜" % c
        ]
    matched = table[matched_idx]
    ver = str(matched["version"])
    notes: list[str] = []
    if not matched.get("released_at"):
        notes.append(
            "版本 %s 未正式发布（pending：released_at 未登记）——"
            "不得作为批/冻结基准，产物须保留 pending 标注" % ver
        )
    newer_pending = [
        str(e["version"]) for e in table[matched_idx + 1 :] if not e.get("released_at")
    ]
    if matched.get("released_at") and newer_pending and not matched_exact:
        notes.append(
            "存在未发布版本 %s（pending）——该 commit 位于 %s 之后的开放"
            "区间，不能保证与 %s 逐位同语义" % ("/".join(newer_pending), ver, ver)
        )
    return ver, notes


def sim_version(repo_dir: str | None = None) -> dict[str, Any]:
    """产物 meta 版本戳：{commit, dirty, version, generated_at}（S5.432+486）。

    `version` = 检出 commit 的显式版本区间归属（`version_for_commit`；
    无法归属/非 git → `UNKNOWN_VERSION`）。pending/开放区间的判据提示不进
    doc（保持批 meta 字段稳定）；需要提示时直调 `version_for_commit`。
    """
    commit, dirty = git_state(repo_dir)
    if commit == UNKNOWN_COMMIT:
        version = UNKNOWN_VERSION
    else:
        version, _notes = version_for_commit(commit, repo_dir)
    return {
        "commit": commit,
        "dirty": dirty,
        "version": version,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def write_sim_version(path: str, *, repo_dir: str | None = None) -> dict[str, Any]:
    """版本戳落盘（JSON/UTF-8）并返回写入内容（供调用方日志/断言）。"""
    doc = sim_version(repo_dir)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    return doc


def sha256_file(path: str) -> str:
    """文件**原始字节** sha256（流式，64 位小写 hex）——VERSION 卡锚点用。

    口径 = raw（不规范化 EOL）：批产物 VERSION 卡锚点 / 评分表数据面
    （`eval.score_table_version`，显式登记的例外）。**设施资产卡**
    （KMA / 求解器设施 / 摆放协议）一律用 `canonical_sha256_file`。
    """
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_bytes(data: bytes) -> bytes:
    """规范化内容字节（CRLF → LF）——设施资产卡 canonical sha 的规范化步骤。

    口径 = 只把 CRLF 折叠为 LF（不动裸 CR）：跨 Windows/autocrlf/gitattributes/
    checkout 稳定；裸 `sha256sum` 仅在 LF 检出下与 canonical 口径等同。
    """
    return data.replace(b"\r\n", b"\n")


def canonical_sha256(data: bytes) -> str:
    """规范化内容 sha256（**设施资产卡唯一口径**；S5.621 单点实现）。

    消费方 = `eval.kma` / `layout.solver_facility` / `layout.protocol_version`
    （各自 import 本函数；无本地副本）。
    """
    return hashlib.sha256(canonical_bytes(data)).hexdigest()


def canonical_sha256_file(path: str) -> str:
    """文件内容规范化 sha256（`canonical_sha256` 的文件读入口）。"""
    with open(path, "rb") as fh:
        return canonical_sha256(fh.read())


def sha256_json(doc: Any) -> str:
    """文档/规格映射的规范化 sha256（sort_keys + 紧凑分隔符）。

    与 `sim.crossset.spec_sha256` 同口径（spec/config 类锚点用）。
    """
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _check_sha256(key: str, val: Any) -> str | None:
    """锚点形状校验：None 放行；其余须 64 位小写 hex（否则硬报错，不静默换值）。"""
    if val is None:
        return None
    s = str(val)
    if not _SHA256_HEX_RE.match(s):
        raise ValueError("VERSION 卡 %s 须为 64 位小写 hex（无此锚传 None）: %r" % (key, val))
    return s


def batch_version_doc(
    *,
    corpus_sha256: str | None = None,
    plan_sha256: str | None = None,
    spec_sha256: str | None = None,
    sim_ver: Mapping[str, Any] | None = None,
    tool: str | None = None,
    repo_dir: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """批产物 VERSION 卡内容（S5.449；不落盘，落盘见 `write_batch_version`）。

    固定字段：`sim_version`（产出该批的代码戳）+ 三锚 `corpus_sha256` /
    `plan_sha256` / `spec_sha256` + `generated_at`。锚 = None 表示该工具无此
    概念（不回填、不猜）。`extra` 追加工具特有锚（与固定字段重名 → 硬报错）。
    """
    doc: dict[str, Any] = {
        "schema": BATCH_VERSION_SCHEMA,
        "tool": None if tool is None else str(tool),
        "sim_version": (dict(sim_ver) if sim_ver is not None else sim_version(repo_dir)),
        "corpus_sha256": _check_sha256("corpus_sha256", corpus_sha256),
        "plan_sha256": _check_sha256("plan_sha256", plan_sha256),
        "spec_sha256": _check_sha256("spec_sha256", spec_sha256),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if extra:
        dup = sorted(set(extra) & set(doc))
        if dup:
            raise ValueError("VERSION 卡 extra 与固定字段重名: %s" % ", ".join(dup))
        doc.update(dict(extra))
    return doc


def write_batch_version(
    root: str,
    *,
    corpus_sha256: str | None = None,
    plan_sha256: str | None = None,
    spec_sha256: str | None = None,
    sim_ver: Mapping[str, Any] | None = None,
    tool: str | None = None,
    repo_dir: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """产物根 `root` 落 `VERSION.json` 卡并返回内容（S5.449）。

    同根重复跑批 → 覆盖为最新卡（卡描述最新一批的锚）。
    """
    doc = batch_version_doc(
        corpus_sha256=corpus_sha256,
        plan_sha256=plan_sha256,
        spec_sha256=spec_sha256,
        sim_ver=sim_ver,
        tool=tool,
        repo_dir=repo_dir,
        extra=extra,
    )
    os.makedirs(str(root), exist_ok=True)
    path = os.path.join(str(root), BATCH_VERSION_FILE)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    return doc


def check_stamp(
    *, expect_commit: str | None = None, require_clean: bool = False, repo_dir: str | None = None
) -> list[str]:
    """批次启动前置检查（机制冻结窗口流程用）→ 问题列表（空 = 通过）。

    例：冻结窗口内批必须以冻结基线 commit 干净启动::

        python -m sim.versioning --expect 9559ffac --require-clean

    判据：`expect_commit` 与检出短哈希不符 → 报错（支持短/全长哈希前缀互匹）；
    `require_clean` 且 dirty is not False（含 unknown）→ 报错；非 git 环境永远
    报错（无法核对冻结基线——不猜、不静默放行）。
    """
    doc = sim_version(repo_dir)
    problems: list[str] = []
    if doc["commit"] == UNKNOWN_COMMIT:
        problems.append("commit=unknown（非 git 环境/git 不可用；无法核对冻结基线）")
    elif expect_commit:
        exp = str(expect_commit)
        if not (
            exp == doc["commit"] or doc["commit"].startswith(exp) or exp.startswith(doc["commit"])
        ):
            problems.append("commit=%s ≠ 期望（冻结基线）%s" % (doc["commit"], expect_commit))
    if require_clean and doc["dirty"] is not False:
        problems.append("工作区 dirty=%r（冻结批要求干净检出 dirty=False）" % (doc["dirty"],))
    return problems


def check_version(
    expect_version: str | None = None, repo_dir: str | None = None
) -> tuple[list[str], list[str]]:
    """按显式版本做批次启动前置检查（S5.486）→ (问题, 提示)。

    例（冻结期批，版本口径）::

        python -m sim.versioning --expect-version 1.0 --require-clean

    判据：expect_version 未知（不在表）→ 问题（列已知版本）；expect_version
    为 pending（released_at=None）→ 问题（未发布版不得作基准）；检出 commit
    归属版本 ≠ 期望 → 问题。`version_for_commit` 的提示（如位于开放区间）
    以 notes 返回——**非致命**（不阻断批，由调用方决定是否展示）。
    """
    exp = str(expect_version or "").strip()
    if not exp:
        return ["--expect-version 为空"], []
    entry = version_entry(exp)
    if entry is None:
        known = "/".join(str(e["version"]) for e in SIM_VERSIONS)
        return (["未知版本 %r（已知: %s）——禁止猜测版本语义" % (exp, known)], [])
    if not entry.get("released_at"):
        return (
            ["版本 %s 未正式发布（pending：released_at 未登记）——不得作为批/冻结基准" % exp],
            [],
        )
    commit, _dirty = git_state(repo_dir)
    ver, notes = version_for_commit(commit, repo_dir)
    if ver == UNKNOWN_VERSION:
        return (["检出 commit=%s 无法归属版本（%s）" % (commit, notes[0])], [])
    if ver != exp:
        return (["检出版本=%s ≠ 期望 %s（commit=%s）" % (ver, exp, commit)], notes)
    return [], notes


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="sim.versioning",
        description="打印/核对 sim 批次版本戳（S5.432+486；冻结窗口前置检查）",
    )
    ap.add_argument("--expect", default=None, help="期望 commit（冻结基线短哈希）；不符 → rc=1")
    ap.add_argument(
        "--expect-version",
        default=None,
        help="期望显式 sim 版本（如 1.0）；pending/未知/不符 → rc=1",
    )
    ap.add_argument(
        "--require-clean", action="store_true", help="要求工作区干净（dirty=False；unknown 也拒绝）"
    )
    ap.add_argument(
        "--duel", action="store_true", help="同时打印 duel 语义版本 + 变更日志（S5.454）"
    )
    args = ap.parse_args(argv)
    doc = sim_version()
    if args.duel:
        doc = dict(doc)
        doc["duel_version"] = duel_version()
        doc["duel_changelog"] = [dict(e) for e in DUEL_CHANGELOG]
    problems = check_stamp(expect_commit=args.expect, require_clean=bool(args.require_clean))
    notes: list[str] = []
    if args.expect_version:
        vprobs, vnotes = check_version(args.expect_version)
        problems += vprobs
        notes += vnotes
    print(json.dumps(doc, ensure_ascii=False))
    for n in notes:
        print("[sim-version] NOTE %s" % n, file=sys.stderr)
    for p in problems:
        print("[sim-version] FAIL %s" % p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
