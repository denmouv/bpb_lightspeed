# -*- coding: utf-8 -*-
"""layout.instance_resolve — S5.324: 实例级解析（表快速路径 → 在线求值）。

语义（唯一语义源 = `layout/predicates.py` 引擎；表 = 引擎在**静态面**（无实例绑定）
的物化视图）：

  1. 表 T/F → 直答（实例不改变结论；谓词的摆放时已知项已含在静态面）
  2. 表 U 且 owner/target 双侧实例齐备 → **在线求值**（`_Inst` 绑定，Kleene 三值）
  3. 表 U 且实例不全 → 返回 None（= 表原值 U，不猜）
  4. 通道体缺失（引擎无谓词体）但表为 U → 硬报错（暴露，不静默回落）

缓存键 = (owner_uid, channel, target_uid, owner attrs 签名, target attrs 签名)——
实例属性在摆放时定型（U 分类表的「信息时刻」= placement），故键稳定可缓存；
属性被后续装配改写（如环 pd 前移）→ 签名变化 → 重新求值。

用法：
    res = InstanceResolver(load_truth_table(), evaluator)
    res.resolve(owner_gid, "primary", target_gid, owner=owner_ref, target=target_ref)
    # → True / False / None(U)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Iterable

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from instance_model import InstanceError, InstanceRef  # noqa: E402
from predicates import Tri, _Inst  # noqa: E402

CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary", "lightning")


def _as_inst(ref: InstanceRef | _Inst | None) -> _Inst | None:
    if ref is None:
        return None
    if isinstance(ref, InstanceRef):
        return ref.to_inst()
    return ref


def _uid(ref: InstanceRef | _Inst | None) -> str | None:
    return None if ref is None else getattr(ref, "uid", None)


def _sig(ref: InstanceRef | _Inst | None) -> Any:
    if ref is None:
        return None
    if isinstance(ref, InstanceRef):
        return ref.attr_sig()
    inst = ref
    return (tuple(sorted((str(k), repr(v)) for k, v in inst.attrs.items())),)


class InstanceResolver:
    """表快速路径 + 实例在线求值（缓存键含实例属性签名）。"""

    def __init__(self, table: Any, evaluator: Any, *, use_cache: bool = True) -> None:
        self.table = table
        self.ev = evaluator
        self.use_cache = use_cache
        self._cache: dict[tuple, bool | None] = {}
        self.stats: dict[str, int] = {
            "table_true": 0, "table_false": 0, "table_u_unbound": 0,
            "evaluated": 0, "resolved_true": 0, "resolved_false": 0,
            "residual_unknown": 0, "cache_hits": 0,
        }
        self.residual_reasons: dict[str, int] = {}

    # ------------------------------------------------------------ 表面
    def table_char(self, owner_gid: int, channel: str, target_gid: int) -> str:
        ch = self.table.char(owner_gid, channel, target_gid)
        if not ch:
            raise InstanceError(
                f"真值表无该对：owner={owner_gid} {channel} target={target_gid}")
        return ch

    # ------------------------------------------------------------ 求值
    def evaluate(self, owner_gid: int, channel: str, target_gid: int,
                 owner: InstanceRef | _Inst | None = None,
                 target: InstanceRef | _Inst | None = None) -> Tri:
        """强制实例级求值（跳过表；表 T/F 直答走 `resolve`）。"""
        body, why = self.ev.channel_body(owner_gid, channel)
        if body is None:
            raise InstanceError(
                f"通道体缺失（owner={owner_gid} {channel}）：{why}")
        return self.ev.is_affected(owner_gid, target_gid, body,
                                   owner_inst=_as_inst(owner),
                                   target_inst=_as_inst(target))

    def resolve(self, owner_gid: int, channel: str, target_gid: int, *,
                owner: InstanceRef | _Inst | None = None,
                target: InstanceRef | _Inst | None = None) -> bool | None:
        """表快速路径 → 实例在线求值 → （无绑定）None。"""
        ch = self.table_char(owner_gid, channel, target_gid)
        if ch == "T":
            self.stats["table_true"] += 1
            return True
        if ch == "F":
            self.stats["table_false"] += 1
            return False
        if owner is None or target is None:
            self.stats["table_u_unbound"] += 1
            return None
        key = (_uid(owner), owner_gid, channel, _uid(target), target_gid,
               _sig(owner), _sig(target))
        if self.use_cache and key in self._cache:
            self.stats["cache_hits"] += 1
            return self._cache[key]
        tri = self.evaluate(owner_gid, channel, target_gid, owner, target)
        self.stats["evaluated"] += 1
        if tri.value is None:
            self.stats["residual_unknown"] += 1
            for r in tri.reasons:
                self.residual_reasons[r] = self.residual_reasons.get(r, 0) + 1
            val: bool | None = None
        else:
            val = bool(tri.value)
            self.stats["resolved_true" if val else "resolved_false"] += 1
        if self.use_cache:
            self._cache[key] = val
        return val

    # ------------------------------------------------------------ 批面
    def resolve_targets(self, owner_gid: int, channel: str,
                        targets: Iterable[int], *,
                        ref_of: "Any" = None,
                        owner: InstanceRef | _Inst | None = None,
                        ) -> list[bool | None]:
        """通道内全目标解析（ref_of: gid → InstanceRef|_Inst|None 供目标侧绑定）。"""
        out: list[bool | None] = []
        for tg in targets:
            tgt = ref_of(tg) if ref_of is not None else None
            out.append(self.resolve(owner_gid, channel, tg, owner=owner, target=tgt))
        return out

    def describe(self) -> str:
        s = self.stats
        return (f"tableT={s['table_true']} tableF={s['table_false']} "
                f"U_unbound={s['table_u_unbound']} evaluated={s['evaluated']} "
                f"(T{s['resolved_true']}/F{s['resolved_false']}/U{s['residual_unknown']}) "
                f"cache_hits={s['cache_hits']}")


# ---------------------------------------------------------------- 单例
_DEFAULT: InstanceResolver | None = None


def default_resolver() -> InstanceResolver:
    """仓库默认装配的懒加载单例（S5.324 批 4：多消费面共用）。

    仅当确实需要实例求值（表 U 且双侧绑定）时由消费面调用；初始化成本
    （VanillaIndex 解析源码语料）一次性；无实例路径零开销。
    """
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = build_default_resolver()
    return _DEFAULT


# ---------------------------------------------------------------- 装配
def build_default_resolver(*, table: Any = None, evaluator: Any = None,
                           source: Path | None = None,
                           extracted: Path | None = None,
                           csv: Path | None = None) -> InstanceResolver:
    """仓库默认装配（真值表 + 引擎；源路径缺省按 `star_truth_table` 默认面）。"""
    import star_truth as st
    import star_truth_table as stt
    from predicates import FactsTable, PredicateEvaluator, SceneMap, VanillaIndex

    if table is None:
        table = st.load_truth_table()
    if evaluator is None:
        src = Path(source) if source is not None else stt.default_source()
        ext = Path(extracted) if extracted is not None else stt.default_extracted()
        csvp = Path(csv) if csv is not None else stt.default_csv()
        idx = VanillaIndex(src)
        master = stt.default_master()
        import json
        gids = {int(k) for k in json.loads(master.read_text(encoding="utf-8"))["items"]}
        facts = FactsTable(csvp, gids)
        evaluator = PredicateEvaluator(idx, facts, SceneMap(ext, idx))
    return InstanceResolver(table, evaluator)
