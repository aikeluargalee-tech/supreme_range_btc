import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from test_safety import event, score
from supreme_range.config import RuntimePaths, FOUR_HOURS_MS as H
from supreme_range.feeds import RawMarketBundle
from supreme_range.cli import observations
from supreme_range.storage import ProtocolStorage


class TestPacket(TestCase):
    def test_legacy_restart_correction_and_gap(self):
        with TemporaryDirectory() as d:
            paths = RuntimePaths.from_root(Path(d))
            store = ProtocolStorage(paths)
            b, p, o, f = event()
            raw = score(b, p, o, f)
            t = raw.close_time_ms
            store.record(raw, b)
            with sqlite3.connect(paths.db_file) as db:
                legacy = raw.to_dict()
                for key in ("pack_number", "collection_started_ms", "generated_ms"):
                    legacy.pop(key)
                db.execute(
                    "UPDATE evaluations SET payload_json=?", (json.dumps(legacy),)
                )
            r = replace(raw, collection_started_ms=t + 1000, generated_ms=t + 2000)
            first, _, _ = ProtocolStorage(paths).record(r, b)
            self.assertEqual(first.pack_number, 1)
            retry, transition, _ = store.record(
                replace(r, collection_started_ms=t + 3000, generated_ms=t + 4000), b
            )
            self.assertEqual(first, retry)
            self.assertFalse(transition)
            corrected, _, _ = store.record(
                replace(
                    r,
                    reason="corrected",
                    collection_started_ms=t + 5000,
                    generated_ms=t + 6000,
                ),
                b,
            )
            self.assertEqual(corrected.pack_number, 1)
            with self.assertRaises(ValueError):
                store.record(r, b)
            for i, n in [(1, 2), (5, 3)]:
                missing = replace(score([], {}, {}, []), close_time_ms=t + i * H)
                out, _, _ = ProtocolStorage(paths).record(missing, [])
                self.assertEqual(out.pack_number, n)
                self.assertEqual(
                    json.loads(paths.latest_json.read_text())["pack_number"], n
                )
                self.assertEqual(
                    json.loads(paths.state_file.read_text())["pack_number"], n
                )
                self.assertIn(f"Pack #{n}", paths.latest_md.read_text())
            with self.assertRaises(ValueError):
                store.record(r, b)
            with sqlite3.connect(paths.db_file) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 5
                )
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0], 3
                )

    def test_descriptive_metrics(self):
        b, p, o, f = event()
        t = b[-1].close_time_ms
        bundle = RawMarketBundle(b, True, p, o, f, {})
        obs = observations(bundle, b, t)
        self.assertEqual(obs["spot_taker_delta_btc"], b[-1].spot_delta_btc)
        self.assertEqual(obs["perp_taker_delta_btc"], p[t - H])
        self.assertAlmostEqual(
            obs["oi_change_4h_pct"], 100 * (o[t - H] / o[t - 2 * H] - 1)
        )
        self.assertEqual(obs["settled_funding_8h_fraction"], f[-1])
        self.assertTrue(
            all(
                v is None
                for v in observations(
                    RawMarketBundle([], False, {}, {}, [], {}), [], t
                ).values()
            )
        )
