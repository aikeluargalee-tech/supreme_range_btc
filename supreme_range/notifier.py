from .models import EvaluationResult, format_dual_timestamps


def render_markdown_report(
    result: EvaluationResult, prev_verdict: str | None = None
) -> str:
    def dual(ms):
        return " / ".join(format_dual_timestamps(ms)) if ms else "unknown"

    lines = [
        "# Supreme Range BTC 4H Protocol Report",
        "",
        f"- **Pack #{result.pack_number or 'N/A'}** · v{result.version}",
        f"- Collection started {dual(result.collection_started_ms)}",
        f"- Generated {dual(result.generated_ms)}",
        f"- **Evaluation cutoff (UTC):** `{result.timestamp_utc}`",
        f"- **Evaluation cutoff (SGT):** `{result.timestamp_sgt}`",
        f"- **Verdict:** **{result.verdict}** (Prev: `{prev_verdict or 'NONE'}`)",
        f"- **Direction:** `{result.direction}`",
        f"- **Unvalidated heuristic score:** `{result.score_total if result.score_total is not None else 'N/A'} / {result.score_max}`",
        f"- **Telemetry Degraded:** `{result.telemetry_degraded}`",
        f"- **Missing required inputs:** {result.missing_telemetry}",
        f"- **Summary:** {result.reason}",
        "",
    ]

    diag = result.diagnostics
    for key in ("macro_shock_active", "magnet_swept", "funding_hit"):
        value = diag.get(key)
        lines.append(f"- {key} = {value if value is not None else 'unknown'}")
    for key in ("retest", "pending_retest"):
        if event := diag.get(key):
            lines.extend(
                ["", f"### {key}", *[f"- {k} = {v}" for k, v in event.items()]]
            )
    if sources := diag.get("sources"):
        lines.extend(
            [
                "",
                "## Source health",
                "",
                "Spot uses the close, taker and OI use the interval open, funding uses settlement.",
                "",
                "| Source | Healthy | Accepted | Latest UTC | Latest SGT |",
                "|---|---|---|---|---|",
            ]
        )
        for name, item in sources.items():
            lines.append(
                f"| {name} | {item['healthy']} | {item['accepted']} | {item['latest_utc'] or 'unknown'} | {item['latest_sgt'] or 'unknown'} |"
            )
        lines.append("")
    if result.range_context:
        rc = result.range_context
        lines.extend(
            [
                "## Frozen Range Context (42-Bar Pre-Deviation)",
                "",
                "| Metric | Value |",
                "| :--- | :--- |",
                f"| VAH | `{rc['vah']}` |",
                f"| POC | `{rc['poc']}` |",
                f"| VAL | `{rc['val']}` |",
                f"| Width (%) | `{rc['width_pct']}%` |",
                f"| POC Drift (%) | `{rc['poc_drift_pct']}%` |",
                f"| Prior Rejections (Low / High) | `{rc['prior_low_rejections']} / {rc['prior_high_rejections']}` |",
                f"| Frozen Window (UTC) | `{rc['anchor_start_utc']} -> {rc['anchor_end_utc']}` |",
                "",
            ]
        )

    if result.score_breakdown:
        lines.extend(
            [
                "## Stage 2 Confirmation Breakdown",
                "",
                "| Criterion | Points |",
                "| :--- | :--- |",
            ]
        )
        for k, v in result.score_breakdown.items():
            lines.append(f"| `{k}` | `{v}` |")
        lines.append("")

    if result.execution_plan:
        ep = result.execution_plan
        lines.extend(
            [
                "## Spot Execution Plan (Unleveraged)",
                "",
                f"- **Posture:** {ep['posture']}",
                f"- **Outer-Edge Entry Zone:** `{ep['entry_zone_low']}` to `{ep['entry_zone_high']}`",
                f"- **Target 1 (POC):** `{ep['target_1_poc']}`",
                f"- **Target 2 (Opposite Boundary Cushion):** `{ep['target_2_opposite']}`",
                f"- **Structural Invalidation (4H Close Boundary):** `{ep['invalidation_close_boundary']}`",
                f"- **Hard Structural Break (Sweep Wick Extreme):** `{ep['invalidation_wick_extreme']}`",
                "",
            ]
        )

    return "\n".join(lines)


def notify_transition(result, transition, *, enabled=False):
    """Explicit per-run opt-in. Never log URLs, credentials or provider bodies."""
    if not enabled or not transition:
        return False
    import logging
    import os
    import json
    import re
    from urllib.request import Request, urlopen
    from urllib.parse import urlencode

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not chat:
        logging.warning("Telegram configuration unavailable")
        return False
    try:
        message = f"Supreme Range BTC | {result.timestamp_utc} | {result.timestamp_sgt} | {result.direction} | {result.verdict}"
        request = Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=urlencode(dict(chat_id=chat, text=message)).encode(),
        )
        with urlopen(request, timeout=10) as response:
            if json.load(response).get("ok") is True:
                return True
    except Exception:
        pass
    logging.warning("Telegram delivery unconfirmed")
    return False
