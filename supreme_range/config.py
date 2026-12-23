from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc
SGT = timezone(timedelta(hours=8))
FOUR_HOURS_MS = 4 * 60 * 60 * 1000


@dataclass(frozen=True)
class FeedConfig:
    binance_spot_klines_url: str = "https://data-api.binance.vision/api/v3/klines"
    binance_symbol: str = "BTCUSDT"
    binance_interval: str = "4h"
    binance_limit: int = 120

    okx_base_url: str = "https://www.okx.com"
    okx_inst_id: str = "BTC-USDT-SWAP"
    okx_period: str = "4H"
    okx_limit: int = 100

    timeout_seconds: float = 15.0
    max_retries: int = 3
    retry_backoff_seconds: float = 1.5
    user_agent: str = "SupremeRangeBTCProtocol/1.0"


@dataclass(frozen=True)
class RulesConfig:
    # Volume Profile & Range Structure (Gate 1)
    range_lookback_bars: int = 42  # 7 days of 4H bars
    profile_bins: int = 40
    value_area_pct: float = 0.70
    min_rejections_per_side: int = 2
    rejection_band_pct: float = 0.18
    rejection_rebound_pct: float = 0.20
    min_bars_between_rejections: int = 3
    min_range_width_pct: float = 0.03
    max_poc_drift_pct: float = 0.015

    # Deviation Window & Volatility Shock (Gates 2 & 4)
    max_bars_outside: int = 4
    min_sweep_atr_mult: float = 0.15
    max_shock_bar_atr_mult: float = 3.0

    # Stage 2 Confirmation Thresholds (10 Points Total)
    spot_cvd_lead_sigma: float = 0.50
    perp_cvd_stretch_sigma: float = 1.00
    oi_flush_pct: float = -0.020
    oi_trap_spike_pct: float = 0.025
    climax_vol_sma_mult: float = 1.50
    min_reclaim_to_sweep_vol_ratio: float = 0.75
    funding_low_stretch: float = -0.00010
    funding_high_stretch: float = 0.00030
    funding_z_stretch: float = 1.50
    wall_lookback_bars: int = 18
    wall_touch_zone_pct: float = 0.10
    max_shallow_taps: int = 2  # Pass if <= 2 (< 3)

    # Stage 3 Outer-Edge Filter & Spot Target Cushion
    outer_edge_max_pct: float = 0.20
    opposite_target_cushion_pct: float = 0.10


@dataclass(frozen=True)
class RuntimePaths:
    root_dir: Path
    data_dir: Path
    output_dir: Path
    state_file: Path
    db_file: Path
    overrides_file: Path
    latest_json: Path
    latest_md: Path

    @classmethod
    def from_root(cls, root: Path) -> RuntimePaths:
        data_dir = root / "data"
        output_dir = root / "output"
        return cls(
            root_dir=root,
            data_dir=data_dir,
            output_dir=output_dir,
            state_file=data_dir / "state.json",
            db_file=data_dir / "supreme_range.db",
            overrides_file=data_dir / "overrides.json",
            latest_json=output_dir / "latest_signal.json",
            latest_md=output_dir / "latest_report.md",
        )


def load_overrides(path: Path, cutoff: int) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict) or raw.get("close_time_ms") != cutoff:
        raw = {}
    return {
        k: raw.get(k) if type(raw.get(k)) is bool else None
        for k in ("macro_shock_active", "magnet_swept")
    }
