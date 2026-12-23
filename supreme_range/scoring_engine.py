from __future__ import annotations

import math
import statistics
import time
from dataclasses import asdict
from typing import Literal

from . import __version__
from .config import RulesConfig
from .feeds import H, validate_spot
from .models import (
    Bar4H,
    Direction,
    EvaluationResult,
    RangeContext,
    SpotExecutionPlan,
    TelemetrySnapshot,
    Verdict,
    format_dual_timestamps,
)
from .range_engine import build_frozen_range_context

PROTOCOL_NAME = "SUPREME_RANGE_BTC_4H"


def compute_atr14(bars: list[Bar4H]) -> float:
    if len(bars) < 15:
        raise ValueError("At least 15 closed 4H bars are required to compute ATR14.")
    trs: list[float] = []
    for i in range(1, len(bars)):
        prev_c = bars[i - 1].close
        b = bars[i]
        trs.append(max(b.high - b.low, abs(b.high - prev_c), abs(b.low - prev_c)))
    atr = sum(trs[:14]) / 14.0
    for tr in trs[14:]:
        atr = ((atr * 13.0) + tr) / 14.0
    return atr


def compute_avwap(bars: list[Bar4H], start_idx: int) -> float | None:
    num = 0.0
    den = 0.0
    for b in bars[start_idx:]:
        tp = (b.high + b.low + b.close) / 3.0
        num += tp * b.volume
        den += b.volume
    return num / den if den > 0 else None


def count_shallow_taps(
    bars: list[Bar4H],
    dev_start_idx: int,
    direction: Literal["LOW_SWEEP", "HIGH_SWEEP"],
    rctx: RangeContext,
    cfg: RulesConfig,
) -> int:
    """Count boundary touches in prior 18 bars that failed to bounce halfway to POC."""
    start = max(0, dev_start_idx - cfg.wall_lookback_bars)
    window = bars[start:dev_start_idx]
    if not window:
        return 0

    zone = cfg.wall_touch_zone_pct * rctx.width
    shallow_taps = 0

    if direction == "LOW_SWEEP":
        touch_thresh = rctx.val + zone
        half_target = rctx.val + 0.5 * (rctx.poc - rctx.val)
        tap_indices = [i for i, b in enumerate(window) if b.low <= touch_thresh]
    else:
        touch_thresh = rctx.vah - zone
        half_target = rctx.vah - 0.5 * (rctx.vah - rctx.poc)
        tap_indices = [i for i, b in enumerate(window) if b.high >= touch_thresh]

    clusters: list[int] = []
    for j, idx in enumerate(tap_indices):
        if not j or idx - tap_indices[j - 1] > 1:
            clusters.append(idx)

    for c_i, start_i in enumerate(clusters):
        end_i = clusters[c_i + 1] if c_i + 1 < len(clusters) else len(window)
        seg = window[start_i:end_i]
        if direction == "LOW_SWEEP":
            if max(b.high for b in seg) < half_target:
                shallow_taps += 1
        else:
            if min(b.low for b in seg) > half_target:
                shallow_taps += 1

    return shallow_taps


def build_telemetry_snapshot(
    bars: list[Bar4H],
    dev_start_idx: int,
    sweep_idx: int,
    perp_deltas_by_open_ms: dict[int, float],
    oi_btc_by_open_ms: dict[int, float],
    funding_rates: list[float],
    spot_feed_ok: bool,
    macro_shock_active: bool | None = None,
    magnet_swept: bool | None = None,
) -> TelemetrySnapshot:
    """Align Spot taker flow and OKX derivatives strictly to the sweep -> reclaim window."""
    spot_baseline = [b.spot_delta_btc for b in bars[-21:-1]]
    spot_std20 = statistics.stdev(spot_baseline) if len(spot_baseline) >= 2 else None
    if spot_std20 is not None and spot_std20 <= 0:
        spot_std20 = None
    spot_reclaim_delta = sum(b.spot_delta_btc for b in bars[sweep_idx:])

    perp_baseline = [
        perp_deltas_by_open_ms[b.open_time_ms]
        for b in bars[-21:-1]
        if b.open_time_ms in perp_deltas_by_open_ms
    ]
    perp_window_ok = all(
        b.open_time_ms in perp_deltas_by_open_ms for b in bars[dev_start_idx:]
    )
    perp_std20: float | None = None
    perp_sweep_delta: float | None = None
    perp_reclaim_delta: float | None = None

    if len(perp_baseline) == 20 and perp_window_ok:
        std_val = statistics.stdev(perp_baseline)
        if std_val > 0:
            perp_std20 = std_val
            perp_sweep_delta = sum(
                perp_deltas_by_open_ms[b.open_time_ms]
                for b in bars[dev_start_idx : sweep_idx + 1]
            )
            perp_reclaim_delta = sum(
                perp_deltas_by_open_ms[b.open_time_ms] for b in bars[sweep_idx:]
            )

    pre_idx = max(0, dev_start_idx - 1)
    pre_ts = bars[pre_idx].open_time_ms
    sweep_ts = bars[sweep_idx].open_time_ms
    oi_pct_change: float | None = None
    if pre_ts in oi_btc_by_open_ms and sweep_ts in oi_btc_by_open_ms:
        oi_pre = oi_btc_by_open_ms[pre_ts]
        oi_sweep = oi_btc_by_open_ms[sweep_ts]
        if oi_pre > 0:
            oi_pct_change = (oi_sweep - oi_pre) / oi_pre

    funding_8h: float | None = None
    funding_z20: float | None = None
    if len(funding_rates) >= 20:
        funding_8h = funding_rates[-1]
        window_f = funding_rates[-20:]
        f_std = statistics.stdev(window_f)
        if f_std > 0:
            funding_z20 = (funding_8h - statistics.fmean(window_f)) / f_std

    return TelemetrySnapshot(
        spot_feed_ok=spot_feed_ok,
        macro_shock_active=macro_shock_active,
        spot_cvd_reclaim_delta=spot_reclaim_delta,
        spot_cvd_std20=spot_std20,
        perp_cvd_reclaim_delta=perp_reclaim_delta,
        perp_cvd_sweep_delta=perp_sweep_delta,
        perp_cvd_std20=perp_std20,
        oi_sweep_pct_change=oi_pct_change,
        funding_8h_rate=funding_8h,
        funding_z20=funding_z20,
        magnet_swept=magnet_swept,
    )


def pending_event(verdict, direction, bar, sweep, box):
    due = bar.close_time_ms + H
    utc, sgt = format_dual_timestamps(due)
    return dict(
        status="PENDING",
        watch=verdict,
        direction=direction,
        sweep_open_ms=sweep.open_time_ms,
        anchor_end_utc=box.anchor_end_utc,
        val=box.val,
        poc=box.poc,
        vah=box.vah,
        due_ms=due,
        due_utc=utc,
        due_sgt=sgt,
    )


def evaluate_protocol(
    bars: list[Bar4H],
    perp_deltas_by_open_ms: dict[int, float],
    oi_btc_by_open_ms: dict[int, float],
    funding_rates: list[float],
    spot_feed_ok: bool = True,
    macro_shock_active: bool | None = None,
    magnet_swept: bool | None = None,
    cfg: RulesConfig = RulesConfig(),
    *,
    cutoff_ms: int | None = None,
) -> EvaluationResult:
    # Historical callers pass already aligned series. Live callers pin the cutoff.
    cutoff = (
        cutoff_ms if cutoff_ms is not None else (bars[-1].close_time_ms if bars else 0)
    )
    utc, sgt = format_dual_timestamps(cutoff)
    try:
        if (
            cutoff > int(time.time() * 1000)
            or not spot_feed_ok
            or cutoff % H
            or len(bars) < cfg.range_lookback_bars + cfg.max_bars_outside + 4
        ):
            raise ValueError
        validate_spot(bars, cutoff)
    except (TypeError, ValueError, OverflowError):
        return EvaluationResult(
            PROTOCOL_NAME,
            __version__,
            cutoff,
            utc,
            sgt,
            "NONE",
            "DATA_UNAVAILABLE",
            True,
            ["binance_spot_4h"],
            {},
            None,
            10,
            {},
            {},
            {},
            None,
            "Missing or invalid closed spot history.",
        )

    def valid(x):
        return type(x) in (float, int) and math.isfinite(x)

    missing = []
    if not all(valid(perp_deltas_by_open_ms.get(b.open_time_ms)) for b in bars[-21:]):
        missing.append("perp_flow")
        perp_deltas_by_open_ms = {}
    if not all(
        valid(oi_btc_by_open_ms.get(b.open_time_ms))
        and oi_btc_by_open_ms[b.open_time_ms] > 0
        for b in bars[-21:]
    ):
        missing.append("oi_btc")
        oi_btc_by_open_ms = {}
    if len(funding_rates) < 20 or not all(map(valid, funding_rates)):
        missing.append("funding_8h")
        funding_rates = []
    if type(macro_shock_active) is not bool:
        macro_shock_active = None
        missing.append("macro_shock_active")
    if type(magnet_swept) is not bool:
        magnet_swept = None

    rctx, anchor = build_frozen_range_context(bars, cfg)
    curr = bars[-1]
    atr14 = compute_atr14(bars)
    min_sweep = cfg.min_sweep_atr_mult * atr14

    direction: Direction = "NONE"
    bars_closed_outside = 0
    dev_start_idx = len(bars) - 1
    reclaimed_inside = rctx.val < curr.close < rctx.vah
    whipsaw_both = (curr.low <= rctx.val - min_sweep) and (
        curr.high >= rctx.vah + min_sweep
    )

    dev_start_idx = anchor
    bars_closed_outside = len(bars) - anchor - int(reclaimed_inside)
    if bars_closed_outside:
        direction = "LOW_SWEEP" if bars[anchor].close <= rctx.val else "HIGH_SWEEP"
        whipsaw_both |= any(
            (b.close >= rctx.vah if direction == "LOW_SWEEP" else b.close <= rctx.val)
            or (b.low <= rctx.val - min_sweep and b.high >= rctx.vah + min_sweep)
            for b in bars[anchor:]
        )
    elif not whipsaw_both:
        if curr.low <= rctx.val - min_sweep:
            direction = "LOW_SWEEP"
        elif curr.high >= rctx.vah + min_sweep:
            direction = "HIGH_SWEEP"

    rctx_dict = {
        "val": round(rctx.val, 2),
        "poc": round(rctx.poc, 2),
        "vah": round(rctx.vah, 2),
        "width_pct": round((rctx.width / rctx.poc) * 100.0, 2) if rctx.poc > 0 else 0.0,
        "poc_drift_pct": round(rctx.poc_drift_pct * 100.0, 2),
        "prior_low_rejections": rctx.prior_low_rejections,
        "prior_high_rejections": rctx.prior_high_rejections,
        "anchor_start_utc": rctx.anchor_start_utc,
        "anchor_end_utc": rctx.anchor_end_utc,
    }

    g1_range = (
        sum(b.volume for b in bars[anchor - cfg.range_lookback_bars : anchor]) > 0
        and rctx.prior_low_rejections >= cfg.min_rejections_per_side
        and rctx.prior_high_rejections >= cfg.min_rejections_per_side
        and (rctx.width / rctx.poc) >= cfg.min_range_width_pct
        and abs(rctx.poc_drift_pct) <= cfg.max_poc_drift_pct
    )
    if (
        direction == "NONE"
        and not whipsaw_both
        and macro_shock_active is not True
        and atr14 > 0
        and (curr.high - curr.low) <= cfg.max_shock_bar_atr_mult * atr14
    ):
        range_pos = (curr.close - rctx.val) / rctx.width if rctx.width > 0 else 0.5
        return EvaluationResult(
            protocol=PROTOCOL_NAME,
            version=__version__,
            close_time_ms=curr.close_time_ms,
            timestamp_utc=curr.close_iso_utc,
            timestamp_sgt=curr.close_sgt,
            direction="NONE",
            verdict="NO_SETUP" if g1_range else "INVALID_RANGE",
            telemetry_degraded=bool(missing),
            missing_telemetry=missing,
            gates={},
            score_total=None,
            score_max=10,
            score_breakdown={},
            diagnostics={
                "close": round(curr.close, 2),
                "atr14": round(atr14, 2),
                "range_position_pct": round(range_pos * 100.0, 2),
            },
            range_context=rctx_dict,
            execution_plan=None,
            reason="Invalid balance window."
            if not g1_range
            else "Price closed inside Value Area with no qualifying boundary sweep. Default posture: STAND ASIDE.",
        )

    sweep_slice = bars[dev_start_idx:]
    if direction == "LOW_SWEEP":
        rel_idx = min(range(len(sweep_slice)), key=lambda k: sweep_slice[k].low)
        sweep_extreme = sweep_slice[rel_idx].low
        sweep_depth_ok = sweep_extreme <= (rctx.val - min_sweep)
    else:
        rel_idx = max(range(len(sweep_slice)), key=lambda k: sweep_slice[k].high)
        sweep_extreme = sweep_slice[rel_idx].high
        sweep_depth_ok = sweep_extreme >= (rctx.vah + min_sweep)
    sweep_idx = dev_start_idx + rel_idx

    g2_window = (bars_closed_outside <= cfg.max_bars_outside) and sweep_depth_ok
    g3_reclaim = reclaimed_inside and (not whipsaw_both)
    bar_atr_mult = (curr.high - curr.low) / atr14 if atr14 > 0 else 0.0
    g4_macro_core = (
        spot_feed_ok
        and atr14 > 0
        and (macro_shock_active is not True)
        and (bar_atr_mult <= cfg.max_shock_bar_atr_mult)
    )

    gates = {
        "G1_range_valid": g1_range,
        "G2_deviation_window": g2_window,
        "G3_reclaim_close": g3_reclaim,
        "G4_macro_and_core_feed": g4_macro_core,
        "all_passed": all([g1_range, g2_window, g3_reclaim, g4_macro_core]),
    }

    if macro_shock_active is None and g4_macro_core:
        gates["G4_macro_and_core_feed"] = None
        gates["all_passed"] = None if gates["all_passed"] else False
    if gates["all_passed"] is False:
        failed = [k for k, v in gates.items() if k != "all_passed" and v is False]
        return EvaluationResult(
            protocol=PROTOCOL_NAME,
            version=__version__,
            close_time_ms=curr.close_time_ms,
            timestamp_utc=curr.close_iso_utc,
            timestamp_sgt=curr.close_sgt,
            direction=direction,
            verdict="HARD_VETO",
            telemetry_degraded=bool(missing),
            missing_telemetry=missing,
            gates=gates,
            score_total=None,
            score_max=10,
            score_breakdown={},
            diagnostics={
                "close": round(curr.close, 2),
                "bars_closed_outside": bars_closed_outside,
                "sweep_extreme": round(sweep_extreme, 2),
                "atr14": round(atr14, 2),
                "bar_atr_mult": round(bar_atr_mult, 2),
                "failed_gates": failed,
            },
            range_context=rctx_dict,
            execution_plan=None,
            reason=f"Hard Veto triggered by {', '.join(failed)}. Stand aside.",
        )

    tel = build_telemetry_snapshot(
        bars=bars,
        dev_start_idx=dev_start_idx,
        sweep_idx=sweep_idx,
        perp_deltas_by_open_ms=perp_deltas_by_open_ms,
        oi_btc_by_open_ms=oi_btc_by_open_ms,
        funding_rates=funding_rates,
        spot_feed_ok=spot_feed_ok,
        macro_shock_active=macro_shock_active,
        magnet_swept=magnet_swept,
    )

    missing_fields = missing

    s1_pts = 0
    spot_z: float | None = None
    perp_reclaim_z: float | None = None
    perp_sweep_z: float | None = None

    if (
        tel.spot_cvd_reclaim_delta is None
        or tel.spot_cvd_std20 is None
        or tel.perp_cvd_reclaim_delta is None
        or tel.perp_cvd_sweep_delta is None
        or tel.perp_cvd_std20 is None
    ):
        missing_fields.append("cvd_spot_or_perp")
    else:
        spot_z = tel.spot_cvd_reclaim_delta / tel.spot_cvd_std20
        perp_reclaim_z = tel.perp_cvd_reclaim_delta / tel.perp_cvd_std20
        perp_sweep_z = tel.perp_cvd_sweep_delta / tel.perp_cvd_std20
        if direction == "LOW_SWEEP":
            if spot_z >= cfg.spot_cvd_lead_sigma and spot_z > perp_reclaim_z:
                s1_pts = 3
            elif (
                abs(spot_z) < cfg.spot_cvd_lead_sigma
                and perp_sweep_z <= -cfg.perp_cvd_stretch_sigma
            ):
                s1_pts = 1
        else:
            if spot_z <= -cfg.spot_cvd_lead_sigma and spot_z < perp_reclaim_z:
                s1_pts = 3
            elif (
                abs(spot_z) < cfg.spot_cvd_lead_sigma
                and perp_sweep_z >= cfg.perp_cvd_stretch_sigma
            ):
                s1_pts = 1

    s2_pts = 0
    if tel.oi_sweep_pct_change is None:
        missing_fields.append("oi_sweep_pct_change")
    elif (
        tel.oi_sweep_pct_change <= cfg.oi_flush_pct
        or tel.oi_sweep_pct_change >= cfg.oi_trap_spike_pct
    ):
        s2_pts = 2

    sweep_avwap = compute_avwap(bars, sweep_idx)
    if sweep_avwap is None:
        missing_fields.append("sweep_avwap")
        s3_pts = 0
    elif direction == "LOW_SWEEP":
        s3_pts = 2 if curr.close > sweep_avwap else 0
    else:
        s3_pts = 2 if curr.close < sweep_avwap else 0

    vol_sma20 = statistics.fmean(b.volume for b in bars[-21:-1])
    vol_sweep = bars[sweep_idx].volume
    vol_reclaim = curr.volume
    s4_pts = (
        1
        if (
            vol_sma20 > 0
            and max(vol_sweep, vol_reclaim) >= cfg.climax_vol_sma_mult * vol_sma20
            and vol_reclaim >= cfg.min_reclaim_to_sweep_vol_ratio * vol_sweep
        )
        else 0
    )

    s5_pts = 0
    if direction == "LOW_SWEEP":
        funding_hit = (
            tel.funding_8h_rate is not None
            and tel.funding_8h_rate <= cfg.funding_low_stretch
        ) or (tel.funding_z20 is not None and tel.funding_z20 <= -cfg.funding_z_stretch)
    else:
        funding_hit = (
            tel.funding_8h_rate is not None
            and tel.funding_8h_rate >= cfg.funding_high_stretch
        ) or (tel.funding_z20 is not None and tel.funding_z20 >= cfg.funding_z_stretch)
    if bool(tel.magnet_swept) or funding_hit:
        s5_pts = 1

    assert direction in ("LOW_SWEEP", "HIGH_SWEEP")
    shallow_taps = count_shallow_taps(bars, dev_start_idx, direction, rctx, cfg)
    s6_pts = 1 if shallow_taps <= cfg.max_shallow_taps else 0

    total_score = s1_pts + s2_pts + s3_pts + s4_pts + s5_pts + s6_pts
    telemetry_degraded = len(missing_fields) > 0

    range_pos = (curr.close - rctx.val) / rctx.width
    cushion = cfg.opposite_target_cushion_pct * rctx.width

    if direction == "LOW_SWEEP":
        outer_edge_ok = (0.0 < range_pos <= cfg.outer_edge_max_pct) and (
            curr.close < rctx.poc
        )
        plan = SpotExecutionPlan(
            posture="SPOT_BUY_TRANCHE (Accumulate BTC at VAL Reclaim)",
            entry_zone_low=round(rctx.val, 2),
            entry_zone_high=round(rctx.val + cfg.outer_edge_max_pct * rctx.width, 2),
            target_1_poc=round(rctx.poc, 2),
            target_2_opposite=round(rctx.vah - cushion, 2),
            invalidation_close_boundary=round(rctx.val, 2),
            invalidation_wick_extreme=round(sweep_extreme, 2),
        )
    else:
        outer_edge_ok = ((1.0 - cfg.outer_edge_max_pct) <= range_pos < 1.0) and (
            curr.close > rctx.poc
        )
        plan = SpotExecutionPlan(
            posture="SPOT_TRIM_TRANCHE (Rotate BTC to USDT at VAH Reclaim)",
            entry_zone_low=round(rctx.vah - cfg.outer_edge_max_pct * rctx.width, 2),
            entry_zone_high=round(rctx.vah, 2),
            target_1_poc=round(rctx.poc, 2),
            target_2_opposite=round(rctx.val + cushion, 2),
            invalidation_close_boundary=round(rctx.vah, 2),
            invalidation_wick_extreme=round(sweep_extreme, 2),
        )

    verdict: Verdict
    if total_score >= 8:
        if telemetry_degraded:
            verdict = "WATCH_DEGRADED_FEED"
            reason = f"Score {total_score}/10 but required telemetry degraded ({', '.join(missing_fields)}). Capped at WATCH."
        elif not outer_edge_ok:
            verdict = "WATCH_WAIT_RETEST"
            reason = f"Score {total_score}/10 confirmed, but close ({range_pos * 100:.1f}% of box) already left outer 20% edge. Wait for retest."
        else:
            verdict = "VALID_RECLAIM"
            reason = f"All 4 gates passed with {total_score}/10 confirmation inside outer 20% edge. Actionable spot setup."
    elif total_score >= 6:
        verdict = "BORDERLINE_WATCH"
        reason = f"Score {total_score}/10. Require next 4H bar to hold inside boundary and favorable side of Sweep AVWAP."
    else:
        verdict = "DEAD_CAT_REJECT"
        reason = f"Score {total_score}/10. Insufficient spot confirmation; treat as dead-cat bounce and stand aside."

    observation = {}
    if verdict in ("WATCH_WAIT_RETEST", "BORDERLINE_WATCH"):
        observation["pending_retest"] = pending_event(
            verdict, direction, curr, bars[sweep_idx], rctx
        )

    return EvaluationResult(
        protocol=PROTOCOL_NAME,
        version=__version__,
        close_time_ms=curr.close_time_ms,
        timestamp_utc=curr.close_iso_utc,
        timestamp_sgt=curr.close_sgt,
        direction=direction,
        verdict=verdict,
        telemetry_degraded=telemetry_degraded,
        missing_telemetry=missing_fields,
        gates=gates,
        score_total=total_score,
        score_max=10,
        score_breakdown={
            "S1_spot_vs_perp_cvd": s1_pts,
            "S2_oi_dislocation": s2_pts,
            "S3_sweep_avwap": s3_pts,
            "S4_climax_volume": s4_pts,
            "S5_magnet_or_funding": s5_pts,
            "S6_wall_integrity": s6_pts,
        },
        diagnostics={
            **observation,
            "magnet_swept": magnet_swept,
            "macro_shock_active": macro_shock_active,
            "funding_hit": funding_hit if tel.funding_8h_rate is not None else None,
            "close": round(curr.close, 2),
            "bars_closed_outside": bars_closed_outside,
            "atr14": round(atr14, 2),
            "bar_atr_mult": round(bar_atr_mult, 2),
            "range_position_pct": round(range_pos * 100.0, 2),
            "outer_edge_ok": outer_edge_ok,
            "sweep_extreme": round(sweep_extreme, 2),
            "sweep_avwap": round(sweep_avwap, 2) if sweep_avwap is not None else None,
            "shallow_taps_prior_18": shallow_taps,
            "spot_cvd_z": round(spot_z, 3) if spot_z is not None else None,
            "perp_reclaim_z": round(perp_reclaim_z, 3)
            if perp_reclaim_z is not None
            else None,
            "perp_sweep_z": round(perp_sweep_z, 3)
            if perp_sweep_z is not None
            else None,
            "oi_sweep_pct": round(tel.oi_sweep_pct_change * 100.0, 3)
            if tel.oi_sweep_pct_change is not None
            else None,
            "funding_8h_pct": round(tel.funding_8h_rate * 100.0, 4)
            if tel.funding_8h_rate is not None
            else None,
            "funding_z20": round(tel.funding_z20, 3)
            if tel.funding_z20 is not None
            else None,
        },
        range_context=rctx_dict,
        execution_plan=asdict(plan) if verdict == "VALID_RECLAIM" else None,
        reason=reason,
    )
