# -*- coding: utf-8 -*-
"""S5.347：排行榜 run 语料紧凑编解码（compact codec，无外部依赖）。

背景（实测，见报告 S5.347 §一）：语料 run 的 JSON 表示 ~14.3 KB/run，其中
`rounds` 占 ~96%——每轮把**全部物品**写成带键对象 `{"gid","x","y","f"}`。
实测：逐轮物品有 ~64% 与上一轮完全相同（平均每轮只有 ~9 件新增/移动）。

本模块提供两档**无损**编码（encode → decode 逐字段全等，含逐轮全量还原）：

  * `FORMAT_BIN`（默认）——二进制 varint + **轮间 delta**：每轮物品列表按
    「引用上一轮同值物品（varint 索引） / 新物品全量」逐条编码；字符串/数值
    用 varint/定长浮点；每 run 一条自描述 field-id 流（未识别字段进 extras
    尾块，保证不丢信息）。分片（shard）可 gzip。
  * `FORMAT_JSON`——数组式 compact JSON（行=位置数组 + 字段掩码；物品=[gid,
    x,y,f,(g),(pd)] 数组）。人类可读，供对拍/调试。

字段口径（canonical，与语料 schema 一致）：
  rating / class / entry_version / results / rounds[{health,stamina,items[...]}]
  / player_id / run_id / encoded_name / timestamp_ms / score_seq / problems /
  meta_ok / pool / main_pool / source / sources[] / snapshots[] / corpus_key /
  corpus_key_kind / player_name / name_decoded / values[] / unknown_gids[]；
  未知字段（上游新增）→ extras 尾块 JSON 原样保留（encode 不静默丢字段）。

线格式（BIN，v1；S5.515 起 shard = **帧容器**）：
  frame := MAGIC(8B "BPBCRP01") | version(1B) | fmt(1B 'B'|'J') | varint n_rows
           | record*
  shard := frame*        # 单帧 = 旧格式（旧文件直接可读）；追加写入 = 尾加帧
                         # （gzip 时每帧独立一个 gzip member，拼接仍整体可解压）
  record := (varint field_id, payload)* varint 0 | varint extras_len | extras
  rounds := varint n_rounds | round*（round: flags(1B) health stamina n_items
            item*；item tag varint：0=新物品（flags/gid/xyf/(g)/(pd)/extra）,
            k>0=引用上一轮第 k-1 个物品）
  item   := flags(1B: bits0-1=f, bit2=has_g, bit3=has_pd, bit4=xy_packed,
            bit5=has_extra) gid varint (xyf 1B | x varint y varint) ...

数值合法性在 encode 侧即校验（gid/x/y/f 缺字段、f∉0..3、负 gid/len 超界等
一律硬报错 RunCodecError——不静默改写数据）。

用法（CLI）：
  python -m sim.run_codec measure  --input runs.jsonl [--limit N] [--sample 200]
  python -m sim.run_codec roundtrip --input runs.jsonl [--sample 200] [--seed 0]
  python -m sim.run_codec inspect  --input runs.jsonl [--limit 2]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import struct
import sys
import zlib
from typing import Any, Iterable, Iterator, Sequence

MAGIC = b"BPBCRP01"
CODEC_VERSION = 1
FORMAT_BIN = "bin"
FORMAT_JSON = "json"
FMT_BYTE = {FORMAT_BIN: b"B", FORMAT_JSON: b"J"}
FMT_NAME = {b"B": FORMAT_BIN, b"J": FORMAT_JSON}
GZIP_MAGIC = b"\x1f\x8b"

# 字段表（顺序 = field_id = compact JSON 位置；改动必须递增 CODEC_VERSION）
FIELDS: tuple[tuple[str, str], ...] = (
    ("rating", "f64"),
    ("class", "int"),
    ("entry_version", "str"),
    ("results", "intlist"),
    ("rounds", "rounds"),
    ("player_id", "str"),
    ("run_id", "str"),
    ("encoded_name", "str"),
    ("timestamp_ms", "f64n"),
    ("score_seq", "intn"),
    ("problems", "int"),
    ("meta_ok", "bool"),
    ("pool", "str"),
    ("main_pool", "bool"),
    ("source", "str"),
    ("sources", "strlist"),
    ("snapshots", "strlist"),
    ("corpus_key", "str"),
    ("corpus_key_kind", "str"),
    ("player_name", "strn"),
    ("name_decoded", "booln"),
    ("values", "flistn"),
    ("unknown_gids", "intlistn"),
)
FIELD_ID = {name: i + 1 for i, (name, _k) in enumerate(FIELDS)}
FIELD_NAME = {i + 1: name for i, (name, _k) in enumerate(FIELDS)}
FIELD_KIND = {name: kind for name, kind in FIELDS}
NULLABLE_KINDS = {"f64n", "intn", "strn", "booln", "flistn", "intlistn"}
EXTRA_BIT = len(FIELDS)          # compact JSON 掩码：extras 位（=23）

MAX_X_PACK, MAX_Y_PACK = 8, 6    # xy 打包域（x + 9*y ≤ 62；超界走 varint 逃逸）


class RunCodecError(ValueError):
    """编解码/校验错误（数据不合法、格式版本不符、容器截断等）。"""


# ---------------------------------------------------------------------------
# 基础读写
# ---------------------------------------------------------------------------

class _Writer:
    """小端 varint / 定长写（无符号 LEB128；负数由调用方 zigzag 或拒绝）。"""

    __slots__ = ("buf",)

    def __init__(self) -> None:
        self.buf = bytearray()

    def u8(self, v: int) -> None:
        if not 0 <= v <= 0xFF:
            raise RunCodecError(f"u8 越界: {v!r}")
        self.buf.append(v)

    def raw(self, b: bytes) -> None:
        self.buf += b

    def varint(self, v: int) -> None:
        if v < 0:
            raise RunCodecError(f"varint 不接受负数: {v!r}")
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                self.buf.append(b | 0x80)
            else:
                self.buf.append(b)
                return

    def f64(self, v: float) -> None:
        self.buf += struct.pack("<d", float(v))

    def blob(self, b: bytes) -> None:
        self.varint(len(b))
        self.buf += b


class _Reader:
    __slots__ = ("buf", "off")

    def __init__(self, buf: bytes, off: int = 0) -> None:
        self.buf = buf
        self.off = off

    def need(self, n: int) -> None:
        if self.off + n > len(self.buf):
            raise RunCodecError(
                f"容器截断: 需 {n}B @{self.off}，仅剩 {len(self.buf) - self.off}B")

    def u8(self) -> int:
        self.need(1)
        v = self.buf[self.off]
        self.off += 1
        return v

    def varint(self) -> int:
        shift = 0
        out = 0
        while True:
            self.need(1)
            b = self.buf[self.off]
            self.off += 1
            out |= (b & 0x7F) << shift
            if not b & 0x80:
                return out
            shift += 7
            if shift > 63:
                raise RunCodecError("varint 超 64bit（数据损坏）")

    def f64(self) -> float:
        self.need(8)
        (v,) = struct.unpack_from("<d", self.buf, self.off)
        self.off += 8
        return float(v)

    def blob(self) -> bytes:
        n = self.varint()
        self.need(n)
        b = bytes(self.buf[self.off:self.off + n])
        self.off += n
        return b


def _s(v: Any) -> str:
    if not isinstance(v, str):
        raise RunCodecError(f"字段需 str，得到 {type(v).__name__}: {v!r}")
    return v


def _i(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunCodecError(f"字段需 int，得到 {type(v).__name__}: {v!r}")
    return v


def _f(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RunCodecError(f"字段需 float，得到 {type(v).__name__}: {v!r}")
    return float(v)


def _b(v: Any) -> bool:
    if not isinstance(v, bool):
        raise RunCodecError(f"字段需 bool，得到 {type(v).__name__}: {v!r}")
    return v


# ---------------------------------------------------------------------------
# 物品/逐轮编解码（BIN）
# ---------------------------------------------------------------------------

def _item_key(it: dict[str, Any]) -> tuple:
    """物品等价键（轮间 delta 引用判定 + extras 归一）。"""
    g = it.get("g")
    pd = it.get("pd")
    extra = {k: v for k, v in it.items()
             if k not in ("gid", "x", "y", "f", "g", "pd")}
    return (it.get("gid"), it.get("x"), it.get("y"), it.get("f"),
            tuple(g) if g is not None else None,
            pd if pd is not None else None,
            json.dumps(extra, sort_keys=True, ensure_ascii=False) if extra else "")


def _enc_item(w: _Writer, it: dict[str, Any], where: str) -> None:
    for k in ("gid", "x", "y", "f"):
        if k not in it:
            raise RunCodecError(f"{where} 物品缺字段 {k!r}: {it!r}")
    gid = _i(it["gid"])
    x = _i(it["x"])
    y = _i(it["y"])
    f = _i(it["f"])
    if gid < 0 or x < 0 or y < 0:
        raise RunCodecError(f"{where} gid/x/y 为负: {it!r}")
    if f not in (0, 1, 2, 3):
        raise RunCodecError(f"{where} f={f!r} 非法（0..3）: {it!r}")
    has_g = "g" in it and it["g"] is not None
    has_pd = "pd" in it and it["pd"] is not None
    extra = {k: v for k, v in it.items()
             if k not in ("gid", "x", "y", "f", "g", "pd")}
    packed = x <= MAX_X_PACK and y <= MAX_Y_PACK
    flags = f | (4 if has_g else 0) | (8 if has_pd else 0) \
        | (16 if packed else 0) | (32 if extra else 0)
    w.u8(flags)
    w.varint(gid)
    if packed:
        w.u8(x + 9 * y)
    else:
        w.varint(x)
        w.varint(y)
    if has_g:
        gems = it["g"]
        if not isinstance(gems, (list, tuple)):
            raise RunCodecError(f"{where} g 需为列表: {gems!r}")
        w.varint(len(gems))
        for gv in gems:
            gi = _i(gv)
            if gi < 0:
                raise RunCodecError(f"{where} gem 下标为负: {gv!r}")
            w.varint(gi)
    if has_pd:
        w.blob(_s(it["pd"]).encode("utf-8"))
    if extra:
        w.blob(json.dumps(extra, ensure_ascii=False,
                          sort_keys=True).encode("utf-8"))


def _dec_item(r: _Reader, where: str) -> dict[str, Any]:
    flags = r.u8()
    f = flags & 3
    has_g = bool(flags & 4)
    has_pd = bool(flags & 8)
    packed = bool(flags & 16)
    has_extra = bool(flags & 32)
    if flags & 0xC0:
        raise RunCodecError(f"{where} item flags 保留位非零: {flags:#x}")
    gid = r.varint()
    if packed:
        v = r.u8()
        if v > 62:
            raise RunCodecError(f"{where} xy 打包值越界: {v}")
        x, y = v % 9, v // 9
    else:
        x, y = r.varint(), r.varint()
    it: dict[str, Any] = {"gid": gid, "x": x, "y": y, "f": f}
    if has_g:
        n = r.varint()
        it["g"] = [r.varint() for _ in range(n)]
    if has_pd:
        try:
            it["pd"] = r.blob().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RunCodecError(f"{where} pd 非 utf-8: {exc}") from exc
    if has_extra:
        it.update(_json_obj(r.blob(), f"{where} item"))
    return it


def _enc_rounds(w: _Writer, rounds: Sequence[dict[str, Any]], where: str) -> None:
    if not isinstance(rounds, (list, tuple)):
        raise RunCodecError(f"{where} rounds 需为列表: {type(rounds).__name__}")
    w.varint(len(rounds))
    prev: list[dict[str, Any]] | None = None
    for ri, rd in enumerate(rounds):
        if not isinstance(rd, dict):
            raise RunCodecError(f"{where} rounds[{ri}] 非 dict")
        for k in ("health", "stamina", "items"):
            if k not in rd:
                raise RunCodecError(f"{where} rounds[{ri}] 缺字段 {k!r}")
        health = _i(rd["health"])
        stamina = _i(rd["stamina"])
        items = rd["items"]
        if not isinstance(items, (list, tuple)):
            raise RunCodecError(f"{where} rounds[{ri}].items 需为列表")
        extra = {k: v for k, v in rd.items()
                 if k not in ("health", "stamina", "items")}
        if health < 0 or stamina < 0:
            raise RunCodecError(f"{where} rounds[{ri}] health/stamina 为负")
        w.u8(1 if extra else 0)
        w.varint(health)
        w.varint(stamina)
        w.varint(len(items))
        # 上一轮物品索引表：等价键 → 未用索引序列（顺序稳定 → 编码确定）
        idx_map: dict[tuple, list[int]] = {}
        used: set[int] = set()
        if prev is not None:
            for j, pj in enumerate(prev):
                idx_map.setdefault(_item_key(pj), []).append(j)
        for ii, it in enumerate(items):
            pick = None
            if prev is not None:
                cands = idx_map.get(_item_key(it))
                if cands:
                    for j in cands:
                        if j not in used:
                            pick = j
                            break
            if pick is None:
                w.varint(0)
                _enc_item(w, it, f"{where} rounds[{ri}].items[{ii}]")
            else:
                used.add(pick)
                w.varint(pick + 1)
        if extra:
            w.blob(json.dumps(extra, ensure_ascii=False,
                              sort_keys=True).encode("utf-8"))
        prev = list(items)


def _dec_rounds(r: _Reader, where: str) -> list[dict[str, Any]]:
    n = r.varint()
    out: list[dict[str, Any]] = []
    prev: list[dict[str, Any]] | None = None
    for ri in range(n):
        flags = r.u8()
        if flags & 0xFE:
            raise RunCodecError(f"{where} round flags 保留位非零: {flags:#x}")
        health = r.varint()
        stamina = r.varint()
        n_items = r.varint()
        items: list[dict[str, Any]] = []
        for ii in range(n_items):
            tag = r.varint()
            if tag == 0:
                items.append(_dec_item(r, f"{where} r{ri} i{ii}"))
            else:
                if prev is None or tag - 1 >= len(prev):
                    raise RunCodecError(
                        f"{where} r{ri} i{ii} 轮间引用越界: tag={tag} "
                        f"prev_n={0 if prev is None else len(prev)}")
                items.append(prev[tag - 1])
        rd: dict[str, Any] = {"health": health, "stamina": stamina, "items": items}
        if flags & 1:
            rd.update(_json_obj(r.blob(), f"{where} r{ri}"))
        out.append(rd)
        prev = items
    return out


def _json_obj(b: bytes, where: str) -> dict[str, Any]:
    try:
        obj = json.loads(b.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunCodecError(f"{where} extras JSON 损坏: {exc}") from exc
    if not isinstance(obj, dict):
        raise RunCodecError(f"{where} extras 非 dict: {type(obj).__name__}")
    return obj


# ---------------------------------------------------------------------------
# 字段编解码（BIN）
# ---------------------------------------------------------------------------

def _enc_value(w: _Writer, kind: str, v: Any, where: str) -> None:
    if kind == "f64":
        w.f64(_f(v))
    elif kind == "int":
        iv = _i(v)
        if iv < 0:
            raise RunCodecError(f"{where} 负值不可编码: {iv}")
        w.varint(iv)
    elif kind == "str":
        w.blob(_s(v).encode("utf-8"))
    elif kind == "intlist":
        if not isinstance(v, (list, tuple)):
            raise RunCodecError(f"{where} 需为 int 列表: {type(v).__name__}")
        w.varint(len(v))
        for x in v:
            iv = _i(x)
            if iv < 0:
                raise RunCodecError(f"{where} 列表含负值: {iv}")
            w.varint(iv)
    elif kind == "bool":
        w.u8(1 if _b(v) else 0)
    elif kind == "strlist":
        if not isinstance(v, (list, tuple)):
            raise RunCodecError(f"{where} 需为 str 列表: {type(v).__name__}")
        w.varint(len(v))
        for x in v:
            w.blob(_s(x).encode("utf-8"))
    elif kind == "flistn":
        if not isinstance(v, (list, tuple)):
            raise RunCodecError(f"{where} 需为 float 列表: {type(v).__name__}")
        w.varint(len(v))
        for x in v:
            w.f64(_f(x))
    elif kind == "rounds":
        _enc_rounds(w, v, where)
    elif kind in ("f64n", "intn", "strn", "booln", "intlistn"):
        if v is None:
            w.u8(0)
            return
        w.u8(1)
        _enc_value(w, kind[:-1], v, where)
    else:
        raise RunCodecError(f"未知字段类型 {kind!r}")


def _dec_value(r: _Reader, kind: str, where: str) -> Any:
    if kind == "f64":
        return r.f64()
    if kind == "int":
        return r.varint()
    if kind == "str":
        try:
            return r.blob().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RunCodecError(f"{where} 非 utf-8 字符串: {exc}") from exc
    if kind == "intlist":
        return [r.varint() for _ in range(r.varint())]
    if kind == "bool":
        return bool(r.u8())
    if kind == "strlist":
        out = []
        for _ in range(r.varint()):
            try:
                out.append(r.blob().decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise RunCodecError(f"{where} 非 utf-8 字符串: {exc}") from exc
        return out
    if kind == "flistn":
        return [r.f64() for _ in range(r.varint())]
    if kind == "rounds":
        return _dec_rounds(r, where)
    if kind in ("f64n", "intn", "strn", "booln", "intlistn"):
        flag = r.u8()
        if flag == 0:
            return None
        if flag != 1:
            raise RunCodecError(f"{where} 空值标志非法: {flag}")
        return _dec_value(r, kind[:-1], where)
    raise RunCodecError(f"未知字段类型 {kind!r}")


# ---------------------------------------------------------------------------
# 行编解码
# ---------------------------------------------------------------------------

def encode_row_bin(row: dict[str, Any]) -> bytes:
    """单 run → BIN record 字节。未知字段 → extras 尾块（不丢信息）。"""
    if not isinstance(row, dict):
        raise RunCodecError(f"row 需为 dict: {type(row).__name__}")
    w = _Writer()
    for name, kind in FIELDS:
        if name not in row:
            continue
        w.varint(FIELD_ID[name])
        v = row[name]
        if kind in NULLABLE_KINDS and v is None:
            _enc_value(w, kind, None, name)
        else:
            _enc_value(w, kind, v, name)
    w.varint(0)
    extra = {k: v for k, v in row.items() if k not in FIELD_KIND}
    if extra:
        w.blob(json.dumps(extra, ensure_ascii=False,
                          sort_keys=True).encode("utf-8"))
    else:
        w.varint(0)
    return bytes(w.buf)


def decode_row_bin(buf: bytes, off: int = 0) -> tuple[dict[str, Any], int]:
    """BIN record → (row, 新偏移)。"""
    r = _Reader(buf, off)
    row: dict[str, Any] = {}
    seen: set[int] = set()
    while True:
        fid = r.varint()
        if fid == 0:
            break
        if fid not in FIELD_NAME:
            raise RunCodecError(f"未知 field_id {fid}（codec 版本不符？）")
        name = FIELD_NAME[fid]
        if fid in seen:
            raise RunCodecError(f"字段重复出现: {name!r}")
        seen.add(fid)
        row[name] = _dec_value(r, FIELD_KIND[name], name)
    n_extra = r.varint()
    if n_extra:
        r.need(n_extra)
        raw = bytes(r.buf[r.off:r.off + n_extra])
        r.off += n_extra
        row.update(_json_obj(raw, "run extras"))
    return row, r.off


# ---------------------------------------------------------------------------
# compact JSON（数组式）
# ---------------------------------------------------------------------------

def _item_to_arr(it: dict[str, Any], where: str) -> list[Any]:
    for k in ("gid", "x", "y", "f"):
        if k not in it:
            raise RunCodecError(f"{where} 物品缺字段 {k!r}: {it!r}")
    arr: list[Any] = [_i(it["gid"]), _i(it["x"]), _i(it["y"]), _i(it["f"])]
    has_g = "g" in it and it["g"] is not None
    has_pd = "pd" in it and it["pd"] is not None
    extra = {k: v for k, v in it.items()
             if k not in ("gid", "x", "y", "f", "g", "pd")}
    if has_g or has_pd or extra:
        arr.append(it["g"] if has_g else None)
    if has_pd or extra:
        arr.append(it["pd"] if has_pd else None)
    if extra:
        arr.append(extra)
    return arr


def _arr_to_item(arr: Sequence[Any], where: str) -> dict[str, Any]:
    if not isinstance(arr, (list, tuple)) or len(arr) < 4:
        raise RunCodecError(f"{where} 物品数组非法: {arr!r}")
    it: dict[str, Any] = {"gid": _i(arr[0]), "x": _i(arr[1]),
                          "y": _i(arr[2]), "f": _i(arr[3])}
    if len(arr) >= 5 and arr[4] is not None:
        it["g"] = list(arr[4])
    if len(arr) >= 6 and arr[5] is not None:
        it["pd"] = _s(arr[5])
    if len(arr) >= 7 and arr[6] is not None:
        if not isinstance(arr[6], dict):
            raise RunCodecError(f"{where} 物品 extras 非 dict: {arr[6]!r}")
        it.update(arr[6])
    return it


def _rounds_to_arr(rounds: Sequence[dict[str, Any]], where: str) -> list[Any]:
    out = []
    for ri, rd in enumerate(rounds):
        if not isinstance(rd, dict):
            raise RunCodecError(f"{where} rounds[{ri}] 非 dict")
        items = rd.get("items")
        if not isinstance(items, (list, tuple)):
            raise RunCodecError(f"{where} rounds[{ri}].items 非列表")
        extra = {k: v for k, v in rd.items()
                 if k not in ("health", "stamina", "items")}
        arr = [_i(rd["health"]), _i(rd["stamina"]),
               [_item_to_arr(it, f"{where} r{ri}") for it in items]]
        if extra:
            arr.append(extra)
        out.append(arr)
    return out


def _arr_to_rounds(arrs: Sequence[Any], where: str) -> list[dict[str, Any]]:
    out = []
    for ri, arr in enumerate(arrs):
        if not isinstance(arr, (list, tuple)) or len(arr) < 3:
            raise RunCodecError(f"{where} rounds[{ri}] 数组非法: {arr!r}")
        rd: dict[str, Any] = {"health": _i(arr[0]), "stamina": _i(arr[1]),
                              "items": [_arr_to_item(it, f"{where} r{ri}")
                                        for it in arr[2]]}
        if len(arr) >= 4 and arr[3] is not None:
            if not isinstance(arr[3], dict):
                raise RunCodecError(f"{where} rounds[{ri}] extras 非 dict")
            rd.update(arr[3])
        out.append(rd)
    return out


def _json_value(kind: str, v: Any, where: str) -> Any:
    """canonical 字段值 → compact JSON 可序列化值（无损）。"""
    if kind == "f64":
        return _f(v)
    if kind == "int":
        return _i(v)
    if kind == "str":
        return _s(v)
    if kind == "bool":
        return _b(v)
    if kind == "rounds":
        return _rounds_to_arr(v, where)
    if kind == "intlist":
        return [_i(x) for x in v]
    if kind == "strlist":
        return [_s(x) for x in v]
    if kind == "flist":
        return [_f(x) for x in v]
    if kind in ("f64n", "intn", "strn", "booln", "intlistn", "flistn"):
        if v is None:
            return None
        return _json_value(kind[:-1], v, where)
    raise RunCodecError(f"{where} 类型 {kind} 无 JSON 编码")


def encode_row_json(row: dict[str, Any]) -> str:
    """单 run → compact JSON 数组文本（字段掩码 + 位置值 + 可选 extras 尾）。"""
    if not isinstance(row, dict):
        raise RunCodecError(f"row 需为 dict: {type(row).__name__}")
    mask = 0
    vals: list[Any] = []
    for i, (name, kind) in enumerate(FIELDS):
        if name not in row:
            continue
        mask |= 1 << i
        vals.append(_json_value(kind, row[name], name))
    extra = {k: v for k, v in row.items() if k not in FIELD_KIND}
    if extra:
        mask |= 1 << EXTRA_BIT
        vals.append(extra)
    return json.dumps([mask] + vals, ensure_ascii=False, separators=(",", ":"))


def _from_json_value(kind: str, v: Any, where: str) -> Any:
    """compact JSON 值 → canonical 字段值（无损）。"""
    if kind == "f64":
        return _f(v)
    if kind == "int":
        return _i(v)
    if kind == "str":
        return _s(v)
    if kind == "bool":
        return _b(v)
    if kind == "rounds":
        return _arr_to_rounds(v if isinstance(v, list) else [], where)
    if kind == "intlist":
        return [_i(x) for x in v]
    if kind == "strlist":
        return [_s(x) for x in v]
    if kind == "flist":
        return [_f(x) for x in v]
    if kind in ("f64n", "intn", "strn", "booln", "intlistn", "flistn"):
        return None if v is None else _from_json_value(kind[:-1], v, where)
    raise RunCodecError(f"{where} 类型 {kind} 无 JSON 解码")


def decode_row_json(text: str) -> dict[str, Any]:
    """compact JSON 数组文本 → run dict。"""
    try:
        arr = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunCodecError(f"compact JSON 解析失败: {exc}") from exc
    if not isinstance(arr, list) or not arr:
        raise RunCodecError(f"compact JSON 行非数组: {type(arr).__name__}")
    mask = arr[0]
    if not isinstance(mask, int) or isinstance(mask, bool) \
            or mask < 0 or mask >> (EXTRA_BIT + 1):
        raise RunCodecError(f"compact JSON 掩码非法: {mask!r}")
    vals = list(arr[1:])
    extra = None
    if mask & (1 << EXTRA_BIT):
        if not vals:
            raise RunCodecError("掩码标了 extras 但无尾元素")
        extra = vals.pop()
        if not isinstance(extra, dict):
            raise RunCodecError(f"extras 尾元素非 dict: {type(extra).__name__}")
    row: dict[str, Any] = {}
    vi = 0
    for i, (name, kind) in enumerate(FIELDS):
        if not mask & (1 << i):
            continue
        if vi >= len(vals):
            raise RunCodecError(f"compact JSON 值不足（缺 {name}）")
        row[name] = _from_json_value(kind, vals[vi], name)
        vi += 1
    if vi != len(vals):
        raise RunCodecError(f"compact JSON 多余值: {len(vals) - vi}")
    if extra:
        row.update(extra)
    return row


# ---------------------------------------------------------------------------
# 分片（shard）
# ---------------------------------------------------------------------------

def encode_shard(rows: Iterable[dict[str, Any]], fmt: str = FORMAT_BIN) -> bytes:
    """行列表 → 分片字节（含头；未 gzip）。"""
    if fmt not in FMT_BYTE:
        raise RunCodecError(f"未知格式 {fmt!r}（可用 {sorted(FMT_BYTE)}）")
    rows = list(rows)
    w = _Writer()
    w.raw(MAGIC)
    w.u8(CODEC_VERSION)
    w.raw(FMT_BYTE[fmt])
    w.varint(len(rows))
    if fmt == FORMAT_BIN:
        for row in rows:
            w.raw(encode_row_bin(row))
    else:
        for row in rows:
            w.blob(encode_row_json(row).encode("utf-8"))
    return bytes(w.buf)


def iter_frame_rows(blob: bytes, off: int = 0,
                    fmt: str | None = None) -> Iterator[dict[str, Any]]:
    """从 `off` 解析一个帧并**逐行**产出 run dict（生成器；帧内零行堆积）。

    生成器正常结束时以 ``return`` 返回**下一帧偏移**（多帧容器迭代用）。
    与 `decode_frame` 共用同一解析实现（后者 = list() 包装）。
    """
    if blob[off:off + len(MAGIC)] != MAGIC:
        raise RunCodecError(
            f"分片魔数不符（期望 {MAGIC!r}，得到 {blob[off:off + 8]!r}）")
    ver = blob[off + len(MAGIC)]
    if ver != CODEC_VERSION:
        raise RunCodecError(f"codec 版本不符: {ver}（当前 {CODEC_VERSION}）")
    fbyte = blob[off + len(MAGIC) + 1:off + len(MAGIC) + 2]
    if fbyte not in FMT_NAME:
        raise RunCodecError(f"分片格式字节非法: {fbyte!r}")
    fname = FMT_NAME[fbyte]
    if fmt is not None and fmt != fname:
        raise RunCodecError(f"分片格式不符: 头部 {fname} ≠ 期望 {fmt}")
    r = _Reader(blob, off + len(MAGIC) + 2)
    n = r.varint()
    for i in range(n):
        if fname == FORMAT_BIN:
            row, r.off = decode_row_bin(blob, r.off)
        else:
            try:
                txt = r.blob().decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RunCodecError(f"分片第 {i} 行非 utf-8: {exc}") from exc
            row = decode_row_json(txt)
        yield row
    return r.off


def decode_frame(blob: bytes, off: int = 0,
                 fmt: str | None = None) -> tuple[list[dict[str, Any]], int]:
    """从 `off` 解析一个帧（v1 单段结构）→ (rows, next_off)。

    帧 = 旧版单段分片（MAGIC|version|fmt|varint n_rows|rows）；分片文件可含多帧
    （S5.515 追加容器），帧间无额外包裹、不重叠。
    """
    gen = iter_frame_rows(blob, off, fmt=fmt)
    out: list[dict[str, Any]] = []
    while True:
        try:
            out.append(next(gen))
        except StopIteration as stop:
            return out, stop.value


def iter_shard_rows(blob: bytes, fmt: str | None = None,
                    stats: dict[str, Any] | None = None
                    ) -> Iterator[dict[str, Any]]:
    """分片字节（含头；**未 gzip** 载荷）→ 逐行迭代（多帧按帧序；帧内流式）。

    `stats`（可选）被就地累计：``rows``（行数）、``frames``（帧数）、
    ``fmt``（首帧格式名）——供分片摘要一次遍历记账（免二次解析）。
    空载荷 / 帧解析未前进 → 硬报错（不静默截断）。
    """
    if not blob:
        raise RunCodecError("分片为空（无帧）")
    if stats is not None and not stats.get("fmt"):
        stats["fmt"] = probe_frame_fmt(blob)
    off = 0
    frames = 0
    while off < len(blob):
        start = off
        gen = iter_frame_rows(blob, off, fmt=fmt)
        while True:
            try:
                row = next(gen)
            except StopIteration as stop:
                off = stop.value
                break
            if stats is not None:
                stats["rows"] = int(stats.get("rows") or 0) + 1
            yield row
        if off <= start:
            raise RunCodecError("分片帧解析未前进（内部错误）")
        frames += 1
        if stats is not None:
            stats["frames"] = int(stats.get("frames") or 0) + 1
    if not frames:
        raise RunCodecError("分片为空（无帧）")


def iter_shard_blob_rows(raw: bytes, stats: dict[str, Any] | None = None
                         ) -> Iterator[dict[str, Any]]:
    """文件字节（自动识别 gzip）→ 逐行迭代。

    gzip：逐 member 解压（每 member 独立缓冲；内存 = 单 member 载荷），member
    内容继续按帧容器解析。非 gzip：直接按载荷解析。
    """
    if not is_gzip(raw):
        yield from iter_shard_rows(raw, stats=stats)
        return
    pos = 0
    while pos < len(raw):
        d = zlib.decompressobj(31)      # wbits=31 → gzip 容器
        payload = d.decompress(raw[pos:])
        if not d.eof:
            raise RunCodecError("gzip member 未正常结束（文件截断？）")
        nxt = len(raw) - len(d.unused_data)
        if nxt <= pos:
            raise RunCodecError("gzip member 解析未前进（内部错误）")
        pos = nxt
        yield from iter_shard_rows(payload, stats=stats)


def iter_shard_file_rows(path: str, stats: dict[str, Any] | None = None
                         ) -> Iterator[dict[str, Any]]:
    """分片文件 → 逐行迭代（自动识别 gzip；内存 = 文件字节 + 单 member 载荷）。"""
    with open(path, "rb") as f:
        raw = f.read()
    yield from iter_shard_blob_rows(raw, stats=stats)


def decode_shard_frames(blob: bytes, fmt: str | None = None
                        ) -> list[list[dict[str, Any]]]:
    """分片字节（含头；未 gzip）→ 帧列表（每帧一个 v1 段；S5.515 追加容器）。

    单帧旧文件 → 长度 1 的列表（旧文件直接可读）；尾部非帧 / 帧格式不一致 →
    硬报错，不静默截断。
    """
    frames: list[list[dict[str, Any]]] = []
    off = 0
    while off < len(blob):
        rows, nxt = decode_frame(blob, off, fmt=fmt)
        if nxt <= off:
            raise RunCodecError("分片帧解析未前进（内部错误）")
        frames.append(rows)
        off = nxt
    if not frames:
        raise RunCodecError("分片为空（无帧）")
    return frames


def decode_shard(blob: bytes, fmt: str | None = None) -> list[dict[str, Any]]:
    """分片字节（含头；未 gzip）→ 行列表；格式默认读头部，显式给出则校验。

    多帧容器按帧序拼接（旧单帧文件同口径）。
    """
    return [row for frame in decode_shard_frames(blob, fmt=fmt) for row in frame]


def probe_frame_fmt(blob: bytes) -> str:
    """首帧格式名（'B'/'J'；只读头 1 字节，不解析行）。`blob` = 未 gzip 载荷。"""
    if blob[:len(MAGIC)] != MAGIC:
        raise RunCodecError(
            f"分片魔数不符（期望 {MAGIC!r}，得到 {blob[:8]!r}）")
    fbyte = blob[len(MAGIC) + 1:len(MAGIC) + 2]
    if fbyte not in FMT_NAME:
        raise RunCodecError(f"分片格式字节非法: {fbyte!r}")
    return FMT_NAME[fbyte]


def gzip_bytes(blob: bytes) -> bytes:
    """确定性 gzip（mtime=0、无文件名）——重复运行字节一致（幂等核验用）。"""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf,
                       compresslevel=9, mtime=0) as f:
        f.write(blob)
    return buf.getvalue()


def is_gzip(blob: bytes) -> bool:
    return blob[:2] == GZIP_MAGIC


def maybe_gunzip(blob: bytes) -> bytes:
    return gzip.decompress(blob) if is_gzip(blob) else blob


def write_shard(path: str, rows: Iterable[dict[str, Any]], fmt: str = FORMAT_BIN,
                compress: bool = True) -> dict[str, Any]:
    """行列表 → 分片文件（原子替换）；返回 {path, name, rows, bytes, sha256}。"""
    rows = list(rows)
    payload = encode_shard(rows, fmt)
    blob = gzip_bytes(payload) if compress else payload
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(tmp, "wb") as f:
        f.write(blob)
    os.replace(tmp, path)
    return {"name": os.path.basename(path), "rows": len(rows),
            "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
            "path": os.path.abspath(path)}


def read_shard(path: str) -> list[dict[str, Any]]:
    """分片文件 → 行列表（自动识别 gzip；多帧按帧序拼接）。"""
    with open(path, "rb") as f:
        blob = f.read()
    return decode_shard(maybe_gunzip(blob))


def read_shard_frames(path: str) -> list[list[dict[str, Any]]]:
    """分片文件 → 帧列表（自动识别 gzip；多 member 拼接 = 多帧）。"""
    with open(path, "rb") as f:
        blob = f.read()
    return decode_shard_frames(maybe_gunzip(blob))


# ---------------------------------------------------------------------------
# CLI（测量/对拍/查看）
# ---------------------------------------------------------------------------

def _read_rows(path: str, limit: int | None = None) -> list[dict[str, Any]]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            rows.append(json.loads(ln))
            if limit is not None and len(rows) >= limit:
                break
    return rows


def cmd_measure(args: argparse.Namespace) -> int:
    rows = _read_rows(args.input, args.limit)
    if not rows:
        raise SystemExit("[ERROR] 无输入行")
    per = {}
    for fmt in (FORMAT_JSON, FORMAT_BIN):
        blob = encode_shard(rows, fmt)
        per[fmt] = len(blob) / len(rows)
        per[fmt + "+gz"] = len(gzip_bytes(blob)) / len(rows)
    raw = os.path.getsize(args.input)
    jsonl = sum(len(json.dumps(r, ensure_ascii=False)) + 1 for r in rows)
    per["jsonl"] = jsonl / len(rows)
    print(f"runs={len(rows)}  源文件={raw}B（{raw / len(rows):.1f} B/run）")
    for k in ("jsonl", FORMAT_JSON, FORMAT_JSON + "+gz",
              FORMAT_BIN, FORMAT_BIN + "+gz"):
        print(f"  {k:>10}: {per[k]:8.1f} B/run")
    return 0


def cmd_roundtrip(args: argparse.Namespace) -> int:
    import random
    rows = _read_rows(args.input, None)
    if args.sample and len(rows) > args.sample:
        rnd = random.Random(args.seed)
        rows = rnd.sample(rows, args.sample)
    bad = 0
    for i, row in enumerate(rows):
        for fmt in (FORMAT_BIN, FORMAT_JSON):
            blob = encode_shard([row], fmt)
            back = decode_shard(blob)[0]
            if back != row:
                bad += 1
                diff = {k for k in set(back) | set(row)
                        if back.get(k) != row.get(k)}
                print(f"[FAIL] #{i} fmt={fmt} run_id={row.get('run_id')!r} "
                      f"差异字段={sorted(diff)[:6]}", flush=True)
                if bad >= 5:
                    raise SystemExit("[FAIL] 差异过多，提前终止")
    print(f"roundtrip: {len(rows)} runs × 2 格式 "
          f"{'全等 ✅' if bad == 0 else f'失败 {bad} ❌'}")
    return 0 if bad == 0 else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    rows = _read_rows(args.input, args.limit)
    for i, row in enumerate(rows):
        blob = encode_shard([row], FORMAT_BIN)
        print(f"--- run #{i} run_id={row.get('run_id')!r} "
              f"rounds={len(row.get('rounds') or [])} "
              f"bin={len(blob)}B json={len(encode_shard([row], FORMAT_JSON))}B")
        print("compact-json:", encode_row_json(row)[:400])
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="run_codec")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("measure", help="编码体积测量（B/run）")
    p.add_argument("--input", required=True, help="run JSONL（每行一 run）")
    p.add_argument("--limit", type=int, default=None)
    p.set_defaults(func=cmd_measure)
    p = sub.add_parser("roundtrip", help="encode→decode 全等核验")
    p.add_argument("--input", required=True)
    p.add_argument("--sample", type=int, default=0, help="抽样条数（0=全量）")
    p.add_argument("--seed", type=int, default=0)
    p.set_defaults(func=cmd_roundtrip)
    p = sub.add_parser("inspect", help="打印 compact JSON 预览")
    p.add_argument("--input", required=True)
    p.add_argument("--limit", type=int, default=2)
    p.set_defaults(func=cmd_inspect)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 控制台编码兜底
            pass
    sys.exit(main())
