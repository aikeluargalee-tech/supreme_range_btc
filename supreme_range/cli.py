from __future__ import annotations

import argparse
from dataclasses import replace
import json
import logging
import sys
import time
import unittest
from pathlib import Path

from .config import FOUR_HOURS_MS as H
from .config import FeedConfig, RulesConfig, RuntimePaths, load_overrides
from .feeds import MarketDataFetcher
from .models import format_dual_timestamps
from .scoring_engine import evaluate_protocol
from .notifier import notify_transition
from .storage import ProtocolStorage


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def observations(bundle, bars, cutoff):
    """Descriptive feed facts only. Never used by the scoring engine."""
    bar = bars[-1] if bars and bars[-1].close_time_ms == cutoff else None
    oi = bundle.oi_btc_by_open_ms
    current, prior = oi.get(cutoff - H), oi.get(cutoff - 2 * H)
    return {
        "spot_open_usdt": bar.open if bar else None,
        "spot_high_usdt": bar.high if bar else None,
        "spot_low_usdt": bar.low if bar else None,
        "spot_close_usdt": bar.close if bar else None,
        "spot_volume_btc": bar.volume if bar else None,
        "spot_taker_delta_btc": bar.spot_delta_btc if bar else None,
        "perp_taker_delta_btc": bundle.perp_deltas_by_open_ms.get(cutoff - H),
        "oi_btc": current,
        "prior_oi_btc": prior,
        "oi_change_4h_pct": 100 * (current - prior) / prior
        if prior and current is not None
        else None,
        "settled_funding_8h_fraction": bundle.funding_rates[-1]
        if bundle.funding_rates
        else None,
    }


def cmd_run(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    paths = RuntimePaths.from_root(root)
    now = int(time.time() * 1000)
    cutoff = now // H * H
    overrides = load_overrides(paths.overrides_file, cutoff)
    macro_shock = True if args.macro_shock else overrides["macro_shock_active"]
    magnet_swept = True if args.magnet_swept else overrides["magnet_swept"]
    fetcher = MarketDataFetcher(FeedConfig())
    bundle = fetcher.fetch_all(now)
    storage = ProtocolStorage(paths)
    try:
        bars = storage.replay(bundle.spot_bars)
    except ValueError as exc:
        logging.error("Replay refused: %s", exc)
        bars = []
        fetcher.audit["spot"]["error"] = str(exc)
    if int(time.time() * 1000) // H * H != cutoff:
        raise RuntimeError("Close changed while fetching. Retry.")
    result = evaluate_protocol(
        bars=bars,
        cutoff_ms=cutoff,
        perp_deltas_by_open_ms=bundle.perp_deltas_by_open_ms,
        oi_btc_by_open_ms=bundle.oi_btc_by_open_ms,
        funding_rates=bundle.funding_rates,
        spot_feed_ok=bundle.spot_feed_ok,
        macro_shock_active=macro_shock,
        magnet_swept=magnet_swept,
        cfg=RulesConfig(),
    )

    result.diagnostics.update(
        macro_shock_active=macro_shock,
        magnet_swept=magnet_swept,
        replay_bars=len(bars),
        score_kind="unvalidated heuristic",
    )
    sources = {}
    for name, info in fetcher.audit.items():
        stamp = info.get("latest_ms")
        utc, sgt = format_dual_timestamps(stamp) if stamp else (None, None)
        sources[name] = dict(
            healthy=bool(stamp and "error" not in info),
            latest_utc=utc,
            latest_sgt=sgt,
            accepted=info.get("accepted", 0),
        )
    result.diagnostics["sources"] = sources
    result.diagnostics["observations"] = observations(bundle, bars, cutoff)
    generated = int(time.time() * 1000)
    if generated // H * H != cutoff:
        raise RuntimeError("Close changed during evaluation. Retry.")
    result = replace(result, collection_started_ms=now, generated_ms=generated)
    result, transition, _ = storage.record(result, bars)
    notify_transition(result, transition, enabled=args.telegram)
    utc, sgt = format_dual_timestamps(now)
    logging.info(
        "Source audit %s", json.dumps(dict(utc=utc, sgt=sgt, sources=fetcher.audit))
    )
    print(json.dumps(result.to_dict(), indent=2, allow_nan=False))
    return 2 if result.verdict == "DATA_UNAVAILABLE" else 0


def cmd_self_test(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    suite = unittest.defaultTestLoader.discover(
        start_dir=str(root / "tests"), pattern="test_*.py"
    )
    runner = unittest.TextTestRunner(verbosity=2)
    outcome = runner.run(suite)
    return 0 if outcome.wasSuccessful() else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="supreme-range",
        description="Supreme Range BTC 4H Range Trading Protocol",
    )
    parser.add_argument("--root", default=".", help="Project root directory")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser(
        "run", help="Fetch latest closed 4H data, evaluate, persist, and report"
    )
    p_run.add_argument(
        "--macro-shock", action="store_true", help="Force Gate 4 macro shock veto"
    )
    p_run.add_argument(
        "--magnet-swept",
        action="store_true",
        help="Mark external liquidation magnet as swept (+1 pt)",
    )
    p_run.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)
    p_run.add_argument(
        "--telegram",
        action="store_true",
        help="Opt in to transition-only Telegram notifications",
    )
    p_run.set_defaults(func=cmd_run)

    p_test = sub.add_parser(
        "self-test", help="Run full offline deterministic unit test suite"
    )
    p_test.set_defaults(func=cmd_self_test)

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
