"""sim.obs_encode_patch —— 观测编码的增量补丁器（S5.1157）。

单源面：一张 `ObsEncoding` 的**增量维护**——给定上一态编码与本步 `FaceDelta`，只重算
受影响件，其余行按序位重排（序位变动不算重算）。全量路径 `sim/obs_encode.py::encode`
保持为初值与对拍基准，两者逐态指纹全等由回归与 `retain/bench_patch.py` 对拍。

**受影响面（逐段）**：
  * token 与数值面：`delta` 报出的实例号（`board_changed`／`storage_changed`）＋新增件；
    盘面件的 socket 宝石表逐件比对（镶入／取下会改宿主的 `gems` 与插槽占用）；
    商店槽按段内容逐槽比对（五槽，无属性面）。
  * 合成面：受影响件本身 ＋ 候选邻件集可能变化的件（格集相邻／socket 宝石／背包容器）；
    单件重算走 `obs_encode_craft` 的静态缓存。
  * 点级行：受影响件本身 ＋ 星格与受影响件占格相交的件。
  * 几何偏置与 4-邻接：盘面段整表重量（14×14 级，一次向量化）；L2 通道偏置按边表重建。
  * L2 图：`L2Cache.patch_rows` 只重算受影响源件的边。

**序位与身份**：token 不存序号（位次即身份）、点行按实例键归属（位置由 `PointTable.tokens`
平行给出），故「插入一件、其后全部移位」只改数组行的排列，不改记录。

**序位维持**：盘面段序的键是 `(y, x, instance_id)`（已镶宝石取宿主锚点，
`sim/lineup_std.py::board_entry_order` 同口径），本模块按受影响件重算键后整段排序。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np

from . import action_face as face
from . import lineup_std as LS
from . import rel_channels as rel_ch
from .obs_encode_craft import CraftItems, craft_item_of, recipe_rows
from .obs_encode_l2 import L2Cache, full_cache
from .obs_encode_patch_face import (
    board_geom,
    feat_of,
    meta_of,
    object_of,
    points_ledger,
    rows_of_keys,
)
from .obs_encode_points import PointTable, point_rows_of, point_tables
from .obs_encode_rows import _ledger_of, _storage_accounting, entry_gid, rec_key
from .obs_encode_schema import (
    FEAT_NAMES,
    K_BOARD,
    K_EMPTY,
    K_GLOBAL,
    K_OWNED,
    K_RECIPE,
    K_SHOP,
    K_TRADE_A,
    K_TRADE_B,
    OWNED_CAPACITY,
    POINT_FEAT_NAMES,
    POINT_FLAG_NAMES,
    ObsEncodeError,
)
from .obs_encode_tokens import L2Edge, ObsEncoding, Token, _recipe_token, _token_of_object
from .obs_encode_trade import trade_table, trade_tokens


class ObsPatch:
    """一张编码的增量维护：`FaceDelta` → 逐段补丁 → 新编码（与全量路径逐位相同）。

    `encoding` ＝最近一次产出（种子、补丁或整面重建）的编码，供上层在种子后直接取用。
    """

    def __init__(
        self,
        raw: Mapping[str, Any],
        enc: ObsEncoding,
        cache: L2Cache,
        *,
        points: bool = True,
        l2_channels: bool = True,
    ) -> None:
        self.cache = cache
        self.points_on = bool(points)
        self.l2_channels = bool(l2_channels)
        self.stats = {"steps": 0, "rebuilt_items": 0, "rebuilt_rows": 0, "affected": 0}
        self.reseed(raw, enc)

    # ---------------------------------------------------------------- 种子
    def reseed(self, raw: Mapping[str, Any], enc: ObsEncoding) -> None:
        """以上一态全量编码为起点，重建逐件缓存（每局一次／整面变动时一次）。"""
        entries = LS.board_entries_of(raw)
        self.encoding = enc
        self._raw = raw
        self._anchor_map = None
        self.board_iids = [int(e.get("instance_id", 0) or 0) for e in entries]
        self.storage_iids = [int(e.get("instance_id", 0) or 0) for e in raw.get("storage") or ()]
        self.n_board = len(self.board_iids)
        self.n_storage = len(self.storage_iids)
        self.board_pos = {iid: i for i, iid in enumerate(self.board_iids)}
        self.storage_pos = {iid: i for i, iid in enumerate(self.storage_iids)}
        self.owned = LS.owned_entries(raw)
        self.owned_pos = {item.instance_id: i for i, item in enumerate(self.owned)}
        self.n_owned = len(self.owned)
        self.n_held = min(self.n_owned, int(OWNED_CAPACITY))
        held_tok = {
            int(t.instance_id): t
            for t in enc.tokens[: self.n_held]
            if int(t.kind) == K_OWNED
        }
        self.craft = CraftItems()
        for entry in entries:
            rec = craft_item_of(entry)
            self.craft[rec.key] = rec
        self.craft.reindex()
        self.bx = [int(held_tok[iid].x) for iid in self.board_iids if iid in held_tok]
        self.by = [int(held_tok[iid].y) for iid in self.board_iids if iid in held_tok]
        self.bcells = [frozenset(held_tok[iid].cells) for iid in self.board_iids if iid in held_tok]
        self.tokens = enc.tokens
        self.feats = enc.feats
        self.kind = enc.kind
        self.gid = enc.gid
        self.iid = enc.instance_id
        self.geom_bias = enc.geom_bias
        self.geom_adj = enc.geom_adj
        self.rel_counts = enc.rel_counts
        self.rel_edges = enc.rel_edges
        self.pt_table = enc.points
        self.ledger = enc.ledger
        self.trade = enc.trade
        self.trade_key = self._trade_key_of(raw)
        self.shop_key = self._shop_key_of(raw)
        self.special = bool((raw.get("meta") or {}).get("choose_one_shop", False))
        self.meta = enc.meta
        self.pt_rows: dict[str, tuple] = {}
        self.pt_span: dict[str, tuple[int, int]] = {}
        if enc.points is not None:
            rows = enc.points.rows
            starts: dict[str, int] = {}
            for i, r in enumerate(rows):
                starts.setdefault(r.key, i)
            for key, start in starts.items():
                cnt = 0
                while start + cnt < len(rows) and rows[start + cnt].key == key:
                    cnt += 1
                self.pt_rows[key] = rows[start : start + cnt]
                self.pt_span[key] = (start, cnt)
        elif self.points_on:
            raise ObsEncodeError("点级列开启但全量编码未带点表——种子不可用")
        self.sig = {rec_key(e): self._sig_of(e) for e in entries}

    @staticmethod
    def _sig_of(entry: Mapping[str, Any]) -> tuple:
        """盘面件的属性面变更签名（动作连带改写的件由此捕获，不依赖 delta 报全）。

        含条目身份面（descriptor／name／price 与商店位）：`identify` 替换链会就地改写
        实例的 gid 与名，件号不变，只看 `attrs` 会漏。
        """
        attrs = entry.get("attrs") or {}
        return (
            tuple(attrs.get("bonded") or ()),
            attrs.get("cur_recipe"),
            tuple(attrs.get("recipe_progress") or ()),
            attrs.get("base"),
            bool(attrs.get("locked", False)),
            bool(attrs.get("fusing", False)),
            bool(attrs.get("available_for_crafting", False)),
            bool(attrs.get("ready_to_fuse", False)),
            tuple(attrs.get("gems") or ()),
            attrs.get("gem_host"),
            attrs.get("pd"),
            entry.get("descriptor"),
            str(entry.get("name") or ""),
            int(entry.get("price", 0) or 0),
            bool(entry.get("reserved", False)),
            bool(entry.get("bought", False)),
            bool(entry.get("on_sale", False)),
        )

    # ---------------------------------------------------------------- 取面
    def _anchors(self) -> dict[int, tuple[int, int]]:
        if self._anchor_map is None:
            self._anchor_map = {h.instance_id: h.anchor for h in LS.host_anchors(self._raw)}
        return self._anchor_map

    def _row_of(self, entry: Mapping[str, Any]) -> tuple[int, int, int, int]:
        """盘面条目 → 布局行（已镶宝石取宿主锚点位姿、`rot = GA.ANCHOR_ROT`）。"""
        from layout import gem_anchor as GA

        gid = entry_gid(entry)
        if gid < 0:
            raise ObsEncodeError(
                "盘面条目无 descriptor（name=%r）——行集要求逐行可解析"
                % (str(entry.get("name") or ""),)
            )
        if LS.socketed_of(entry):
            a = self._anchors().get(int(LS.socket_host_id_of(entry)))
            if a is None:
                raise ObsEncodeError("镶嵌态宝石条目（gid=%d）宿主不可定" % (int(gid),))
            return (int(gid), int(a[0]), int(a[1]), int(GA.ANCHOR_ROT))
        return (
            int(gid),
            int(entry.get("x", 0) or 0),
            int(entry.get("y", 0) or 0),
            int(entry.get("rot", 0) or 0),
        )

    @staticmethod
    def _shop_key_of(raw: Mapping[str, Any]) -> tuple:
        return tuple(
            (
                int(e.get("instance_id", 0) or 0),
                str(e.get("name") or ""),
                int(entry_gid(e)),
                int(e.get("sale_price", 0) or 0),
                bool(e.get("reserved", False)),
                bool(e.get("bought", False)),
                bool(e.get("on_sale", False)),
                str(e.get("pd") or ""),
                int(e.get("restock_from_gid", -1) or -1),
            )
            for e in (raw.get("shop") or ())
        )

    @staticmethod
    def _trade_key_of(raw: Mapping[str, Any]) -> tuple:
        trade = raw.get("trade") or {}
        face_map = (raw.get("meta") or {}).get("trade_face") or {}
        return (
            bool(trade.get("active", False)),
            str(trade.get("want_item") or ""),
            str(trade.get("give_item") or ""),
            str(face_map.get("give_data") or ""),
            float(face_map.get("chance", 0.0) or 0.0),
        )

    # ---------------------------------------------------------------- 整面重建
    def rebuild(self, raw: Mapping[str, Any], *, masks: Any = None) -> ObsEncoding:
        """整面变动（开战／熔断／交易换物／掩码校验请求）→ 全量路径重取并换种子。"""
        from .obs_encode import encode

        cache = full_cache(raw)
        enc = encode(
            raw,
            masks=masks,
            l2=cache,
            l2_channels=self.l2_channels,
            points=self.points_on,
        )
        self.cache = cache
        self.reseed(raw, enc)
        return enc

    # ---------------------------------------------------------------- 逐段补丁
    def step(self, raw: Mapping[str, Any], delta: Any) -> ObsEncoding:
        """一次动作增量 → 新编码（只重算受影响件，其余行按序位重排）。"""
        ledger = _ledger_of(raw)
        acct = _storage_accounting(raw)
        self._raw = raw
        self._anchor_map = None
        moved = {int(i) for i in delta.board_changed} | {int(i) for i in delta.storage_changed}
        old_craft = self.craft
        old_board_pos = self.board_pos
        old_storage_pos = self.storage_pos
        old_n_board, old_n_storage = self.n_board, self.n_storage
        old_shop = len(self.shop_key)
        items = (raw.get("board") or {}).get("items") or ()
        storage = raw.get("storage") or ()
        shop = raw.get("shop") or ()
        craft = CraftItems()
        board_iids: list[int] = []
        rebuilt: dict[int, Mapping[str, Any]] = {}
        entry_of: dict[int, Mapping[str, Any]] = {}
        touched: set = set()
        hit_rows: dict[str, Sequence[int]] = {}
        for entry in items:
            iid = int(entry.get("instance_id", 0) or 0)
            key = rec_key(entry)
            board_iids.append(iid)
            entry_of[iid] = entry
            sig = self._sig_of(entry)
            rec = old_craft.get(key)
            if rec is not None and iid not in moved and self.sig.get(key) == sig:
                craft[key] = rec
                continue
            if rec is not None:
                touched |= rec.cells
            rec = craft_item_of(entry)
            craft[key] = rec
            rebuilt[iid] = entry
            self.sig[key] = sig
            hit_rows[key] = self._row_of(entry)
            touched |= rec.cells
        craft.reindex()
        gone = [k for k in old_craft if k not in craft]
        for key in gone:
            touched |= old_craft[key].cells
        if gone:
            for key in gone:
                self.sig.pop(key, None)
        # 宿主位姿变化 ⇒ 已镶宝石的序位键与布局行随之变化（其行取宿主锚点）
        sockets: dict[int, list[int]] = {}
        for iid, entry in entry_of.items():
            host = (entry.get("attrs") or {}).get("gem_host")
            if host is not None:
                sockets.setdefault(int(host), []).append(iid)
        pending = list(rebuilt)
        while pending:
            host = pending.pop()
            for gem in sockets.get(host, ()):
                if gem in rebuilt:
                    continue
                entry = entry_of[gem]
                rebuilt[gem] = entry
                hit_rows[rec_key(entry)] = self._row_of(entry)
                touched |= frozenset((int(c[0]), int(c[1])) for c in (entry.get("cells") or ()))
                pending.append(gem)
        board_iids.sort()
        board_entry_index = {iid: i for i, iid in enumerate(board_iids)}
        order_keys = ["i%d" % iid for iid in board_iids]
        self.cache.patch_rows(hit_rows, gone, order_keys)
        # 受影响格集：本步改写件的格 ＋ L2 侧判定受影响的源件格（含几何重定位的镶嵌宝石）
        hot = set(touched)
        for key in self.cache.last_affected:
            rec = self.cache.recs.get(key)
            if rec is not None:
                hot |= rec.cells
        zone = set(hot)
        for cx, cy in hot:
            zone.update(((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)))
        # ---- 合成面：本步改写件（配方段按当前盘面与商店整段重建）
        changed_keys = {"i%d" % iid for iid in rebuilt}
        # ---- 点级行（先算：token 列要用它；只覆盖进 token 表的盘面件）
        order_keys = ["i%d" % iid for iid in board_iids]
        points, fresh_point_keys = self._patch_points(
            raw,
            board_iids,
            order_keys,
            hot,
            craft,
            changed_keys,
            {"i%d" % iid: entry_gid(entry_of[iid]) for iid in board_iids},
        )
        point_rebuilt = {int(k[1:]) for k in fresh_point_keys}
        # ---- token 面（已拥有物品按获得序混排后整段重建序号；只重算受影响件）
        old_tokens = self.tokens
        old_owned_pos = self.owned_pos
        old_n_held = self.n_held
        shop_key = self._shop_key_of(raw)
        shop_hit = shop_key != self.shop_key
        special = bool((raw.get("meta") or {}).get("choose_one_shop", False))
        special_hit = special != self.special
        n_board = len(board_iids)
        storage_iids = [int(e.get("instance_id", 0) or 0) for e in storage]
        n_storage = len(storage_iids)
        n_shop = len(shop)
        storage_entry = {int(e.get("instance_id", 0) or 0): i for i, e in enumerate(storage)}
        storage_by_iid = {int(e.get("instance_id", 0) or 0): e for e in storage}
        owned: list[tuple[int, int, Mapping[str, Any]]] = [
            (iid, face.WHERE_BOARD, entry_of[iid]) for iid in board_iids
        ] + [(iid, face.WHERE_STORAGE, storage_by_iid[iid]) for iid in storage_iids]
        owned.sort(key=lambda t: int(t[0]))
        n_owned = len(owned)
        n_held = min(n_owned, int(OWNED_CAPACITY))
        n_folded = n_owned - n_held
        held = owned[:n_held]
        tok_pos = {iid: i for i, (iid, _w, _e) in enumerate(held)}
        trade_key = self._trade_key_of(raw)
        trade = self.trade if trade_key == self.trade_key else trade_table(raw)
        blocks: dict[str, tuple] = {}
        if points is not None:
            rows = points.rows
            start = 0
            while start < len(rows):
                key = rows[start].key
                end = start
                while end < len(rows) and rows[end].key == key:
                    end += 1
                blocks[key] = rows[start:end]
                start = end
        tokens: list[Token] = []
        new_feat: dict[int, np.ndarray] = {}
        new_meta: dict[int, tuple[int, int, int]] = {}
        for pos, (iid, where, entry) in enumerate(held):
            old_at = old_owned_pos.get(iid, -1)
            old_tok = old_tokens[old_at] if 0 <= old_at < old_n_held else None
            # 身份面（gid／名／价）可被 identify 替换链就地改写：变化即重建 token
            face_sig = (
                entry_gid(entry),
                str(entry.get("name") or ""),
                int(entry.get("price", 0) or 0),
                bool(entry.get("reserved", False)),
                bool(entry.get("bought", False)),
                bool(entry.get("on_sale", False)),
            )
            old_sig = (
                (
                    int(old_tok.gid),
                    old_tok.name,
                    int(old_tok.price),
                    bool(old_tok.reserved),
                    bool(old_tok.bought),
                    bool(old_tok.on_sale),
                )
                if old_tok is not None
                else None
            )
            reuse = (
                iid not in rebuilt
                and iid not in moved
                and iid not in point_rebuilt
                and old_tok is not None
                and old_sig == face_sig
            )
            if reuse:
                tokens.append(old_tok)
                continue
            gid = entry_gid(entry)
            idx = board_entry_index[iid] if where == face.WHERE_BOARD else storage_entry[iid]
            tok = _token_of_object(
                object_of(where, idx, iid, entry.get("name"), gid),
                entry,
                ledger,
            )
            tokens.append(tok)
            new_feat[pos] = feat_of(
                tok,
                raw,
                ledger,
                points=blocks.get("i%d" % iid, ()),
                n_folded=n_folded,
                trade=trade,
            )
            new_meta[pos] = (K_OWNED, gid, iid)
        for slot, entry in enumerate(shop):
            pos = n_held + slot
            if not shop_hit:
                tok = old_tokens[old_n_held + slot]
                tokens.append(tok)
                if special_hit:
                    new_feat[pos] = feat_of(
                        tok, raw, ledger, slot, n_folded=n_folded, trade=trade
                    )
                continue
            gid = entry_gid(entry)
            iid = int(entry.get("instance_id", 0) or 0)
            tok = _token_of_object(
                object_of(face.WHERE_SHOP, slot, iid, entry.get("name"), gid), entry, ledger
            )
            tokens.append(tok)
            new_feat[pos] = feat_of(tok, raw, ledger, slot, n_folded=n_folded, trade=trade)
            new_meta[pos] = (K_SHOP, gid, iid)
        tokens.append(old_tokens[old_n_held + old_shop])
        tokens.append(old_tokens[old_n_held + old_shop + 1])
        trade_a, trade_b = trade_tokens(trade)
        tokens.append(trade_a)
        tokens.append(trade_b)
        recipe_stats: dict[str, int] = {}
        recipes = recipe_rows(raw, craft, stats=recipe_stats)
        recipe_tokens = [_recipe_token(row) for row in recipes]
        tokens.extend(recipe_tokens)
        tokens.append(old_tokens[-1])
        n_new = len(tokens)
        tail = n_held + n_shop
        new_feat[tail + 2] = feat_of(trade_a, raw, ledger, n_folded=n_folded, trade=trade)
        new_feat[tail + 3] = feat_of(trade_b, raw, ledger, n_folded=n_folded, trade=trade)
        for i, tok in enumerate(recipe_tokens):
            new_feat[tail + 4 + i] = feat_of(tok, raw, ledger)
        new_feat[n_new - 1] = feat_of(tokens[-1], raw, ledger, n_folded=n_folded, trade=trade)
        # 表尾各段的身份面随本态取值：交易两行的 gid 由 `trade_table` 给出（开／关交易会变），
        # 空对象、全部盘面物品与全局行恒为定值；不覆盖会让数组面停在上一态的置换值上。
        new_meta[tail] = (K_EMPTY, -1, 0)
        new_meta[tail + 1] = (K_BOARD, -1, 0)
        new_meta[tail + 2] = (K_TRADE_A, int(trade.gid[0]), 0)
        new_meta[tail + 3] = (K_TRADE_B, int(trade.gid[1]), 0)
        for i, tok in enumerate(recipe_tokens):
            new_meta[tail + 4 + i] = (K_RECIPE, int(tok.gid), 0)
        new_meta[n_new - 1] = (K_GLOBAL, -1, 0)
        # ---- 数组装配（序位重排 + 受影响行覆盖）
        perm: list[int] = []
        for iid, _w, _e in held:
            old_at = old_owned_pos.get(iid, -1)
            perm.append(old_at if 0 <= old_at < old_n_held else -1)
        perm += [old_n_held + s for s in range(min(n_shop, old_shop))]
        perm += [-1] * max(0, n_shop - old_shop)
        perm += [old_n_held + old_shop]
        perm += [old_n_held + old_shop + 1]
        perm += [old_n_held + old_shop + 2, old_n_held + old_shop + 3]
        perm += [-1] * len(recipe_tokens)
        perm.append(len(old_tokens) - 1)
        old_idx = np.fromiter(perm, dtype=np.intp, count=n_new)
        old_idx[old_idx < 0] = 0
        feats = self.feats[old_idx]
        kinds = self.kind[old_idx]
        gids = self.gid[old_idx]
        iids = self.iid[old_idx]
        for pos, row in new_feat.items():
            feats[pos] = row
        for pos, (kind, gid, iid) in new_meta.items():
            kinds[pos] = kind
            gids[pos] = gid
            iids[pos] = iid
        # ---- 几何面（盘面段整表重量；只覆盖进 token 表的盘面件）
        board_held = [iid for iid in board_iids if iid in tok_pos]
        xs: list[int] = []
        ys: list[int] = []
        cells: list[frozenset] = []
        for iid in board_held:
            at = old_board_pos.get(iid, -1)
            xs.append(self.bx[at] if 0 <= at < len(self.bx) else 0)
            ys.append(self.by[at] if 0 <= at < len(self.by) else 0)
            cells.append(self.bcells[at] if 0 <= at < len(self.bcells) else frozenset())
        for i, iid in enumerate(board_held):
            tok = tokens[tok_pos[iid]]
            if iid in rebuilt or iid not in old_board_pos:
                xs[i], ys[i] = int(tok.x), int(tok.y)
                cells[i] = frozenset(tok.cells)
        geom_bias, geom_adj = board_geom(
            xs, ys, cells, n_new, [tok_pos[iid] for iid in board_held]
        )
        # ---- 关系面（全部关系记录 → token 端点；单源 `sim/rel_channels.all_edges`）
        edges: tuple[L2Edge, ...] = ()
        rel_counts = None
        rel_records: tuple[dict, ...] = ()
        rel_ledger: dict[str, Any] = {}
        if self.l2_channels:
            skipped: dict[str, int] = {}
            edges = rel_ch.all_edges(raw, self.cache, tokens, recipes, skipped=skipped)
            overflow: dict = {}
            rel_counts = rel_ch.rel_tensor(edges, n_new, overflow=overflow)
            rel_ledger = rel_ch.channel_ledger(
                edges, undecided=self.cache.rel_undecided, overflow=overflow
            )
            rel_ledger["undecided_n"] = int(self.cache.rel_undecided_n)
            rel_ledger["craft_folded"] = int(skipped.get("craft_folded", 0))
            rel_records = rel_ch.rel_records(edges, [int(t.instance_id) for t in tokens])
        meta = meta_of(
            self.meta,
            raw,
            acct,
            {
                "owned": n_owned,
                "owned_tokens": n_held,
                "owned_board": sum(1 for _iid, w, _e in held if w == face.WHERE_BOARD),
                "owned_storage": sum(1 for _iid, w, _e in held if w == face.WHERE_STORAGE),
                "shop": n_shop,
                "recipe": len(recipe_tokens),
                "recipe_candidates": int(recipe_stats.get("candidates", 0)),
            },
            n_new,
            len(edges),
            rel_ledger,
            trade.active,
            0 if points is None else points.n_rows,
            None if points is None else points.ledger,
            {"step": self.stats["steps"] + 1, "reused": False, "rebuilt": len(new_feat)},
        )
        self.bx, self.by, self.bcells = xs, ys, cells
        self.tokens = tuple(tokens)
        self.feats = feats
        self.kind = kinds
        self.gid = gids
        self.iid = iids
        self.geom_bias = geom_bias
        self.geom_adj = geom_adj
        self.rel_counts = rel_counts
        self.rel_edges = edges
        self.rel_records = rel_records
        self.rel_ledger = rel_ledger
        self.pt_table = points
        self.ledger = ledger
        self.meta = meta
        self.board_iids = board_iids
        self.storage_iids = storage_iids
        self.n_board, self.n_storage = n_board, n_storage
        self.board_pos = {iid: i for i, iid in enumerate(board_iids)}
        self.storage_pos = {iid: i for i, iid in enumerate(storage_iids)}
        self.owned_pos = {iid: i for i, (iid, _w, _e) in enumerate(owned)}
        self.n_owned, self.n_held = n_owned, n_held
        self.craft = craft
        self.shop_key = shop_key
        self.special = special
        self.trade = trade
        self.trade_key = trade_key
        self.stats = {
            "steps": self.stats["steps"] + 1,
            "rebuilt_items": len(rebuilt),
            "rebuilt_rows": len(new_feat),
            "affected": len(changed_keys),
        }
        self.encoding = ObsEncoding(
            tokens=self.tokens,
            kind=kinds,
            gid=gids,
            instance_id=iids,
            feats=feats,
            feat_names=FEAT_NAMES,
            geom_bias=geom_bias,
            geom_adj=geom_adj,
            rel_counts=rel_counts,
            rel_edges=edges,
            rel_records=rel_records,
            rel_ledger=rel_ledger,
            ledger=ledger,
            meta=meta,
            points=points,
            trade=trade,
        )
        return self.encoding

    # ---------------------------------------------------------------- 点级行
    def _patch_points(
        self,
        raw: Mapping[str, Any],
        board_iids: Sequence[int],
        order_keys: Sequence[str],
        touched: set,
        craft: CraftItems,
        forced: set,
        gid_by_key_in: Mapping[str, int],
    ) -> tuple[Any, tuple[str, ...]]:
        """点级行：只重算受影响件（本步改写件与星格被波及件），其余块按序位搬运。

        返回（新点表, 本步重算过点行的实例键）——后者同时决定哪些件的 token 数值行要
        连同 A13 列一起重建。已镶入宿主的宝石不进点表
        （`sim/obs_encode_points.py::point_table` 同口径）；超容量件（不在 token 表内）
        不进点表，其旧行随序位重排自然消失。
        """
        if not self.points_on or self.pt_table is None:
            return None, ()
        owned_iids = sorted(
            list(board_iids)
            + [int(e.get("instance_id", 0) or 0) for e in raw.get("storage") or ()]
        )
        held = {iid: i for i, iid in enumerate(owned_iids[: int(OWNED_CAPACITY)])}
        keys = [k for k in order_keys if int(k[1:]) in held]
        token_index = [held[int(k[1:])] for k in keys]
        recs = self.cache.recs
        old_rows = self.pt_rows
        old_span = self.pt_span
        gid_by_key = dict(gid_by_key_in)
        fresh: dict[str, tuple] = {}
        for iid in board_iids:
            key = "i%d" % iid
            if key not in keys:
                continue
            crec = craft.get(key)
            if crec is not None and crec.socketed:
                fresh[key] = ()
                continue
            rec = recs.get(key)
            if rec is None:
                fresh[key] = ()
                continue
            gid = int(gid_by_key.get(key, rec.gid))
            if key not in old_rows or key in forced or gid != int(rec.gid):
                fresh[key] = point_rows_of(self.cache, key, gid=gid)
                continue
            for _ch, cells in rec.stars:
                if cells & touched:
                    fresh[key] = point_rows_of(self.cache, key, gid=gid)
                    break
        rows, tokens, values, flags = rows_of_keys(
            keys,
            token_index,
            fresh,
            old_rows,
            old_span,
            self.pt_table,
            len(POINT_FEAT_NAMES),
            len(POINT_FLAG_NAMES),
        )
        n_items = 0
        new_rows: dict[str, tuple] = {}
        new_span: dict[str, tuple[int, int]] = {}
        pos = 0
        for key in keys:
            block = fresh.get(key)
            if block is None:
                block = old_rows.get(key, ())
            if block:
                new_rows[key] = block
                new_span[key] = (pos, len(block))
                n_items += 1
            pos += len(block)
        self.pt_rows = new_rows
        self.pt_span = new_span
        self.pt_table = PointTable(
            rows=rows,
            tokens=tokens,
            pid_order=self.pt_table.pid_order,
            values=values,
            flags=flags,
            ledger=points_ledger(rows, n_items, self.pt_table.ledger),
        )
        return self.pt_table, tuple(fresh)
