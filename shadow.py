"""Silent, ticks-only shadow scan. Unix seconds at tick completion, NULL = unknown.
Proxies, not confirmations: smart holdings + market flow (not wallet buys),
point prices rather than K-line highs/lows, same symbol rather than narrative.
Neither rating nor ok is a security review. Risk never gates observations.
"""

import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path

DURATION = 14 * 86400
STRATEGIES = ("early", "smart", "breakout", "pullback", "leader")
METRICS = (
    "price creation_timestamp price_1m price_5m volume_1m volume_5m "
    "buy_volume_5m sell_volume_5m smart_wallets liquidity top_10_holder_rate "
    "rat_trader_amount_rate bundler_rate sniper_wallets visiting_count"
).split()
PROXY = "early:age+5m;smart:holders+flow;breakout:points+volume;pullback:points;leader:symbol+liq+buy5m;risk:partial"


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def evaluate(ts, f, peers):
    price, created, m1, m5, v1, v5, buy, sell, smart, liq, top, rat, bundle, _, _ = (f[k] for k in METRICS)
    risk = "unknown"
    if (liq is not None and liq < 10000) or any(
        x is not None and cap < x <= 1 for x, cap in ((top, 0.5), (rat, 0.3), (bundle, 0.3))
    ):
        risk = "block"
    elif liq is not None and all(x is not None and x <= 1 for x in (top, rat, bundle)) and top:
        risk = "proxy_pass"
    leader = None
    if peers and None not in (liq, buy) and all(None not in pair for pair in peers):
        leader = liq > max(x for x, y in peers) and buy > max(y for x, y in peers)
    flags = (
        ts - created <= 3600 and price >= 1.05 * m5 if created and created <= ts and m5 else None,
        smart >= 3 and buy > sell if None not in (smart, buy, sell) else None,
        price > max(m1, m5) and 2 * v1 >= v5 - v1
        if m1 and m5 and v1 is not None and v5 and v1 < v5
        else None,
        0.65 <= m1 / m5 <= 0.95 and m1 < price < m5 if m1 and m5 else None,
        leader,
    )
    return risk, flags


def record(db, tick, ts):
    for chain in ("bsc", "sol"):
        section = tick.get(chain)
        rows = section.get("evaluations") if isinstance(section, dict) else None
        if not isinstance(rows, list):
            continue
        batch = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            ca, fields = row.get("ca"), row.get("fields")
            if not isinstance(ca, str) or not ca.strip() or not isinstance(fields, dict):
                continue
            ca = ca.strip().lower() if chain == "bsc" else ca.strip()
            f = {k: number(fields.get(k)) for k in METRICS}
            if not f["price"]:
                continue
            symbol = fields.get("symbol")
            symbol = symbol.strip().casefold() if isinstance(symbol, str) else ""
            if symbol in ("unknown", "n/a", "-", "?"):
                symbol = ""
            batch[ca] = symbol, f
        # Make the entire tick visible before ranking, independent of row order.
        for ca, (symbol, f) in batch.items():
            db.execute(
                """INSERT OR IGNORE INTO candidates(chain,ca,ts,symbol,price,liquidity,buy_volume_5m,metrics,proxy)
                          VALUES (?,?,?,?,?,?,?,?,?)""",
                (chain, ca, ts, symbol, f["price"], f["liquidity"], f["buy_volume_5m"], json.dumps(f), PROXY),
            )
        for ca, (symbol, f) in batch.items():
            peers = []
            if symbol:
                peers = db.execute(
                    """SELECT liquidity,buy_volume_5m FROM (
                    SELECT liquidity,buy_volume_5m,row_number() OVER (PARTITION BY ca ORDER BY ts DESC) AS n
                    FROM candidates WHERE chain=? AND symbol=? AND ca<>? AND ts BETWEEN ? AND ?)
                    WHERE n=1""",
                    (chain, symbol, ca, ts - 300, ts),
                ).fetchall()
            risk, flags = evaluate(ts, f, peers)
            changed = db.execute(
                """UPDATE candidates SET risk=?,early=?,smart=?,breakout=?,pullback=?,leader=?,peers=?
                WHERE chain=? AND ca=? AND ts=? AND risk IS NULL""",
                (risk, *flags, len(peers), chain, ca, ts),
            )
            if changed.rowcount:
                for strategy, hit in zip(STRATEGIES, flags):
                    if hit:
                        db.execute(
                            """INSERT INTO hits VALUES (?,?,?,?,?,?) ON CONFLICT(chain,ca,strategy)
                            DO UPDATE SET ts=excluded.ts,price=excluded.price,risk=excluded.risk WHERE excluded.ts<hits.ts""",
                            (chain, ca, strategy, ts, f["price"], risk),
                        )


def observe(db, stream, start, now, inode=0):
    if not start <= now < start + DURATION:
        return
    db.executescript("""
    CREATE TABLE IF NOT EXISTS candidates(chain TEXT,ca TEXT,ts REAL,symbol TEXT,price REAL,
      liquidity REAL,buy_volume_5m REAL,metrics TEXT,proxy TEXT,risk TEXT,early INTEGER,
      smart INTEGER,breakout INTEGER,pullback INTEGER,leader INTEGER,peers INTEGER,PRIMARY KEY(chain,ca,ts));
    CREATE INDEX IF NOT EXISTS theme ON candidates(chain,symbol,ts);
    CREATE TABLE IF NOT EXISTS hits(chain TEXT,ca TEXT,strategy TEXT,ts REAL,price REAL,risk TEXT,
      PRIMARY KEY(chain,ca,strategy));
    CREATE TABLE IF NOT EXISTS progress(id INTEGER PRIMARY KEY,start REAL,inode INTEGER,pos INTEGER);
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT start,inode,pos FROM progress WHERE id=1").fetchone()
        if saved and saved[0] != start:
            raise ValueError("different deployment")
        size = stream.seek(0, 2)
        stream.seek(saved[2] if saved and saved[1] == inode and saved[2] <= size else 0)
        while stream.tell() < size:
            pos = stream.tell()
            line = stream.readline()
            if not line.endswith(b"\n"):
                stream.seek(pos)
                break
            try:
                tick = json.loads(line)
            except (ValueError, RecursionError):
                continue
            ts = number(tick.get("finished")) if isinstance(tick, dict) else None
            if ts is None or ts < start:
                continue
            if ts > now:
                stream.seek(pos)
                break
            record(db, tick, ts)
        db.execute("INSERT OR REPLACE INTO progress VALUES (1,?,?,?)", (start, inode, stream.tell()))
