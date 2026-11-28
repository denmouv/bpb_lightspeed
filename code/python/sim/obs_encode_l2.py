"""sim.obs_encode_l2 —— 观测编码的 L2 图增量维护（S5.1151）。

单源面：布局 L2 图的增量维护类 `L2Cache`——实例身份取盘面件 `instance_id`，行集变化时
只重算受影响的源件（`set_rows` 全量给定、`patch_rows` 只给变更行与移除键）；规则与判据
全部取自 `layout/`（真值 `truth_of_edge`、行几何 `row_geom.row_geoms`、充能路径、镶嵌
宿主），四类关系出边走解析化模块：星格 `layout/rel_star.py`（E1＋E3）、背包内容物
`layout/rel_inside.py`（E4）、镶嵌 `layout/rel_embed.py`（E5）、充能步与充能接收
`layout/rel_charge_recv.py`。本类只维护「哪些源件的出边需要重算」与「哪些格位的层计数
变了」。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from layout import gem_anchor as GA
from layout import rel_charge_recv as RC
from layout import rel_embed as RE
from layout import rel_inside as RI
from layout import rel_star as RS
from layout.rel_charge_recv import MappingChargeBoard
from layout.rel_star import MappingBoard
from layout.row_geom import acorn_ace_gid

from .obs_encode_geom import _Rec, _l2, make_rec
from .obs_encode_rows import _touches_card, board_entries, board_rows, rec_key
from .obs_encode_schema import ObsEncodeError


def _truth_table():
    """星格真值表句柄（单源 `layout.star_truth.load_truth_table`，按路径缓存复用）。"""
    from layout.star_truth import load_truth_table

    return load_truth_table()


class L2Cache:
    """布局 L2 图的增量维护：实例身份＝盘面件 `instance_id`，行集变化只重算受影响源件。
    规则与判据全部取自 `layout/`（真值 `truth_of_edge`、行几何 `row_geom.row_geoms`、
    充能路径 `_charge_paths`、镶嵌宿主 `_embedded_hosts`）；
    本类只维护「哪些源件的出边需要重算」与「哪些格位的层计数变了」。

    受影响源件（覆盖全部出边与入边变化）：
      * 行集变化件本身（新增／移除／位姿变更）；
      * 星格面与「触碰格集」相交的件（星位边与空包格边的源件）；
      * 充能步格集与「触碰格集」相交的件（充能步边的源件）；
      * 占格与「触碰格集」相交的背包（包内包含边的源件）；
      * 镶嵌宿主状态变化的宝石。
    「触碰格集」＝ 新增件的占格 ∪ 移除件的旧占格 ∪ 变更件的新旧占格并集。
    """

    __slots__ = (
        "_recs",
        "_edges",
        "_cell_keys",
        "_filled_n",
        "recomputed_edges",
        "_diag",
        "last_affected",
        "_truth",
        "_star_view",
        "_charge_view",
        "_acorn",
        "_acorn_gid",
        "_undecided_why",
        "_undecided_n",
    )

    def __init__(self) -> None:
        self._recs: dict[str, _Rec] = {}
        self._edges: dict[tuple, int] = {}
        self._cell_keys: dict[tuple[int, int], set[str]] = {}
        self._filled_n: dict[tuple[int, int], int] = {}
        self.recomputed_edges = 0
        self.last_affected: tuple[str, ...] = ()
        self._undecided_why: dict[str, int] = {}
        self._undecided_n = 0
        self._truth = _truth_table()
        rank_of = self._rank_of
        self._star_view = MappingBoard(self._recs, self._cell_keys, rank_of)
        self._charge_view = MappingChargeBoard(self._recs, self._cell_keys, rank_of)
        self._acorn = False
        self._acorn_gid = acorn_ace_gid()
        self._diag: dict[str, int] = {
            "dropped_bag_target": 0,
            "dropped_truth": 0,
            "display_only": 0,
            "dropped_inside_cae": 0,
            "dropped_inside_endpoint": 0,
            "inventory_gems": 0,
            "embedded_weapon": 0,
            "embedded_armor": 0,
            "dropped_charge_no_effect": 0,
            "star_charge_direct": 0,
        }

    def _rank_of(self, key: str) -> tuple:
        """实例规范序秩 `(gid, y, x, rot, 实例号)`（格主裁决与输出定序用）。"""
        rec = self._recs[key]
        tail = str(key)[1:]
        tie = int(tail) if tail.isdigit() else int(rec.pos)
        return (rec.gid, rec.y, rec.x, rec.rot, tie)

    # ---- 记录面（增量编码器按实例键取几何缓存） ----
    @property
    def recs(self) -> Mapping[str, "_Rec"]:
        return self._recs

    def rec_of(self, key: str) -> "_Rec | None":
        return self._recs.get(str(key))

    # ---- 行集 ----
    def set_rows(self, rows: Mapping[str, Sequence[int]]) -> dict:
        """行集（实例键 → `(gid, x, y, rot)`）全量给定；内部折算为增量后走 `patch_rows`。"""
        new_rows = {str(k): (int(v[0]), int(v[1]), int(v[2]), int(v[3])) for k, v in rows.items()}
        old = self._recs
        added = sorted(k for k in new_rows if k not in old)
        removed = sorted(k for k in old if k not in new_rows)
        changed = sorted(k for k in new_rows if k in old and old[k].row != new_rows[k])
        return self.patch_rows(
            {k: new_rows[k] for k in added + changed}, removed, list(new_rows)
        )

    def patch_rows(
        self,
        rows: Mapping[str, Sequence[int]],
        removed_keys: Iterable[str],
        order: Sequence[str],
    ) -> dict:
        """增量行集更新：只给变更行与移除键（`order` 决定行集位次 `pos`）；返回本次统计。"""
        new_rows = {str(k): (int(v[0]), int(v[1]), int(v[2]), int(v[3])) for k, v in rows.items()}
        removed = sorted({str(k) for k in removed_keys})
        added = sorted(k for k in new_rows if k not in self._recs)
        changed = sorted(k for k in new_rows if k in self._recs and self._recs[k].row != new_rows[k])
        row_by_key = {k: rec.row for k, rec in self._recs.items()}
        row_by_key.update(new_rows)
        for k in removed:
            row_by_key.pop(k, None)

        # 整盘受影扩展面（Acorn Ace 在场）：星格面在 `_Rec.stars` 层并扩展，在场状态
        # 一变则全部行几何重估（受影件的主星格集随之变化）。
        want_acorn = any(int(r[0]) == self._acorn_gid for r in row_by_key.values())
        if want_acorn != self._acorn:
            self._acorn = want_acorn
            added = sorted(row_by_key)
            changed = []
            removed = sorted(k for k in self._recs if k not in row_by_key)

        touched: set = set()
        for k in removed:
            touched.update(self._recs[k].cells)
        for k in changed:
            touched.update(self._recs[k].cells)
        fresh: dict[str, _Rec] = {}
        for k in added + changed:
            rec = make_rec(k, row_by_key[k], acorn_ace=self._acorn)
            fresh[k] = rec
            touched.update(rec.cells)

        for k in added + changed:
            if k in self._recs:
                self._detach(self._recs[k])
        for k in removed:
            self._detach(self._recs.pop(k))
        for k in added + changed:
            self._recs[k] = fresh[k]
            self._attach(fresh[k])
        pos_of = {str(k): i for i, k in enumerate(order)}
        for k, rec in self._recs.items():
            rec.pos = pos_of[k]

        host_changed = self._refresh_hosts(touched, added + changed)
        for k in host_changed:
            touched.update(self._recs[k].cells)

        affected = set(added) | set(changed) | set(host_changed)
        for k, rec in self._recs.items():
            if k in affected:
                continue
            if any(cells & touched for _, cells in rec.stars):
                affected.add(k)
            elif any(cells & touched for _, cells in rec.step_cells):
                affected.add(k)
            elif rec.is_bag and bool(rec.cells & touched):
                affected.add(k)
        for k in list(removed) + sorted(affected):
            self._drop_src(k)

        recomputed = 0
        for k in sorted(affected):
            for ek, count in self._edges_of(k):
                self._edges[ek] = int(count)
                recomputed += 1
        card_dirty = bool(removed) or any(_touches_card(self._recs.get(k)) for k in added + changed)
        if card_dirty:
            for ek, count in self._card_edges():
                self._edges[ek] = int(count)
                recomputed += 1
        self.recomputed_edges += recomputed
        self.last_affected = tuple(sorted(set(removed) | affected))
        return {
            "added": len(added),
            "removed": len(removed),
            "changed": len(changed),
            "touched_cells": len(touched),
            "affected_src": len(affected),
            "recomputed_edges": recomputed,
            "host_changed": len(host_changed),
            "card_rebuilt": card_dirty,
        }

    def key_edges(self) -> tuple[tuple, ...]:
        """边表（实例键端点）：`(src, dst, kind, channel, gem_mode, socket_index, step,
        rank, delivery, scale, count)`。"""
        out = []
        for ek, count in self._edges.items():
            src, dst, kind, channel, gem_mode, socket_index, step, rank, delivery, scale = ek
            if src not in self._recs or dst not in self._recs:
                raise ObsEncodeError("L2 边端点不在当前行集内：%r→%r" % (src, dst))
            out.append(
                (
                    src,
                    dst,
                    kind,
                    channel,
                    gem_mode,
                    socket_index,
                    step,
                    rank,
                    delivery,
                    int(scale),
                    int(count),
                )
            )
        out.sort()
        return tuple(out)

    def canonical_keys(self) -> tuple[str, ...]:
        """实例规范序（`(gid, y, x, rot)` 升序；等值按当前行位次稳定）。"""
        return tuple(
            sorted(
                self._recs,
                key=lambda k: (
                    self._recs[k].gid,
                    self._recs[k].y,
                    self._recs[k].x,
                    self._recs[k].rot,
                    self._recs[k].pos,
                ),
            )
        )

    # ---- 格位索引 ----
    def _attach(self, rec: _Rec) -> None:
        for c in rec.cells:
            self._cell_keys.setdefault(c, set()).add(rec.key)
        self._adjust_filled(rec, 1)

    def _detach(self, rec: _Rec) -> None:
        for c in rec.cells:
            got = self._cell_keys.get(c)
            if got is not None:
                got.discard(rec.key)
                if not got:
                    del self._cell_keys[c]
        self._adjust_filled(rec, -1)

    def _adjust_filled(self, rec: _Rec, sign: int) -> None:
        if rec.is_bag:
            return
        for c in rec.active_cells:
            n = self._filled_n.get(c, 0) + int(sign)
            if n <= 0:
                self._filled_n.pop(c, None)
            else:
                self._filled_n[c] = n

    def _refresh_hosts(self, touched: Iterable[tuple[int, int]], moved: Sequence[str]) -> list[str]:
        """宝石镶嵌宿主重算（判据单源 `gem_anchor.hosts_of`：宝石行 `(x, y)` 等于宿主
        锚点即镶入，同锚点上限 = 宿主插槽数）。"""
        L = _l2()
        candidates = {k for k in moved if self._recs[k].is_gem}
        for c in touched:
            for k in self._cell_keys.get(c, ()):
                if self._recs[k].is_gem:
                    candidates.add(k)
        if not candidates:
            return []
        keys = sorted(self._recs)
        anchors = [self._recs[k].anchor for k in keys]
        gids = [self._recs[k].gid for k in keys]
        try:
            host_rows = GA.hosts_of(anchors, gids)
        except GA.GemAnchorError as exc:
            raise L.L2GraphError(str(exc)) from exc
        row_of = {k: i for i, k in enumerate(keys)}
        changed: list[str] = []
        for k in sorted(candidates):
            rec = self._recs[k]
            h = int(host_rows[row_of[k]])
            new_host = keys[h] if h >= 0 else None
            if new_host != rec.host:
                self._adjust_filled(rec, -1)
                rec.host = new_host
                self._adjust_filled(rec, 1)
                changed.append(k)
        return changed

    # ---- 边 ----
    def _drop_src(self, key: str) -> None:
        for ek in [ek for ek in self._edges if ek[0] == key]:
            del self._edges[ek]

    def edge_key(
        self,
        src: str,
        dst: str,
        kind: str,
        count: int,
        *,
        channel: str = "",
        gem_mode: str = "",
        socket_index: int = -1,
        step: int = -1,
        rank: int = -1,
        delivery: str = "",
        scale: int = -1,
    ) -> tuple:
        """边键（去重键）＋计数（`scale` = 归一分母，见 `sim/rel_channels.py`）。"""
        return (
            (
                src,
                dst,
                str(kind),
                str(channel),
                str(gem_mode),
                int(socket_index),
                int(step),
                int(rank),
                str(delivery),
                int(scale),
            ),
            int(count),
        )

    def _edges_of(self, key: str) -> list[tuple]:
        """单源出边（判据全部走 `layout/`：星格 `rel_star`、内容物 `rel_inside`、
        镶嵌 `rel_embed`、充能步与充能接收 `rel_charge_recv`；空包格与卡链在本类内
        直译既有判据）。

        背包类件只有内容物出边（`AffectsInside`）；镶入态宝石只有镶嵌出边（`embedded`）；
        其余件走星位四通道、空包格、充能步、充能接收。
        """
        L = _l2()
        rec = self._recs[key]
        out: list[tuple] = []
        if rec.is_bag:
            for j in RI.inside_edges_of(self._star_view, key, diag=self._diag):
                out.append(
                    self.edge_key(
                        key,
                        j,
                        L.LAYOUT_INSIDE,
                        1,
                        delivery=L.inside_delivery(rec.gid, self._recs[j].gid),
                    )
                )
            return out
        if rec.host is not None:
            mode, host, idx = RE.embed_of(self._star_view, key)
            if host is None:
                return out
            return [
                self.edge_key(
                    key, host, L.LAYOUT_EMBEDDED, 1, gem_mode=str(mode), socket_index=int(idx)
                )
            ]
        board = self._star_view
        for dst, ch_i, count in RS.star_edges_of(board, key, self._truth, diag=self._diag):
            out.append(self.edge_key(key, dst, L.STAR_LAYOUT_KINDS[ch_i], int(count)))
        stars = dict(rec.stars)
        for ch in L.OCCUPY_CHANNELS:
            cells = stars.get(ch) or frozenset()
            if not cells:
                continue
            ok, code = L.truth_of_edge(rec.gid, L.EDGE_EMPTY_SPACE, ch, L.BAG_CLASS_DST)
            if not ok:
                if code == L.DROP_EMPTY_DISPLAY:
                    self._diag["display_only"] += 1
                continue
            for j, o in list(self._recs.items()):
                if not o.is_bag:
                    continue
                hits = sum(1 for c in cells if c in o.cells and not self._filled_n.get(c, 0))
                if hits:
                    out.append(self.edge_key(key, j, L.LAYOUT_EMPTY_SPACE, int(hits), channel=ch))
        n_steps = 0
        for si, _cells in rec.step_cells:
            n_steps = max(n_steps, int(si) + 1)
        for si, cells in rec.step_cells:
            acc: dict[str, int] = {}
            for c in cells:
                j = RC.owner_of(self._charge_view, c)
                if j is None or j == key:
                    continue
                acc[j] = acc.get(j, 0) + 1
            for j, n in sorted(acc.items()):
                out.append(
                    self.edge_key(
                        key, j, L.LAYOUT_CHARGE_STEP, int(n), step=int(si), scale=int(n_steps)
                    )
                )
        for j, via in RC.charge_received_edges_of(
            self._charge_view, key, self._truth, diag=self._diag
        ):
            out.append(self.edge_key(key, j, L.LAYOUT_CHARGE_RECV, 1, channel=str(via)))
        return out

    def _card_edges(self) -> list[tuple]:
        """卡链边（甲板 → 链上卡；走链单源 `sim/combat_prepare.card_chain_walk`）。"""
        from .board_parse import parse_layout
        from .combat_prepare import card_chain_walk

        order = self.canonical_keys()
        rows = [
            [self._recs[k].gid, self._recs[k].x, self._recs[k].y, self._recs[k].rot] for k in order
        ]
        placed, _ = parse_layout(rows)
        if len(placed) != len(rows):
            raise ObsEncodeError("卡链面布局行被剔除（%d → %d）" % (len(rows), len(placed)))
        idx = [
            i
            for i, k in enumerate(order)
            if not self._recs[k].is_bag and self._recs[k].host is None
        ]
        items = [placed[i] for i in idx]
        deck_i, walk = card_chain_walk(items, lambda k: items[k].stars)
        if deck_i is None:
            return []
        return [
            self.edge_key(
                order[idx[deck_i]],
                order[idx[j]],
                "card_chain",
                1,
                rank=int(rank),
                scale=int(len(walk)),
            )
            for rank, j in enumerate(walk)
        ]

    # ---- 关系面（`sim/rel_channels.py` 取用） ----
    @property
    def star_board(self) -> MappingBoard:
        """实例键面的星格视图（`layout/rel_star.py::MappingBoard`）。"""
        return self._star_view

    @property
    def truth(self) -> Any:
        """星格真值表（`layout/star_truth.py` 单源）。"""
        return self._truth

    def note_undecided(self, why: Mapping[str, int], total: int) -> None:
        """登记全盘作用未决对（`sim/rel_channels.py::extra_edges` 写入，账本随编码输出）。"""
        self._undecided_why = {str(k): int(v) for k, v in sorted(why.items())}
        self._undecided_n = int(total)

    @property
    def rel_undecided(self) -> Mapping[str, int]:
        """全盘作用未决对的计数（首因键 → 条数；由 `sim/rel_channels.py` 写入）。"""
        return self._undecided_why

    @property
    def rel_undecided_n(self) -> int:
        return self._undecided_n


def full_cache(raw: Mapping[str, Any]) -> L2Cache:
    """按当前行集全量建缓存（初值；后续 `set_rows` 走增量）。"""
    cache = L2Cache()
    rows = board_rows(raw)
    keys = [rec_key(e) for e in board_entries(raw)]
    cache.set_rows({k: rows[i] for i, k in enumerate(keys)})
    return cache
