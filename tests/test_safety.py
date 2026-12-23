import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from test_protocol import _baseline_derivatives, _make_balanced_range_bars

from supreme_range.config import RulesConfig, RuntimePaths
from supreme_range.feeds import H, parse_okx, parse_spot
from supreme_range.models import Bar4H, RangeContext
from supreme_range.range_engine import build_frozen_range_context
from supreme_range.scoring_engine import (
    compute_avwap,
    count_shallow_taps,
    evaluate_protocol,
)
from supreme_range.storage import ProtocolStorage


def event(high=False):
    bars = _make_balanced_range_bars()
    t = bars[-1].close_time_ms
    values = (
        [(91500, 93200, 91400, 92700, 900), (92700, 92800, 91200, 91400, 500)]
        if high
        else [(88200, 88300, 86800, 87500, 1100), (87500, 88550, 87450, 88450, 1150)]
    )
    for o, h, l, c, buy in values:
        bars.append(Bar4H(t, t + H, o, h, l, c, 2000, buy))
        t += H
    p, o, f = _baseline_derivatives(bars)
    p[t - 2 * H] = 250 if high else -250
    o[t - 2 * H] = 48000
    f[-1] = 0.0004 if high else -0.0002
    return bars, p, o, f


def score(*args):
    return evaluate_protocol(*args, macro_shock_active=False, magnet_swept=False)


class Safety(TestCase):
    def test_symmetric_paths(self):
        for high in (True, False):
            data = event(high)
            r = score(*data)
            self.assertEqual(r.verdict, "VALID_RECLAIM", r)
            self.assertEqual(r.direction, "HIGH_SWEEP" if high else "LOW_SWEEP")
            bars, p, o, f = data
            scaled = score(bars, {k: 100 * v for k, v in p.items()}, o, f)
            self.assertEqual(r.score_breakdown, scaled.score_breakdown)
            self.assertEqual(
                r.diagnostics["perp_reclaim_z"], scaled.diagnostics["perp_reclaim_z"]
            )

    def test_unknowns(self):
        b, p, o, f = event()
        for res in [
            evaluate_protocol(b, p, o, f),
            evaluate_protocol(
                b, p, o, f[:19], macro_shock_active=False, magnet_swept=True
            ),
            score(b, p, {}, f),
        ]:
            self.assertTrue(res.telemetry_degraded)
            self.assertIsNone(res.execution_plan)
        self.assertEqual(evaluate_protocol(b, p, o, f).verdict, "WATCH_DEGRADED_FEED")
        del p[b[-21].open_time_ms]
        self.assertEqual(score(b, p, o, f).score_breakdown["S1_spot_vs_perp_cvd"], 0)

    def test_freeze_and_restart(self):
        b, p, o, f = event()
        b[-2] = replace(b[-2], volume=1e7)
        anchor = build_frozen_range_context(b[:-1])
        with TemporaryDirectory() as d:
            paths = RuntimePaths.from_root(Path(d))
            ProtocolStorage(paths).replay(b[:-1])
            store = ProtocolStorage(paths)
            self.assertEqual(build_frozen_range_context(store.replay(b[5:])), anchor)
            with self.assertRaises(ValueError):
                store.replay(b + [b[-1]])
            with self.assertRaises(ValueError):
                store.replay(b[:-1] + [replace(b[-1], volume=3000)])
            with self.assertRaises(ValueError):
                store.replay(
                    [
                        replace(
                            b[-1],
                            open_time_ms=b[-1].close_time_ms + H,
                            close_time_ms=b[-1].close_time_ms + 2 * H,
                        )
                    ]
                )
            self.assertEqual(store.replay(b), b)

    def test_spot_cutoff(self):
        b, p, o, f = event()
        t = b[-1].close_time_ms
        rows = [
            [
                x.open_time_ms,
                x.open,
                x.high,
                x.low,
                x.close,
                x.volume,
                x.close_time_ms - 1,
                0,
                0,
                x.taker_buy_base_vol,
            ]
            for x in b
        ]
        self.assertEqual(parse_spot(rows, t), b)
        self.assertEqual(parse_spot(rows, t - H), b[:-1])
        for bad in (
            rows[:-1],
            rows + [rows[-1]],
            rows[:4] + rows[5:],
            rows + [[t + H, 1, 1, 1, 1, 1, t + 2 * H - 1]],
        ):
            with self.assertRaises(ValueError):
                parse_spot(bad, t)
        rows[-1][6] = t
        with self.assertRaises(ValueError):
            parse_spot(rows, t)
        for x in (float("nan"), float("inf"), -10):
            self.assertEqual(
                score(b[:-1] + [replace(b[-1], low=x)], p, o, f).verdict,
                "DATA_UNAVAILABLE",
            )
        self.assertEqual(
            evaluate_protocol(b, p, o, f, cutoff_ms=t - H).verdict, "DATA_UNAVAILABLE"
        )

    def test_okx(self):
        t = 100 * H
        rows = [[t - i * H, "2", "5"] for i in range(22)]
        self.assertEqual(parse_okx(rows, "taker", t, "X")[t - H], 3)
        self.assertEqual(parse_okx([r + [999] for r in rows], "oi", t, "X")[t - H], 5)
        for bad in (
            rows[2:],
            rows + [rows[1]],
            rows + [[t + H, 2, 3]],
            rows[:-1] + [[t - 21 * H, 0, "NaN"]],
        ):
            with self.assertRaises(ValueError):
                parse_okx(bad, "taker", t, "X")

    def test_funding(self):
        t = 100 * H
        rows = [
            dict(fundingTime=t - 2 * i * H, instId="X", instType="SWAP", realizedRate=i)
            for i in range(20)
        ]
        self.assertEqual(parse_okx(rows, "funding", t + H, "X")[-1], 0)
        for bad in (
            rows[1:],
            rows + [rows[1]],
            rows + [dict(rows[0], fundingTime=t - H)],
            rows + [dict(rows[0], fundingTime=t + 2 * H)],
        ):
            with self.assertRaises(ValueError):
                parse_okx(bad, "funding", t, "X")

    def test_visits_and_volume(self):
        b = Bar4H(0, H, 10, 11, 9, 10, 0, 0)
        self.assertIsNone(compute_avwap([b], 0))
        rc = RangeContext(10, 15, 20, 2, 2, 0, "", "")
        self.assertEqual(
            count_shallow_taps([b] * 7, 7, "LOW_SWEEP", rc, RulesConfig()), 1
        )

    def test_audit(self):
        b, p, o, f = event()
        with TemporaryDirectory() as d:
            paths = RuntimePaths.from_root(Path(d))
            store = ProtocolStorage(paths)
            old = score(b[:-2], p, o, f)
            store.record_and_detect_transition(old)
            r = score(b, p, o, f)
            store.record_and_detect_transition(r)
            store.record_and_detect_transition(r)
            store.record_and_detect_transition(evaluate_protocol(b, p, o, f))
            with self.assertRaises(ValueError):
                store.record_and_detect_transition(old)
            self.assertEqual(
                json.loads(paths.state_file.read_text())["missed_closes"], 1
            )
            with sqlite3.connect(paths.db_file) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 3
                )

    def test_cutoff_millisecond_and_stale_source(self):
        from supreme_range.feeds import MarketDataFetcher

        b, p, o, f = event()
        t = b[-1].close_time_ms
        rows = [
            [
                x.open_time_ms,
                x.open,
                x.high,
                x.low,
                x.close,
                x.volume,
                x.close_time_ms - 1,
                0,
                0,
                x.taker_buy_base_vol,
            ]
            for x in b
        ]
        fetcher = MarketDataFetcher()
        fetcher.http.get_json = lambda url, params: (
            rows if "binance" in url else {"code": "0", "data": []}
        )
        with self.assertLogs("supreme_range.feeds"):
            self.assertEqual(fetcher.fetch_all(t - 1).spot_bars, b[:-1])
            self.assertEqual(fetcher.fetch_all(t).spot_bars, b)
            self.assertFalse(fetcher.fetch_all(t + H).spot_feed_ok)

    def test_output_contract(self):
        from dataclasses import fields
        from typing import get_args

        from supreme_range.models import EvaluationResult, Verdict

        b, p, o, f = event()
        results = [
            score(b, p, o, f),
            evaluate_protocol(b, p, o, f),
            score([], {}, {}, []),
            score(b[:-2], p, o, f),
            score(b[:-1], p, o, f),
        ]
        for r in results:
            data = json.loads(json.dumps(r.to_dict(), allow_nan=False))
            self.assertEqual(set(data), {x.name for x in fields(EvaluationResult)})
            self.assertIn(r.verdict, get_args(Verdict))
            self.assertEqual(bool(r.execution_plan), r.verdict == "VALID_RECLAIM")
            if r.score_total is not None:
                self.assertEqual(r.score_total, sum(r.score_breakdown.values()))
        self.assertEqual(results[2].verdict, "DATA_UNAVAILABLE")
        self.assertEqual(results[3].verdict, "NO_SETUP")

    def test_flat_invalid_and_watch(self):
        b, p, o, f = event()
        flat = [replace(x, open=10, close=10, high=10.01, low=9.99) for x in b]
        flat[-1] = replace(flat[-1], high=10.001, low=9.999)
        self.assertEqual(score(flat, p, o, f).verdict, "INVALID_RANGE")
        b[-1] = replace(b[-1], close=89250, high=89400)
        r = score(b, p, o, f)
        self.assertEqual(r.verdict, "WATCH_WAIT_RETEST")
        self.assertIsNone(r.execution_plan)
