"""sim.obs —— M6 整局面 → AIBridge raw obs 逐键投影 + 布局 JSON 双向编解码（S5.154 批 2 Part 1）。

目标（825/历史-设计/bpb_lightspeed规划-v1.md §3.4）：simulator 整局面状态 → 与真机
（AIBridge v2.55 _collect_obs）
**逐键同构**的 raw obs dict（后端可替换的观察面契约：同一份 raw obs 既是
观测编码的输入，也是真机与模拟器共用的状态载体）。

raw obs schema（键结构 = AIBridgeTrain.gd 直读，2026-09-08）：
  {type:"obs", seq:int, ts:int,
   meta:{round,gold,tries,state,in_combat,phase,edit_mode,sell_board,resetting,
         selected_class,
         configured_loadout,effective_mode,rerolls_this_round,rerolls_this_run,
         reroll_cost,reroll_progress,choose_one_shop,treasure_chance,
         treasure_capacity,treasure_count,combat_stats,opponent_src,
         opponent_id,wins,survival_mode,survival_prompt,run_over,lobby_result,
         run_over_label,opponent_count,opponent_names},
   shop:[5 槽 {slot,name,instance_id,descriptor,price,sale_price,on_sale,
         reserved,rarity,bought}],        # v2.7 固定 5 槽权威（坑 86）
   board:{w:9,h:7,items:[{name,instance_id,locked,descriptor,x,y,rot,w,h,
         cells}],filled},
   storage:[{idx,name,instance_id,locked,descriptor,price}],
   placable_cells:[[x,y],...],
   trade:{active,want_item,want_price,give_item,give_price,live_chance},
   mask:{buy:[5],can_reroll,can_combat,can_skip,place:[[x,y],...]},
         (v4.0/S5.256：storage_placeable 随 from_storage 动作删除)
   hp:{player,opponent}, opponent:{count,items:[{name,x,y,cells[,descriptor,rot]}]}}
    （descriptor/rot = S5.248 W6 可选键，sim 侧额外推；真机 items 只有
    name/x/y/cells）

对齐注记（v1 裁剪面，差异记账）：
  - cells = BoardItem.occ 实体占用格（L1 坐标与形状口径；真机 occupiedCells
    属性含星与否不影响本面行为——sim 星格不参与占位，投影保持 sim 内部
    自洽；board_mask/place 掩码消费方均为 sim 侧实体占用面）；
  - trade 商店期透出 TradeState（S5.222：RunEngine.trade 邀约态；未开
    交易/trade 未建 → 默认 inactive）/ treasure_* 恒 0（宝藏商店面 v1
    后置，spec §M6 裁剪注记 1/4）；choose_one_shop=sim 真值透出（S5.208：
    ShopEngine 技能轮/子类轮置位，env 侧技能轮 freeze 掩码消费）；
  - rarity 数值字符串（'0'-'5'=CSV rarity rank 直译，env RARITY_INT_RANK）；
    已购槽 rarity="?"（真机同——AIBridge 已购残留分支）。
  - meta.state：sim 语义 1=商店 / 3=终局 obs（真机 Game.state 训练面仅
    reset 链判据用 state==1，模拟器商店态恒 1——终局 obs 走 run_over
    判据，不依赖 state）。

布局 JSON 双向可逆（env 布局 ↔ sim 布局，825/历史-设计/bpb_lightspeed规划-v1.md §3.4 输入面）：编解码、实例装配与
引用体检在 `sim/obs_layout.py`（`sim_board_to_json`／`layout_json_to_rows`／
`layout_json_to_sim_items`／`obs_board_to_rows`／`obs_instances_from_items`）。

**模块边界（S5.1151）**：本模块只留 raw obs 的 meta 与三条投影入口
（`project_shop_obs`／`project_battle_obs`／`project_run_over_obs`）；逐段投影在
`sim/obs_board.py`（盘面／储物箱／商店／可放置域／掩码／血量）与 `sim/obs_opponent.py`
（对手面），全局面与交易面解析量在 `sim/obs_global.py`，布局 JSON 与实例装配在
`sim/obs_layout.py`。下列导入即对外契约面：`sim/backend.py`、`env`、验收档与训练侧按
模块属性取用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .board_parse import BOARD_COLS, BOARD_ROWS
from .board_state import gid_of
from .obs_board import (
    board_obs,
    hp_obs,
    mask_obs,
    placable_cells_obs,
    shop_obs,
    storage_export_stats,
    storage_obs,
)
from .obs_global import _global_face, _shop_ledger, _trade_face
from .obs_layout import (
    REF_OUT_OF_SCOPE,
    _uid_int,
    layout_json_of_placements,
    layout_json_to_rows,
    layout_json_to_sim_items,
    obs_board_to_rows,
    obs_instances_from_items,
    ref_scope_stats,
    sim_board_to_json,
)
from .obs_opponent import opponent_obs
from .run_face import rng_state_of, run_state_of, shop_state_of

if TYPE_CHECKING:  # 仅类型面：本模块运行期不依赖引擎（S5.1251 投影面去引擎）
    from .run_engine import RunEngine

# obs 顶层/board 常量（真机 _collect_obs 直读）
OBS_TOP_KEYS = (
    "type",
    "seq",
    "ts",
    "meta",
    "shop",
    "board",
    "storage",
    "placable_cells",
    "trade",
    "mask",
    "hp",
    "opponent",
)
META_KEYS = (
    "round",
    "gold",
    "tries",
    "state",
    "in_combat",
    "phase",
    "edit_mode",
    "sell_board",
    "resetting",
    "selected_class",
    "configured_loadout",
    "effective_mode",
    "rerolls_this_round",
    "rerolls_this_run",
    "reroll_cost",
    "reroll_progress",
    "choose_one_shop",
    "treasure_chance",
    "treasure_capacity",
    "treasure_count",
    "combat_stats",
    "opponent_src",
    "opponent_id",
    "wins",
    "survival_mode",
    "survival_prompt",
    "run_over",
    "lobby_result",
    "run_over_label",
    "opponent_count",
    "opponent_names",
    "shop_ledger",
    "hp_max",
    "stamina_max",
    "stamina_usage",
    "gold_next",
    "rating",
    "rarity_odds",
    "hook_counters",
    "trade_face",
    # S5.1251：首店强制打折槽（`ShopEngine._sale_slots`）进公开面——推进面需要它，
    # 观测编码不读（导出面清单见 `sim/state_face.py`）
    "sale_slots",
    # S5.1283：回合决策步预算与本回合已用步数进公开面——掩码收窄（`action_face.build_masks`）
    # 与回放、逐轮读数取这一处；观测编码不读
    "round_step_budget",
    "round_steps_used",
    # S5.1159 状态面内部段（raw obs 是引擎状态的严格超集；本键与逐条目 `_internal`
    # 是**状态面内部面**——观测编码一律不读，模型侧只按导出面清单接线）
    "_internal",
    "storage_total",
    "storage_exported",
)
# 编码键序（声明序＝编码序；冻结——漂移即红，
# test_m6_obs_env 锁）。S5.309：v5 唯一世代 27 键（v4 已删除）。
ENV_OBS_KEYS_V5 = (
    "gold",
    "round",
    "tries",
    "in_combat",
    "storage_n",
    "target_pool",
    "target_valid",
    "target_gid",
    "mask_A",
    "hp",
    "opponent_n",
    "reroll",
    "selected_class",
    "configured_loadout",
    "effective_mode",
    "run_over",
    "wins",
    "combat_stats",
    "edit_mode",
    "edit_mode_mask",
    "place_candidate_mask",
    "place_candidate_feat",
    "item_graph",
    "activation_board",
    "place_feedback",
    "place_last_sel",
    "place_last_fail",
)


def meta_obs(
    eng: RunEngine,
    *,
    in_combat: bool = False,
    run_over: bool = False,
    opponent_src: str = "mirror",
    combat_stats: dict[str, Any] | None = None,
    state: int | None = None,
    rating: float = 0.0,
) -> dict[str, Any]:
    """raw obs meta（真机字段全集；商店态默认值对齐 env 编码面）。

    `rating`：本局起点段位分（`SimBackend.run_rating`）。单局内 rating 不随回合变化
    （结算在终局 `train.rating_sim.settle_run`），故观测面取该常值。
    """
    rr_round = eng.shop.rerolls_this_round if eng.shop is not None else 0
    rr_run = eng.shop.rerolls_this_run if eng.shop is not None else 0
    rr_cost = eng.shop.reroll_cost() if eng.shop is not None else 0
    meta: dict[str, Any] = {
        "round": int(eng.round),
        "gold": int(eng.gold),
        "tries": int(eng.tries),
        "state": 3 if run_over else (2 if in_combat else 1),
        "in_combat": bool(in_combat),
        "phase": 3 if in_combat else -1,
        "edit_mode": int(eng.edit_mode),
        # v4.0（S5.256）：sim 可选键——棋盘条目可一步直接卖（sell{instance_id}）；
        # 真机 AIBridge 只有 storage 槽位面 → env.legal_bmask(A_SELL) 缺键时仅 owned 段。
        "sell_board": True,
        "resetting": False,
        "selected_class": _CLASS_INDEX.get(eng.class_name, -1),
        "configured_loadout": int(eng.cfg.loadout),
        "effective_mode": 0,  # Ranked（真机 Mode 面 v1 裁剪）
        "rerolls_this_round": rr_round,
        "rerolls_this_run": rr_run,
        "reroll_cost": rr_cost,
        "reroll_progress": min(1.0, rr_round / 4.0),
        "choose_one_shop": (bool(eng.shop.choose_one_shop) if eng.shop is not None else False),
        # S5.208：技能轮/子类轮真值（Shop.gd 323/278 showSkillShop/
        # showSubclassShop 置位；无 shop=构造期 False）
        "treasure_chance": 0.0,
        "treasure_capacity": 0,
        "treasure_count": 0,
        "combat_stats": combat_stats or {},
        "opponent_src": opponent_src,
        "opponent_id": "sim",
        "wins": int(eng.wins),
        "survival_mode": False,
        "survival_prompt": False,
        "run_over": bool(run_over),
        "lobby_result": False,
        "run_over_label": bool(run_over),
        "opponent_count": 1,
        "opponent_names": [],
        # S5.1123：商店账本（隐藏随机源状态；真机面不可见，sim 侧扩展键）
        "shop_ledger": _shop_ledger(eng),
        # S5.1149：观测面 v8 全局面解析量与交易面解析量（sim 侧扩展键）
        **_global_face(eng, rating),
        # S5.1206：run 级持有物钩子计数（`RunEngine.hook_counters`）——下一槽
        # 打折概率的重算输入（`Shop.gd:390-401` 的 bonusSaleChance 面）；
        # sim 侧扩展键，编码不读。
        "hook_counters": {str(k): int(v) for k, v in sorted(eng.hook_counters.items())},
        "trade_face": _trade_face(eng),
        # S5.1251：首店强制打折槽（`ShopEngine._sale_slots`）——进公开面，编码不读
        "sale_slots": (
            [int(v) for v in eng.shop._sale_slots] if eng.shop is not None else []
        ),
        # S5.1283：回合决策步预算（0＝关）与本回合已用步数——两者同进公开面，
        # 掩码收窄与回放、逐轮读数都取这一处；编码不读
        "round_step_budget": int(eng.cfg.round_step_budget),
        "round_steps_used": int(eng.round_steps_used),
        # S5.1159：状态面内部面——随机流（种子＋消费序）、整局级状态、商店状态。
        # 三者属状态面（raw obs 是引擎状态的严格超集），归在 `_internal` 统一分区；
        # 观测编码与模型输入一律不读（导出面清单见 `sim/state_face.py`）。
        "_internal": {
            "rng_state": rng_state_of(eng),
            "run_state": run_state_of(eng),
            "shop_state": shop_state_of(eng),
        },
    }
    return meta


_CLASS_INDEX = {
    "Ranger": 0,
    "Reaper": 1,
    "Berserker": 2,
    "Pyromancer": 3,
    "Mage": 4,
    "Adventurer": 5,
    "Engineer": 6,
}


_INACTIVE_TRADE: dict[str, Any] = {
    "active": False,
    "want_item": None,
    "want_price": 0,
    "give_item": None,
    "give_price": 0,
    "live_chance": 0.0,
}


def trade_obs(eng: RunEngine) -> dict[str, Any]:
    """交易面板态（trade.TradeState.as_dict；AIBridgeTrain.gd:1722-1753 键序）。

    商店期由 RunEngine._on_shop_refreshed → trade.roll 刷出交易邀约；
    未开交易（active=False）时各键值与默认一致。trade 未建（开局前/
    旧调用面）→ 默认 dict。
    """
    trade = getattr(eng, "trade", None)
    if trade is None:
        return dict(_INACTIVE_TRADE)
    return trade.state.as_dict()


def project_shop_obs(
    eng: RunEngine,
    seq: int,
    *,
    ts: int = 0,
    opponent_src: str = "mirror",
    locks: dict[str, bool] | None = None,
    rating: float = 0.0,
) -> dict[str, Any]:
    """整局面商店态 → raw obs（seq 由调用方单调给——SimBackend 管理）。

    S5.1123：`meta.storage_total`（储物箱真值条数）与 `meta.storage_exported`
    （storage 段长度）成对登记——截断即缺口，消费方按差值记账，禁静默。
    `rating` 透传到 `meta_obs`（观测面 v8 G9）。
    """
    meta = meta_obs(eng, opponent_src=opponent_src, combat_stats=_cs_final(eng), rating=rating)
    storage = storage_obs(eng, locks)
    meta["storage_total"] = len(eng.board.storage_items())
    meta["storage_exported"] = len(storage)
    return {
        "type": "obs",
        "seq": int(seq),
        "ts": int(ts),
        "meta": meta,
        "shop": shop_obs(eng),
        "board": board_obs(eng, locks),
        "storage": storage,
        "placable_cells": placable_cells_obs(eng),
        "trade": trade_obs(eng),
        "mask": mask_obs(eng),
        "hp": hp_obs(eng),
        "opponent": {"count": 0, "items": []},
    }


def _cs_final(eng: RunEngine) -> dict[str, Any]:
    """商店期 combat_stats：真机=战斗结束缓存（_cs_final，S5.63 补充判据
    combat_stats.total 活跃）——sim 最近一场战斗聚合；无战斗 → 空聚合。"""
    if eng.last_fight_stats is not None:
        return eng.last_fight_stats
    from .combat_stats import battle_combat_stats

    r = getattr(eng, "last_fight_result", None)
    if r is None:
        return {"window": {}, "total": {}, "events": 0}
    return battle_combat_stats(r)


def project_battle_obs(
    eng: RunEngine, seq: int, *, ts: int = 0, opponent_src: str = "mirror"
) -> dict[str, Any]:
    """战斗终态 obs（hp 双判据消费面：in_combat=True 且一方 hp=0 →
    env._reward_and_done ±1；combat_stats 三路聚合事件齐）。

    真机战斗 obs=最小分支（shop/board/storage 空、mask 全 0、trade 默认、
    opponent 可见面填充、hp 双值）——逐键同构。"""
    from .combat_stats import battle_combat_stats

    if getattr(eng, "last_fight_stats", None) is not None:
        cs = eng.last_fight_stats
    else:
        r = getattr(eng, "last_fight_result", None)
        cs = battle_combat_stats(r) if r is not None else {"window": {}, "total": {}, "events": 0}
    meta = meta_obs(eng, in_combat=True, combat_stats=cs, opponent_src=opponent_src)
    opp = opponent_obs(eng)
    meta["opponent_count"] = int(opp.get("count", 0))
    meta["opponent_names"] = [it["name"] for it in opp.get("items", [])[:10]]
    meta["storage_total"] = 0  # 战斗最小分支不导出储物箱段
    meta["storage_exported"] = 0
    return {
        "type": "obs",
        "seq": int(seq),
        "ts": int(ts),
        "meta": meta,
        "shop": [],
        "board": {"w": BOARD_COLS, "h": BOARD_ROWS, "items": [], "filled": 0},
        "storage": [],
        "placable_cells": [],
        "trade": dict(_INACTIVE_TRADE),
        "mask": mask_obs(eng, in_combat=True),
        "hp": hp_obs(eng, in_combat=True),
        "opponent": opp,
    }


def project_run_over_obs(
    eng: RunEngine, seq: int, *, ts: int = 0, opponent_src: str = "mirror"
) -> dict[str, Any]:
    """终局 obs（run_over=True：终止判据 + reset 分支消费）。真机 RunOver 界面态
    shop 已清——同最小分支。

    **in_combat 残留对齐（S5.156 C 复核 S5154 发现 4）**：真机终局界面
    Combat.visible 残留 → raw obs meta.in_combat=True（S5.68 实测）；消费方
    以 in_combat 分支消费终局 obs 并做 run_over 检测终止 episode。
    sim 早期用 run_over=True+in_combat=False → 消费方把终局 obs 当商店态
    决策 → 多发一次 combat（fail）+ _wait_obs 15s 兜底忙循环才终止（每终局
    ~15s 空耗）。对齐后 in_combat=True：消费方 in_combat 分支直接 run_over
    return（快路径），与真机同构。hp 保持商店面（player=cur_health/
    opponent=-1）——若被 step 消费（非主路径）不触发 hp 双判据 ±1
    （战斗 obs 已结算），避免重复 reward；run_over → terminated 判据不变。
    """
    # state=3（run_over 优先于 in_combat）；in_combat=True（真机终局残留面）；
    # phase=3（真机终局=战斗 tip 残留，AIBridge phase 战斗面同值）
    meta = meta_obs(eng, in_combat=True, run_over=True, opponent_src=opponent_src)
    meta["storage_total"] = 0  # 终局最小分支不导出储物箱段
    meta["storage_exported"] = 0
    return {
        "type": "obs",
        "seq": int(seq),
        "ts": int(ts),
        "meta": meta,
        "shop": [],
        "board": {"w": BOARD_COLS, "h": BOARD_ROWS, "items": [], "filled": 0},
        "storage": [],
        "placable_cells": [],
        "trade": dict(_INACTIVE_TRADE),
        "mask": {
            "buy": [False] * 5,
            "can_reroll": False,
            "can_combat": False,
            "can_skip": False,
            "place": [],
        },
        "hp": hp_obs(eng),
        "opponent": {"count": 0, "items": []},
    }
