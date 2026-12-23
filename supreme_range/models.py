from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from .config import SGT, UTC

Direction = Literal["LOW_SWEEP", "HIGH_SWEEP", "NONE"]
Verdict = Literal[
    "DATA_UNAVAILABLE",
    "INVALID_RANGE",
    "NO_SETUP",
    "HARD_VETO",
    "DEAD_CAT_REJECT",
    "BORDERLINE_WATCH",
    "WATCH_WAIT_RETEST",
    "WATCH_DEGRADED_FEED",
    "VALID_RECLAIM",
]


def format_dual_timestamps(ts_ms: int) -> tuple[str, str]:
    dt_utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)
    dt_sgt = dt_utc.astimezone(SGT)
    return (
        dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        dt_sgt.strftime("%Y-%m-%d %H:%M SGT"),
    )


@dataclass(frozen=True)
class Bar4H:
    """Strictly closed 4H Binance Spot OHLCV bar with taker-flow delta."""

    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_base_vol: float

    @property
    def spot_delta_btc(self) -> float:
        """Net aggressive spot volume in BTC: taker_buy - taker_sell."""
        return (2.0 * self.taker_buy_base_vol) - self.volume

    @property
    def close_iso_utc(self) -> str:
        return format_dual_timestamps(self.close_time_ms)[0]

    @property
    def close_sgt(self) -> str:
        return format_dual_timestamps(self.close_time_ms)[1]


@dataclass(frozen=True)
class RangeContext:
    """Frozen pre-deviation 42-bar Value Area and horizontal balance metrics."""

    val: float
    poc: float
    vah: float
    prior_low_rejections: int
    prior_high_rejections: int
    poc_drift_pct: float
    anchor_start_utc: str
    anchor_end_utc: str

    @property
    def width(self) -> float:
        return self.vah - self.val


@dataclass(frozen=True)
class TelemetrySnapshot:
    """Aligned Spot + OKX Perp derivatives snapshot for a candidate sweep window."""

    spot_feed_ok: bool
    macro_shock_active: bool | None
    spot_cvd_reclaim_delta: float | None
    spot_cvd_std20: float | None
    perp_cvd_reclaim_delta: float | None
    perp_cvd_sweep_delta: float | None
    perp_cvd_std20: float | None
    oi_sweep_pct_change: float | None
    funding_8h_rate: float | None
    funding_z20: float | None
    magnet_swept: bool | None


@dataclass(frozen=True)
class SpotExecutionPlan:
    """Unleveraged bidirectional spot swing levels (no tight stop-loss assumption)."""

    posture: str
    entry_zone_low: float
    entry_zone_high: float
    target_1_poc: float
    target_2_opposite: float
    invalidation_close_boundary: float
    invalidation_wick_extreme: float


@dataclass(frozen=True)
class EvaluationResult:
    protocol: str
    version: str
    close_time_ms: int
    timestamp_utc: str
    timestamp_sgt: str
    direction: Direction
    verdict: Verdict
    telemetry_degraded: bool
    missing_telemetry: list[str]
    gates: dict[str, bool | None]
    score_total: int | None
    score_max: int
    score_breakdown: dict[str, int]
    diagnostics: dict[str, Any]
    range_context: dict[str, Any]
    execution_plan: dict[str, Any] | None
    reason: str
    pack_number: int | None = None
    collection_started_ms: int | None = None
    generated_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
