"""sim.eventbus —— EventBus 直译（S5.144 M1；效果钩子主通道，E3 等价模拟）。

对照源码：Utility/EventBus.gd（133 行全）。
关键语义（必须保留）：
  1. connectEvent(emitter, signalName, receiver, method)：signalIDs 按名字
     首次出现顺序分配 int；connections 以 emissionID 为键——Godot 用
     emitter.instance_id() + signalID<<32 拼键（同 emitter+signal 多 handler
     = 数组追加；Godot 场景树信号重复 connect 报错语义在自建总线不适用——
     这里允许多 handler）。
  2. emitAndLog：event 非空先入 CombatLog（ctx.combat_log.log_event）；
     分发时**每次调用 handler 前检查 Game.fightEnded → 立即中止剩余分发**
     （战斗结束即切断效果链，防终局后连锁效果越权执行）。
  3. loggingMode：游戏默认 Instant；Delayed 仅对账/回放 UI 用 → v0 只实现
     Instant（queueSignal/flush 接口保留占位）。
  4. disconnectAll：combatEndDeferred 时全清（Game.gd:2954）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import GameContext


class EventBus:
    """模拟器内 EventBus（无 Godot 节点，emitter=任意对象 identity）。"""

    __slots__ = ("ctx", "_signal_ids", "_connections")

    def __init__(self, ctx: GameContext) -> None:
        self.ctx = ctx
        self._signal_ids: dict[str, int] = {}
        self._connections: dict[tuple[int, int], list[Callable[..., None]]] = {}

    # -- 连接管理 --------------------------------------------------------------
    def _emission_id(self, emitter: object, signal_id: int) -> tuple[int, int]:
        return (id(emitter), signal_id)

    def connect_event(self, emitter: object, signal_name: str,
                      handler: Callable[..., None]) -> None:
        if signal_name not in self._signal_ids:
            self._signal_ids[signal_name] = len(self._signal_ids)
        signal_id = self._signal_ids[signal_name]
        key = self._emission_id(emitter, signal_id)
        self._connections.setdefault(key, []).append(handler)

    # -- 发射 ------------------------------------------------------------------
    def emit_signal(self, emitter: object, signal_name: str,
                    args: list[Any] | None = None) -> None:
        """emitSignal：无事件入日志。"""
        self._emit_and_log(emitter, signal_name, None, args or [])

    def emit_event(self, emitter: object, signal_name: str, event, args=None) -> None:
        """emitEvent：event 非空先入 combat log。"""
        self._emit_and_log(emitter, signal_name, event, args or [])

    def log_event(self, event) -> None:
        """logEvent：无 emitter 的纯日志。"""
        self._emit_and_log(None, "", event, [])

    def _emit_and_log(self, emitter, signal_name: str, event, args: list[Any]) -> None:
        ctx = self.ctx
        if event is not None:
            ctx.combat_log.log_event(event)
        if emitter is None or signal_name not in self._signal_ids:
            return
        signal_id = self._signal_ids[signal_name]
        key = self._emission_id(emitter, signal_id)
        for handler in self._connections.get(key, []):
            if ctx.fight_ended:
                return
            handler(*args)

    def disconnect_all(self) -> None:
        self._connections.clear()
