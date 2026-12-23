# Supreme Range BTC • v1.2.0

Read-only BTC/USDT spot swing companion. Python 3.10+ standard library and self-contained HTML. No trading, exchange credentials or leverage. Optional alerts are off by default. The score is an unvalidated heuristic. No performance claims.

## Run from this directory

```sh
python run_protocol.py self-test
python run_protocol.py run --verbose
python -m http.server 8000 --bind 127.0.0.1
```

Open http://127.0.0.1:8000/ and refresh after a new run. The dashboard rejects expired results at the next UTC four-hour boundary. Preview States cycles synthetic illustrations. Load Live JSON returns to the file. Run the CLI before opening a fresh checkout.

## Decision contract

The latest completed UTC slot is the evaluation cutoff. DATA_UNAVAILABLE (exit 2) means missing, stale, inconsistent or insufficient spot history. The timestamp then denotes an expected cutoff only. INVALID_RANGE means an invalid balance without an event. NO_SETUP means a balanced window without a qualifying sweep. HARD_VETO indicates failed gates. A null gate is unknown. Only VALID_RECLAIM gets a spot plan. All watches and rejections have a null plan.

Only in an isolated private copy, manual facts expire each close. Edit data/overrides.json only with verified facts. Use the numeric close_time_ms from that run and true, false or null for each flag. The CLI also supports --macro-shock and --magnet-swept to affirm these events for this invocation. An unknown macro check keeps unattended candidates watch-only until that cutoff is verified. An optional unknown magnet remains null. S5 earns at most one point for either a confirmed swept magnet or qualifying funding. Missing funding still blocks action even with a confirmed magnet. Spot and perp use separate 20-slot standard deviations. The original thresholds are unchanged.

## One-close retest observation

WATCH_WAIT_RETEST and BORDERLINE_WATCH persist a pending event in the SQLite evaluation and state.json. Direction, sweep open and frozen anchor identify the event. At the immediately following close the test requires a strict close inside the original unrounded VAL and VAH and above the updated sweep AVWAP for a low sweep or below it for a high sweep. FAILED records a violated condition. EXPIRED records an unavailable or missed observation. A corrected same-close rerun can resolve missing data. A later close cannot substitute.

CONFIRMED_HOLD keeps the original watch for that observation when the independent evaluation finds NO_SETUP. The current range and prior frozen box are reported separately. No automatic promotion, repeated extension or reuse of the previous score occurs. Independent new events keep their own verdict and gates. The original watch and the retest remain in the audit.

## Optional notifications

Only an explicit --telegram on a run with a new-close verdict or direction transition enables a send. The initial evaluation counts as a transition. Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID outside the project only if separately authorized. Same-close corrections do not resend. Delivery is best effort with no automatic retry. The workflow never opts in. QA uses a mocked transport.

## Data and replay

- [Binance Spot](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market) BTCUSDT klines use UTC opens, inclusive close at open + 4h − 1ms and base taker buy at index 9. The model uses exclusive closes. A forming row is excluded.
- [OKX v5](https://www.okx.com/docs-v5/en/) BTC-USDT-SWAP only. Contract taker volume requests unit 0 (crypto), subtracting sell from buy. OI uses oiCcy at index 2. Both are keyed by period start. The docs call ts a timestamp. check_alignment.py compares four-hour observations with hourly data. The sample supports start labels through hourly volume sums and last-hour OI proximity, with small OI sampling differences. Funding requires the last 20 consecutive 8h realizedRate settlements ending at or before cutoff. Changed cadence disables this input.
- The CLI validates timestamps and source freshness. evaluate_protocol is a replay function for prealigned inputs, including settled funding values in chronological order. Explicit cutoff_ms pins the expected end. Do not send raw provider rows to this function.
- The first run seeds the SQLite candles table from available closed history. The engine replays forward, freezing the preceding 42 bars at the first outside close through the return inside, including expired deviations. A same-bar sweep uses only prior bars. A prolonged breakout stays vetoed until return. Initial history cannot reveal events predating the seed.
- Missing scheduled closes are replayed from overlapping spot history and counted in state. Only the current verdict is produced. Historical manual flags and derivatives are never invented. Gaps beyond the feed window and conflicts require review and restoration of verified history before resuming. Preserve data/supreme_range.db between runs.
- evaluations indexes the latest result per close. audit retains changed versions. Exact repeats regenerate exports without duplicating audit entries. Older writes fail. Files replace individually. Retry after interruption. The database and full replay grow with history.


## Public hosting

**This repository and its history are public.** The scheduled job records public market candles, model output, SQLite state and the market evaluation audit here. Never commit private trading decisions, personal details, credentials or overrides. Keep all three fields in data/overrides.json null. Use a separate private copy for any manual checks. The public workflow does not enable messaging, place trades or use exchange credentials.

In Settings → Pages select GitHub Actions. Set the Actions repository variable SUPREME_RANGE_ENABLED to true, allow the workflow to write contents on main and permit the github-pages environment to deploy from main. Run Supreme Range BTC 4H manually on main for the first evaluation. The first run seeds history from public feeds. Later runs request minute 11 after each four-hour UTC boundary and replay persisted history. Scheduling can be delayed or skipped.

Only a successful evaluation and state push stage index.html and output/latest_signal.json for Pages. The deploy job has Pages and OIDC permissions. Never use the repository root as a Pages source. Spot failure records unavailability in the repository and stops deployment. Earlier dashboard data expires at the next cutoff.

## Data packets

Copy Data Packet creates a read-only text snapshot locally from the loaded signal. It includes the evaluation cutoff, collection start, generation and copy times, descriptive observations, source coverage, gates and any scored criteria. Unknown inputs stay unknown. Expired packets are labeled historical and omit the plan. Simulated previews cannot copy a data packet. Copy Raw JSON remains separate. No packet is automatically sent to an AI service.

Pack numbers count distinct evaluated UTC four-hour cutoffs in the persisted SQLite history, starting at 1. An unavailable evaluation counts. Skipped slots have no number. A same-close correction retains its number and adds an audit revision. Identical retries keep the original revision timestamps. Keep the database to preserve numbering.

The clock shows each instant in UTC and Singapore time. The next close is the next strict four-hour boundary. The next requested update is the upcoming minute 11 slot, including the wait immediately after a close. The schedule does not indicate successful publication. Refresh to load a later signal.

The six UTC requests are 00:11, 04:11, 08:11, 12:11, 16:11 and 20:11. In Singapore these are 08:11, 12:11, 16:11, 20:11, 00:11 and 04:11 respectively. The final two fall on the next Singapore date. Minute 11 reduces exposure to start-of-hour congestion. It does not move candle boundaries or extend freshness. Verify automation by looking for the schedule event in Actions, separately from manual workflow_dispatch runs.
