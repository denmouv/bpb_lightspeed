"""sim.obs_encode_rows —— 观测编码的 raw obs 取面与账本对账（S5.1151）。

单源面：盘面条目与布局行（`sim/lineup_std.board_entries_of`／`board_rows_of_obs`）、
已拥有物品对象条目序（`board_entry_order`）、条目实例键与 gid、镶嵌态宝石判据、
储物箱段截断记账、商店全局账本。
入口仍是 `sim/obs_encode.py::encode`；本模块只做「raw obs → 可用于编码的记录」。
"""

from __future__ import annotations

from typing import Any, Mapping

from .obs_encode_schema import ObsEncodeError


# ======================================================================
# raw obs 取面（与三段面对象表同序）
# ======================================================================
def board_entries(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """盘面条目（只盘面、不含储物箱），序 = `instance_id` 升序。

    单源 `lineup_std.board_entries_of`；对象表用 `lineup_std.board_entry_order`
    （盘面与储物箱合并成一段，同为获得序）。
    """
    from . import lineup_std as LS

    return list(LS.board_entries_of(raw))


def owned_entries(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """已拥有物品条目（盘面与储物箱合并成一段），序 = 单源 `board_entry_order`。"""
    from . import lineup_std as LS

    return list(LS.board_entry_order(raw))


def entry_gid(entry: Mapping[str, Any]) -> int:
    """条目 gid（descriptor 直读；缺失/非数值 → -1，不猜 name）。"""
    d = entry.get("descriptor", -1)
    if d is None or d == "":
        return -1
    try:
        return int(d)
    except (TypeError, ValueError):
        return -1


def rec_key(entry: Mapping[str, Any]) -> str:
    """盘面条目的稳定实例键（L2 图实例身份 = `instance_id`）。"""
    iid = int(entry.get("instance_id", 0) or 0)
    if iid <= 0:
        raise ObsEncodeError(
            "盘面条目缺 instance_id（name=%r）——L2 实例身份不可定" % (str(entry.get("name") or ""),)
        )
    return "i%d" % iid


def board_rows(raw: Mapping[str, Any]) -> list[tuple[int, int, int, int]]:
    """raw obs 盘面 → 布局行集 `[(gid, x, y, rot), ...]`（序 = 对象表盘面段）。

    折算单源 = `sim.lineup_std.board_rows_of_obs`：已镶入宿主的宝石条目取宿主锚点位姿
    （`rot = 0`），其余条目直读 `(x, y, rot)`。与条目 1:1 对齐。
    """
    from . import lineup_std as LS

    try:
        return LS.board_rows_of_obs(raw)
    except LS.LineupStdError as exc:
        raise ObsEncodeError(str(exc)) from exc


def _row_is_socketed_gem(entry: Mapping[str, Any]) -> bool:
    """该条目是否是已镶入宿主的宝石（身份在 sockets 段，不占布局行）。"""
    from . import lineup_std as LS

    return bool(LS.socketed_of(entry))


# ======================================================================
# 储物箱截断记账
# ======================================================================
STORAGE_TRUNCATED: dict[str, int] = {"events": 0, "items": 0}


def storage_truncation_stats(*, reset: bool = False) -> dict[str, int]:
    """储物箱截断读数（可查询／可清零）。"""
    out = dict(STORAGE_TRUNCATED)
    if reset:
        STORAGE_TRUNCATED["events"] = 0
        STORAGE_TRUNCATED["items"] = 0
    return out


def _storage_accounting(raw: Mapping[str, Any]) -> dict[str, int]:
    """raw obs 的储物箱段记账（真值条数 - 段长度 = 截断缺口）。"""
    exported = len(raw.get("storage") or [])
    meta = raw.get("meta") or {}
    total = meta.get("storage_total")
    if total is None:
        raise ObsEncodeError(
            "raw obs 缺 meta.storage_total——储物箱段长度无法与真值条数对账（截断必须记账）"
        )
    total_i = int(total)
    gap = max(0, total_i - exported)
    if gap:
        STORAGE_TRUNCATED["events"] += 1
        STORAGE_TRUNCATED["items"] += gap
    return {"storage_total": total_i, "storage_exported": exported, "storage_truncated": gap}


# ======================================================================
# 全局账本
# ======================================================================
def _ledger_of(raw: Mapping[str, Any]) -> dict[str, Any]:
    """全局账本（商店随机源状态；`meta.shop_ledger` 由 `sim/obs.py` 导出）。

    面＝观测面 v8 G17：原始四项（`bag_pity`／`sale_acc`／`unique_acc`／记忆游标）＋
    派生两项（`bag_pity_left`／`next_sale_chance`）；缺任一 ⇒ 拒绝（不补零）。
    """
    meta = raw.get("meta") or {}
    ledger = meta.get("shop_ledger")
    if not isinstance(ledger, Mapping):
        raise ObsEncodeError(
            "raw obs 缺 meta.shop_ledger（bagPityCounter／saleAcc／uniqueAcc／记忆游标）"
            "——编码要求全账本入状态（`825/端到端训练计划.md §九`）"
        )
    encountered = ledger.get("memory_encountered") or {}
    if not isinstance(encountered, Mapping):
        raise ObsEncodeError("meta.shop_ledger.memory_encountered 须为映射")
    missing = [key for key in ("bag_pity_left", "next_sale_chance") if key not in ledger]
    if missing:
        raise ObsEncodeError(
            "meta.shop_ledger 缺派生键 %s——观测面 v8 G17 要求原始四项与派生两项同源导出"
            % (missing,)
        )
    return {
        "bag_pity": int(ledger.get("bag_pity", 0) or 0),
        "sale_acc": float(ledger.get("sale_acc", 0.0) or 0.0),
        "unique_acc": float(ledger.get("unique_acc", 0.0) or 0.0),
        "rolls_this_run": int(ledger.get("rolls_this_run", 0) or 0),
        "memory_n": len(encountered),
        "memory_encountered": {str(k): int(v) for k, v in sorted(encountered.items())},
        "bag_pity_left": int(ledger["bag_pity_left"]),
        "next_sale_chance": float(ledger["next_sale_chance"]),
    }


# ======================================================================
# 物品表索引（gid → 标识符／类型词）
# ======================================================================
_NAME_BY_GID: dict[int, str] = {}
_TYPES_CACHE: dict[int, tuple] = {}


def _identifier_of(gid: int) -> str:
    got = _NAME_BY_GID.get(int(gid))
    if got is None:
        from layout.item_data_csv import row_by_id

        row = row_by_id(int(gid))
        got = str(row["name"]) if row is not None else ""
        _NAME_BY_GID[int(gid)] = got
    return got


def _types_of_gid(gid: int) -> tuple:
    got = _TYPES_CACHE.get(int(gid))
    if got is None:
        from .crafting import types_of

        got = types_of(_identifier_of(gid))
        _TYPES_CACHE[int(gid)] = got
    return got


def _touches_card(rec: "_Rec | None") -> bool:
    if rec is None:
        return True
    return "Card" in _types_of_gid(rec.gid)
