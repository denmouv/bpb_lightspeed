# -*- coding: utf-8 -*-
"""sim.real_pool —— 现行版本（≥1.1.9）真机日志池定位（S5.352）。

1.1.8 期真机自跑日志（``real1-20260909`` / ``real2-20260910`` / ``real3-mixed`` /
``real3-multiclass`` / ``s5175-20260909`` / ``baselines_20260910``）已随
「1.1.9 数据退役」归档到 ``<根>/825/work/archive/1.1.8/real_data/``——**不再作为
活跃输入**。本模块只定位现行批次（``real4`` 及以后）的真机池，**不回落归档件**；
找不到 = 返回空 → 调用方按「缺数据」处置（测试 skip / 脚本明确报错）。

解析顺序：
  1. 环境变量 ``BPB_REAL_DATA_DIR``：显式指定批次目录（如
     ``825/work/real_data/real4-multiclass``）或 real_data 根；
  2. 默认根 ``<项目根>/825/work/real_data/``（worktree 检出内无 ``work/`` 树时
     向上定位主仓，与 ``code/gd/build_probe.py::_data_root`` 同法）。

**「存在」≠「有数据」（S5.753，坑 S5743-2）**：向上找数据根时，候选目录可能
**存在但是空的**（例：worktree 首跑有测试往 ``<repo>/825/work/real_data/`` 落了个
日志文件 ⇒ 次跑起该目录「存在但无批次」）。旧实现撞到第一个 ``is_dir()`` 就返回，
于是真数据用例改读空目录 ⇒ **静默 skip**（墙钟 41s→0s、覆盖变窄却全绿）。
现行口径：候选必须**有现行数据证据**才算命中（``corpus/shards`` 或
``cache_freeze/runs_steam_*.cache`` 或 ``real<N>-*``（N≥4）批次），**空候选跳过并
继续向上找**；全部落空 ⇒ ``None`` + 可读原因（`probe_data_root()`），调用方据
原因显式 skip/报错，禁止无声降级。

批次命名约定（采集面）：``real<N>-<tag>/runlog_real<N>``（单批）或
``real<N>-multiclass/<Class>-b<n>/{runlog,events,traj}``（多职业批）；``N>=4`` 视作
现行版本批次（``real1..real3`` + 回归/基线目录已被 S5.352 排除）。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ENV_REAL_DATA_DIR = "BPB_REAL_DATA_DIR"

# 1.1.8 期批次/目录名（已归档：archive/1.1.8/real_data/）——显式排除，防误用
ARCHIVED_118 = (
    "real1-20260909", "real2-20260910", "real3-mixed", "real3-multiclass",
    "s5175-20260909", "baselines_20260910",
)

# 现行批次：real<N>-*（N >= 4）
_CURRENT_BATCH_RE = re.compile(r"^real(\d+)-")
_CURRENT_MIN_N = 4


def _repo_root(start: Path) -> Path:
    d = start.resolve()
    for cand in (d, *d.parents):
        if (cand / ".git").exists() or (cand / "825" / "work").is_dir():
            return cand
    return d


# 向上找数据根时的候选相对路径（两种仓库布局：<根>/825/work/real_data 与 <根>/work/real_data）
CANDIDATE_RELS = (("825", "work", "real_data"), ("work", "real_data"))
# 临时面根的天花板标记（`bpb_tmp.bpb_tmp_root()` 建）：向上探测到此目录即停，
# 不再升到主仓——pytest `tmp_path` 落在 `<主仓根>/tmp` 之下，否则会探到真数据根。
TMP_CEILING_MARK = ".bpb_tmp_ceiling"
# 「该候选真的有现行数据」的证据（任一命中即算；空表 = 存在但空）
CORPUS_SHARD_REL = ("corpus", "shards")
FREEZE_GLOB = "runs_steam_*.cache"


def _data_markers(p: Path) -> list[str]:
    """候选根的现行数据证据清单（空表 ⇒ 「存在但空」，不得当数据根用）。"""
    markers: list[str] = []
    if p.joinpath(*CORPUS_SHARD_REL).is_dir():
        markers.append("corpus/shards")
    freeze = p / "cache_freeze"
    if freeze.is_dir():
        hits = sorted(x.name for x in freeze.glob(FREEZE_GLOB))
        if hits:
            more = "（+%d）" % (len(hits) - 1) if len(hits) > 1 else ""
            markers.append("cache_freeze/" + hits[0] + more)
    batches = _current_batches(p)
    if batches:
        markers.append("batch:" + ",".join(b.name for b in batches))
    return markers


def _walk_data_root(start: Path) -> dict:
    """向上探测现行数据根（唯一实现；`_data_root` / `probe_data_root` 共用）。

    → ``{"root": Path|None, "candidates": [{"path": Path, "state": str,
    "markers": [str]}]}``；``state`` ∈ ``"data"``（命中，含证据）/ ``"empty"``
    （目录存在但无任何证据——**跳过并继续向上找**，坑 S5743-2）。
    候选按「起点 → 祖先」顺序去重（两种布局可能指同一目录）。
    """
    d = start.resolve()
    seen: set[str] = set()
    candidates: list[dict] = []
    for cand in (d, *d.parents):
        if (cand / TMP_CEILING_MARK).exists():   # 临时面根之上不探测（见标记定义）
            break
        for rel in CANDIDATE_RELS:
            p = cand.joinpath(*rel)
            if not p.is_dir():
                continue
            key = str(p).lower()
            if key in seen:
                continue
            seen.add(key)
            markers = _data_markers(p)
            candidates.append({"path": p, "state": "data" if markers else "empty",
                               "markers": markers})
            if markers:                       # 命中：最近的有数据祖先
                return {"root": p, "candidates": candidates}
    return {"root": None, "candidates": candidates}


def _data_root(start: Path) -> Path | None:
    """定位含**现行数据**的 825/work/real_data（worktree 内向上找主仓）。

    空候选（存在但无 ``corpus/shards`` / ``cache_freeze`` / ``real<N>-*`` 批次）
    **跳过并继续向上找**；全部落空 ⇒ ``None``（调用方按缺数据处理，禁静默降级）。
    """
    return _walk_data_root(start)["root"]


def real_data_root() -> Path | None:
    """默认数据根；``None`` = 向上没找到任何**有现行数据**的 real_data。"""
    return _data_root(Path(__file__))


def probe_data_root(start: Path | None = None) -> dict:
    """数据根探测报告（skip/报错文案与 summary 记录的唯一来源）。

    → ``{"root": str|None, "reason": str, "candidates": [{"path": str,
    "state": "data"|"empty", "markers": [str]}]}``

    ``reason`` **恒非空**：命中给证据，未命中给「候选存在但为空」/「无候选」的
    可读结论 —— 静默 skip 之所以不可接受，就是因为缺了这一段（坑 S5743-2）。
    """
    origin = Path(__file__) if start is None else Path(start)
    walk = _walk_data_root(origin)
    rows = [{"path": str(c["path"]), "state": c["state"], "markers": list(c["markers"])}
            for c in walk["candidates"]]
    root = walk["root"]
    if root is not None:
        markers = next(c["markers"] for c in walk["candidates"] if c["path"] == root)
        reason = "命中数据根 %s（证据：%s）" % (root, "、".join(markers))
    elif rows:
        reason = ("无含现行数据的 real_data 根：%d 个候选目录**存在但为空**"
                  "（无 corpus/shards、无 cache_freeze/%s、无 real4+ 批次）：%s"
                  % (len(rows), FREEZE_GLOB, "、".join(r["path"] for r in rows)))
    else:
        reason = ("无 real_data 候选目录（自 %s 向上未找到 %s）"
                  % (origin.resolve(), " / ".join("/".join(rel) for rel in CANDIDATE_RELS)))
    return {"root": None if root is None else str(root), "reason": reason,
            "candidates": rows}


def missing_reason(what: str) -> str:
    """缺数据原因（skip/报错共用）：``what`` + `probe_data_root()` 的可读结论。"""
    return "%s：%s" % (what, probe_data_root()["reason"])


def _explicit_dir() -> Path | None:
    raw = os.environ.get(ENV_REAL_DATA_DIR)
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = _repo_root(Path(__file__)) / p
    return p if p.is_dir() else None


def _current_batches(root: Path) -> list[Path]:
    """某 real_data 根下的现行批次目录（``real<N>-*``，N≥4），按名字降序。"""
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name in ARCHIVED_118:
            continue
        m = _CURRENT_BATCH_RE.match(d.name)
        if m and int(m.group(1)) >= _CURRENT_MIN_N:
            out.append(d)
    out.sort(key=lambda p: p.name, reverse=True)
    return out


def batch_dirs() -> list[Path]:
    """现行（1.1.9 期）批次根目录，按批号降序（real5 > real4）。"""
    exp = _explicit_dir()
    if exp is not None:
        return [exp]
    root = real_data_root()
    return _current_batches(root) if root is not None else []


def _scan(batch: Path, kind: str) -> list[Path]:
    """在一个批次根内找指定类型的池目录（``runlog_real4`` / ``<Class>-b1/runlog``）。"""
    prefix = batch.name.split("-")[0]          # real4-multiclass -> real4
    hits: list[Path] = []
    single = batch / (kind + "_" + prefix)
    if single.is_dir():
        hits.append(single)
    hits += sorted(p for p in batch.glob("*/" + kind) if p.is_dir())
    return hits


def _pools(kind: str) -> list[Path]:
    out: list[Path] = []
    for b in batch_dirs():
        out.extend(_scan(b, kind))
    return out


def runlog_dirs() -> list[Path]:
    return _pools("runlog")


def events_dirs() -> list[Path]:
    return _pools("events")


def traj_dirs() -> list[Path]:
    return _pools("traj")


def mixed_files() -> list[Path]:
    out: list[Path] = []
    for b in batch_dirs():
        out.extend(sorted(b.glob("mixed_fights.jsonl")))
    return out


def latest_runlog() -> Path | None:
    d = runlog_dirs()
    return d[0] if d else None


def latest_traj() -> Path | None:
    d = traj_dirs()
    return d[0] if d else None


def latest_events() -> Path | None:
    d = events_dirs()
    return d[0] if d else None


def default_real_dirs() -> list[str]:
    """脚本 ``--real-dirs`` 默认面：现行批次的 runlog 目录 + mixed 池文件。

    无现行数据 → 空表（调用方须**明确报错**，禁止回落 1.1.8 归档件）。
    """
    return [str(p) for p in runlog_dirs()] + [str(p) for p in mixed_files()]


MISSING_HINT = (
    "缺现行（≥1.1.9）真机池：825/work/real_data/ 下无 real4+ 批次"
    "（real1-3/s5175/baselines 已归档 825/work/archive/1.1.8/real_data/）；"
    "请显式传入数据路径，或设 BPB_REAL_DATA_DIR。"
)
