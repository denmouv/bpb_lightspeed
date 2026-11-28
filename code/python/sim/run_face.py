"""sim.run_face —— 状态面并入段与装载面（引擎无关；S5.1251）。

本模块承载「运行态 → 状态面并入段」的投影（`meta._internal` 的取数面）与「raw obs →
状态面」的装载（`build_state`），全部按**宿主契约**取值（`board`／`crafting`／`shop`／
`trade`／`rng`／`counters`／`log`／`cfg` 与整局级标量），不 import `run_engine`／
`backend`。因此推进面（`sim/advance.py`）与投影面（`sim/obs.py`）都不经引擎对象。

分面：
  * `rng_state_of`／`run_state_of`／`shop_state_of`／`opponent_state`／
    `offboard_socket_gems`——运行态 → `meta._internal` 三段（随机流／整局级／商店）；
  * `build_state`——raw obs → 状态面字典（重建所需子集；取值只走 raw obs）。

`sim/state_face.py` 从本模块重导出这些函数（既有调用面不变），并留下引擎侧的重建入口
（`build_engine`／`_restore_opponent`，需要 `RunEngine`）与字段登记表 `STATE_FIELDS`。
"""

from __future__ import annotations

import copy
from typing import Any, Mapping

STATE_SCHEMA = "bpb.state_face.v1"

#: 职业序号 → 职业名（`meta.selected_class` 的逆；单源 `sim/classes_data.CLASS_ORDER`）
CLASS_NAMES = {
    0: "Ranger",
    1: "Reaper",
    2: "Berserker",
    3: "Pyromancer",
    4: "Mage",
    5: "Adventurer",
    6: "Engineer",
}

#: 条目在 raw obs 里的三段位置（盘面／储物箱／离板镶嵌宝石）
_BOARD_SEG = "board.items"
_STORAGE_SEG = "storage"


def recipe_from_key(key: str) -> Any:
    """配方串（`base+料[*]+…>产物`）→ `Recipe`；表内无此串即硬错。"""
    from .crafting import recipe_key, recipes_of_base

    if not isinstance(key, str) or ">" not in key:
        raise StateFaceError("配方串非法：%r" % (key,))
    head, fused = key.split(">", 1)
    base = head.split("+", 1)[0]
    hits = [r for r in recipes_of_base(base) if recipe_key(r) == key]
    if not hits:
        raise StateFaceError("配方串不在合成表内：%r（base=%r）" % (key, base))
    if len(hits) > 1:
        raise StateFaceError("配方串对应多条配方（表内不唯一）：%r" % (key,))
    return hits[0]


class StateFaceError(RuntimeError):
    """状态面不完整／不可装载（硬错，禁静默回落）。"""


def _need(mapping: Mapping[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise StateFaceError("raw obs 缺 %s.%s（状态面不完整）" % (where, key))
    return mapping[key]


def rng_state_of(host: Any) -> dict[str, int]:
    """随机流状态：种子 ＋ 消费序（流的全部可变状态；观测编码不导出）。"""
    return host.rng.state()


def lock_face(host: Any) -> dict[str, bool]:
    """锁面投影源（公开面 `board.items[].locked`／`storage[].locked` 的取值面）。

    条目真值是单源：`BoardItem.locked`（`set_item_locked` 就地置位、随件跨轮持久）。
    公开面的锁字段只是它的投影，投影接口 `sim/obs.py::board_obs`／`storage_obs` 收
    `locks` 形参，因此运行态取面统一从本函数出，不在投影侧另存字典。
    """
    return {it.uid: bool(it.locked) for it in host.board.items}


def offboard_socket_gems(host: Any) -> list[dict[str, Any]]:
    """宿主不在盘面上的镶嵌态宝石实例（盘面／储物箱两段都不收，只能在此处登记）。"""
    on_board = {it.uid for it in host.board.placed_items()}
    out: list[dict[str, Any]] = []
    for it in host.board.socketed_items():
        if str(it.socket_host) in on_board:
            continue
        out.append(
            {
                "uid": it.uid,
                "name": it.identifier,
                "x": int(it.x),
                "y": int(it.y),
                "rot": int(it.rot),
                "placed": bool(it.placed),
                "socket_host": str(it.socket_host),
                "socket_slot": int(it.socket_slot),
                "pd": it.pd,
                "state": dict(it.state),
            }
        )
    return out


def opponent_state(src: Any) -> dict[str, Any]:
    """对手源可变面与池标识（`meta._internal.run_state.opponent`）。

    按属性面分派（不 import 对手源类）：

      * `_cursor` → 轮询源游标；
      * `mm` → 匹配源的池标识与抽取面（S5.1261）：两层池版本
        （`pool_version`／`corpus_pool_version`／`snapshot_pool_version`）、当前抽取来源
        `draw_source`（`corpus`／`snapshot`）、抽取种子 `seed`、匹配流位置 `rng`
        〔seed, consumed〕、上战场次表 `recent`（〔名, 职业序号〕）、`last_round` 与
        `last_handicap`。池标识是重建与回放对账的输入：同一份公开面只有在池版本一致时
        才对应同一批候选盘面。

    匹配源缺池标识属性即硬报错（不写半份面，也不留空串兜底）。
    """
    if src is None:
        return {}
    out: dict[str, Any] = {"kind": type(src).__name__}
    cursor = getattr(src, "_cursor", None)
    if isinstance(cursor, int):
        out["cursor"] = int(cursor)
        return out
    mm = getattr(src, "mm", None)
    if mm is None:
        return out
    for name in ("pool_version", "corpus_pool_version", "snapshot_pool_version", "draw_source"):
        value = getattr(src, name, None)
        if not isinstance(value, str) or not value:
            raise StateFaceError(
                "对手源 %s 缺池标识属性 %s（池版本与抽取来源须随状态面走）"
                % (type(src).__name__, name)
            )
        out[name] = str(value)
    seed = getattr(src, "source_seed", None)
    if not isinstance(seed, int):
        raise StateFaceError("对手源 %s 缺抽取种子 source_seed" % type(src).__name__)
    out["seed"] = int(seed)
    out["rng"] = _rng_face_of(mm.rng, where="对手源匹配流")
    out["recent"] = _recent_face_of(mm)
    out["last_round"] = int(getattr(src, "_last_round", 0) or 0)
    out["last_handicap"] = [int(v) for v in getattr(src, "last_handicap", (0, 0))]
    return out


def _rng_face_of(rng: Any, *, where: str) -> dict[str, int]:
    """随机流位置（流的全部可变状态＝seed ＋ consumed）；不可取值即硬报错。"""
    state = getattr(rng, "state", None)
    if not callable(state):
        raise StateFaceError("%s不携带状态面（须为 sim.rng.RngApi）" % where)
    got = dict(state())
    return {"seed": int(got["seed"]), "consumed": int(got["consumed"])}


def _recent_face_of(mm: Any) -> list[list[Any]]:
    """匹配器上战场次表 → 〔〔encoded_name, 职业序号〕〕（rematch 惩罚与职业均衡的输入）。"""
    runs = list(getattr(mm, "recent_opponent_runs", []) or ())
    names = list(getattr(mm, "recent_opponent_names", []) or ())
    if len(runs) != len(names):
        raise StateFaceError(
            "匹配器上战场次表与名表长度不等（%d ≠ %d）" % (len(runs), len(names))
        )
    return [[str(r.encoded_name), int(r.character_class)] for r in runs]


def check_opponent_face(face: Mapping[str, Any], src: Any) -> None:
    """状态面内的对手源标识与本次注入的源逐项核对（不符即硬报错）。"""
    if not face:
        return
    kind = face.get("kind")
    if kind is not None and str(kind) != type(src).__name__:
        raise StateFaceError("对手源类型不符：状态面 %r ≠ 本次注入 %r" % (kind, type(src).__name__))
    if getattr(src, "mm", None) is None:
        return
    for name in ("pool_version", "corpus_pool_version", "snapshot_pool_version", "seed"):
        want = face.get(name)
        got = getattr(src, name, None) if name != "seed" else getattr(src, "source_seed", None)
        if want is None:
            raise StateFaceError("状态面缺对手池标识 %s（池版本须可追溯）" % name)
        if str(want) != str(got):
            raise StateFaceError(
                "对手池标识不符（%s：状态面 %r ≠ 本次注入 %r）——同一份公开面对应同一批候选盘面"
                % (name, want, got)
            )


def restore_opponent_face(src: Any, face: Mapping[str, Any]) -> None:
    """状态面内的对手源抽取面恢复到本次注入的源（重建后继续推进用）。

    核对的项由 `check_opponent_face` 给出；恢复的项＝匹配流位置、上战场次表、
    `last_round`／`last_handicap`／`draw_source`。轮询源（`MockPoolSource`）恢复游标。
    """
    if not face:
        return
    check_opponent_face(face, src)
    cursor = face.get("cursor")
    if getattr(src, "_cursor", None) is not None and cursor is not None:
        src._cursor = int(cursor)
        return
    mm = getattr(src, "mm", None)
    if mm is None:
        return
    rng = _rng_face_of(mm.rng, where="对手源匹配流")
    want = face.get("rng")
    if not isinstance(want, Mapping):
        raise StateFaceError("状态面缺对手源匹配流位置 rng")
    if int(want["seed"]) != int(rng["seed"]):
        raise StateFaceError(
            "对手源匹配流种子不符（状态面 %r ≠ 本次注入 %r）" % (want["seed"], rng["seed"])
        )
    mm.rng.seek(int(want["consumed"]))
    recent = face.get("recent")
    if recent is None:
        raise StateFaceError("状态面缺上战场次表 recent")
    mm.recent_opponent_names = [str(name) for name, _cls in recent]
    mm.recent_opponent_runs = [_recent_run(name, cls) for name, cls in recent]
    src._last_round = int(face.get("last_round", 0) or 0)
    src.last_handicap = tuple(int(v) for v in (face.get("last_handicap") or (0, 0)))
    draw = face.get("draw_source")
    if isinstance(draw, str) and hasattr(src, "last_draw"):
        src.last_draw = str(draw)


def _recent_run(name: Any, class_index: Any) -> Any:
    """上战场次的只读替身（匹配器只读 `encoded_name` 与 `character_class`）。"""
    from .matchmaking import PoolRun

    return PoolRun(encoded_name=str(name), character_class=int(class_index))


def run_state_of(host: Any) -> dict[str, Any]:
    """整局级状态（raw obs 未导出的运行态字段并入面）。"""
    cfg = host.cfg
    return {
        "losses": int(host.losses),
        "survival_mode": bool(host.survival_mode),
        "round_results": [int(v) for v in host.round_results],
        "stamina_base": int(host.stamina),
        "uid_counter": int(host.board._uid_counter),
        "title_hooks_done": bool(host._title_hooks_done),
        "random_class_index": host.random_class_index,
        "run_started": bool(host.run_started),
        "finished": bool(host.finished),
        "hook_counters": {str(k): int(v) for k, v in host.hook_counters.items()},
        "bag_carry": {str(k): [str(u) for u in v] for k, v in host.bag_carry.items()},
        "socket_gems_offboard": offboard_socket_gems(host),
        "opponent": opponent_state(host.opponent),
        "cfg": {
            "max_rounds": int(cfg.max_rounds),
            "max_tries": int(cfg.max_tries),
            "max_wins": int(cfg.max_wins),
            "skills_enabled": bool(cfg.skills_enabled),
            "load_exclusive": bool(cfg.load_exclusive),
            "auto_place": bool(cfg.auto_place),
            "mode": str(cfg.mode),
            "survival": bool(cfg.survival),
            "round_step_budget": int(cfg.round_step_budget),
            "r8_settlement_round": cfg.r8_settlement_round,
            "random_character": bool(cfg.random_character),
            "last_random_class": int(cfg.last_random_class),
        },
    }


def shop_state_of(host: Any) -> dict[str, Any]:
    """商店状态（raw obs 未导出的商店字段并入面）。"""
    shop = host.shop
    trade = host.trade
    if shop is None:
        return {
            "sold_before": {},
            "stashed": [],
            "chance_accumulators": {},
            "unidentified_skill_pool": [],
            "offer_sale_mode": [0] * 5,
            "offer_bought_name": [""] * 5,
            "trade_bonus": 0,
        }
    return {
        "sold_before": {str(k): bool(v) for k, v in shop.sold_before.items()},
        "stashed": [
            [None if item is None else item.identifier, bool(sale), str(pd)]
            for item, sale, pd in shop._stashed
        ],
        "chance_accumulators": {str(k): float(v) for k, v in shop.chance_accumulators.items()},
        "unidentified_skill_pool": [it.identifier for it in shop.unidentified_skill_pool],
        "offer_sale_mode": [int(o.sale_mode) for o in shop.offers],
        "offer_bought_name": [str(o.bought_name) for o in shop.offers],
        "trade_bonus_cached": int(trade.state.bonus_value) if trade is not None else 0,
    }


def _entry_runtime(entry: Mapping[str, Any], where: str) -> Mapping[str, Any]:
    """条目内部面（`_internal`；缺失即硬错——重建所需字段在此）。"""
    got = entry.get("_internal")
    if not isinstance(got, Mapping):
        raise StateFaceError("%s 缺 _internal（条目内部面）" % where)
    return got


def _uid_of(entry: Mapping[str, Any]) -> str:
    iid = int(entry.get("instance_id", 0) or 0)
    if iid <= 0:
        raise StateFaceError("条目缺 instance_id（name=%r）" % (str(entry.get("name") or ""),))
    return "i%d" % iid


def _item_record(entry: Mapping[str, Any], *, where: str) -> dict[str, Any]:
    """raw obs 条目 → 条目状态记录（重建 BoardItem 的唯一输入面）。"""
    attrs = entry.get("attrs") or {}
    if not isinstance(attrs, Mapping):
        raise StateFaceError("%s 条目 attrs 不是映射" % (where,))
    rt = _entry_runtime(entry, where)
    cur = attrs.get("cur_recipe")
    return {
        "uid": _uid_of(entry),
        "name": str(_need(entry, "name", where)),
        "x": int(rt["x"]),
        "y": int(rt["y"]),
        "rot": int(rt["rot"]),
        "placed": bool(rt["placed"]),
        "socket_slot": int(rt["socket_slot"]),
        "state": copy.deepcopy(dict(rt.get("state") or {})),
        "pd": attrs.get("pd") or None,
        "locked": bool(attrs.get("locked", False)),
        "fusing": bool(attrs.get("fusing", False)),
        "gems": [str(g) for g in (attrs.get("gems") or ())],
        "socket_host": attrs.get("gem_host") or None,
        "bond": {
            "cur_recipe": None if cur is None else str(cur),
            "bonded": ["i%d" % int(u) for u in (attrs.get("bonded") or ())],
            "bound_to": None if attrs.get("base") is None else "i%d" % int(attrs["base"]),
        },
    }


def build_state(raw: Mapping[str, Any]) -> dict[str, Any]:
    """raw obs → 状态面（重建所需状态子集；取值只走 raw obs，不回读运行态）。"""
    meta = raw.get("meta") or {}
    internal = meta.get("_internal")
    if not isinstance(internal, Mapping):
        raise StateFaceError("raw obs 缺 meta._internal（状态面内部面）")
    run_state = internal.get("run_state") or {}
    shop_state = internal.get("shop_state") or {}
    ledger = meta.get("shop_ledger") or {}
    combat_stats = meta.get("combat_stats") or {}
    rng_state = internal.get("rng_state") or {}
    if not isinstance(rng_state, Mapping) or "seed" not in rng_state or "consumed" not in rng_state:
        raise StateFaceError("raw obs 缺 meta._internal.rng_state{seed, consumed}")

    board = [dict(e) for e in ((raw.get("board") or {}).get("items") or [])]
    storage = [dict(e) for e in (raw.get("storage") or [])]
    items = [_item_record(e, where=_BOARD_SEG) for e in board]
    items += [_item_record(e, where=_STORAGE_SEG) for e in storage]
    seen: dict[str, dict[str, Any]] = {}
    for rec in items:
        if rec["uid"] in seen:
            raise StateFaceError("条目 uid 重复：%s" % rec["uid"])
        seen[rec["uid"]] = rec
    offboard: list[dict[str, Any]] = []
    for rec in run_state.get("socket_gems_offboard") or ():
        uid = str(rec["uid"])
        if uid in seen:
            raise StateFaceError("离板镶嵌宝石 uid 与段内条目重复：%s" % uid)
        offboard.append(copy.deepcopy(dict(rec)))
    items.sort(key=lambda r: int(r["uid"][1:]))

    offers = []
    for slot, entry in enumerate(raw.get("shop") or ()):
        # 空槽／已购残留（`descriptor == -1`）与有实物槽（`descriptor >= 0`，gid 0 是
        # 合法 descriptor＝Stone，禁按假值判空）的判别：`shop_obs` 对有实物槽导 gid，
        # 空槽导 -1；已购残留的 name 来自 `bought_name`，其值另见
        # `meta._internal.shop_state.offer_bought_name`。
        desc = entry.get("descriptor")
        desc_i = -1 if desc is None or desc == "" else int(desc)
        has_item = desc_i >= 0
        offers.append(
            {
                "slot": int(entry.get("slot", slot)),
                "name": str(entry.get("name") or "") if has_item else "",
                "bought": bool(entry.get("bought", False)),
                "reserved": bool(entry.get("reserved", False)),
                "on_sale": bool(entry.get("on_sale", False)),
                "sale_mode": int((shop_state.get("offer_sale_mode") or [0] * 5)[slot]),
                "bought_name": str((shop_state.get("offer_bought_name") or [""] * 5)[slot]),
                "pd": str(entry["pd"]),
                "restock_from_gid": int(entry["restock_from_gid"]),
            }
        )
    trade = raw.get("trade") or {}
    trade_face = meta.get("trade_face") or {}
    return {
        "schema": STATE_SCHEMA,
        "rng": {"seed": int(rng_state["seed"]), "consumed": int(rng_state["consumed"])},
        "run": {
            "class_name": str(_need(meta, "selected_class", "meta")),
            "loadout": int(meta.get("configured_loadout", 0) or 0),
            "round": int(meta["round"]),
            "gold": int(meta["gold"]),
            "max_health": int(meta["hp_max"]),
            "cur_health": int(((raw.get("hp") or {}).get("player"))),
            "stamina_base": int(run_state["stamina_base"]),
            "wins": int(meta["wins"]),
            "losses": int(run_state["losses"]),
            "tries": int(meta["tries"]),
            "survival_mode": bool(run_state["survival_mode"]),
            "round_results": [int(v) for v in run_state["round_results"]],
            "round_steps_used": int(meta["round_steps_used"]),
            "run_started": bool(run_state["run_started"]),
            "finished": bool(run_state["finished"]),
            "edit_mode": int(meta.get("edit_mode", 0) or 0),
            "random_class_index": run_state.get("random_class_index"),
            "title_hooks_done": bool(run_state["title_hooks_done"]),
            "uid_counter": int(run_state["uid_counter"]),
            "hook_counters": {
                str(k): int(v) for k, v in (run_state.get("hook_counters") or {}).items()
            },
            "bag_carry": {
                str(k): [str(u) for u in v] for k, v in (run_state.get("bag_carry") or {}).items()
            },
            "cfg": dict(run_state["cfg"]),
            "opponent": copy.deepcopy(dict(run_state.get("opponent") or {})),
        },
        "items": items,
        "socket_gems_offboard": offboard,
        "shop": {
            "round_num": int(meta["round"]),
            "choose_one_shop": bool(meta.get("choose_one_shop", False)),
            "rerolls_this_round": int(meta.get("rerolls_this_round", 0) or 0),
            "rerolls_this_run": int(meta.get("rerolls_this_run", 0) or 0),
            "rolls_this_run": int(ledger.get("rolls_this_run", 0) or 0),
            "sale_acc": float(ledger.get("sale_acc", 0.0) or 0.0),
            "unique_acc": float(ledger.get("unique_acc", 0.0) or 0.0),
            "bag_pity": int(ledger.get("bag_pity", 0) or 0),
            "memory_encountered": {
                str(k): int(v) for k, v in (ledger.get("memory_encountered") or {}).items()
            },
            "sold_before": {
                str(k): bool(v) for k, v in (shop_state.get("sold_before") or {}).items()
            },
            "sale_slots": [int(v) for v in (meta.get("sale_slots") or ())],
            "stashed": [
                [("" if name is None else str(name)), bool(sale), str(pd)]
                for name, sale, pd in (shop_state.get("stashed") or ())
            ],
            "chance_accumulators": {
                str(k): float(v) for k, v in (shop_state.get("chance_accumulators") or {}).items()
            },
            "unidentified_skill_pool": [
                str(v) for v in (shop_state.get("unidentified_skill_pool") or ())
            ],
            "offers": offers,
        },
        "trade": {
            "active": bool(trade.get("active", False)),
            "want": trade.get("want_item"),
            "give": trade.get("give_item"),
            "want_price": int(trade.get("want_price", 0) or 0),
            "give_price": int(trade.get("give_price", 0) or 0),
            "live_chance": float(trade.get("live_chance", 0.0) or 0.0),
            "bonus_value": int(shop_state.get("trade_bonus_cached", 0) or 0),
            "give_data": trade_face.get("give_data"),
        },
        "battle_cache": {
            "combat_stats": copy.deepcopy(dict(combat_stats)),
        },
    }


__all__ = [
    "STATE_SCHEMA",
    "StateFaceError",
    "build_state",
    "lock_face",
    "offboard_socket_gems",
    "opponent_state",
    "rng_state_of",
    "run_state_of",
    "shop_state_of",
]
