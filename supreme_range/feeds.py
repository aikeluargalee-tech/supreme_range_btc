from __future__ import annotations

import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import FOUR_HOURS_MS, FeedConfig
from .models import Bar4H

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawMarketBundle:
    spot_bars: list[Bar4H]
    spot_feed_ok: bool
    perp_deltas_by_open_ms: dict[int, float]
    oi_btc_by_open_ms: dict[int, float]
    funding_rates: list[float]
    feed_health: dict[str, bool]


class HttpClient:
    def __init__(self, cfg: FeedConfig) -> None:
        self.cfg = cfg

    def get_json(self, base_url: str, params: dict[str, Any] | None = None) -> Any:
        url = base_url
        if params:
            url = f"{base_url}?{urlencode(params)}"

        last_err: Exception | None = None
        for attempt in range(1, self.cfg.max_retries + 1):
            req = Request(
                url,
                headers={
                    "User-Agent": self.cfg.user_agent,
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                with urlopen(req, timeout=self.cfg.timeout_seconds) as resp:
                    payload = resp.read().decode("utf-8")
                    return json.loads(payload)
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_err = exc
                logger.warning(
                    "HTTP fetch failed (attempt %d/%d) for %s: %s",
                    attempt,
                    self.cfg.max_retries,
                    base_url,
                    type(exc).__name__,
                )
                if attempt < self.cfg.max_retries:
                    time.sleep(self.cfg.retry_backoff_seconds * attempt)

        raise RuntimeError(
            f"Failed to fetch {base_url} after {self.cfg.max_retries} attempts: {last_err}"
        )


H = FOUR_HOURS_MS


def number(x):
    if type(x) not in (int, float, str) or not math.isfinite(float(x)):
        raise ValueError("invalid number")
    return float(x)


def stamp(x):
    if type(x) not in (str, int) or not str(x).isascii() or not str(x).isdigit():
        raise ValueError("invalid timestamp")
    return int(x)


def validate_spot(bars, cutoff):
    expected = cutoff - len(bars) * H
    for b in bars:
        if b.open_time_ms != expected or b.close_time_ms != expected + H:
            raise ValueError("spot gap, duplicate or stale")
        expected += H
        for x in (b.low, b.high, b.open, b.close, b.volume, b.taker_buy_base_vol):
            number(x)
        if not (
            0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
            and 0 <= b.taker_buy_base_vol <= b.volume
        ):
            raise ValueError("invalid OHLCV")


def parse_spot(rows, cutoff):
    bars = []
    seen = set()
    for row in rows:
        t = stamp(row[0])
        if t in seen or t % H or t > cutoff or stamp(row[6]) != t + H - 1:
            raise ValueError("bad Binance interval")
        seen.add(t)
        if t < cutoff:
            bars.append(Bar4H(t, t + H, *map(number, row[1:6]), number(row[9])))
    bars.sort(key=lambda b: b.open_time_ms)
    validate_spot(bars, cutoff)
    if len(bars) < 60:
        raise ValueError("short history")
    return bars


def parse_okx(rows, kind, cutoff, instrument):
    series = {}
    for row in rows:
        if kind == "funding":
            if row["instId"] != instrument or row["instType"] != "SWAP":
                raise ValueError("wrong instrument")
            t = stamp(row["fundingTime"])
            value = number(row["realizedRate"])
            if t % (2 * H):
                raise ValueError("non-8H settlement")
        else:
            t = stamp(row[0])
            values = list(map(number, row[1:]))
            if min(values) < 0 or t % H:
                raise ValueError("invalid OKX row")
            if kind == "oi":
                contracts, value, usd = values
                if value <= 0:
                    raise ValueError("invalid coin OI")
            else:
                sell, buy = values
                value = buy - sell
        if t in series or t > cutoff:
            raise ValueError("duplicate or future OKX row")
        series[t] = value
    if kind == "funding":
        end = cutoff // (2 * H) * (2 * H)
        if any(end - i * 2 * H not in series for i in range(20)):
            raise ValueError("missing funding slot")
        return [series[end - i * 2 * H] for i in reversed(range(20))]
    series.pop(cutoff, None)  # open-time label of forming period
    if any(cutoff - i * H not in series for i in range(1, 22)):
        raise ValueError("missing OKX slot")
    return series


class MarketDataFetcher:
    def __init__(self, cfg=FeedConfig()):
        self.cfg = cfg
        self.http = HttpClient(cfg)
        self.audit = {}

    def fetch_all(self, now_ms=None):
        c = self.cfg
        cutoff = (int(time.time() * 1000) if now_ms is None else now_ms) // H * H
        params = dict(instId=c.okx_inst_id, period=c.okx_period, limit=c.okx_limit)
        sources = [
            (
                "spot",
                c.binance_spot_klines_url,
                dict(
                    symbol=c.binance_symbol,
                    interval=c.binance_interval,
                    limit=c.binance_limit,
                ),
            ),
            (
                "taker",
                c.okx_base_url + "/api/v5/rubik/stat/taker-volume-contract",
                dict(params, unit="0"),
            ),
            (
                "oi",
                c.okx_base_url + "/api/v5/rubik/stat/contracts/open-interest-history",
                params,
            ),
            (
                "funding",
                c.okx_base_url + "/api/v5/public/funding-rate-history",
                dict(instId=c.okx_inst_id, limit=40),
            ),
        ]

        def load(source):
            kind, url, p = source
            info = self.audit[kind] = dict(url=url, params=p)
            try:
                rows = self.http.get_json(url, p)
                if kind != "spot":
                    info["code"] = rows["code"]
                    if rows["code"] != "0":
                        raise ValueError("provider error")
                    rows = rows["data"]
                info["rows"] = len(rows)
                data = (
                    parse_spot(rows, cutoff)
                    if kind == "spot"
                    else parse_okx(rows, kind, cutoff, c.okx_inst_id)
                )
                info["accepted"] = len(data)
                info["latest_ms"] = (
                    data[-1].close_time_ms
                    if kind == "spot"
                    else cutoff // (2 * H) * (2 * H)
                    if kind == "funding"
                    else max(data)
                )
                return data
            except Exception as exc:
                info["error"] = type(exc).__name__
                logger.warning("%s unavailable (%s)", kind, info["error"])
                return [] if kind in ("spot", "funding") else {}

        with ThreadPoolExecutor(4) as pool:
            bars, perp, oi, funding = pool.map(load, sources)
        return RawMarketBundle(
            bars,
            bool(bars),
            perp,
            oi,
            funding,
            dict(
                binance_spot_4h=bool(bars),
                okx_perp_taker_4h=bool(perp),
                okx_oi_history_4h=bool(oi),
                okx_funding_history=bool(funding),
            ),
        )
