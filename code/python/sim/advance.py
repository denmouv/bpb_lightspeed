"""sim.advance —— 解析推进（S5.1251，解析推进第四步 4b）。

**一层动作推进由纯函数给出**：`advance(公开面, 原子动作)` 输出下一公开面与随机流位置
`(seed, consumed)`。公开面的可写载体是 `sim/mutable_state.MutableState`（`PlayerState` 是
它的不可变视图）；动作是 `sim/action_face.FaceAction`（对象／操作／位姿三元组）；执行
编译单源在 `sim/action_face.apply`（买／卖／落板／入箱／镶嵌／取下／锁定／冻结／解冻／
刷新／开战／全部收起／四向整体平移各自编译到同一批原语），本模块只做三件事：

1. **写面映射表**：`WRITE_FACE` 逐操作给出「读哪些字段 → 写哪些字段 → 编译到哪些原语」，
   字段 id 单源 `sim/action_rw`（导入时自检，两表不一致即硬错）；表外操作硬报错。
2. **推进入口**：`advance` 建掩码（同一份公开面投影）→ 校验动作合法 → 编译执行 → 回投影
   公开面，返回 `(PlayerState, FlowState)`；`advance_step` 是同一实现的结果面更全形态
   （另给本步当事对象与执行事件，供增量与回放面直接取用）。
3. **非公开面形参登记**：`RUN_PARAMS`（对局参数，`load_exclusive` 在内）与
   `PRIVATE_FACE_FIELDS`（仍在 raw obs 内部面、由 `MutableState.from_raw` 读入的量）逐条
   登记来源与处置。

生成面（熔炼产物／买后生成／交易生成）经 `sim/run_host.RunHost` 读宿主，不穿引擎对象图；
战斗装配与战斗本体是唯一的模拟器出现处（`combat_prepare` → `combat_execute` →
`settle_combat`，见 `MutableState.fight`）。对手抽样属机会节点面，由调用方注入
`OpponentProvider`。

**本模块不 import `run_engine`／`backend`**（含函数体内嵌套导入；用例以 `ast` 逐节点断言）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from . import action_face as AF
from .action_rw import ACTION_RW, write_fields
from .mutable_state import MutableState
from .player_state import PlayerState


class AdvanceError(ValueError):
    """推进面违反（未登记动作、缺对手源、动作非法；硬报错，禁静默回落）。"""


# ======================================================================
# 随机流位置（流的全部可变状态 = (seed, consumed)）
# ======================================================================
@dataclass(frozen=True)
class FlowState:
    """run 级随机流位置（`advance` 的输出增量面）。"""

    seed: int
    consumed: int

    @classmethod
    def of(cls, state: MutableState) -> "FlowState":
        got = state.rng.state()
        return cls(seed=int(got["seed"]), consumed=int(got["consumed"]))


# ======================================================================
# 写面映射表（动作 → 公开面字段更新；字段 id 单源 `sim/action_rw`）
# ======================================================================
@dataclass(frozen=True)
class WriteFace:
    """一类原子动作的推进面：读面、写面与编译到的原语序列。"""

    op: int
    name: str
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    primitives: tuple[str, ...]
    note: str = ""


#: 逐操作的编译原语（`sim/action_face.apply` 的分支面；写面字段不在此重复）
_PRIMITIVES: dict[int, tuple[str, ...]] = {
    AF.OP_PLACE: (
        "buy(落板)",
        "buy(入箱)",
        "buy(镶嵌)",
        "unplace_item",
        "unsocket",
        "place_item",
        "place_socket",
        "place_item_auto/入箱",
        "_fuse_all_ready(卖出触发链)",
        "_push_floating_to_storage",
    ),
    AF.OP_LOCK: ("set_item_locked",),
    AF.OP_SELL: ("sell", "_fuse_all_ready(Cog 触发链)"),
    AF.OP_FREEZE: ("freeze",),
    AF.OP_UNFREEZE: ("freeze",),
    AF.OP_REROLL: ("reroll", "_on_shop_refreshed(交易重掷)"),
    AF.OP_COMBAT: (
        "combat_prepare",
        "combat_execute",
        "settle_combat",
        "_open_round(轮记账＋进店钩子＋熔炼＋商店掷取)",
    ),
    AF.OP_EXCHANGE: ("accept_trade",),
    AF.OP_UNPLACE_ALL: ("unplace_item(盘面件逐件)",),
    AF.OP_SHIFT_UP: ("unplace_item(盘面件逐件)", "place_item(整盘 y−1)"),
    AF.OP_SHIFT_DOWN: ("unplace_item(盘面件逐件)", "place_item(整盘 y+1)"),
    AF.OP_SHIFT_LEFT: ("unplace_item(盘面件逐件)", "place_item(整盘 x−1)"),
    AF.OP_SHIFT_RIGHT: ("unplace_item(盘面件逐件)", "place_item(整盘 x+1)"),
}

#: 写面表：逐操作一行（`reads`／`writes` 直接取 `sim/action_rw` 的同一行，
#: 导入期自检 op 集合与字段集合一致）
WRITE_FACE: dict[int, WriteFace] = {
    row.op: WriteFace(
        op=row.op,
        name=row.name,
        reads=row.reads,
        writes=row.writes,
        primitives=_PRIMITIVES[row.op],
        note=row.note,
    )
    for row in ACTION_RW
}

#: 表外操作（`OP_NAMES` 与表必须一一对应；缺一即导入期硬错）
if sorted(WRITE_FACE) != sorted(range(len(AF.OP_NAMES))) or sorted(_PRIMITIVES) != sorted(
    WRITE_FACE
):  # pragma: no cover - 结构自检
    raise AdvanceError(
        "写面映射表与动作面不一致：表=%r 动作面=%r 原语=%r"
        % (sorted(WRITE_FACE), list(range(len(AF.OP_NAMES))), sorted(_PRIMITIVES))
    )


def write_face(op: int) -> WriteFace:
    """操作号 → 写面行（表外硬报错，不猜）。"""
    got = WRITE_FACE.get(int(op))
    if got is None:
        raise AdvanceError("写面映射表无操作号 %r（已登记 %r）" % (op, sorted(WRITE_FACE)))
    return got


#: 非公开面形参：对局参数面（`RunConfig` 成员；`load_exclusive` 在本表内）
RUN_PARAMS: tuple[tuple[str, str, str], ...] = (
    ("seed", "RunConfig.seed", "随机流种子；流位置与 consumed 一起构成流的全部状态"),
    ("consumed", "RunConfig.consumed", "已消费抽样次数；`advance` 输出增量回填"),
    ("loadout", "RunConfig.loadout", "起始 loadout 序号；只用于开局与 RandomLoadoutBag 链"),
    (
        "load_exclusive",
        "RunConfig.load_exclusive",
        "已发布判据输入（52 个引用件里 30 个只在全量行存在）；不进公开面，按形参给",
    ),
    ("skills_enabled", "RunConfig.skills_enabled", "技能轮开关（稀有度与商店分支输入）"),
    ("auto_place", "RunConfig.auto_place", "买入未给坐标时按 findPlaceForItem 兜底"),
    ("mode", "RunConfig.mode", "对局模式（r8 结算与 survival 门控）"),
    ("survival", "RunConfig.survival", "10 胜续打开关"),
    ("max_rounds", "RunConfig.max_rounds", "轮次上限（终止判据）"),
    ("max_tries", "RunConfig.max_tries", "tries 上限（终止判据与 giveTry 上限）"),
    ("max_wins", "RunConfig.max_wins", "胜场上限（终止判据）"),
    ("r8_settlement_round", "RunConfig.r8_settlement_round", "r8 子类轮 +1 try 的结算轮回填"),
    ("random_character", "RunConfig.random_character", "全随机开局（职业在 start 内选定）"),
    ("last_random_class", "RunConfig.last_random_class", "全随机开局的排除职业序号"),
)

#: 仍在 raw obs 内部面（`meta._internal`）的量：由 `MutableState.from_raw` 读入，
#: 逐条登记进公开面的状态与处置
PRIVATE_FACE_FIELDS: tuple[tuple[str, str, str], ...] = (
    (
        "meta._internal.rng_state",
        "随机流位置 (seed, consumed)",
        "以 `FlowState` 形参进出；不进公开面（模型输入看不到随机数）",
    ),
    ("meta._internal.run_state.cfg", "对局参数面", "`RUN_PARAMS` 形参（`RunConfig`）"),
    (
        "meta._internal.run_state.socket_gems_offboard",
        "宿主不在盘面的镶嵌态宝石实例",
        "条目表的三段之一；进公开面需扩盘面／储物箱两段的表达，4c 后处置",
    ),
    ("meta._internal.run_state.losses", "败场数", "终局记账；与 tries／wins 同源可派生"),
    ("meta._internal.run_state.round_results", "逐场胜负序列", "终局面；进公开面留 4c 后"),
    (
        "meta._internal.run_state.survival_mode",
        "10 胜续打状态",
        "公开面 `meta.survival_mode` 现为 False 常量（真机 AIBridge 口径），续打态另存",
    ),
    ("meta._internal.run_state.uid_counter", "实例号计数器", "`instance_id` 的单调源"),
    (
        "meta._internal.run_state.title_hooks_done",
        "首店 TitleToShop 钩子已触发",
        "一次性钩子标记；进公开面留 4c 后",
    ),
    ("meta._internal.run_state.random_class_index", "全随机开局选中序号", "开局面"),
    ("meta._internal.run_state.run_started", "开局标记", "相位门控"),
    ("meta._internal.run_state.finished", "终局标记", "与 `meta.run_over` 同源（后者是投影）"),
    (
        "meta._internal.run_state.hook_counters",
        "run 级商店钩子计数",
        "公开面 `meta.hook_counters` 同一份",
    ),
    (
        "meta._internal.run_state.bag_carry",
        "背包连带内容登记",
        "编辑模式切回时带回；进公开面留 4c 后",
    ),
    (
        "meta._internal.run_state.opponent",
        "对手源标识与抽取面（两层池版本／抽取来源／种子／匹配流位置／上战场次表／handicap）",
        "机会节点面（`825/端到端训练计划.md §三`）；池标识是重建对账的输入，抽取面按它回填",
    ),
    (
        "meta._internal.shop_state.stashed",
        "技能轮／子类轮暂存的保留槽",
        "选一商店面的暂存；进公开面留 4c 后",
    ),
    (
        "meta._internal.shop_state.chance_accumulators",
        "钩子保底累加（King chanceAcc）",
        "发牌钩子的累加器；进公开面留 4c 后",
    ),
    (
        "meta._internal.shop_state.unidentified_skill_pool",
        "Unidentified Skill 的 identify 池快照",
        "入槽时抓取、落物时抽样；进公开面留 4c 后",
    ),
    (
        "meta._internal.shop_state.offer_sale_mode",
        "槽位定价模式 0=Roll 1=NoSale 2=Sale 3=Free",
        "公开面 `shop[].on_sale` 是其投影；模式本身留内部面",
    ),
    (
        "meta._internal.shop_state.offer_bought_name",
        "已购残留槽的物品名",
        "公开面 `shop[].name` 已带该名",
    ),
    (
        "meta._internal.shop_state.trade_bonus_cached",
        "Seal the Deal 加成值",
        "公开面 `meta.trade_face.bonus` 同一份",
    ),
    (
        "*[]._internal.x/y/rot",
        "储物箱条目的位姿（含离板镶嵌宝石）",
        "储物箱段不导位姿；重建需要，留内部面",
    ),
    (
        "*[]._internal.state",
        "逐件跨轮持久位（DragonEgg roundsToHatch 等）",
        "进公开面需扩逐件 attrs；留内部面",
    ),
    (
        "*[]._internal.socket_slot",
        "镶嵌态宝石的宿主槽位号",
        "宿主 `gems` 名表序已表达到位；槽位号留内部面（重建精确位）",
    ),
)


# ======================================================================
# 推进入口
# ======================================================================
@dataclass(frozen=True)
class AdvanceStep:
    """一步推进的结果面（`advance_step` 的产物）。

    `face`／`flow` 是转移面（与 `advance` 的返回值同物）；`public` 是同一状态导出的公开面
    字典（`face.to_raw()`，采集与回放面发的就是它）；`obj` 与 `event` 是本步的当事对象与执行
    事件——`sim/face_delta.delta_of` 的 `obj`／`event` 入参直接取这两项，消费方因此不必重建
    对象表、也不必按对象序号回推实例身份。
    """

    face: PlayerState
    flow: FlowState
    public: dict[str, Any]
    obj: AF.FaceObject
    event: dict[str, Any]


def _make_masks(state: MutableState, *, seq: int, ts: int, rating: float) -> AF.FaceMasks:
    """由同一份公开面投影建三段面掩码（与决策面同源）。"""
    return AF.build_masks(state.to_raw(seq, ts=ts, rating=rating))


def _step(
    state: MutableState,
    action: AF.FaceAction,
    *,
    opponent: Any,
    seq: int,
    ts: int,
    rating: float,
) -> tuple[PlayerState, FlowState, AF.FaceObject, dict[str, Any]]:
    """一步推进的核心（`advance` 与 `advance_step` 共用；不重复建掩码、不重复投影）。"""
    row = write_face(int(action.op))
    if int(action.op) == AF.OP_COMBAT:
        if opponent is not None:
            state.opponent = opponent
        if state.opponent is None:
            raise AdvanceError("开战动作缺对手源（对手抽样属机会节点面，须由调用方注入）")
    masks = _make_masks(state, seq=seq, ts=ts, rating=rating)
    try:
        event = AF.apply(state, masks, action)
    except AF.FaceActionError as exc:
        raise AdvanceError("动作推进失败（%s）：%s" % (row.name, exc)) from exc
    state.last_advance_event = event
    return (
        state.to_state(seq, ts=ts, rating=rating),
        FlowState.of(state),
        masks.objs[int(action.obj)],
        event,
    )


def advance(
    state: MutableState,
    action: AF.FaceAction,
    *,
    opponent: Any = None,
    seq: int = 0,
    ts: int = 0,
    rating: float = 0.0,
) -> tuple[PlayerState, FlowState]:
    """推进一个原子动作：就地写 `state`，返回（下一公开面, 随机流位置）。

    `state` 是公开面的可写载体（`MutableState`）；`action` 是三元组（对象／操作／位姿）。
    `opponent` 是开战步的对手源（`OpponentProvider`；机会节点面，由调用方给）；
    `seq`／`ts`／`rating` 是观测面信封与段位分（不属转移状态，另由调用方持有）。
    需要本步的当事对象、执行事件与公开面字典时走 `advance_step`（同一实现，结果面更全）。
    """
    face, flow, _obj, _event = _step(
        state, action, opponent=opponent, seq=seq, ts=ts, rating=rating
    )
    return face, flow


def advance_step(
    state: MutableState,
    action: AF.FaceAction,
    *,
    opponent: Any = None,
    seq: int = 0,
    ts: int = 0,
    rating: float = 0.0,
) -> AdvanceStep:
    """推进一个原子动作并给出结果面（下一公开面、流位置、公开面字典、当事对象、事件）。

    采集与回放面用：`sim/face_delta.delta_of(..., obj=step.obj, event=step.event, ...)`
    直接得到本步增量，观测编码按增量打补丁；转移语义与 `advance` 逐位相同。
    """
    face, flow, obj, event = _step(
        state, action, opponent=opponent, seq=seq, ts=ts, rating=rating
    )
    return AdvanceStep(face=face, flow=flow, public=face.to_raw(), obj=obj, event=event)


def advance_many(
    state: MutableState,
    actions: list[AF.FaceAction],
    *,
    opponent: Any = None,
    seq: int = 0,
    ts: int = 0,
    rating: float = 0.0,
) -> tuple[PlayerState, FlowState]:
    """同一初始态上连续推进一串动作（逐步写 `state`；返回末态与末流位置）。"""
    face: PlayerState | None = None
    flow = FlowState.of(state)
    for i, action in enumerate(actions):
        face, flow = advance(
            state,
            action,
            opponent=opponent,
            seq=seq + i,
            ts=ts,
            rating=rating,
        )
    if face is None:
        face = state.to_state(seq, ts=ts, rating=rating)
    return face, flow


#: 读面（决策层共用读面 ∪ 执行层读面；与 `sim/action_rw.read_fields` 同源）
def read_face(op: int) -> tuple[str, ...]:
    """该动作的完整读面（`sim/action_rw.read_fields` 的转出，禁第二份）。"""
    from .action_rw import read_fields

    return read_fields(int(op))


__all__ = [
    "AdvanceError",
    "AdvanceStep",
    "FlowState",
    "PRIVATE_FACE_FIELDS",
    "RUN_PARAMS",
    "WRITE_FACE",
    "WriteFace",
    "advance",
    "advance_many",
    "advance_step",
    "read_face",
    "write_face",
    "write_fields",
]
