"""One subsequent close, strictly observational. Never re-score a past event."""

from dataclasses import replace

from .config import FOUR_HOURS_MS as H
from .models import format_dual_timestamps
from .scoring_engine import compute_avwap


def observe(result, pending, bars):
    if not pending:
        return result
    t = result.close_time_ms
    event = dict(pending, status="EXPIRED", observed_ms=t)
    if (
        t == pending["due_ms"]
        and result.verdict != "DATA_UNAVAILABLE"
        and bars
        and bars[-1].close_time_ms == t
    ):
        start = pending["sweep_open_ms"]
        window = [b for b in bars if start <= b.open_time_ms < t]
        if [b.open_time_ms for b in window] == list(range(start, t, H)):
            avwap = compute_avwap(window, 0)
            close = window[-1].close
            inside = pending["val"] < close < pending["vah"]
            low = pending["direction"] == "LOW_SWEEP"
            favorable = (
                None if avwap is None else (close > avwap if low else close < avwap)
            )
            event.update(close=close, avwap=avwap, inside=inside, favorable=favorable)
            if not inside or favorable is False:
                event["status"] = "FAILED"
            elif favorable:
                event["status"] = "CONFIRMED_HOLD"
    diag = dict(result.diagnostics, retest=event)
    if event["status"] == "CONFIRMED_HOLD" and result.verdict == "NO_SETUP":
        diag["independent_verdict"] = result.verdict
        return replace(
            result,
            diagnostics=diag,
            verdict=pending["watch"],
            direction=pending["direction"],
            execution_plan=None,
            reason="Prior watch held inside the frozen range on the favorable side of sweep AVWAP. Observation only.",
        )
    return replace(result, diagnostics=diag)
