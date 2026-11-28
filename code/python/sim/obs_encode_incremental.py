"""sim.obs_encode_incremental —— 观测编码的逐步编码器（S5.1151／S5.1157）。

单源面：同一对局逐步编码的 `ObsEncoder`——本类是 `sim/obs_encode_patch.py::ObsPatch` 的
对外薄壳：给了 `FaceDelta` 且非整面变动就走增量补丁，否则走全量路径
（`sim/obs_encode.py::encode`，同时换种子）。两条路径逐位相同由回归与
`retain/bench_patch.py` 对拍（满盘、宝石、合成、交易态）。
"""

from __future__ import annotations

from typing import Any, Mapping

from . import action_face as face
from .obs_encode_l2 import full_cache
from .obs_encode_patch import ObsPatch
from .obs_encode_tokens import ObsEncoding


class ObsEncoder:
    """同一对局逐步编码：按 `FaceDelta` 只重算受影响件，其余行按序位复用。

    走增量的条件＝给了 `delta` 且 `delta.full` 为假；否则走全量路径并重取种子
    （开战、熔断、交易换物、以及要求掩码校验的调用）。
    """

    __slots__ = ("l2_channels", "points", "_patch", "_steps", "_encoding")

    def __init__(
        self,
        raw: Mapping[str, Any],
        *,
        l2_channels: bool = True,
        points: bool = True,
        masks: face.FaceMasks | None = None,
    ) -> None:
        self.l2_channels = bool(l2_channels)
        self.points = bool(points)
        self._steps = 0
        self._patch = self._seed(raw, masks=masks)
        self._encoding = self._patch.encoding

    def _seed(self, raw: Mapping[str, Any], *, masks: face.FaceMasks | None = None) -> ObsPatch:
        """按当前 raw obs 建种子（一次全量编码 ＋ L2 缓存）。"""
        from .obs_encode import encode

        cache = full_cache(raw)
        enc = encode(
            raw, l2=cache, masks=masks, l2_channels=self.l2_channels, points=self.points
        )
        return ObsPatch(
            raw, enc, cache, points=self.points, l2_channels=self.l2_channels
        )

    @property
    def encoding(self) -> ObsEncoding:
        """最近一次产出的编码（种子调用后即为种子态的编码）。"""
        return self._encoding

    def encode(
        self, raw: Mapping[str, Any], *, masks: face.FaceMasks | None = None, delta: Any = None
    ) -> ObsEncoding:
        """按当前公开状态编码（增量维护；与 `encode()` 全量逐位相同）。

        `delta`＝`SimBackend.face_step` 回传的 `FaceDelta`：给了就按它定位本步改了什么，
        不再逐件比对属性面；不给或 `delta.full` 为真则走全量路径。
        """
        self._steps += 1
        if masks is None and delta is not None and not delta.full:
            self._encoding = self._patch.step(raw, delta)
        else:
            self._encoding = self._patch.rebuild(raw, masks=masks)
        return self._encoding

    def stats(self) -> dict[str, int]:
        """增量统计：步数 ／ 本步重算件数 ／ 重算行数 ／ 受影响件数。"""
        out = dict(self._patch.stats)
        out["steps"] = int(self._steps)
        out["cache_edges"] = len(self._patch.cache.key_edges())
        return out
