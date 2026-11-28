# -*- coding: utf-8 -*-
"""layout.star_truth — S5.320：星位配对真值表运行时装载面（判定面语义源）。

背景（`825/报告/S5.310-5.319/S5.318-谓词转译与星位真值表.md` §〇/§四）：
星位「是否被激活」由游戏 per-item `canAffect*` 谓词决定（`Core/Inventory.gd:311-345`
逐格判定；`Items/Item.gd:3528-3548` 四通道分派）；S5.318 已把真值物化为
`data/catalogs/star_truth_table.json`（schema `star-truth-table-v1`；295 owner ×
4 通道 × 519 目标三值 T/F/U）。本模块 = 该产物的**单次载入 + 缓存 + 查询**面，
供 score_v1 / greedy_v1 / activation_graph / theta_spec 的判定替换消费（S5.320）。

语义契约：
  - 三值：`T`=满足 / `F`=不满足 / `U`=unknown（运行态不可判定）——**unknown 不
    算满足也不算不满足**（禁止二值化；调用方按 `char()` 原样分流）。
  - 通道：`primary/secondary/tertiary/lightning`（`predicates.CHANNEL_FUNCS` 同源）。
  - 目标域：JSON `targets` 列表（519 gid 升序）——`target_gid` 不在表内 → 无数据
    （返回 ""/None；生产链上未收录 gid 不参与判定，不静默归类为 F）。
  - owner 缺行（非星主/未收录 gid）→ 无数据（同上）。
  - `cells(owner, channel)` = 静态星格坐标（动态星格通道恒空，坐标走
    `cells_by_rot`）；`n_cells(owner, channel)` = 该通道星格数（动态通道为四朝向
    面最大格数）——判定「通道可被覆盖」用 `n_cells > 0`（S5.320 theta 反演门控）。
  - 版本锚点：`meta.schema == star-truth-table-v1` + 文件 sha256 == `TRUTH_SHA256`
    （S5.964 重生成产物：动态星格 19 个 (星主, primary) 入表、宝石目标按占格态
    求值）；不符 → **硬报错**（禁止静默回落/重生成）。
    有意重生成（源谓词演进）→ 同时更新 `TRUTH_SHA256` 与
    `data/catalogs/star_truth_table.json`，并在报告中登记（两处显式变更，不静默）。

产物落位与生成命令（S5.320 决策，理由见报告 §一）：
  - 落位 = `data/catalogs/star_truth_table.json`（git 跟踪；与 item_master.json /
    item_catalog.json 同族派生表——运行时消费面必须随代码分发到本机/服务器）。
  - 生成（在含 vanilla 源的环境；master/csv 必须显式给**主仓 canonical 路径**——
    meta 会把路径字符串写进产物，默认值会烘入 worktree 路径导致不可复现）：
      D:/anaconda3/envs/backpack/python.exe 825/code/python/layout/star_truth_table.py \
        --source D:/denmouv/backpack/825/work/decrypted_src_vanilla_1.1.9b \
        --extracted D:/denmouv/backpack/825/work/extracted_pure_1.1.9b \
        --master D:/denmouv/backpack/data/catalogs/item_master.json \
        --csv D:/denmouv/backpack/data/catalogs/ItemData_e.csv \
        --out data/catalogs/star_truth_table.json
    校验：`python 825/code/python/layout/star_truth.py`（打印 meta/sha/通道统计）。

自检：`layout/test_star_truth_table.py`、`layout/test_s5964_dynamic_stars.py`。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent          # code/python/layout

TRUTH_SCHEMA = "star-truth-table-v1"
# 产线 sha256 锚（S5.1106 重生成：vanilla 源与提取物换 1.1.10、CSV 换 1.1.10 明文，
# 出处字段随之更新；真值判据面两次对拍 changed_pairs=0、kind_totals 不变，
# 唯一内容差异为 Scale 的 canAffect 行锚 21→22（Scale.gd 插入 undoStack 连线 1 行）。
# S5.964 基线 0b68b319… 随本次显式更新；S5.1168 把三处出处字段改指
# `layout.row_geom`（闪电格 / 动态受影响面）后重生成，真值判据面逐字段相同）。
TRUTH_SHA256 = "07f5c9857607de0e45daefe509ffabe2fbe8e76d11f70e242478f9730951f92d"

# 通道序（与 star_truth_table.CHANNELS / activation_graph.GRAPH_SYMBOLS 同源）
CHANNELS: tuple[str, ...] = ("primary", "secondary", "tertiary", "lightning")
DYNAMIC_ROTS: tuple[int, ...] = (0, 90, 180, 270)
CHAR_TRUE = "T"
CHAR_FALSE = "F"
CHAR_UNKNOWN = "U"


def _repo_root(start: Path) -> Path | None:
    d = start
    while True:
        if (d / ".git").exists():
            return d
        if d.parent == d:
            return None
        d = d.parent


_REPO_ROOT = _repo_root(_HERE)


def truth_table_path() -> Path:
    """真值表稳定路径（git 跟踪的 data/catalogs；未定位到仓库根 → 同目录回退）。"""
    if _REPO_ROOT is not None:
        return _REPO_ROOT / "data" / "catalogs" / "star_truth_table.json"
    return _HERE / "star_truth_table.json"


class StarTruthTable:
    """星位配对真值表（不可变视图；查询 O(1)）。

    结构：`_values[owner_gid][channel] = "TFTU…"`（与 `targets` 同序）；
    `target_index[gid] = 位次`；`_true_gids[owner][channel] = (gid, …)`；
    `_cells`／`_cells_n`／`_dynamic`／`_cells_rot` = 星格面（静态坐标、格数、
    动态标记、四朝向坐标面）。
    """

    __slots__ = ("meta", "targets", "target_index", "_values", "_kinds",
                 "_true_gids", "_has_true", "_cells", "_cells_n", "_dynamic",
                 "_cells_rot", "_affects_empty", "_distinct", "path", "sha256")

    def __init__(self, doc: dict, *, sha256: str | None = None,
                 path: Path | None = None) -> None:
        meta = doc.get("meta")
        if not isinstance(meta, dict) or meta.get("schema") != TRUTH_SCHEMA:
            raise ValueError(
                "真值表 schema 不符：期望 %s，实际 %r（重跑 layout/star_truth_table.py）"
                % (TRUTH_SCHEMA, (meta or {}).get("schema")))
        self.meta: dict[str, Any] = meta
        self.targets: tuple[int, ...] = tuple(int(g) for g in doc.get("targets", ()))
        self.target_index: dict[int, int] = {
            g: i for i, g in enumerate(self.targets)}
        values: dict[int, dict[str, str]] = {}
        kinds: dict[int, dict[str, str]] = {}
        true_gids: dict[int, dict[str, tuple[int, ...]]] = {}
        cells: dict[int, dict[str, tuple[tuple[int, int], ...]]] = {}
        cells_n: dict[int, dict[str, int]] = {}
        dynamic: dict[int, dict[str, bool]] = {}
        cells_rot: dict[int, dict[str, dict[int, tuple[tuple[int, int], ...]]]] = {}
        affects_empty: dict[int, dict[str, bool]] = {}
        distinct: dict[int, dict[str, bool]] = {}
        has_true: set[tuple[int, str]] = set()
        n_targets = len(self.targets)
        for owner in doc.get("owners", ()):
            gid = int(owner["gid"])
            chans = owner.get("channels") or {}
            cells_doc = owner.get("cells") or {}
            dyn_doc = owner.get("cells_dynamic") or {}
            rot_doc = owner.get("cells_by_rot") or {}
            vmap: dict[str, str] = {}
            kmap: dict[str, str] = {}
            tmap: dict[str, tuple[int, ...]] = {}
            cmap: dict[str, tuple[tuple[int, int], ...]] = {}
            nmap: dict[str, int] = {}
            dmap: dict[str, bool] = {}
            rmap: dict[str, dict[int, tuple[tuple[int, int], ...]]] = {}
            amap: dict[str, bool] = {}
            dmap2: dict[str, bool] = {}
            for ch in CHANNELS:
                raw_cells = cells_doc.get(ch) or ()
                cmap[ch] = tuple((int(c[0]), int(c[1])) for c in raw_cells)
                dmap[ch] = bool(dyn_doc.get(ch))
                nmap[ch] = 0
                if dmap[ch]:
                    if cmap[ch]:
                        raise ValueError(
                            "真值表 owner %d 通道 %s：动态星格通道不得带静态坐标"
                            % (gid, ch))
                    rmap[ch] = {
                        int(rot): tuple((int(c[0]), int(c[1])) for c in coords)
                        for rot, coords in (rot_doc.get(ch) or {}).items()}
                    nmap[ch] = max((len(v) for v in rmap[ch].values()), default=0)
                ch_doc = chans.get(ch)
                if not ch_doc:
                    continue
                if dmap[ch]:
                    if int(ch_doc.get("cells_n", -1)) != nmap[ch]:
                        raise ValueError(
                            "真值表 owner %d 通道 %s：cells_n 与四朝向面不符（%r ≠ %d）"
                            % (gid, ch, ch_doc.get("cells_n"), nmap[ch]))
                else:
                    nmap[ch] = int(ch_doc.get("cells_n", len(cmap[ch])))
                vals = str(ch_doc.get("values") or "")
                if len(vals) != n_targets:
                    raise ValueError(
                        "真值表 owner %d 通道 %s values 长度 %d != targets %d"
                        % (gid, ch, len(vals), n_targets))
                vmap[ch] = vals
                kmap[ch] = str(ch_doc.get("kind") or "")
                amap[ch] = bool((ch_doc.get("affects_empty") or {}).get("value"))
                dmap2[ch] = bool((ch_doc.get("is_affecting_distinct") or {}).get("value"))
                tg = tuple(int(g) for g in ch_doc.get("true_gids", ()))
                tmap[ch] = tg
                if tg:
                    has_true.add((gid, ch))
            if vmap:
                values[gid] = vmap
                kinds[gid] = kmap
                true_gids[gid] = tmap
                cells[gid] = cmap
                cells_n[gid] = nmap
                dynamic[gid] = dmap
                cells_rot[gid] = rmap
                affects_empty[gid] = amap
                distinct[gid] = dmap2
        self._values = values
        self._kinds = kinds
        self._true_gids = true_gids
        self._has_true = has_true
        self._cells = cells
        self._cells_n = cells_n
        self._dynamic = dynamic
        self._cells_rot = cells_rot
        self._affects_empty = affects_empty
        self._distinct = distinct
        self.sha256 = sha256
        self.path = path

    # ---------------------------------------------------------------- 查询
    def values(self, owner_gid: int, channel: str) -> str | None:
        """owner × 通道 真值串（与 `targets` 同序）；无数据 → None。"""
        d = self._values.get(int(owner_gid))
        if d is None:
            return None
        return d.get(channel)

    def values_map(self, owner_gid: int) -> dict[str, str]:
        """owner 四通道真值串（缺失通道不在 dict 内）。"""
        return self._values.get(int(owner_gid)) or {}

    def kind(self, owner_gid: int, channel: str) -> str:
        """通道 kind（always_true/always_false/selective/partial_runtime）；无 → ""。"""
        return (self._kinds.get(int(owner_gid)) or {}).get(channel, "")

    def true_gids(self, owner_gid: int, channel: str) -> tuple[int, ...]:
        """通道 T 位 gid 元组（升序）；无数据 → ()。"""
        return (self._true_gids.get(int(owner_gid)) or {}).get(channel, ())

    def has_true(self, owner_gid: int, channel: str) -> bool:
        """通道是否存在可满足目标（T 位非空）。"""
        return (int(owner_gid), channel) in self._has_true

    def cells(self, owner_gid: int, channel: str) -> tuple[tuple[int, int], ...]:
        """owner × 通道静态星格相对坐标（动态通道恒空；无数据 → ()）。"""
        return (self._cells.get(int(owner_gid)) or {}).get(channel, ())

    def n_cells(self, owner_gid: int, channel: str) -> int:
        """owner × 通道星格数（动态通道 = 四朝向面最大格数；无数据 → 0）。"""
        return int((self._cells_n.get(int(owner_gid)) or {}).get(channel, 0))

    def is_dynamic(self, owner_gid: int, channel: str) -> bool:
        """该通道星格是否由动态面（朝向决定位置）给出（无数据 → False）。"""
        return bool((self._dynamic.get(int(owner_gid)) or {}).get(channel, False))

    def cells_by_rot(self, owner_gid: int, channel: str, rot: int
                     ) -> tuple[tuple[int, int], ...]:
        """动态通道的朝向星格面（rot → 坐标；非动态通道 → 静态 cells，rot 无关）。"""
        if not self.is_dynamic(owner_gid, channel):
            return self.cells(owner_gid, channel)
        face = (self._cells_rot.get(int(owner_gid)) or {}).get(channel) or {}
        got = face.get(int(rot) % 360)
        if got is None:
            raise ValueError("真值表 owner %d 通道 %s：朝向 %r 不在动态面内"
                             % (int(owner_gid), channel, rot))
        return got

    def affects_empty(self, owner_gid: int, channel: str) -> bool:
        """owner × 通道是否影响空格（`affectsEmpty`；无数据 → False）。

        源：`Items/Item.gd:3524-3525`（基线 false；覆写 Spear/LongSpear/
        MoltenSpear(2)/PoisonSpear/HolySpear/Halberd/ChessPiece 全通道、
        ExtraBags 仅 Secondary）。空格判定 = `Inventory.isCellEmpty`
        （`Core/Inventory.gd:716-717`：格在 bagCells 且不在 filledCells），
        即只有**空背包格**计入——这一条是 L2 `occupy` 背包接收件的成立判据。
        """
        return bool((self._affects_empty.get(int(owner_gid)) or {})
                    .get(channel, False))

    def is_affecting_distinct(self, owner_gid: int, channel: str) -> bool:
        """owner × 通道是否按描述符去重（`isAffectingDistinct`；无数据 → False）。

        源：`Items/Item.gd:3550-3551`（基线 false；覆写 5 条：GirlPower／
        HeavyDrinking／MercuryElemental／SpiritBells 限 Primary、RainbowPotion 限
        Secondary 与 Tertiary）。true → 该通道受影响名单只收同名首个件
        （`Core/Inventory.gd:326-327`、`:347-351`，见 `825/权威/盘面解析面.md §四` E3）。
        """
        return bool((self._distinct.get(int(owner_gid)) or {})
                    .get(channel, False))

    def char(self, owner_gid: int, channel: str, target_gid: int) -> str:
        """三值字符 "T"/"F"/"U"；owner/target/channel 无数据 → ""（无数据）。"""
        i = self.target_index.get(int(target_gid))
        if i is None:
            return ""
        v = self.values(owner_gid, channel)
        if v is None:
            return ""
        return v[i]

    def hit(self, owner_gid: int, channel: str, target_gid: int) -> bool:
        """是否满足（仅 T；U/F/无数据 → False）。"""
        return self.char(owner_gid, channel, target_gid) == CHAR_TRUE

    def tri(self, owner_gid: int, channel: str, target_gid: int) -> bool | None:
        """三值：True/False/None（unknown 或无数据）。"""
        c = self.char(owner_gid, channel, target_gid)
        if c == CHAR_TRUE:
            return True
        if c == CHAR_FALSE:
            return False
        return None

    def owner_gids(self) -> tuple[int, ...]:
        """owner 全集（表内；升序）。"""
        return tuple(sorted(self._values))

    def counts(self) -> dict[str, int]:
        """三值字符总计数（审计用）。"""
        out = {CHAR_TRUE: 0, CHAR_FALSE: 0, CHAR_UNKNOWN: 0}
        for d in self._values.values():
            for v in d.values():
                out[CHAR_TRUE] += v.count(CHAR_TRUE)
                out[CHAR_FALSE] += v.count(CHAR_FALSE)
                out[CHAR_UNKNOWN] += v.count(CHAR_UNKNOWN)
        return out

    def describe(self) -> str:
        c = self.counts()
        return ("star_truth: schema=%s owners=%d targets=%d "
                "T=%d F=%d U=%d sha256=%s path=%s"
                % (self.meta.get("schema"), len(self._values),
                   len(self.targets), c[CHAR_TRUE], c[CHAR_FALSE],
                   c[CHAR_UNKNOWN], self.sha256, self.path))


# ---------------------------------------------------------------------------
# 载入（单次 + 缓存；sha256/ schema 不符 → 硬报错）
# ---------------------------------------------------------------------------
_CACHE: dict[str, StarTruthTable] = {}


def load_truth_table(path: str | Path | None = None) -> StarTruthTable:
    """载入真值表（同 path 缓存复用；sha256/schema 断言失败 → 硬报错）。

    硬报错语义（工程原则①：不静默回落）：
      - 文件缺失 → FileNotFoundError（附生成命令）；
      - sha256 != TRUTH_SHA256 → ValueError（附重生成 + 锚点更新说明）；
      - schema != star-truth-table-v1 → ValueError。
    """
    p = Path(path) if path is not None else truth_table_path()
    key = str(p)
    got = _CACHE.get(key)
    if got is not None:
        return got
    if not p.is_file():
        raise FileNotFoundError(
            "真值表缺失：%s\n生成：python 825/code/python/layout/star_truth_table.py "
            "--source <decrypted_src_vanilla_1.1.9b> --extracted 825/work/extracted_pure_1.1.9b "
            "--out %s" % (p, p))
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != TRUTH_SHA256:
        raise ValueError(
            "真值表 sha256 不符：%s\n  期望 %s（产线锚）\n  实际 %s\n"
            "重生成后须同步更新 layout/star_truth.TRUTH_SHA256（显式两步，禁止静默）。"
            % (p, TRUTH_SHA256, sha))
    doc = json.loads(data.decode("utf-8"))
    got = StarTruthTable(doc, sha256=sha, path=p)
    _CACHE[key] = got
    return got


def table_from_doc(doc: dict) -> StarTruthTable:
    """内存构造（测试注入小表用；不走文件 sha 断言）。"""
    return StarTruthTable(doc)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t = load_truth_table(*sys.argv[1:2])
    print(t.describe())
    for ch in CHANNELS:
        kinds: dict[str, int] = {}
        for g in t.owner_gids():
            k = t.kind(g, ch)
            kinds[k] = kinds.get(k, 0) + 1
        print("  %-9s %s" % (ch, dict(sorted(kinds.items()))))
