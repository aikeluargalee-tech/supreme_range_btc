from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict, replace
from pathlib import Path

from .config import RuntimePaths
from .retest import observe
from .feeds import H, validate_spot
from .models import Bar4H
from .notifier import render_markdown_report


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


class ProtocolStorage:
    def __init__(self, paths: RuntimePaths) -> None:
        self.paths = paths
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.paths.output_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.paths.db_file) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS evaluations (
                    close_time_ms INTEGER PRIMARY KEY,
                    timestamp_utc TEXT NOT NULL,
                    timestamp_sgt TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    score_total INTEGER,
                    telemetry_degraded INTEGER NOT NULL,
                    close_price REAL,
                    val REAL,
                    poc REAL,
                    vah REAL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def replay(self, fresh):
        """Persist immutable inputs before evaluation. Refuse revisions and gaps."""
        if not fresh:
            return []
        with sqlite3.connect(self.paths.db_file) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS candles(t INTEGER PRIMARY KEY, body TEXT NOT NULL)"
            )
            prior = [
                Bar4H(**json.loads(row[0]))
                for row in db.execute("SELECT body FROM candles ORDER BY t")
            ]
            history = {b.open_time_ms: b for b in prior}
            validate_spot(fresh, fresh[-1].close_time_ms)
            for b in fresh:
                if b.open_time_ms in history:
                    if history[b.open_time_ms] != b:
                        raise ValueError("closed spot revision")
                elif not prior or b.open_time_ms > prior[-1].open_time_ms:
                    db.execute(
                        "INSERT INTO candles VALUES (?,?)",
                        (b.open_time_ms, json.dumps(asdict(b), allow_nan=False)),
                    )
                    history[b.open_time_ms] = b
            bars = list(history.values())
            validate_spot(bars, fresh[-1].close_time_ms)
            return bars

    def record_and_detect_transition(self, result):
        _, transition, prev = self.record(result, [])
        return transition, prev

    def record(self, result, bars):
        with sqlite3.connect(self.paths.db_file) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS audit(
                id INTEGER PRIMARY KEY, t INTEGER, recorded_utc TEXT DEFAULT CURRENT_TIMESTAMP,
                missed INTEGER, payload TEXT)""")
            t = result.close_time_ms
            last = db.execute("SELECT MAX(close_time_ms) FROM evaluations").fetchone()[
                0
            ]
            if last is not None and t < last:
                raise ValueError("out-of-order close")
            previous = db.execute(
                """SELECT close_time_ms,verdict,direction FROM evaluations
                WHERE close_time_ms < ? ORDER BY close_time_ms DESC LIMIT 1""",
                (t,),
            ).fetchone()
            old, verdict, direction = previous or (None, None, None)
            missed = (t - old) // H - 1 if old else 0
            if old:
                prior = db.execute(
                    "SELECT payload_json FROM evaluations WHERE close_time_ms=?", (old,)
                ).fetchone()
                pending = json.loads(prior[0])["diagnostics"].get("pending_retest")
                result = observe(result, pending, bars)
            # evaluations has one immutable key per observed cutoff. Count only
            # existing earlier rows, including pre-upgrade rows and unavailable runs.
            earlier = db.execute(
                "SELECT COUNT(*) FROM evaluations WHERE close_time_ms < ?", (t,)
            ).fetchone()[0]
            result = replace(result, pack_number=earlier + 1)
            if last == t:
                previous_body = json.loads(
                    db.execute(
                        "SELECT payload_json FROM evaluations WHERE close_time_ms=?",
                        (t,),
                    ).fetchone()[0]
                )
                if (
                    result.collection_started_ms is not None
                    and result.collection_started_ms
                    < (previous_body.get("collection_started_ms") or 0)
                ):
                    raise ValueError("superseded collection")
                # Exact retries reuse the first observation times for that revision.
                stable = replace(
                    result,
                    collection_started_ms=previous_body.get("collection_started_ms"),
                    generated_ms=previous_body.get("generated_ms"),
                )
                if stable.to_dict() == previous_body:
                    result = stable
            body = json.dumps(result.to_dict(), indent=2, allow_nan=False)
            latest = db.execute(
                "SELECT payload FROM audit ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if latest != (body,):
                db.execute(
                    "INSERT INTO audit(t,missed,payload) VALUES (?,?,?)",
                    (t, missed, body),
                )
                rc = result.range_context
                db.execute(
                    "INSERT OR REPLACE INTO evaluations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        t,
                        result.timestamp_utc,
                        result.timestamp_sgt,
                        result.direction,
                        result.verdict,
                        result.score_total,
                        result.telemetry_degraded,
                        result.diagnostics.get("close"),
                        rc.get("val"),
                        rc.get("poc"),
                        rc.get("vah"),
                        body,
                    ),
                )
            state = dict(
                pack_number=result.pack_number,
                last_close_time_ms=t,
                last_timestamp_utc=result.timestamp_utc,
                last_timestamp_sgt=result.timestamp_sgt,
                last_verdict=result.verdict,
                last_direction=result.direction,
                last_score=result.score_total,
                missed_closes=missed,
                pending_retest=result.diagnostics.get("pending_retest"),
                retest=result.diagnostics.get("retest"),
                range_context=result.range_context,
            )
            # All exports are regenerated on retry, including identical evaluations.
            atomic_write_text(self.paths.state_file, json.dumps(state, indent=2))
            atomic_write_text(
                self.paths.latest_md, render_markdown_report(result, verdict)
            )
            atomic_write_text(self.paths.latest_json, body)
            changed = (result.verdict, result.direction) != (verdict, direction)
            return (
                result,
                last != t and changed,
                dict(last_verdict=verdict, last_close_time_ms=old),
            )
