"""sim.duel_table —— M5 对账数据面：per-fight 行表 schema + 布局对表 + legacy 读入（S5.151）。

工具链数据接口（sim/duel_batch.py 产 sim 行、游戏侧产物产 real 行、
sim/reconcile.py 消费两侧行表）：

- 每场对局 = 一行（canonical per-fight 行，schema **m5.duel_fight.v1**，
  键序冻结：schema/pair_id/side/fight_no/winner/p_n/o_n/p_reg/o_reg/
  duration/n_events/source）：
  - side：'sim'（同布局对 × seed，fight_no=seed）| 'real'（真游戏场，
    fight_no=局号 1..K）；
  - winner：0 = p 布局侧胜、1 = o 布局侧胜（与 m4.battle_outcome.v1
    winner 同语义——player=p；真表 result W/L 换算同向）；
  - p_n/o_n：p/o 布局条目数（数据层 len(rows)，宽容读入剔除的行在
    problems/meta 单独立账，不并入 p_n——层口径两侧同源可比）；
  - p_reg/o_reg：sim 侧=families REGISTRY 命中数（assemble meta
    n_registered）；real 侧无对应物=None（宽容消费）；
  - duration：秒（sim=引擎时轴；real=游戏墙钟或 None）；n_events：sim
    事件数；real 侧=None。
- 布局对表（同一对布局双方在 K 场复用）json 文件 schema
  **m5.layout_pairs.v1**：{"schema", "pairs": {pair_id: {"p": [[gid,x,y,
  rot],...], "o": [...], "meta": {...}}}}——真游戏结果表与 sim 批跑共用
  同一对布局源，pair_id 为两侧行表的关联键。
- legacy 读入：s553_s557_scored.jsonl（S5.57 互搏 216 场）→ canonical
  real 行（宽容：o 侧布局不在 legacy 表内——缺失问题记录；可作真表
  玩家侧统计的历史对照，无法作 sim 复刻的 real 侧——part2 重 dump 前
  reconcile 须跳过无布局对的行，见 accounting.missing_layout_real_rows）。

宽容纪律与 sim 包一致：行/格式/字段问题收集 problems，strict=True 首
问题抛 ValueError。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# schema 键冻结（读写共用；漂移即红）
FROZEN_KEYS: tuple[str, ...] = (
    "schema", "pair_id", "side", "fight_no", "winner",
    "p_n", "o_n", "p_reg", "o_reg", "duration", "n_events", "source",
)
SCHEMA = "m5.duel_fight.v1"
LAYOUT_SCHEMA = "m5.layout_pairs.v1"


def make_row(*, pair_id: str, side: str, fight_no: int, winner: int,
             p_n: int, o_n: int, p_reg: int | None = None,
             o_reg: int | None = None, duration: float | None = None,
             n_events: int | None = None,
             source: str = "sim") -> dict[str, Any]:
    """构造 canonical per-fight 行（FROZEN_KEYS 键序）。"""
    return {
        "schema": SCHEMA,
        "pair_id": str(pair_id),
        "side": str(side),
        "fight_no": int(fight_no),
        "winner": int(winner),
        "p_n": int(p_n),
        "o_n": int(o_n),
        "p_reg": None if p_reg is None else int(p_reg),
        "o_reg": None if o_reg is None else int(o_reg),
        "duration": None if duration is None else float(duration),
        "n_events": None if n_events is None else int(n_events),
        "source": str(source),
    }


def validate_row(row: dict[str, Any]) -> tuple[bool, str]:
    """canonical 行校验 → (ok, problem)。宽容读入与写前防御共用。"""
    if row.get("schema") != SCHEMA:
        return False, f"schema 非 {SCHEMA}: {row.get('schema')!r}"
    if row.get("side") not in ("sim", "real"):
        return False, f"side 非法: {row.get('side')!r}"
    if row.get("winner") not in (0, 1):
        return False, f"winner 非法: {row.get('winner')!r}"
    if not isinstance(row.get("pair_id"), str) or not row["pair_id"]:
        return False, f"pair_id 缺/非法: {row.get('pair_id')!r}"
    for key in ("fight_no", "p_n", "o_n"):
        v = row.get(key)
        if not isinstance(v, int):
            return False, f"{key} 缺/非法: {v!r}"
    return True, ""


def write_rows(path: str | Path, rows: list[dict[str, Any]]) -> int:
    """canonical 行表 → jsonl（每行一 json，FROZEN_KEYS 序）。写前防御
    校验：非法行 raise ValueError（宽容读入的 problem 不落表）。"""
    out: list[str] = []
    for row in rows:
        ok, problem = validate_row(row)
        if not ok:
            raise ValueError(f"write_rows 拒绝非法行: {problem} row={row}")
        ordered = {k: row.get(k) for k in FROZEN_KEYS}
        out.append(json.dumps(ordered, ensure_ascii=False))
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(out)


def read_rows(path: str | Path, *,
              strict: bool = False) -> tuple[list[dict[str, Any]],
                                             list[str]]:
    """canonical jsonl → (rows, problems)。宽容：坏行记 problem 跳过。
    strict=True：首个 problem raise ValueError（problem 文本入异常）。"""
    rows: list[dict[str, Any]] = []
    problems: list[str] = []

    def reject(msg: str) -> None:
        if strict:
            raise ValueError(msg)
        problems.append(msg)

    for i, line in enumerate(Path(path).read_text(encoding="utf-8",
                                                  errors="replace")
                             .splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            reject(f"line {i}: JSON 解析失败: {exc.msg}")
            continue
        if not isinstance(row, dict):
            reject(f"line {i}: 非 dict 行: {type(row).__name__}")
            continue
        ok, problem = validate_row(row)
        if not ok:
            reject(f"line {i}: {problem}")
            continue
        rows.append(row)
    return rows, problems


# ---------------------------------------------------------------------------
# 布局对表（m5.layout_pairs.v1）
# ---------------------------------------------------------------------------

def _validate_layout_rows(layout: Any) -> str | None:
    if not isinstance(layout, list):
        return "布局非 list"
    for j, item in enumerate(layout):
        if (not isinstance(item, (list, tuple)) or len(item) != 4
                or any(not isinstance(v, int) for v in item)):
            return f"第 {j} 行非 [gid,x,y,rot] 整数四元组: {item!r}"
    return None


def read_layout_pairs(
    path: str | Path, *, strict: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """布局对表 json → (pairs, problems)。pairs[pair_id] =
    {"p": rows, "o": rows, "meta": dict}。宽容读入（缺字段/坏行记
    problem 跳过该对）。"""
    pairs: dict[str, dict[str, Any]] = {}
    problems: list[str] = []

    def reject(msg: str) -> None:
        if strict:
            raise ValueError(msg)
        problems.append(msg)

    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"布局对表读取失败: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != LAYOUT_SCHEMA:
        raise ValueError(f"布局对表 schema 非 {LAYOUT_SCHEMA}: {path}")
    raw_pairs = doc.get("pairs")
    if not isinstance(raw_pairs, dict) or not raw_pairs:
        raise ValueError(f"布局对表无 pairs: {path}")
    for pair_id, entry in raw_pairs.items():
        if not isinstance(entry, dict):
            reject(f"pair {pair_id}: 条目非 dict")
            continue
        p_rows = entry.get("p")
        o_rows = entry.get("o")
        if _validate_layout_rows(p_rows) or _validate_layout_rows(o_rows):
            reject(f"pair {pair_id}: "
                   f"{_validate_layout_rows(p_rows) or _validate_layout_rows(o_rows)}")
            continue
        pairs[str(pair_id)] = {
            "p": [list(r) for r in p_rows],
            "o": [list(r) for r in o_rows],
            "meta": dict(entry.get("meta") or {}),
        }
    return pairs, problems


def write_layout_pairs(path: str | Path,
                       pairs: dict[str, dict[str, Any]],
                       *, note: str = "") -> int:
    """pairs → m5.layout_pairs.v1 json（写前防御校验）。"""
    doc: dict[str, Any] = {"schema": LAYOUT_SCHEMA, "pairs": {}}
    if note:
        doc["note"] = note
    for pair_id, entry in pairs.items():
        for side in ("p", "o"):
            problem = _validate_layout_rows(entry.get(side))
            if problem:
                raise ValueError(f"write_layout_pairs pair={pair_id}: {problem}")
        doc["pairs"][str(pair_id)] = {
            "p": [list(r) for r in entry["p"]],
            "o": [list(r) for r in entry["o"]],
            "meta": dict(entry.get("meta") or {}),
        }
    Path(path).write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                          encoding="utf-8")
    return len(doc["pairs"])


# ---------------------------------------------------------------------------
# legacy 真表读入（s553_s557_scored.jsonl，S5.57）
# ---------------------------------------------------------------------------

def read_legacy_s557(path: str | Path, *,
                     strict: bool = False) -> tuple[list[dict[str, Any]],
                                                    list[str]]:
    """S5.57 legacy jsonl → canonical real 行（宽容）。

    字段映射：result W/L→winner（0/1）；p_n=n_items 列（缺省
    len(player_items)）；o_n=o_n 列；pair_id="legacy:{pidx}~{oidx}"；
    duration=dur_ms/1000；fight_no=1（legacy 每对仅 1 场真局）；
    source="s553_s557_scored"。

    注：legacy 表无 o 侧布局（数据源问题见 825/历史-设计/sim-spec-legacy-20260908.md
    §8.3）——行本身
    可用作真表玩家侧统计（part3 历史对照），不能作 sim 复刻 real 侧。
    """
    rows: list[dict[str, Any]] = []
    problems: list[str] = []

    def reject(msg: str) -> None:
        if strict:
            raise ValueError(msg)
        problems.append(msg)

    for i, line in enumerate(Path(path).read_text(encoding="utf-8",
                                                  errors="replace")
                             .splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            reject(f"line {i}: JSON 解析失败: {exc.msg}")
            continue
        if not isinstance(raw, dict):
            reject(f"line {i}: 非 dict 行")
            continue
        pidx, oidx = raw.get("pidx"), raw.get("oidx")
        result = raw.get("result")
        if not isinstance(pidx, int) or not isinstance(oidx, int):
            reject(f"line {i}: pidx/oidx 缺失或非 int")
            continue
        if result not in ("W", "L"):
            reject(f"line {i}: result 非法: {result!r}")
            continue
        p_items = raw.get("player_items")
        p_n = raw.get("n_items")
        if not isinstance(p_n, int):
            p_n = len(p_items) if isinstance(p_items, list) else None
        if not isinstance(p_n, int):
            reject(f"line {i}: p 侧物品数不可得")
            continue
        o_n = raw.get("o_n")
        if isinstance(o_n, str):
            try:
                o_n = int(o_n)
            except ValueError:
                o_n = None
        if not isinstance(o_n, int):
            o_n = None  # legacy o_n 列不可信/缺失时宽容置 None
        dur_ms = raw.get("dur_ms")
        duration: float | None = None
        if isinstance(dur_ms, (int, float)) or (
                isinstance(dur_ms, str) and dur_ms.strip().lstrip("-")
                .isdigit()):
            duration = float(dur_ms) / 1000.0
        rows.append(make_row(
            pair_id=f"legacy:{pidx}~{oidx}", side="real", fight_no=1,
            winner=0 if result == "W" else 1,
            p_n=p_n, o_n=o_n if o_n is not None else -1,
            duration=duration, source="s553_s557_scored",
        ))
        if o_n is None or o_n < 0:
            reject(f"line {i}: pair legacy:{pidx}~{oidx} o_n 缺失"
               "（legacy 表无 o 布局，o_n=-1 占位）")
    return rows, problems
