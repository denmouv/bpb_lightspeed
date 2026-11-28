"""sim.obs_layout —— 布局 JSON 编解码、实例装配与引用体检（S5.1151）。

单源面：布局 JSON（`m6.layout.v2`，sim ↔ env 双向可逆载体：`sim_board_to_json`／
`layout_json_to_rows`／`layout_json_to_sim_items`／`layout_json_of_placements`）、raw obs 盘面
条目 → M4 行（`obs_board_to_rows`）、条目 → 实例记录（`obs_instances_from_items`）与引用越界
读数（`ref_scope_stats`）。raw obs 的逐段投影见 `sim/obs_board.py`，全局面解析量见
`sim/obs_global.py`；对外入口仍是 `sim/obs.py`。
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from .board_state import gid_of
from .combat_prepare import card_chain_positions
from .crafting import recipe_key, types_of

if TYPE_CHECKING:  # 仅类型面（S5.1251 投影面去引擎）
    from .run_engine import RunEngine

# ======================================================================
# 布局 JSON（schema：m6.layout.v2 —— sim ↔ env 双向可逆载体；attrs=实例属性面）
# ======================================================================


def sim_board_to_json(eng: RunEngine, *, include_storage: bool = False) -> dict[str, Any]:
    """sim 棋盘 → 布局 JSON（schema m6.layout.v2；键序冻结 test 锁）。

    items 序 = BoardItem 列表序（add 序）；bag/placed 结构面齐，`attrs` =
    **唯一实例属性面**（S5.324：pd 环持久位 / locked 锁态 / gems socket
    宝石名列表；S5.329 批 5 扩展：fusing / bonded / base / gem_host /
    deck / chain_position；只放已定值）；`uid` 为实例身份键。
    include_storage=True 时 storage（placed=False）条目同入（挂载区面
    也参与 JSON 载体——env storage 段 ↔ sim storage 可逆）。
    """
    out: dict[str, Any] = {"schema": "m6.layout.v2", "items": []}
    chains = _card_chains(eng.board.items)
    for it in eng.board.items:
        if it.placed or include_storage:
            attrs = _item_attrs_json(it, chain=chains.get(it.uid))
            out["items"].append(
                {
                    "uid": it.uid,
                    "gid": gid_of(it.identifier),
                    "name": it.identifier,
                    "x": it.x,
                    "y": it.y,
                    "rot": it.rot,
                    "bag": bool(it.is_bag),
                    "placed": bool(it.placed),
                    "attrs": attrs,
                }
            )
    return out


def _card_chains(items: list[Any]) -> dict[str, tuple[str, int]]:
    """棋盘条目序列 → {卡 uid: (甲板 uid, chainPosition)}（仅 placed 面走链）。

    无甲板 → {}（零开销：先做 identifier 速查）。走链实现 = `sim.combat_prepare`
    `card_chain_positions`（DeckofCards.gd:35-56 单一语义）。
    """
    placed = [it for it in items if getattr(it, "placed", True)]
    if not any(it.identifier == "Deck of Cards" for it in placed):
        return {}
    return card_chain_positions(placed)


def _ref_id(uid: str) -> int:
    """引用 uid → 本投影身份键（= obs `instance_id`；不可解析 → 硬报错）。"""
    n = _uid_int(str(uid))
    if not n:
        raise ValueError(f"实例引用 uid 不可解析: {uid!r}")
    return n


def _item_attrs_json(it, chain: tuple[str, int] | None = None) -> dict[str, Any]:
    """BoardItem → 实例属性 JSON（载体 schema，只放已定值）。

    键集（S5.329 批 5；消费方 `layout.instance_model` 属性构造器；
    互引键值 = **instance_id 整数面**（同 obs 条目 `instance_id`）：
      pd              环持久位（PD_RING_NAMES 族；创建点定型）
      locked/fusing   锁态/熔炼态（bool，恒发——两态均已在 BoardItem 定型）
      bonded/base     本物作 base 的配料 instance_id 表 / 本物挂的 base id（None=未挂）
      gems            宿主侧 socket 宝石名列表（B4 数据面；非空才发）
      gem_host        宝石侧宿主 instance_id（None=未入槽；镶嵌态 = 宿主 id，
                      S5.1136 宝石实例面：装载后仍在本条目表内、occ 为空）
      deck/chain_position  卡牌：甲板 instance_id（None=不在链上）+ 链位
                      （chain=None 且 placed → 无甲板/不在链上：deck=None、
                      chain_position=-1，同 Card.notifyChainPosition(-1)；
                      chain=None 且未 placed → 只发 deck=None，链位读面不存在）
      cur_recipe      配方串（`crafting.recipe_key` 形态 `base+料>产物`；None=无配方）
      recipe_progress [已绑料数, 配方料数]（无配方 → 料数 0）
      ready_to_fuse / available_for_crafting  两个派生布尔（引擎谓词直读）
    """
    attrs: dict[str, Any] = {}
    pd = it.pd  # 环持久位（S5.324 批 4：创建点定型单源）
    if isinstance(pd, str) and pd:
        attrs["pd"] = pd
    attrs["locked"] = bool(it.locked)
    attrs["fusing"] = bool(it.fusing)
    attrs["bonded"] = [_ref_id(u) for u in it.bond.bonded]
    attrs["base"] = None if it.bond.bound_to is None else _ref_id(it.bond.bound_to)
    gems = list(getattr(it, "gems", ()) or ())
    if gems:
        attrs["gems"] = gems
    if getattr(it, "is_gem", False):
        host = getattr(it, "socket_host", None)
        attrs["gem_host"] = None if host is None else _ref_id(str(host))
    if "Card" in types_of(it.identifier):
        if chain is not None:
            attrs["deck"] = _ref_id(chain[0])
            attrs["chain_position"] = int(chain[1])
        elif it.placed:
            attrs["deck"] = None
            attrs["chain_position"] = -1
        else:
            attrs["deck"] = None
    # ---- 合成派生面（S5.1123）：curRecipe／配方进度／readyToFuse／isAvailableForCrafting
    # 取导出而非反推：bond 图贪心绑定依赖放置序（CraftingManager pending 序），公开状态
    # 不含该历史；Recombobulator 无 CSV 配方却可 readyToFuse（bonded 非空／自身非他人
    # 原料），反推必错。`recipe_progress` = [已绑料数, 配方料数]（无配方 → 料数 0）。
    rec = it.cur_recipe
    attrs["cur_recipe"] = None if rec is None else recipe_key(rec)
    attrs["recipe_progress"] = [len(it.bond.bonded), (rec.n_ingredients if rec is not None else 0)]
    attrs["ready_to_fuse"] = bool(it.ready_to_fuse())
    attrs["available_for_crafting"] = bool(it.is_available_for_crafting())
    return attrs


def layout_json_to_rows(js: dict[str, Any]) -> list[list[int]]:
    """布局 JSON → M4 rows [[gid,x,y,rot],...]（parse_layout 直喂）。"""
    rows: list[list[int]] = []
    for it in js.get("items", []):
        if not it.get("placed", True):
            continue  # storage 条目不入战斗布局面
        rows.append([int(it["gid"]), int(it["x"]), int(it["y"]), int(it["rot"])])
    return rows


def layout_json_to_sim_items(js: dict[str, Any]) -> list[dict[str, Any]]:
    """布局 JSON → sim 棋盘条目创建参数（PlayerBoard.add_item 直喂）。

    attrs.pd（环持久位）随行携带（S5.324 批 4）；缺失不入键（add_item
    对环无 pd 时会硬错/当场擩定）。
    """
    out = []
    for it in js.get("items", []):
        attrs = it.get("attrs") or {}
        entry = {
            "identifier": str(it.get("name") or ""),
            "x": int(it["x"]),
            "y": int(it["y"]),
            "rot": int(it["rot"]),
            "to_storage": not bool(it.get("placed", True)),
        }
        pd = attrs.get("pd") if isinstance(attrs, dict) else None
        if isinstance(pd, str) and pd:
            entry["pd"] = pd
        out.append(entry)
    return out


def layout_json_of_placements(placements) -> dict[str, Any]:
    """board_parse.PlacedItem 列表 → 布局 JSON（M4 布局 ↔ sim 布局 JSON
    可逆载体；rows() 无 uid/bag/gems 面）。"""
    out: dict[str, Any] = {"schema": "m6.layout.v2", "items": []}
    for p in placements:
        out["items"].append(
            {
                "gid": p.gid,
                "name": p.identifier,
                "x": p.x,
                "y": p.y,
                "rot": p.rot,
                "bag": bool(p.is_bag),
                "placed": True,
                "attrs": {},
            }
        )
    return out


def obs_board_to_rows(raw_board: dict[str, Any]) -> list[list[int]]:
    """raw obs board.items → M4 rows（训练栈 layout_from_raw 几何等价面：
    board.items 的 descriptor/x/y/rot 直读，行序 (y,x) 稳定——与
    env._build_target_pool_v5 board 段同排序）。"""
    items = raw_board.get("items", []) or []
    rows = []
    for bi in sorted(items, key=lambda b: (int(b.get("y", 0)), int(b.get("x", 0)))):
        d_raw = bi.get("descriptor")
        if d_raw is None or d_raw == "":
            d_raw = -1
        d = int(d_raw)
        if d < 0:
            continue  # gid 0（Stone）是合法 descriptor，不跳过
        rows.append(
            [d, int(bi.get("x", 0) or 0), int(bi.get("y", 0) or 0), int(bi.get("rot", 0) or 0)]
        )
    return rows


def _is_chess_piece_gid(gid: int) -> bool:
    """gid 是否 Chess Piece（CSV type 列；pieceColor 只对棋子有语义）。"""
    from layout.item_data_csv import row_by_id

    row = row_by_id(int(gid))
    return bool(row) and str(row.get("type") or "") == "Chess Piece"


def obs_instances_from_items(items: Any, *, prefix: str = "b") -> list[Any]:
    """raw obs board/storage 条目列表 → 与 `obs_board_to_rows` **同序**的实例
    记录列表（S5.324 批 4：激活图/评分面实例装配的唯一入口）。

    数据面（**无条件装配**：条目带什么属性就装什么属性；缺 → 对应属性不下发，
    谓词引擎 _RT 兜底为 U）：
      - uid = `{prefix}{instance_id}`；instance_id 缺失（0）→ `{prefix}#{i}`
        （canonical 序）；
      - gid/name 直读（descriptor 缺省/为负 → 该行 None；**gid 0（Stone）
        是合法 descriptor**——`bpb_gid_mapping stone=0`，不因假值被吐）；
      - rot 合法 → faceDirection；name 非空 → pieceColor（ChessPiece 语义）；
      - attrs.pd（环持久位）→ ringTypes/effectDict/gainedStacks；
      - attrs.locked / attrs.fusing → locked / fusing；attrs.locked 缺省时
        读条目顶层 `locked`（真机 obs 载体面，AIBridge v2.0/S5.36）；
      - attrs.bonded（配料 uid 表）+ attrs.base（挂的 base uid）→
        bondedIngredients / bondedBaseItem / bound（引用解到同盘实例）；
      - attrs.gem_host（宿主 uid | None）→ 宝石 socket：宿主 → _Inst（带
        `isWeapon`（CSV types → Item.gd:955-956）+ `getItem` 自引用供
        `socket.getItem()` 链）；None=未入槽；
      - attrs.gems → 宿主侧 socket_gems（宝石名列表；B4 数据面）；
      - attrs.deck / attrs.chain_position（卡牌）→ deck / chainPosition；
      - placed（条目 `placed` 键；缺省 True）。
    引用越界（bonded/base/gem_host/deck 指向不在本批次内的 uid；S5.329 批 5
    实证 sim `bond.bonded` 可含已移除 uid——`run_engine` 的 fuse/consume 直接
    `board.remove_item`，不经 crafting 清链）→ **该面整体不下发**（bond =
    `bondedIngredients`/`bondedBaseItem`/`bound` 三键同撤；gem = `socket`；
    卡 = `deck`/`chainPosition`）——保守 U，三值语义不变；越界逐条计入
    `REF_OUT_OF_SCOPE`（`ref_scope_stats()` 读数，禁静默丢弃）。
    """
    from layout.instance_model import InstanceRef, is_weapon_gid, socket_host_attrs

    ordered = sorted(items, key=lambda b: (int(b.get("y", 0) or 0), int(b.get("x", 0) or 0)))
    refs: list[Any] = [None] * len(ordered)
    by_uid: dict[str, Any] = {}
    # ---- pass 1：实体面（uid/gid/rot/花色/环/泊位/宝石宿主名面） ----
    for i, bi in enumerate(ordered):
        d_raw = bi.get("descriptor")
        if d_raw is None or d_raw == "":
            d_raw = -1
        d = int(d_raw)
        if d < 0:
            continue
        iid = int(bi.get("instance_id", 0) or 0)
        uid = f"{prefix}{iid}" if iid else f"{prefix}#{i}"
        ref = InstanceRef(uid, d, {}, True)
        rot = bi.get("rot")
        if rot is not None:
            try:
                from layout.instance_model import face_direction_attrs

                ref.attrs.update(face_direction_attrs(int(rot)))
            except Exception:  # noqa: BLE001 —— rot 非法 → 不下发（U 兜底）
                pass
        name = str(bi.get("name") or "")
        if name and _is_chess_piece_gid(d):
            from layout.instance_model import piece_color_attrs

            ref.attrs.update(piece_color_attrs(name))
        attrs = bi.get("attrs") or {}
        if not isinstance(attrs, dict):
            attrs = {}
        if attrs.get("pd"):
            from layout.instance_model import ring_attrs_from_pd
            from sim.item_actions import _ring_num_effects

            try:
                ref.attrs.update(ring_attrs_from_pd(str(attrs["pd"]), _ring_num_effects(name)))
            except Exception:  # noqa: BLE001 —— 非环/解码失败：不下发
                pass
        if "locked" in attrs:
            ref.attrs["locked"] = bool(attrs["locked"])
        elif "locked" in bi:
            # 真机 obs（AIBridge v2.0/35：条目顶层 locked=isLocked()）——
            # attrs 载体缺省时按顶层消费（sim obs 恒有 attrs.locked，不走此支）
            ref.attrs["locked"] = bool(bi["locked"])
        if "fusing" in attrs:
            ref.attrs["fusing"] = bool(attrs["fusing"])
        gems = attrs.get("gems")
        if gems:
            ref.attrs["socket_gems"] = [str(g) for g in gems]
        parked = bi.get("placed")
        ref.placed = True if parked is None else bool(parked)
        refs[i] = ref
        by_uid[uid] = ref
    # ---- pass 2：互引面（bond 链 / 宝石 socket / 卡链——前向引用安全） ----
    # 引用体检（S5.329 批 5）：任一面出现本批次外引用 → **该面整体不下发**
    # （保守 U）+ 计数（禁静默）。
    for i, bi in enumerate(ordered):
        ref = refs[i]
        if ref is None:
            continue
        attrs = bi.get("attrs") or {}
        if not isinstance(attrs, dict):
            attrs = {}
        if "bonded" in attrs or "base" in attrs:
            bonded_ids = [int(u) for u in (attrs.get("bonded") or [])]
            bad = [u for u in bonded_ids if not _ref_ok(by_uid, prefix, ref.uid, "bonded", u)]
            base_uid = attrs.get("base")
            base_id = int(base_uid) if base_uid else None
            if base_id is not None and not _ref_ok(by_uid, prefix, ref.uid, "base", base_id):
                bad.append(base_id)
            if not bad:
                bonded = [by_uid[f"{prefix}{u}"] for u in bonded_ids]
                base = None if base_id is None else by_uid[f"{prefix}{base_id}"]
                ref.attrs["bondedIngredients"] = [r.to_inst() for r in bonded]
                ref.attrs["bondedBaseItem"] = None if base is None else base.to_inst()
                ref.attrs["bound"] = base_id is not None
        if "gem_host" in attrs:
            host_uid = attrs.get("gem_host")
            host_id = int(host_uid) if host_uid else None
            if host_id is None or _ref_ok(by_uid, prefix, ref.uid, "gem_host", host_id):
                host = None if host_id is None else by_uid[f"{prefix}{host_id}"]
                if host is not None:
                    is_weapon = bool(is_weapon_gid(host.gid))
                    host.attrs.update(socket_host_attrs(is_weapon=is_weapon))
                    host.attrs["getItem"] = host.to_inst()
                from layout.instance_model import gem_socket_attrs

                ref.attrs.update(gem_socket_attrs(host))
        if "deck" in attrs:
            deck_uid = attrs.get("deck")
            deck_id = int(deck_uid) if deck_uid else None
            if deck_id is None or _ref_ok(by_uid, prefix, ref.uid, "deck", deck_id):
                deck = None if deck_id is None else by_uid[f"{prefix}{deck_id}"]
                ref.attrs["deck"] = None if deck is None else deck.to_inst()
                if "chain_position" in attrs:
                    ref.attrs["chainPosition"] = int(attrs["chain_position"])
    return refs


# 引用越界诊断（S5.329 批 5）：key = "{owner_uid}.{载体键}->{越界引用}"。
REF_OUT_OF_SCOPE: Counter = Counter()


def ref_scope_stats(*, reset: bool = False) -> dict[str, int]:
    """引用体检越界读数（可查询/可清零——对拍与审计的保守 U 量化面）。

    计数点 = `obs_instances_from_items` pass 2：bonded/base/gem_host/deck
    出现指向本批次外 uid 的**逐条**引用（一个面的多个越界引用逐条计，不
    短路）；对应面整体不下发（保守 U）。reset=True → 读数后清零。
    """
    out = dict(REF_OUT_OF_SCOPE)
    if reset:
        REF_OUT_OF_SCOPE.clear()
    return out


def _ref_ok(by_uid: dict, prefix: str, owner_uid: str, key: str, ref_id: Any) -> bool:
    """引用体检：ref_id（instance_id 面）是否落在本批次实例表内。

    越界 → `REF_OUT_OF_SCOPE` 计数 + False（调用方对该面整体不下发）。
    """
    u = f"{prefix}{int(ref_id)}"
    if u in by_uid:
        return True
    REF_OUT_OF_SCOPE[f"{owner_uid}.{key}->{int(ref_id)}"] += 1
    return False


# ======================================================================
# 观测面公用小件
# ======================================================================
def _uid_int(uid: str) -> int:
    """BoardItem.uid（"i3"）→ int（3）——instance_id 观测面（sim 域内稳定，
    无真机节点 id 语义；lock/place 透传面自洽）。"""
    try:
        return int(uid[1:])
    except (TypeError, ValueError):
        return 0


def _bbox(occ) -> tuple[int, int]:
    if not occ:
        return (0, 0)
    xs = [c[0] for c in occ]
    ys = [c[1] for c in occ]
    return (max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def _cells_sorted(occ) -> list[list[int]]:
    return [[int(c[0]), int(c[1])] for c in sorted(occ, key=lambda c: (c[1], c[0]))]
