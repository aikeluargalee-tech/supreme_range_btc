from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest

from supreme_range.config import FOUR_HOURS_MS, RulesConfig, RuntimePaths
from supreme_range.models import Bar4H
from supreme_range.scoring_engine import evaluate_protocol
from supreme_range.storage import ProtocolStorage


def _make_balanced_range_bars(count: int = 70, start_ms: int = 1_766_000_000_000 // FOUR_HOURS_MS * FOUR_HOURS_MS) -> list[Bar4H]:
    """Generate clean horizontal 4H range bars oscillating between 88,000 and 94,000."""
    bars: list[Bar4H] = []
    cycle_closes = [91000, 92600, 93800, 92400, 91000, 89600, 88200, 89500, 91000, 91200]
    for i in range(count):
        open_ms = start_ms + (i * FOUR_HOURS_MS)
        c = float(cycle_closes[i % len(cycle_closes)])
        o = float(cycle_closes[(i - 1) % len(cycle_closes)]) if i > 0 else 91000.0
        hi = max(o, c) + (450.0 if c >= 93500 else 250.0)
        lo = min(o, c) - (450.0 if c <= 88500 else 250.0)
        vol = 1000.0
        delta = 60.0 * math.sin(i * 0.9)
        taker_buy = (vol + delta) / 2.0
        bars.append(
            Bar4H(
                open_time_ms=open_ms,
                close_time_ms=open_ms + FOUR_HOURS_MS,
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=vol,
                taker_buy_base_vol=taker_buy,
            )
        )
    return bars


def _baseline_derivatives(bars: list[Bar4H]) -> tuple[dict[int, float], dict[int, float], list[float]]:
    perp = {b.open_time_ms: 80.0 * math.cos(i * 0.8) for i, b in enumerate(bars)}
    oi = {b.open_time_ms: 50_000.0 for b in bars}
    funding = [0.0001 + (0.00001 * ((i % 3) - 1)) for i in range(25)]
    return perp, oi, funding


class TestSupremeRangeProtocol(unittest.TestCase):
    def test_valid_low_sweep_reclaim(self) -> None:
        bars = _make_balanced_range_bars(70)
        last = bars[-1]
        t1 = last.open_time_ms + FOUR_HOURS_MS
        sweep_bar = Bar4H(
            open_time_ms=t1,
            close_time_ms=t1 + FOUR_HOURS_MS,
            open=88200.0,
            high=88300.0,
            low=86800.0,
            close=87500.0,
            volume=2100.0,
            taker_buy_base_vol=1100.0,
        )
        t2 = t1 + FOUR_HOURS_MS
        # Closes at 88,450 (~13.8% above VAL=87,912.50, inside outer 20% edge & above Sweep AVWAP)
        reclaim_bar = Bar4H(
            open_time_ms=t2,
            close_time_ms=t2 + FOUR_HOURS_MS,
            open=87500.0,
            high=88550.0,
            low=87450.0,
            close=88450.0,
            volume=1900.0,
            taker_buy_base_vol=1150.0,
        )
        bars.extend([sweep_bar, reclaim_bar])
        perp, oi, funding = _baseline_derivatives(bars)

        perp[t1] = -250.0
        perp[t2] = 40.0
        oi[t1] = 48_250.0
        oi[t2] = 48_600.0
        funding[-1] = -0.00018

        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True, macro_shock_active=False, magnet_swept=False, cfg=RulesConfig())
        self.assertEqual(res.direction, "LOW_SWEEP")
        self.assertEqual(res.verdict, "VALID_RECLAIM")
        self.assertGreaterEqual(res.score_total or 0, 8)
        self.assertFalse(res.telemetry_degraded)
        self.assertIsNotNone(res.execution_plan)

    def test_extended_reclaim_triggers_watch_wait_retest(self) -> None:
        bars = _make_balanced_range_bars(70)
        last = bars[-1]
        t1 = last.open_time_ms + FOUR_HOURS_MS
        sweep_bar = Bar4H(t1, t1 + FOUR_HOURS_MS, 88200.0, 88300.0, 86800.0, 87500.0, 2100.0, 1100.0)
        t2 = t1 + FOUR_HOURS_MS
        # Closes at 89,250 (>20% above VAL) -> high score, but chases middle of box
        reclaim_bar = Bar4H(t2, t2 + FOUR_HOURS_MS, 87500.0, 89400.0, 87450.0, 89250.0, 1900.0, 1150.0)
        bars.extend([sweep_bar, reclaim_bar])
        perp, oi, funding = _baseline_derivatives(bars)

        perp[t1] = -250.0
        perp[t2] = 40.0
        oi[t1] = 48_250.0
        oi[t2] = 48_600.0
        funding[-1] = -0.00018

        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True, macro_shock_active=False, magnet_swept=False, cfg=RulesConfig())
        self.assertEqual(res.verdict, "WATCH_WAIT_RETEST")
        self.assertGreaterEqual(res.score_total or 0, 8)

    def test_degraded_telemetry_caps_at_watch(self) -> None:
        bars = _make_balanced_range_bars(70)
        last = bars[-1]
        t1 = last.open_time_ms + FOUR_HOURS_MS
        t2 = t1 + FOUR_HOURS_MS
        bars.append(Bar4H(t1, t1 + FOUR_HOURS_MS, 88200.0, 88300.0, 86800.0, 87500.0, 2100.0, 1150.0))
        bars.append(Bar4H(t2, t2 + FOUR_HOURS_MS, 87500.0, 88550.0, 87450.0, 88450.0, 1900.0, 1200.0))

        res = evaluate_protocol(bars, {}, {}, [], spot_feed_ok=True, macro_shock_active=False, magnet_swept=False, cfg=RulesConfig())
        self.assertTrue(res.telemetry_degraded)
        self.assertNotEqual(res.verdict, "VALID_RECLAIM")

    def test_gate2_fails_after_five_bars_outside(self) -> None:
        bars = _make_balanced_range_bars(70)
        t = bars[-1].open_time_ms
        for _ in range(5):
            t += FOUR_HOURS_MS
            bars.append(Bar4H(t, t + FOUR_HOURS_MS, 86500.0, 87000.0, 86000.0, 86400.0, 1200.0, 600.0))
        t += FOUR_HOURS_MS
        bars.append(Bar4H(t, t + FOUR_HOURS_MS, 86400.0, 88550.0, 86300.0, 88450.0, 1800.0, 1100.0))

        perp, oi, funding = _baseline_derivatives(bars)
        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True, macro_shock_active=False, magnet_swept=False, cfg=RulesConfig())
        self.assertEqual(res.verdict, "HARD_VETO")
        self.assertFalse(res.gates["G2_deviation_window"])

    def test_dead_cat_bounce_rejected(self) -> None:
        bars = _make_balanced_range_bars(70)
        t1 = bars[-1].open_time_ms + FOUR_HOURS_MS
        t2 = t1 + FOUR_HOURS_MS
        bars.append(Bar4H(t1, t1 + FOUR_HOURS_MS, 89500.0, 89600.0, 86500.0, 87200.0, 2600.0, 700.0))
        bars.append(Bar4H(t2, t2 + FOUR_HOURS_MS, 87200.0, 89500.0, 87100.0, 88450.0, 800.0, 350.0))

        perp, oi, funding = _baseline_derivatives(bars)
        perp[t1] = -40.0
        perp[t2] = 220.0
        oi[t1] = 49_800.0
        oi[t2] = 49_700.0

        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True, macro_shock_active=False, magnet_swept=False, cfg=RulesConfig())
        self.assertEqual(res.verdict, "DEAD_CAT_REJECT")
        self.assertLessEqual(res.score_total or 0, 5)

    def test_macro_shock_triggers_hard_veto(self) -> None:
        bars = _make_balanced_range_bars(70)
        t1 = bars[-1].open_time_ms + FOUR_HOURS_MS
        bars.append(Bar4H(t1, t1 + FOUR_HOURS_MS, 88200.0, 88550.0, 86900.0, 88450.0, 1800.0, 1100.0))
        perp, oi, funding = _baseline_derivatives(bars)

        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True, macro_shock_active=True)
        self.assertEqual(res.verdict, "HARD_VETO")
        self.assertFalse(res.gates["G4_macro_and_core_feed"])

    def test_storage_transition_deduplication(self) -> None:
        bars = _make_balanced_range_bars(70)
        perp, oi, funding = _baseline_derivatives(bars)
        res = evaluate_protocol(bars, perp, oi, funding, spot_feed_ok=True)

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths.from_root(Path(tmp))
            store = ProtocolStorage(paths)

            t1, _ = store.record_and_detect_transition(res)
            self.assertTrue(t1)

            t2, _ = store.record_and_detect_transition(res)
            self.assertFalse(t2)


if __name__ == "__main__":
    unittest.main()
