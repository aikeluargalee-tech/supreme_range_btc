# Supreme Range BTC 4H Protocol Report

- **Pack #13** · v1.2.0
- Collection started 2026-12-26T14:51:20Z / 2026-12-26 22:51 SGT
- Generated 2026-12-26T14:51:21Z / 2026-12-26 22:51 SGT
- **Evaluation cutoff (UTC):** `2026-12-26T12:00:00Z`
- **Evaluation cutoff (SGT):** `2026-12-26 20:00 SGT`
- **Verdict:** **HARD_VETO** (Prev: `HARD_VETO`)
- **Direction:** `HIGH_SWEEP`
- **Unvalidated heuristic score:** `N/A / 10`
- **Telemetry Degraded:** `True`
- **Missing required inputs:** ['macro_shock_active']
- **Summary:** Hard Veto triggered by G2_deviation_window, G3_reclaim_close. Stand aside.

- macro_shock_active = unknown
- magnet_swept = unknown
- funding_hit = unknown

## Source health

Spot uses the close, taker and OI use the interval open, funding uses settlement.

| Source | Healthy | Accepted | Latest UTC | Latest SGT |
|---|---|---|---|---|
| spot | True | 119 | 2026-12-26T12:00:00Z | 2026-12-26 20:00 SGT |
| taker | True | 99 | 2026-12-26T08:00:00Z | 2026-12-26 16:00 SGT |
| oi | True | 99 | 2026-12-26T08:00:00Z | 2026-12-26 16:00 SGT |
| funding | True | 20 | 2026-12-26T08:00:00Z | 2026-12-26 16:00 SGT |

## Frozen Range Context (42-Bar Pre-Deviation)

| Metric | Value |
| :--- | :--- |
| VAH | `46483.8` |
| POC | `45054.64` |
| VAL | `44122.57` |
| Width (%) | `5.24%` |
| POC Drift (%) | `0.23%` |
| Prior Rejections (Low / High) | `4 / 4` |
| Frozen Window (UTC) | `2026-12-16T00:00:00Z -> 2026-12-22T20:00:00Z` |
