from __future__ import annotations

from .config import RulesConfig
from .models import Bar4H, RangeContext


def compute_volume_profile(
    window: list[Bar4H],
    num_bins: int = 40,
    value_area_pct: float = 0.70,
) -> tuple[float, float, float]:
    """Deterministic OHLC Volume Profile returning (VAL, POC, VAH)."""
    if not window:
        raise ValueError("Volume profile window cannot be empty.")

    min_low = min(b.low for b in window)
    max_high = max(b.high for b in window)
    if max_high <= min_low:
        return min_low, min_low, max_high

    bin_size = (max_high - min_low) / num_bins
    bins = [0.0] * num_bins

    for bar in window:
        start_bin = max(0, min(num_bins - 1, int((bar.low - min_low) / bin_size)))
        end_bin = max(0, min(num_bins - 1, int((bar.high - min_low) / bin_size)))
        span = (end_bin - start_bin) + 1
        vol_share = bar.volume / span
        for idx in range(start_bin, end_bin + 1):
            bins[idx] += vol_share

    total_vol = sum(bins)
    if total_vol <= 0:
        mid = (min_low + max_high) / 2.0
        return min_low, mid, max_high

    poc_idx = max(range(num_bins), key=lambda i: bins[i])
    target_vol = total_vol * value_area_pct

    lo = poc_idx
    hi = poc_idx
    cum_vol = bins[poc_idx]

    while cum_vol < target_vol and (lo > 0 or hi < num_bins - 1):
        left_vol = bins[lo - 1] if lo > 0 else -1.0
        right_vol = bins[hi + 1] if hi < num_bins - 1 else -1.0
        if right_vol >= left_vol and hi < num_bins - 1:
            hi += 1
            cum_vol += bins[hi]
        elif lo > 0:
            lo -= 1
            cum_vol += bins[lo]
        else:
            break

    val = min_low + (lo * bin_size)
    vah = min_low + ((hi + 1) * bin_size)
    poc = min_low + ((poc_idx + 0.5) * bin_size)
    return val, poc, vah


def count_boundary_rejections(
    window: list[Bar4H],
    val: float,
    vah: float,
    cfg: RulesConfig,
) -> tuple[int, int]:
    """Count distinct swing rejections off VAL and VAH within the balance window."""
    width = vah - val
    if width <= 0 or len(window) < 5:
        return 0, 0

    band = cfg.rejection_band_pct * width
    rebound = cfg.rejection_rebound_pct * width

    low_rejections: list[int] = []
    high_rejections: list[int] = []

    for i in range(1, len(window) - 1):
        b = window[i]
        if b.low <= window[i - 1].low and b.low <= window[i + 1].low:
            if b.low <= val + band:
                future_high = max(x.high for x in window[i : min(len(window), i + 4)])
                if future_high >= b.low + rebound:
                    if (
                        not low_rejections
                        or (i - low_rejections[-1]) >= cfg.min_bars_between_rejections
                    ):
                        low_rejections.append(i)

        if b.high >= window[i - 1].high and b.high >= window[i + 1].high:
            if b.high >= vah - band:
                future_low = min(x.low for x in window[i : min(len(window), i + 4)])
                if future_low <= b.high - rebound:
                    if (
                        not high_rejections
                        or (i - high_rejections[-1]) >= cfg.min_bars_between_rejections
                    ):
                        high_rejections.append(i)

    return len(low_rejections), len(high_rejections)


def build_frozen_range_context(
    bars: list[Bar4H],
    cfg: RulesConfig = RulesConfig(),
) -> tuple[RangeContext, int]:
    """Build anti-repainting RangeContext frozen immediately prior to any active deviation."""
    n = len(bars)
    min_needed = cfg.range_lookback_bars + cfg.max_bars_outside + 4
    if n < min_needed:
        raise ValueError(f"Need at least {min_needed} closed 4H bars; received {n}.")

    # An outside close locks the preceding window until the first return.
    # Never rebase a long breakout into a fresh four-bar opportunity.
    active = False
    for i in range(cfg.range_lookback_bars, n):
        if not active:
            anchor_end = i
            val, _, vah = compute_volume_profile(
                bars[i - cfg.range_lookback_bars : i],
                cfg.profile_bins,
                cfg.value_area_pct,
            )
        active = not val < bars[i].close < vah

    window = bars[anchor_end - cfg.range_lookback_bars : anchor_end]
    val, poc, vah = compute_volume_profile(
        window,
        num_bins=cfg.profile_bins,
        value_area_pct=cfg.value_area_pct,
    )

    half = len(window) // 2
    _, poc_first, _ = compute_volume_profile(window[:half], num_bins=cfg.profile_bins)
    _, poc_second, _ = compute_volume_profile(window[half:], num_bins=cfg.profile_bins)
    poc_drift_pct = (poc_second - poc_first) / poc_first if poc_first > 0 else 0.0

    low_rej, high_rej = count_boundary_rejections(window, val, vah, cfg)

    rctx = RangeContext(
        val=val,
        poc=poc,
        vah=vah,
        prior_low_rejections=low_rej,
        prior_high_rejections=high_rej,
        poc_drift_pct=poc_drift_pct,
        anchor_start_utc=window[0].close_iso_utc,
        anchor_end_utc=window[-1].close_iso_utc,
    )
    return rctx, anchor_end
