# -*- coding: utf-8 -*-
"""layout.class_table —— 评分表类键表（合并边）装载与精确查询（S5.579）。

定位（用户 2026-10-05 裁决：先合并严格等价的；S5.568 方案 A 键形态映射）：

零成本合并把一个 (src, kind, gate) 组内的全部**精确键**（实测 (src,dst,kind)
行）替换为**一个类键**（含计数边际），键值 = 组内每计数边际（WR 单位）。
类键表 `edges_class.jsonl` 是**独立于 φ 精确表**的文件；查询链（S5.568 §3.4
迁移路径 2）：

    `gen_v1.phi_lookup`：精确键 → 类键 → 未命中（登记 `unmeasured` 原因）

## 行 schema（`bpb.score_table.class_keys.v1`）

::

    {
      "schema": "bpb.score_table.class_keys.v1",
      "op_id": "s5579/zc/0058",           # 合并操作 id（= 可审计的族 id）
      "src_gid": 58, "src_name": "Holy Armor", "kind": "primary",
      "gate_id": "type:Holy",              # 子门 id（同一 op 内唯一）
      "gate_label": "type:Holy",
      "gate_features": ["type"],           # 普查粗门特征（参照）
      "gate_expr": "return item.hasType(Type.Holy)",     # 机制门（真值表）
      "gate_evidence": "Items/HolyArmor.gd:6",           # 机制锚（vanilla）
      "members": [51, 53, ...],            # 门真集（显式；查询=成员判定）
      "members_unknown": [505, 506],       # 三值 U 成员（不覆盖；登记）
      "n_members": 53,
      "value": 0.00946,                    # 类键值 = 每计数边际（WR）
      "se": 0.0012,                       # 类键值标准误（S5.601：成员 se 的
                                           # IVW 合成 1/√Σ(1/se²)；seq 0 = 成员
                                           # 全 se=0（退化，`value_agg.rule`
                                           # = mean(se=0)）——消费出口显著性收缩用
      "value_agg": {"rule": "inverse_variance_mean", "n_measured": 37,
                    "mean": ..., "median": ..., "sd": ..., "var_over_noise": ...},
      "count": {"form": "count_only"|"count_linear"|"none",
                "base": 0.0, "k_effect": 2.0, "unit": "regen",
                "base_to": "point"|null, "conditional_on_count": true,
                "anchor_sim": "sim/families.py:200", "anchor_vanilla": "..."},
      "merged_keys": [[58, 51, "primary"], ...],   # 被替换的精确键（⊆ members）
      "tier": "zero_cost",
      "op_evidence": "..."                 # 合并依据（判据 G/C/R/N/A/T/P/S）
    }

## 校验（硬报错，不静默）

* schema/必填字段缺失、kind 未登记、结构类 kind（有结构字段）→ 错；
* `members` 空/重复/非法 gid、`value` 非有限数、`se` 缺失/非有限/负 → 错
  （S5.601：`se` 为必填——消费出口显著性收缩需要每行标准误，缺失不静默）；
* `merged_keys` 必须 ⊆ `members`（并逐键校验 src/kind 一致）→ 否则错；
* `count.form` 与 base 的一致性 = **用户 10-05 计数口径**：
  `count_only` 必须 `base == 0`；`count_linear` 必须 `base != 0` 且
  `base_to == "point"`；`none` 不得带 base/k → 违反即错（口径入表即校验）；
* 同 (src,kind) 的类键成员集**两两不相交**（batch 1 口径；重叠 = additive
  多命中，属后续复杂合并能力 → 显式拒绝，不静默择首）；
* 精确键重复行/类键重复 (src,kind,gate_id) → 错。

## 查询

`ClassTable.lookup(src, dst, kind)` → `(value|None, info)`；info =
{matched: "class"|None, op_id, gate_id, reason}。dst 不在任何成员集 →
未命中（调用方登记 unmeasured）。
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

SCHEMA = "bpb.score_table.class_keys.v1"
COUNT_FORMS = ("count_only", "count_linear", "none")


class ClassTableError(ValueError):
    """类键表输入/数据面错误（硬报错，不静默回落）。"""


def _read_rows(path: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ClassTableError("类键表 %s:%d JSON 解析失败：%s"
                                      % (path, ln, exc)) from None
            if "_meta" in d:
                continue
            out.append(d)
    return out


@dataclass(frozen=True)
class ClassKey:
    """一个类键行（不可变）。`members` 为门真集（显式物化）。"""

    op_id: str
    src_gid: int
    src_name: str
    kind: str
    gate_id: str
    gate_label: str
    gate_features: tuple[str, ...]
    gate_expr: str
    gate_evidence: str
    members: tuple[int, ...]
    members_unknown: tuple[int, ...]
    value: float
    #: 类键值标准误（S5.601；成员 se 的 IVW 合成；成员全 se=0 → 0.0）
    se: float
    value_agg: Mapping[str, Any]
    count: Mapping[str, Any]
    merged_keys: tuple[tuple[int, int, str], ...]
    tier: str
    op_evidence: str
    #: 成员集索引（装载期一次构建；查询热路径）
    member_set: frozenset[int] = field(default_factory=frozenset,
                                       repr=False, compare=False)

    @property
    def n_members(self) -> int:
        return len(self.members)

    def covers(self, dst_gid: int) -> bool:
        return int(dst_gid) in self.member_set

    def gid_key(self) -> tuple[int, str, str]:
        return (self.src_gid, self.kind, self.gate_id)

    def as_dict(self) -> dict[str, Any]:
        d = {
            "op_id": self.op_id, "src_gid": self.src_gid,
            "src_name": self.src_name, "kind": self.kind,
            "gate_id": self.gate_id, "gate_label": self.gate_label,
            "gate_features": list(self.gate_features),
            "gate_expr": self.gate_expr, "gate_evidence": self.gate_evidence,
            "members": list(self.members),
            "members_unknown": list(self.members_unknown),
            "n_members": self.n_members, "value": self.value,
            "se": self.se,
            "value_agg": dict(self.value_agg), "count": dict(self.count),
            "merged_keys": [list(k) for k in self.merged_keys],
            "tier": self.tier, "op_evidence": self.op_evidence,
        }
        return d


class ClassTable:
    """类键表（装载后只读；按 (src,kind) 索引 → 行列表）。"""

    def __init__(self, rows: Sequence[ClassKey], *, path: str = ""):
        self.rows: tuple[ClassKey, ...] = tuple(rows)
        self.path = str(path)
        by: dict[tuple[int, str], list[ClassKey]] = {}
        for r in self.rows:
            by.setdefault((r.src_gid, r.kind), []).append(r)
        self.by_src_kind: dict[tuple[int, str], tuple[ClassKey, ...]] = {
            k: tuple(v) for k, v in by.items()}

    def __len__(self) -> int:
        return len(self.rows)

    def lookup(self, src_gid: int, dst_gid: int, kind: str
               ) -> tuple[float | None, dict[str, Any]]:
        """类键查询：唯一命中的 (src,kind) 行 → (value, {matched:"class",…})。

        同 (src,kind) 成员集已在装载期校验互斥；命中即唯一。
        """
        rows = self.by_src_kind.get((int(src_gid), str(kind)))
        if not rows:
            return None, {"matched": None, "reason": "class_table_miss"}
        dst = int(dst_gid)
        for r in rows:
            if r.covers(dst):
                return float(r.value), {
                    "matched": "class", "op_id": r.op_id,
                    "gate_id": r.gate_id, "value": float(r.value),
                    "count": dict(r.count)}
        return None, {"matched": None, "reason": "class_miss"}


def _as_int_list(raw: Any, *, what: str, row_ctx: str) -> list[int]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ClassTableError("类键行 %s：%s 须为非空列表（实际 %r）"
                              % (row_ctx, what, raw))
    out: list[int] = []
    for x in raw:
        if isinstance(x, bool) or not isinstance(x, int):
            raise ClassTableError("类键行 %s：%s 含非整数项 %r"
                                  % (row_ctx, what, x))
        out.append(int(x))
    if len(set(out)) != len(out):
        raise ClassTableError("类键行 %s：%s 有重复项" % (row_ctx, what))
    return out


def _validate_count(count: Any, *, row_ctx: str) -> None:
    """用户 10-05 计数口径校验（入表即验；违反 = 硬错）。

    `count.components` = 效果分解列表（每条 {call, base, k, unit}；多效果=多条）：
    * form=`none`：无计数效果（components 须为空）；
    * form=`count_only`：全部 base==0（纯计数；k 入边）；
    * form=`count_linear`：至少一条 base!=0（计数 0 有初始值）且
      `base_to=='point'`（base 入点效果；k 入边）。
    """
    if not isinstance(count, dict):
        raise ClassTableError("类键行 %s：缺 count 模型（dict）" % row_ctx)
    form = count.get("form")
    if form not in COUNT_FORMS:
        raise ClassTableError("类键行 %s：count.form=%r 非法（合法 %s）"
                              % (row_ctx, form, COUNT_FORMS))
    comps = count.get("components")
    if comps is None:
        comps = []
    if not isinstance(comps, (list, tuple)):
        raise ClassTableError("类键行 %s：count.components 须为列表" % row_ctx)
    bases: list[float] = []
    for i, c in enumerate(comps):
        if not isinstance(c, dict):
            raise ClassTableError("类键行 %s：components[%d] 须为对象"
                                  % (row_ctx, i))
        for f in ("call", "base", "k", "unit"):
            if f not in c:
                raise ClassTableError("类键行 %s：components[%d] 缺 %s"
                                      % (row_ctx, i, f))
        base, k = c["base"], c["k"]
        for nm, v in (("base", base), ("k", k)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(float(v)):
                raise ClassTableError("类键行 %s：components[%d].%s 非有限数"
                                      "（%r）" % (row_ctx, i, nm, v))
        if not str(c["unit"]).strip():
            raise ClassTableError("类键行 %s：components[%d].unit 为空"
                                  % (row_ctx, i))
        bases.append(float(base))
    if form == "none":
        if comps:
            raise ClassTableError("类键行 %s：count.form=none 不得带 components"
                                  "（不静默）" % row_ctx)
        return
    if not comps:
        raise ClassTableError("类键行 %s：count.form=%s 缺 components"
                              % (row_ctx, form))
    if form == "count_only" and any(b != 0.0 for b in bases):
        raise ClassTableError(
            "类键行 %s：count_only 要求全部 base==0（计数 0 无初始值）——实际 %r"
            "（用户 10-05 口径：base≠0 应为 count_linear + base 入点效果）"
            % (row_ctx, bases))
    if form == "count_linear":
        if not any(b != 0.0 for b in bases):
            raise ClassTableError(
                "类键行 %s：count_linear 要求至少一条 base!=0（计数 0 有初始值）"
                "——实际全 0（应为 count_only）" % row_ctx)
        if count.get("base_to") != "point":
            raise ClassTableError(
                "类键行 %s：count_linear 的 base 必须入点效果"
                "（base_to='point'，用户 10-05 口径）——实际 %r"
                % (row_ctx, count.get("base_to")))


def parse_row(row: Mapping[str, Any], *, struct_fields: Mapping[str, Any],
              row_ctx: str) -> ClassKey:
    """单行校验 → ClassKey（硬报错，不静默）。"""
    if row.get("schema") not in (None, SCHEMA):
        raise ClassTableError("类键行 %s：schema=%r 不符（期望 %s）"
                              % (row_ctx, row.get("schema"), SCHEMA))
    for f in ("op_id", "src_gid", "kind", "gate_id", "value", "se",
              "count", "merged_keys"):
        if f not in row:
            raise ClassTableError("类键行 %s：缺字段 %r（不静默）"
                                  % (row_ctx, f))
    kind = str(row["kind"])
    if kind not in struct_fields:
        raise ClassTableError("类键行 %s：未知 kind=%r（结构 key schema "
                              "未登记）" % (row_ctx, kind))
    if struct_fields[kind]:
        raise ClassTableError(
            "类键行 %s：kind=%s 含结构字段 %s——类键不适用于结构类"
            "（结构档必须精确键）" % (row_ctx, kind, struct_fields[kind]))
    src = row["src_gid"]
    if isinstance(src, bool) or not isinstance(src, int) or int(src) <= 0:
        raise ClassTableError("类键行 %s：src_gid 非法（%r）" % (row_ctx, src))
    value = row["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(float(value)):
        raise ClassTableError("类键行 %s：value 非有限数（%r）"
                              % (row_ctx, value))
    se = row["se"]
    if isinstance(se, bool) or not isinstance(se, (int, float)) \
            or not math.isfinite(float(se)) or float(se) < 0.0:
        raise ClassTableError(
            "类键行 %s：se 非法（须为有限非负数；实际 %r）——S5.601 起 se 为"
            "必填（成员 se 的 IVW 合成；缺失不静默）" % (row_ctx, se))
    _validate_count(row["count"], row_ctx=row_ctx)
    members = _as_int_list(row.get("members"), what="members",
                           row_ctx=row_ctx)
    unknown = row.get("members_unknown") or []
    if unknown:
        unknown = _as_int_list(unknown, what="members_unknown",
                               row_ctx=row_ctx)
    merged = row["merged_keys"]
    if not isinstance(merged, (list, tuple)) or not merged:
        raise ClassTableError("类键行 %s：merged_keys 须为非空列表" % row_ctx)
    mset = set(members)
    out_keys: list[tuple[int, int, str]] = []
    for k in merged:
        if not isinstance(k, (list, tuple)) or len(k) != 3:
            raise ClassTableError("类键行 %s：merged_keys 项须为 "
                                  "[src,dst,kind]（实际 %r）" % (row_ctx, k))
        ks, kd, kk = int(k[0]), int(k[1]), str(k[2])
        if ks != int(src) or kk != kind:
            raise ClassTableError("类键行 %s：merged_key %r 与行 (src=%s,"
                                  "kind=%s) 不一致" % (row_ctx, k, src, kind))
        if kd not in mset:
            raise ClassTableError(
                "类键行 %s：merged_key dst=%d 不在 members（门真集）内——"
                "合并覆盖不完整（不静默；应改行或剔除该键）"
                % (row_ctx, kd))
        out_keys.append((ks, kd, kk))
    if len(set(out_keys)) != len(out_keys):
        raise ClassTableError("类键行 %s：merged_keys 有重复项" % row_ctx)
    va = row.get("value_agg")
    if not isinstance(va, dict) or "rule" not in va:
        raise ClassTableError("类键行 %s：缺 value_agg.rule（聚合规则须留档）"
                              % row_ctx)
    gid = str(row.get("gate_id") or "")
    if not gid:
        raise ClassTableError("类键行 %s：缺 gate_id" % row_ctx)
    return ClassKey(
        op_id=str(row["op_id"]), src_gid=int(src),
        src_name=str(row.get("src_name") or ""), kind=kind, gate_id=gid,
        gate_label=str(row.get("gate_label") or gid),
        gate_features=tuple(str(x) for x in (row.get("gate_features") or ())),
        gate_expr=str(row.get("gate_expr") or ""),
        gate_evidence=str(row.get("gate_evidence") or ""),
        members=tuple(members), members_unknown=tuple(unknown),
        value=float(value), se=float(se), value_agg=dict(va),
        count=dict(row["count"]),
        merged_keys=tuple(out_keys), tier=str(row.get("tier") or ""),
        op_evidence=str(row.get("op_evidence") or ""),
        member_set=frozenset(members))


def load_class_keys(path: str | None, *,
                    struct_fields: Mapping[str, Any] | None = None
                    ) -> ClassTable | None:
    """类键表装载 + 全表校验（重复/重叠/口径）→ ClassTable | None。

    `path` None → None（调用方按"无类键"处理）；显式给定路径 → 文件必须
    存在（缺失=硬错，不静默回落）；0 行文件 = 合法空表（sham/无操作场景）。
    """
    if path is None:
        return None
    if not os.path.exists(path):
        raise ClassTableError("类键表不存在：%s（显式给定路径即须有效，"
                              "不静默回落）" % path)
    if struct_fields is None:
        from sim.edge_lab import STRUCT_FIELDS
        struct_fields = STRUCT_FIELDS
    rows_raw = _read_rows(path)
    rows: list[ClassKey] = []
    seen_gate: set[tuple[int, str, str]] = set()
    owner: dict[tuple[int, str], dict[int, str]] = {}
    for i, r in enumerate(rows_raw):
        ctx = "%s#%d" % (path, i + 1)
        ck = parse_row(r, struct_fields=struct_fields, row_ctx=ctx)
        gk = ck.gid_key()
        if gk in seen_gate:
            raise ClassTableError("类键重复 (src=%d,kind=%s,gate_id=%s)"
                                  % gk)
        seen_gate.add(gk)
        own = owner.setdefault((ck.src_gid, ck.kind), {})
        for m in ck.members:
            prev = own.get(m)
            if prev is not None:
                raise ClassTableError(
                    "类键成员集重叠：src=%d kind=%s dst=%d 同时属于 %s 与 %s"
                    "——batch 1 口径要求互斥（重叠=additive 多命中，属后续"
                    "复杂合并能力，显式拒绝）"
                    % (ck.src_gid, ck.kind, m, prev, ck.gate_id))
            own[m] = ck.gate_id
        rows.append(ck)
    return ClassTable(rows, path=str(path))


def table_sha256(path: str) -> str:
    """类键表文件 sha256（manifest/版本卡用；单一哈希口径）。"""
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


__all__ = ["SCHEMA", "COUNT_FORMS", "ClassTableError", "ClassKey",
           "ClassTable", "parse_row", "load_class_keys", "table_sha256"]
