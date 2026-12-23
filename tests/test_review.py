import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_safety import event, score
from supreme_range.config import RuntimePaths, FOUR_HOURS_MS as H
from supreme_range.models import Bar4H
from supreme_range.notifier import notify_transition
from supreme_range.scoring_engine import evaluate_protocol, compute_avwap
from supreme_range.storage import ProtocolStorage


class Review(TestCase):
    def test_optional_magnet(self):
        for high in (True, False):
            b, p, o, f = event(high)
            good = evaluate_protocol(b, p, o, f, macro_shock_active=False)
            self.assertEqual(good.verdict, "VALID_RECLAIM")
            self.assertFalse(good.telemetry_degraded)
            self.assertIsNone(good.diagnostics["magnet_swept"])
            self.assertEqual(good.score_breakdown["S5_magnet_or_funding"], 1)
            bad = evaluate_protocol(
                b, p, o, [], macro_shock_active=False, magnet_swept=True
            )
            self.assertEqual(bad.verdict, "WATCH_DEGRADED_FEED")
            self.assertIsNone(bad.execution_plan)
            self.assertIn("funding_8h", bad.missing_telemetry)
            unknown = evaluate_protocol(b, p, o, f)
            self.assertIsNone(unknown.gates["G4_macro_and_core_feed"])
            self.assertIsNone(unknown.execution_plan)

    def check_retest(self, high, status, borderline=False):
        b, p, o, f = event(high)
        c = 91000 if high else 89250
        b[-1] = replace(
            b[-1], close=c, low=min(c - 10, b[-1].low), high=max(c + 10, b[-1].high)
        )
        if borderline:
            o[b[-2].open_time_ms] = 50000
            f = [0.0] * 20
        initial = score(b, p, o, f)
        self.assertEqual(
            initial.verdict, "BORDERLINE_WATCH" if borderline else "WATCH_WAIT_RETEST"
        )
        with TemporaryDirectory() as d:
            paths = RuntimePaths.from_root(Path(d))
            store = ProtocolStorage(paths)
            store.record(initial, store.replay(b))
            pending = json.loads(paths.state_file.read_text())["pending_retest"]
            self.assertEqual(pending["status"], "PENDING")
            self.assertEqual(pending["sweep_open_ms"], b[-2].open_time_ms)
            c = (92500 if high else 87000) if status == "FAILED" else 90500
            for _ in range(2 if status == "EXPIRED" else 1):
                t = b[-1].close_time_ms
                b.append(Bar4H(t, t + H, c, c + 25, c - 25, c, 1000, 500))
                p[t] = 0
                o[t] = 50000
            raw = score(b, p, o, f)
            store = ProtocolStorage(paths)
            out, _, _ = store.record(raw, store.replay(b[-3:]))
            obs = out.diagnostics["retest"]
            self.assertEqual(obs["status"], status)
            self.assertEqual(obs["val"], pending["val"])
            self.assertIsNone(out.execution_plan)
            if status == "CONFIRMED_HOLD":
                self.assertEqual(obs["avwap"], compute_avwap(b, len(b) - 3))
                self.assertEqual(out.verdict, initial.verdict)
                self.assertNotIn("pending_retest", out.diagnostics)
            repeat, transition, _ = ProtocolStorage(paths).record(raw, b)
            self.assertEqual(repeat, out)
            self.assertFalse(transition)
            with sqlite3.connect(paths.db_file) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM audit").fetchone()[0], 2
                )

    def test_holds_after_restart(self):
        for high in (False, True):
            for borderline in (False, True):
                self.check_retest(high, "CONFIRMED_HOLD", borderline)

    def test_failed_or_missed(self):
        for high in (False, True):
            for status in ("FAILED", "EXPIRED"):
                self.check_retest(high, status)

    def test_inside_but_unfavorable(self):
        from supreme_range.retest import observe

        b, p, o, f = event()
        b[-1] = replace(b[-1], close=89250, high=89400)
        pending = score(b, p, o, f).diagnostics["pending_retest"]
        t = b[-1].close_time_ms
        b.append(Bar4H(t, t + H, 88000, 88010, 87990, 88000, 1000, 500))
        obs = observe(score(b, p, o, f), pending, b).diagnostics["retest"]
        self.assertTrue(obs["inside"])
        self.assertFalse(obs["favorable"])
        self.assertEqual(obs["status"], "FAILED")

    def test_telegram_opt_in(self):
        with (
            patch.dict(
                "os.environ",
                {"TELEGRAM_BOT_TOKEN": "0:TEST", "TELEGRAM_CHAT_ID": "TEST"},
                clear=True,
            ),
            patch("urllib.request.urlopen") as send,
        ):
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'
            r = score(*event())
            self.assertFalse(notify_transition(r, True))
            self.assertFalse(notify_transition(r, False, enabled=True))
            send.assert_not_called()
            self.assertTrue(notify_transition(r, True, enabled=True))
            send.assert_called_once()
