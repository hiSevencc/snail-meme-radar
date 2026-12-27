import copy

import fcntl

import json

import os

import tempfile

from pathlib import Path

import re

import sqlite3

import time

import uuid


class Database(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def database():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=0.5, factory=Database)
    db.execute(
        "CREATE TABLE IF NOT EXISTS claims (chain TEXT, ca TEXT, until REAL, owner TEXT, PRIMARY KEY(chain,ca))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS sends (id TEXT PRIMARY KEY, chain TEXT, ca TEXT, attempted REAL, status TEXT, snapshot TEXT, receipt TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS candidates (chain TEXT, ca TEXT, first_seen REAL, expires REAL, last_attempt REAL DEFAULT 0, attempts INTEGER DEFAULT 0, source TEXT, status TEXT, PRIMARY KEY(chain,ca))"
    )
    db.execute("CREATE TABLE IF NOT EXISTS activity (owner TEXT PRIMARY KEY, updated REAL, active INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS reads (ts REAL, weight INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value REAL)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS candles (chain TEXT, ca TEXT, ts INTEGER, raw TEXT, fetched REAL, PRIMARY KEY(chain,ca,ts))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS pages (chain TEXT, ca TEXT, anchor INTEGER, start INTEGER, end INTEGER, fetched REAL, result TEXT, PRIMARY KEY(chain,ca,anchor,start,end))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS samples (chain TEXT, ca TEXT, requested REAL, fetched REAL, raw TEXT, PRIMARY KEY(chain,ca,requested))"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS sends_public_lookup ON sends(status,chain,ca,attempted,id,receipt)"
    )
    return db


def remember_read(args, data, requested, fetched):
    """Reuse existing tracking/shadow/info and kline responses, zero extra API calls."""
    research("remember_read", args, data, requested, fetched)
    try:
        args = list(args)
        if args and args[0] == "gmgn-cli":
            args = args[1:]
        if tuple(args[:2]) not in (("token", "info"), ("market", "kline")) or "--address" not in args:
            return
        chain = args[args.index("--chain") + 1]
        ca = identity(chain, args[args.index("--address") + 1])
        first = first_push(chain, ca)
        if not first or not 0 <= fetched - first["receipt"]["date"] <= 86400:
            return
        raw = data
        while isinstance(raw, dict) and isinstance(raw.get("data"), dict):
            raw = raw["data"]
        if args[:2] == ["token", "info"]:
            with database() as db:
                db.execute(
                    "INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?)",
                    (chain, ca, requested, fetched, json.dumps(scrub(raw))),
                )
        elif args[args.index("--resolution") + 1] == "1m":
            rows = raw.get("list") if isinstance(raw, dict) else raw
            if not isinstance(rows, list) or not rows:
                return
            start = int(min((r["time"] for r in rows)) // 60000) * 60
            end = min(int(max((r["time"] for r in rows)) // 60000) * 60 + 60, int(fetched // 60) * 60) - 1
            if end >= start and end - start < 6000:
                archive_page(
                    chain, ca, first["receipt"]["date"], (start, end), rows, fetched, record_page=False
                )
    except Exception:
        pass


def evidence(event, *, path=None, **fields):
    """Independent bounded local diagnostics; never wait on a trading/storage lock."""
    try:
        path = path or DB_PATH.with_name("public_gate.jsonl")
        record = {"ts": time.time(), "pid": os.getpid(), "event": event}
        record.update(
            {k: scrub(v) for k, v in fields.items() if k in ("chain", "ca", "stage", "status", "details")}
        )
        data = (json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n").encode()
        if len(data) > 16384:
            return False
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if path.exists() and path.stat().st_size + len(data) > 1048576:
                os.replace(path, Path(str(path) + ".1"))
            with path.open("ab") as out:
                out.write(data)
        return True
    except Exception:
        if not globals().get("_evidence_failed"):
            globals()["_evidence_failed"] = True
            try:
                os.write(2, b"research evidence unavailable (disk/lock/io); no payload logged\n")
            except OSError:
                pass
        return False


def bsc_funnel(stage, rows=None, count=1):
    """Counts only; process-local main round, independent of research SQLite."""
    try:
        if stage == "start":
            import atexit

            globals()["_bsc_funnel"] = {"started": time.time(), "counts": {}, "scope": "batch"}
            if not globals().get("_bsc_funnel_registered"):
                atexit.register(bsc_funnel, "flush")
                globals()["_bsc_funnel_registered"] = True
            return
        rec = globals().get("_bsc_funnel")
        if rec is None:
            return
        if stage == "flush":
            globals()["_bsc_funnel"] = None
            evidence(
                "bsc_source_funnel",
                path=DB_PATH.with_name("bsc_source_funnel.jsonl"),
                chain="bsc",
                details=rec,
            )
            return
        if stage in ("trend_enter", "trend_leave"):
            rec["scope"] = "trend" if stage == "trend_enter" else "batch"
            return
        counts = rec["counts"]
        if stage in ("source_opportunity", "source_signal12", "source_signal20", "source_trend"):
            if not isinstance(rows, list):
                counts[stage + ".invalid_list"] = counts.get(stage + ".invalid_list", 0) + 1
                return
            addresses = [
                str(x.get("address") or x.get("token_address") or "").lower()
                for x in rows
                if isinstance(x, dict)
            ]
            valid = [a for a in addresses if re.fullmatch("0x[0-9a-f]{40}", a)]
            for key, value in (("rows", len(rows)), ("valid_ca", len(valid)), ("unique_ca", len(set(valid)))):
                counts[stage + "." + key] = counts.get(stage + "." + key, 0) + value
            return
        allowed = "complete banned config_error source_error_opportunity source_error_signal12 source_error_signal20 source_error_trend opportunity_built batch_offered batch_visited break_messages break_banned break_slots break_buy trend_invalid trend_gain trend_mc trend_volume trend_history trend_cooldown trend_candidate trend_error".split()
        scoped = "entry seen new_id stale invalid_ca token_cooldown second_entry_block prefilter_enter prefilter_reject prefilter_pass bundle_banned deep_A deep_B deep_C legacy_cooldown full_card_cooldown public_enter public_missing public_reject public_publish public_unconfirmed public_exception public_confirmed slot".split()
        if stage == "entry":
            item = rows if isinstance(rows, dict) else {}
            source = item.get("_source")
            rec["source"] = (
                "opportunity"
                if source == "opportunity_trending"
                else "trend_candidate"
                if source == "trending_second_surge"
                else "signal" + str(item.get("signal_type"))
                if str(item.get("signal_type")) in ("12", "20")
                else "signal_other"
            )
        if stage in scoped:
            key = rec.get("source", "signal_other") + "." + stage
            counts[key] = counts.get(key, 0) + 1
            stage = rec["scope"] + "." + stage
        elif stage not in allowed:
            return
        if type(count) is not int or not 0 <= count <= 100000:
            return
        counts[stage] = counts.get(stage, 0) + count
    except Exception:
        pass


def discover(chain, rows, now=None):
    now = time.time() if now is None else now
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM candidates WHERE expires <= ?", (now,))
        count = db.execute("SELECT count(*) FROM candidates WHERE chain=?", (chain,)).fetchone()[0]
        for row in rows:
            trigger = row.get("trigger_at")
            if trigger is not None:
                try:
                    if not now - 600 < float(trigger) <= now + 30:
                        continue
                except (TypeError, ValueError):
                    continue
            try:
                ca = identity(chain, row.get("token_address") or row.get("address"))
            except ValueError:
                continue
            if count >= 32:
                break
            cur = db.execute(
                "INSERT OR IGNORE INTO candidates(chain,ca,first_seen,expires,source,status) VALUES (?,?,?,?,?,?)",
                (
                    chain,
                    ca,
                    now,
                    now + 600,
                    str(row.get("_source") or row.get("signal_type") or "production")[:60],
                    "pending",
                ),
            )
            count += cur.rowcount


def take_candidate(now=None):
    now = time.time() if now is None else now
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT chain,ca,source,first_seen,expires,attempts FROM candidates WHERE expires>? AND attempts<3 AND status='pending' AND (last_attempt=0 OR last_attempt<=?) ORDER BY last_attempt,first_seen,chain,ca LIMIT 1",
            (now, now - 120),
        ).fetchone()
        if not row:
            return None
        db.execute(
            "UPDATE candidates SET last_attempt=?,attempts=attempts+1 WHERE chain=? AND ca=?",
            (now, row[0], row[1]),
        )
    return dict(zip(("chain", "ca", "source", "first_seen", "expires", "attempts"), row))


def production_activity(action, owner, now=None):
    now = time.time() if now is None else now
    with database() as db:
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?)", (owner, now, int(action == "start")))
        db.execute("DELETE FROM activity WHERE updated<?", (now - 3600,))


def reserve_read(weight, now=None):
    """Aux-only weighted ceiling 32/rolling 5m. Not an account quota guarantee.

    Production never waits for auxiliary; auxiliary yields before EACH request.
    A request already in flight cannot be preempted when production resumes.
    """
    now = time.time() if now is None else now
    if type(weight) is not int or not 0 <= weight <= 32:
        raise ValueError("invalid read weight")
    if weight == 0:
        try:
            with sqlite3.connect(
                DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.5, factory=Database
            ) as db:
                ban = db.execute("SELECT value FROM meta WHERE key='backoff'").fetchone()
                busy = db.execute(
                    "SELECT 1 FROM activity WHERE (active=1 AND updated>?) OR updated>? LIMIT 1",
                    (now - 180, now - 0.2),
                ).fetchone()
                used = db.execute(
                    "SELECT coalesce(sum(weight),0) FROM reads WHERE ts>?", (now - 300,)
                ).fetchone()[0]
                return not (ban and ban[0] > now or busy or used + 1 > 32)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            evidence(
                "aux_storage_yield", status="readiness_locked", details={"sqlite_code": exc.sqlite_errorcode}
            )
            return False
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        ban = db.execute("SELECT value FROM meta WHERE key='backoff'").fetchone()
        busy = db.execute(
            "SELECT 1 FROM activity WHERE (active=1 AND updated>?) OR updated>? LIMIT 1",
            (now - 180, now - 0.2),
        ).fetchone()
        used = db.execute("SELECT coalesce(sum(weight),0) FROM reads WHERE ts>?", (now - 300,)).fetchone()[0]
        if ban and ban[0] > now or busy or used + max(weight, 1) > 32:
            return False
        if weight:
            db.execute("INSERT INTO reads VALUES (?,?)", (now, weight))
        db.execute("DELETE FROM reads WHERE ts<?", (now - 86400,))
    return True


def backoff(until):
    with database() as db:
        db.execute(
            "INSERT INTO meta VALUES ('backoff',?) ON CONFLICT(key) DO UPDATE SET value=max(value,excluded.value)",
            (until,),
        )


def archive_page(chain, ca, anchor, window, rows, fetched, record_page=True):
    import math

    ca = identity(chain, ca)
    start, end = window
    if start % 60 or end - start + 1 > 6000 or end < start:
        raise ValueError("invalid kline window")
    validated = {}
    for row in rows:
        raw_time = row.get("time")
        if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)) or raw_time % 60000:
            raise ValueError("invalid candle milliseconds")
        ts = int(raw_time // 1000)
        values = [float(row.get(k)) for k in ("open", "high", "low", "close")]
        o, h, l, c = values
        if not all((math.isfinite(v) and v > 0 for v in values)) or not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("invalid OHLC")
        if start <= ts and ts + 60 <= end + 1 and (ts + 60 <= fetched):
            validated[ts] = scrub(row)
    expected = set(range(start, end + 1, 60))
    with database() as db:
        for ts, row in validated.items():
            previous = db.execute(
                "SELECT raw FROM candles WHERE chain=? AND ca=? AND ts=?", (chain, ca, ts)
            ).fetchone()
            raw = json.dumps(row, sort_keys=True)
            if previous and previous[0] != raw:
                raise ValueError("closed candle cache conflict")
            db.execute("INSERT OR IGNORE INTO candles VALUES (?,?,?,?,?)", (chain, ca, ts, raw, fetched))
        present = {
            r[0]
            for r in db.execute(
                "SELECT ts FROM candles WHERE chain=? AND ca=? AND ts BETWEEN ? AND ?",
                (chain, ca, start, end),
            )
        }
        result = {
            "bars": len(present),
            "missing": sorted(expected - present),
            "complete": expected <= present,
            "boundary_ambiguous": bool(anchor % 60),
            "same_bar_order": "unknown",
            "raw_page": scrub(rows),
        }
        if record_page:
            db.execute(
                "INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?,?,?)",
                (chain, ca, anchor, start, end, fetched, json.dumps(result)),
            )
    return result


def identity(chain, ca):
    if chain not in ("bsc", "sol") or not isinstance(ca, str):
        raise ValueError("invalid chain/CA")
    pattern = "0x[a-fA-F0-9]{40}" if chain == "bsc" else "[1-9A-HJ-NP-Za-km-z]{32,44}"
    if not re.fullmatch(pattern, ca):
        raise ValueError("invalid CA")
    return ca.lower() if chain == "bsc" else ca


def scrub(value):
    if isinstance(value, dict):
        return {
            str(k): scrub(v)
            for k, v in value.items()
            if not re.search(
                "(?i)secret|private.?key|api.?key|authorization|password|credential|mnemonic|seed|signature|error",
                str(k),
            )
        }
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value[:200]]
    if isinstance(value, str):
        return re.sub("(?i)(?:https?://\\S+|bearer\\s+\\S+)", "[redacted]", value)[:500]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if __import__("math").isfinite(value) else None
    return None


def valid_receipt(receipt):
    return (
        isinstance(receipt, dict)
        and receipt.get("chat_id") == os.environ.get("TG_CHAT_ID", "")
        and (type(receipt.get("message_id")) is int)
        and (receipt["message_id"] > 0)
        and (type(receipt.get("date")) is int)
        and (receipt["date"] > 0)
    )


def coordinated():
    return True


def public_database():
    PUBLIC_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(PUBLIC_DB_PATH, timeout=2, factory=Database)
    db.execute(
        "CREATE TABLE IF NOT EXISTS public_first (chain TEXT, ca TEXT, status TEXT, owner TEXT, snapshot TEXT, receipt TEXT, origin TEXT, PRIMARY KEY(chain,ca))"
    )
    db.execute("CREATE TABLE IF NOT EXISTS public_meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS quality_rejects (chain TEXT, ca TEXT, day INTEGER, ts REAL, snapshot TEXT, PRIMARY KEY(chain,ca,day))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS samples (chain TEXT, ca TEXT, requested REAL, fetched REAL, raw TEXT, PRIMARY KEY(chain,ca,requested))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS quality_outcomes (chain TEXT, ca TEXT, kind TEXT, anchor REAL, updated REAL, result TEXT, PRIMARY KEY(chain,ca,kind,anchor))"
    )
    db.execute("CREATE INDEX IF NOT EXISTS public_receipt_lookup ON public_first(status,chain,ca,receipt)")
    return db


def seed_public(paths):
    """Under ALL producer locks at deployment. Read-only history, earliest TG date.

    Never update an already established baseline, nor move receipts between islands.
    """
    rows = []
    for path in paths:
        with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as db:
            for ident, chain, ca, attempted, status, snapshot, receipt in db.execute(
                "SELECT * FROM sends"
            ).fetchall():
                rc = json.loads(receipt) if receipt else None
                if status == "confirmed" and (not valid_receipt(rc)):
                    raise ValueError("invalid historical receipt")
                rows.append(
                    (
                        rc["date"] if status == "confirmed" else float("inf"),
                        attempted,
                        chain,
                        identity(chain, ca),
                        status,
                        ident,
                        snapshot,
                        receipt,
                        str(path),
                    )
                )
    with public_database() as db:
        db.execute("BEGIN IMMEDIATE")
        for _, __, chain, ca, status, owner, snapshot, receipt, origin in sorted(rows):
            db.execute(
                "INSERT OR IGNORE INTO public_first VALUES (?,?,?,?,?,?,?)",
                (chain, ca, status, owner, snapshot, receipt, origin),
            )
        db.execute("INSERT OR IGNORE INTO public_meta VALUES ('seeded','1')")
        db.execute("INSERT OR IGNORE INTO public_meta VALUES ('quality_start',?)", (str(time.time()),))
        db.execute(
            "INSERT OR IGNORE INTO public_meta VALUES ('quality_end',?)", (str(time.time() + 7 * 86400),)
        )
    return len(rows)


def quality_capture(action, *args, **kwargs):
    """Seven-day local study; no network, no promotion, no filter side effects."""
    if not coordinated():
        return
    try:
        import hashlib

        now = kwargs.get("now", time.time())
        if action == "decision":
            chain, ca, stage, item, ok, score, reasons, risks = args[:8]
            if ok:
                return
            ca = identity(chain, ca)
            day = int(now // 86400)
            if int(hashlib.sha256(f"quality-v1|{day}|{chain}|{ca}".encode()).hexdigest()[:8], 16) % 64:
                return
            with public_database() as db:
                db.execute("BEGIN IMMEDIATE")
                cfg = dict(db.execute("SELECT key,value FROM public_meta"))
                if not float(cfg.get("quality_start", "inf")) <= now < float(cfg.get("quality_end", 0)):
                    return
                if (
                    db.execute(
                        "SELECT count(*) FROM quality_rejects WHERE chain=? AND day=?", (chain, day)
                    ).fetchone()[0]
                    >= 8
                ):
                    return
                value = {
                    "price": item.get("price"),
                    "decision": item,
                    "stage": stage,
                    "score": score,
                    "reasons": reasons,
                    "risks": risks,
                }
                db.execute(
                    "INSERT OR IGNORE INTO quality_rejects VALUES (?,?,?,?,?)",
                    (chain, ca, day, now, json.dumps(scrub(value), allow_nan=False)),
                )
        elif action == "remember_read":
            cmd, data, requested, fetched = args
            cmd = list(cmd)
            if cmd and cmd[0] == "gmgn-cli":
                cmd = cmd[1:]
            if (
                cmd[:2] == ["token", "holders"]
                and "--tag" not in cmd
                and ("--order-by" not in cmd)
                and ("--limit" in cmd)
                and (cmd[cmd.index("--limit") + 1] == "100")
            ):
                chain = cmd[cmd.index("--chain") + 1]
                ca = identity(chain, cmd[cmd.index("--address") + 1])
                enrichment_store(
                    chain,
                    ca,
                    "holders",
                    requested,
                    fetched,
                    data,
                    f"passive:{chain}:{ca}:{int(requested // 300)}",
                )
                return
            if cmd[:2] != ["token", "info"] or not requested <= fetched:
                return
            chain = cmd[cmd.index("--chain") + 1]
            ca = identity(chain, cmd[cmd.index("--address") + 1])
            while isinstance(data, dict) and isinstance(data.get("data"), dict):
                data = data["data"]
            if (
                not isinstance(data, dict)
                or data.get("chain") not in (None, chain)
                or data.get("address") not in (None, ca)
            ):
                return
            with public_database() as db:
                cfg = dict(db.execute("SELECT key,value FROM public_meta"))
                if fetched > float(cfg.get("quality_end", 0)) + 86400:
                    return
                row = db.execute(
                    "SELECT receipt FROM public_first WHERE chain=? AND ca=? AND status='confirmed'",
                    (chain, ca),
                ).fetchone()
                admitted = row and 0 <= requested - json.loads(row[0])["date"] <= 86400
                rejected = db.execute(
                    "SELECT 1 FROM quality_rejects WHERE chain=? AND ca=? AND ts BETWEEN ? AND ?",
                    (chain, ca, requested - 86400, requested),
                ).fetchone()
                if admitted or rejected:
                    db.execute(
                        "INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?)",
                        (chain, ca, requested, fetched, json.dumps(scrub(data), allow_nan=False)),
                    )
    except Exception as exc:
        evidence(
            "quality_capture",
            status="unavailable",
            details={"type": type(exc).__name__, "sqlite_code": getattr(exc, "sqlite_errorcode", None)},
        )


def publish(chain, ca, snapshot, send, now=None):
    if not coordinated():
        return _publish_local(chain, ca, snapshot, send, now)
    review = official_review(chain, ca, snapshot, now=now, fetch=True)
    if not review["allow"]:
        return False
    snapshot = dict(snapshot, official_review=review)
    ca = identity(chain, ca)
    owner = uuid.uuid4().hex
    with public_database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM public_meta WHERE key='seeded'").fetchone():
            raise RuntimeError("public history not seeded")
        cur = db.execute(
            "INSERT OR IGNORE INTO public_first VALUES (?,?,?,?,?,?,?)",
            (chain, ca, "pending", owner, json.dumps(scrub(snapshot), allow_nan=False), None, str(DB_PATH)),
        )
        if not cur.rowcount:
            return False
    receipt = _publish_local(chain, ca, snapshot, send, now)
    success = valid_receipt(receipt)
    try:
        with public_database() as db:
            db.execute(
                "UPDATE public_first SET status=?,receipt=? WHERE chain=? AND ca=? AND owner=? AND status=?",
                (
                    "confirmed" if success else "unknown",
                    json.dumps(receipt) if success else None,
                    chain,
                    ca,
                    owner,
                    "pending",
                ),
            )
    except sqlite3.OperationalError as exc:
        if not success or getattr(exc, "sqlite_errorcode", None) not in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            raise
        evidence(
            "public_publish",
            chain=chain,
            ca=ca,
            status="confirmed_registry_pending",
            details={"sqlite_code": exc.sqlite_errorcode},
        )
    return receipt if success else False


def _publish_local(chain, ca, snapshot, send, now=None):
    """Persistent CA claim. Ambiguous/crashed sends quarantine 24h, no blind retries.

    No transaction or runtime position lock is held during send/format/network.
    Telegram cannot offer exactly-once delivery across a client crash; quarantine
    deliberately prefers a missed card over a duplicate of an uncertain send.
    """
    ca = identity(chain, ca)
    now = time.time() if now is None else now
    owner = uuid.uuid4().hex
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT until FROM claims WHERE chain=? AND ca=?", (chain, ca)).fetchone()
        if row and row[0] > now:
            evidence("public_publish", chain=chain, ca=ca, status="claim_blocked")
            return False
        db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)", (chain, ca, now + 86400, owner))
        db.execute(
            "INSERT INTO sends VALUES (?,?,?,?,?,?,?)",
            (owner, chain, ca, now, "pending", json.dumps(scrub(snapshot), allow_nan=False), None),
        )
    evidence("public_publish", chain=chain, ca=ca, status="claimed_send_pending")
    try:
        receipt = send()
    except Exception as exc:
        evidence(
            "public_publish",
            chain=chain,
            ca=ca,
            status="send_exception",
            details={"exception_type": type(exc).__name__},
        )
        receipt = False
    success = valid_receipt(receipt)
    with database() as db:
        db.execute(
            "UPDATE sends SET status=?,receipt=? WHERE id=?",
            ("confirmed" if success else "unknown", json.dumps(scrub(receipt)) if success else None, owner),
        )
        if success:
            db.execute("UPDATE claims SET until=? WHERE owner=?", (max(now, receipt["date"]) + 86400, owner))
    evidence("public_publish", chain=chain, ca=ca, status="confirmed" if success else "unconfirmed_receipt")
    return receipt if success else False


def observe(action, owner, rows=None, error=None):
    """Best effort local telemetry must never change original trade execution."""
    try:
        if action == "public_security":
            with database() as db:
                db.execute(
                    "INSERT INTO meta VALUES ('sol_public_security_attempts',1) ON CONFLICT(key) DO UPDATE SET value=value+1"
                )
        elif action == "discover":
            discover(owner, rows or [])
        else:
            production_activity(action, owner)
        if error and re.search("(?i)HTTP 429|RATE_LIMIT|rate.?limit|too many", str(error)):
            until = read_error_until(error)
            if until is not None:
                backoff(until)
    except Exception:
        pass


def sync_bsc_public(st, record):
    """Only load snapshots which the caller still needs; retain all receipt history."""
    with database() as db:
        rows = db.execute(
            "SELECT id,ca,receipt FROM sends WHERE chain='bsc' AND status='confirmed' ORDER BY attempted,id"
        ).fetchall()
    for ident, addr, receipt in rows:
        if addr in st.get("surge_track", {}):
            continue
        with database() as db:
            snapshot = db.execute("SELECT snapshot FROM sends WHERE id=?", (ident,)).fetchone()[0]
        x = json.loads(snapshot)
        r = json.loads(receipt)
        record(st, addr, x.get("decision") or {}, r)
        if x.get("kind") == "early_candidate" and addr in st.get("surge_track", {}):
            st["surge_track"][addr]["public_only_origin"] = True


def sync_sol_public(st, record):
    """All receipt dates retain dedup; expired unrelated snapshots need no decode."""
    with database() as db:
        rows = db.execute(
            "SELECT id,ca,receipt FROM sends WHERE chain='sol' AND status='confirmed' ORDER BY attempted,id"
        ).fetchall()
    for ident, addr, receipt in rows:
        r = json.loads(receipt)
        last = st.setdefault("pushed_full", {}).get(addr, 0)
        if r["date"] > last:
            st["pushed_full"][addr] = r["date"]
        recent = 0 <= time.time() - r["date"] < 86400
        shadow = st.get("shadow_15m", {}).get("records", {}).get(addr)
        if not recent and (not (shadow and shadow.get("public_sent") is not True)):
            continue
        with database() as db:
            snapshot = db.execute("SELECT snapshot FROM sends WHERE id=?", (ident,)).fetchone()[0]
        x = json.loads(snapshot).get("decision") or {}
        if recent:
            record(st, addr, x, base_ts=r["date"])
        if shadow and shadow.get("public_sent") is not True:
            shadow.update(public_sent=True, public_ts=r["date"], public_price=x.get("price"))


def first_push(chain, ca):
    ca = identity(chain, ca)
    with database() as db:
        row = db.execute(
            "SELECT attempted,snapshot,receipt FROM sends WHERE chain=? AND ca=? AND status='confirmed' ORDER BY attempted,id LIMIT 1",
            (chain, ca),
        ).fetchone()
    return dict(attempted_ts=row[0], snapshot=json.loads(row[1]), receipt=json.loads(row[2])) if row else None


import subprocess

import datetime as _dt


def read_weight(args):
    args = list(args)
    if args and args[0] == "gmgn-cli":
        args = args[1:]
    weights = {
        ("token", "info"): 1,
        ("token", "security"): 1,
        ("token", "pool"): 1,
        ("token", "holders"): 5,
        ("token", "traders"): 5,
        ("market", "trending"): 3,
        ("market", "kline"): 2,
        ("market", "signal"): 1,
        ("market", "search"): 1,
        ("market", "trenches"): 2,
        ("track", "smartmoney"): 1,
        ("portfolio", "created-tokens"): 2,
        ("portfolio", "activity"): 3,
    }
    if tuple(args[:2]) not in weights:
        raise ValueError("non-public command forbidden")
    return weights[tuple(args[:2])]


def read_error_until(error, now=None):
    now = time.time() if now is None else now
    text = str(error)
    if text.startswith("GMGN_LOCAL_DENY"):
        return None
    if text.lstrip().startswith(("[", "{")):
        try:
            obj = json.loads(text)
            if not isinstance(obj, dict):
                return None
            if (
                str(obj.get("code")) != "429"
                and (not obj.get("error"))
                and (obj.get("success") is not False)
                and (obj.get("code") in (None, 0, "0", 200, "200"))
            ):
                return None
        except ValueError:
            pass
    if not re.search("HTTP 429|RATE_LIMIT|[\"\\']?code[\"\\']?\\s*:\\s*[\"\\']?429(?!\\d)", text, re.I):
        return None
    waits = []
    for key, value in re.findall(
        "(reset_at|X-RateLimit-Reset|Retry-After)[\\x22'\\s:=]+(\\d{1,13}(?:\\.\\d+)?)(?!\\d)", text, re.I
    ):
        n = float(value)
        if n < 10**9:
            n += now
        elif n >= 10**12:
            n /= 1000
        waits.append(n + 2)
    m = re.search("resets at (\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d) GMT([+-]\\d\\d:\\d\\d)", text)
    if m:
        try:
            waits.append(_dt.datetime.fromisoformat(m.group(1) + m.group(2)).timestamp() + 2)
        except (ValueError, OverflowError, OSError):
            return max(now + 900, *waits) if waits else now + 900
    return max(now + 2, *waits) if waits else now + 900


def admit_read(weight, max_wait=8):
    if type(weight) is not int or not 1 <= weight <= 5:
        raise ValueError("unsupported public weight")
    deadline = time.monotonic() + max_wait
    while True:
        now = time.time()
        try:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(DB_PATH, timeout=0.5, factory=Database) as db:
                db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value REAL)")
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                vals = dict(db.execute("SELECT key,value FROM meta WHERE key IN ('backoff','free5_next')"))
                if vals.get("backoff", 0) > now:
                    raise RuntimeError("GMGN_LOCAL_DENY: shared cooldown active")
                delay = vals.get("free5_next", 0) - now
                if delay <= 0:
                    db.execute(
                        "INSERT INTO meta VALUES ('free5_next',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (now + weight / 4.0,),
                    )
                    return 2 if now - vals.get("backoff", 0) < 120 else 4
        except sqlite3.Error as e:
            if "locked" in str(e).lower() and time.monotonic() + 0.1 < deadline:
                time.sleep(0.1)
                continue
            raise RuntimeError("GMGN_LOCAL_DENY: shared storage unavailable") from e
        if time.monotonic() + delay > deadline:
            raise RuntimeError("GMGN_LOCAL_DENY: shared budget busy")
        time.sleep(min(delay, 0.25))


def read_priority(args):
    cmd = tuple(args[1:3])
    if (
        cmd in (("token", "security"), ("token", "holders"), ("token", "traders"), ("token", "pool"))
        or args[1] == "portfolio"
    ):
        return 0
    if args[1] == "track" or cmd in (("market", "signal"), ("market", "trending")):
        return 1
    return 2


def read_run(args, timeout, env, *, archive=False):
    weight = read_weight(args)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    level = 3 if archive else read_priority(args)
    with (
        DB_PATH.with_suffix(f".p{level}.lock").open("a") as waiting,
        DB_PATH.with_suffix(".read.lock").open("a") as lock,
    ):
        fcntl.flock(waiting, fcntl.LOCK_SH)
        deadline = time.monotonic() + 8
        while True:
            try:
                for higher in range(level):
                    with DB_PATH.with_suffix(f".p{higher}.lock").open("a") as marker:
                        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("GMGN_LOCAL_DENY: public reader busy")
                time.sleep(0.05)
        grouped = args[1:6] == ["market", "signal", "--chain", "sol", "--groups"] and args[7:] == ["--raw"]
        cache = DB_PATH.with_suffix(".sol-feed.json")
        if grouped:
            try:
                stamp, key, raw = json.loads(cache.read_text())
                if key == args[1:] and 0 <= time.time() - stamp < 10 and isinstance(raw, str):
                    hit = subprocess.CompletedProcess(args, 0, raw, "")
                    hit.cached = True
                    return hit
            except (OSError, ValueError, TypeError):
                pass
        pace = admit_read(weight)
        started = time.time()
        env = {k: env[k] for k in ("PATH", "HOME", "GMGN_API_KEY")}
        env["GMGN_RATE_LIMIT_AUTO_RETRY_MAX_WAIT_MS"] = "0"
        if args[0] != "gmgn-cli":
            raise ValueError("unexpected binary")
        if "--address" in args:
            identity(args[args.index("--chain") + 1], args[args.index("--address") + 1])
        try:
            result = subprocess.run(args, text=True, capture_output=True, timeout=timeout, env=env)
            error = result.stderr or result.stdout
            until = read_error_until(result.stderr) or read_error_until(result.stdout)
            if until is not None:
                error = result.stderr if read_error_until(result.stderr) else result.stdout
                backoff(until)
                result = subprocess.CompletedProcess(
                    result.args, result.returncode or 1, result.stdout, error
                )
            if grouped and result.returncode == 0 and (len(result.stdout) < 4000000):
                try:
                    rows = json.loads(result.stdout)
                    if (
                        isinstance(rows, list)
                        and rows
                        and all(
                            (
                                isinstance(x, dict) and str(x.get("signal_type")) in ("12", "20", "6", "7")
                                for x in rows
                            )
                        )
                    ):
                        with tempfile.NamedTemporaryFile("w", dir=cache.parent, delete=False) as f:
                            json.dump([started, args[1:], result.stdout], f)
                        os.replace(f.name, cache)
                except (OSError, ValueError):
                    import logging

                    logging.warning("SOL discovery cache unavailable")
            return result
        finally:
            time.sleep(weight / pace)


def enrichment_number(value):
    import math

    try:
        return float(value) if not isinstance(value, bool) and math.isfinite(float(value)) else None
    except (TypeError, ValueError):
        return None


def enrichment_view(chain, ca, cutoff, packets):
    """As-of evidence, not a gate. Arrival time prevents hindsight leakage."""
    usable = [p for p in packets if 0 < p["requested"] <= p["fetched"] <= cutoff]
    trades = {}
    feeds = [p for p in usable if p["source"] == "smartmoney" and cutoff - 900 <= p["fetched"]]
    for p in feeds:
        for t in p["data"].get("list", []):
            ts = enrichment_number(t.get("timestamp"))
            amount = enrichment_number(t.get("amount_usd"))
            addr = t.get("base_address")
            addr = addr.lower() if chain == "bsc" and isinstance(addr, str) else addr
            if (
                addr != ca
                or not t.get("transaction_hash")
                or (not t.get("maker"))
                or (t.get("side") not in ("buy", "sell"))
            ):
                continue
            if (
                ts is None
                or not cutoff - 900 <= ts <= min(cutoff, p["fetched"])
                or amount is None
                or (amount < 0)
            ):
                continue
            trades.setdefault(t["transaction_hash"], t)
    sums = {
        side: sum((float(t["amount_usd"]) for t in trades.values() if t["side"] == side))
        for side in ("buy", "sell")
    }
    labels = ["smart_sell_observed"] if sums["sell"] > 0 else []
    smart = {
        "coverage": "truncated_public_sample" if feeds else "unknown",
        "transactions": len(trades),
        "buy_usd": sums["buy"],
        "sell_usd": sums["sell"],
        "net_usd_observed": sums["buy"] - sums["sell"] if feeds else None,
        "sell_wallets": len({t["maker"] for t in trades.values() if t["side"] == "sell"}),
        "full_market_flow": False,
        "window": [cutoff - 900, cutoff],
        "buy_sell_coverage_complete": False,
    }
    holders = {
        "coverage": "unknown",
        "delta_status": "unknown",
        "same_source_is_causal": False,
        "risk_sample_hold_fraction": None,
        "comparable_wallets": 0,
        "observed_sell_count_delta": None,
    }
    snaps = sorted(
        (p for p in usable if p["source"] == "holders" and cutoff - 3600 <= p["fetched"]),
        key=lambda p: p["fetched"],
    )

    def wallets(p):
        return {
            h["address"]: h for h in p["data"].get("list", []) if h.get("address") and h.get("addr_type") == 0
        }

    if snaps:
        latest = wallets(snaps[-1])
        risk = []
        missing = 0
        for h in latest.values():
            f = enrichment_number(h.get("amount_percentage"))
            bal = enrichment_number(h.get("balance"))
            if (
                f is None
                or not 0 <= f <= 1
                or bal is None
                or (not isinstance(h.get("maker_token_tags"), list))
                or (not isinstance(h.get("tags"), list))
            ):
                missing += 1
                continue
            if bal > 0 and set(h["maker_token_tags"] + h["tags"]) & {
                "rat_trader",
                "bundler",
                "sniper",
                "fresh_wallet",
                "wash_trader",
            }:
                risk.append(f)
        holders.update(
            coverage="top100_sample_only",
            risk_sample_hold_fraction=sum(risk) if latest and (not missing) else None,
            missing_wallet_fields=missing,
            observed_wallets=len(latest),
        )
        if risk:
            labels.append("risk_tag_holdings_observed")
    if len(snaps) >= 2 and snaps[-2]["fetched"] < snaps[-1]["requested"]:
        old = wallets(snaps[-2])
        new = wallets(snaps[-1])
        deltas = []
        for addr in old.keys() & new.keys():
            keys = ("buy_tx_count_cur", "sell_tx_count_cur", "balance")
            a = [enrichment_number(old[addr].get(k)) for k in keys]
            b = [enrichment_number(new[addr].get(k)) for k in keys]
            if None in a + b or any((x < 0 for x in a + b)) or b[0] < a[0] or (b[1] < a[1]):
                continue
            deltas.append((b[0] - a[0], b[1] - a[1], b[2] - a[2]))
        if deltas:
            holders.update(
                delta_status="observed_intersection_only",
                comparable_wallets=len(deltas),
                observed_buy_count_delta=sum((d[0] for d in deltas)),
                observed_sell_count_delta=sum((d[1] for d in deltas)),
                interval=[snaps[-2]["fetched"], snaps[-1]["fetched"]],
            )
            if any((d[1] > 0 for d in deltas)):
                labels.append("holder_sell_counter_increased")
    dev = {"coverage": "unknown", "early_sell_events": None, "created_total": None, "full_history": False}
    books = [p for p in usable if p["source"] == "created-tokens"]
    activities = [p for p in usable if p["source"] == "activity"]
    if books:
        book = books[-1]["data"]
        counts = [enrichment_number(book.get(k)) for k in ("inner_count", "open_count")]
        dev["created_total"] = sum(counts) if None not in counts and all((v >= 0 for v in counts)) else None
    if books and activities:
        launches = {
            t.get("token_address"): enrichment_number(t.get("create_timestamp"))
            for t in book.get("tokens", [])
        }
        events = set()
        for packet in activities:
            for t in packet["data"].get("activities", []):
                address = (t.get("token") or {}).get("address")
                created = launches.get(address)
                ts = enrichment_number(t.get("timestamp"))
                tx = t.get("tx_hash") or t.get("transaction_hash")
                if (
                    tx
                    and (t.get("event_type") or t.get("type")) == "sell"
                    and (created is not None)
                    and (ts is not None)
                    and (0 <= ts - created <= 1800)
                    and (ts <= min(cutoff, packet["fetched"]))
                ):
                    events.add(tx)
        dev.update(
            coverage="bounded_history_incomplete",
            early_sell_events=len(events),
            created_rows=len(launches),
            activity_rows=sum((len(p["data"].get("activities", [])) for p in activities)),
        )
        if events:
            labels.append("dev_own_token_early_sell_observed")
    return {
        "labels": labels,
        "smart": smart,
        "holders": holders,
        "dev": dev,
        "action": "observe_only",
        "v1_decision_unchanged": True,
    }


def enrichment_tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS enrichment_reads (job TEXT PRIMARY KEY,chain TEXT,ca TEXT,source TEXT,requested REAL,fetched REAL,data TEXT)"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS enrichment_read_identity ON enrichment_reads(chain,ca,source,requested)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS enrichment_read_time ON enrichment_reads(chain,ca,fetched)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS enrichment_anchors (chain TEXT,ca TEXT,kind TEXT,anchor REAL,baseline TEXT,PRIMARY KEY(chain,ca,kind,anchor))"
    )


def enrichment_store(chain, ca, source, requested, fetched, data, job):
    if not 0 < requested <= fetched:
        return
    while isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    if not isinstance(data, dict):
        return
    fields = {
        "holders": "address addr_type balance amount_percentage maker_token_tags tags buy_tx_count_cur sell_tx_count_cur native_transfer",
        "smartmoney": "transaction_hash maker base_address side amount_usd timestamp",
        "created-tokens": "token_address create_timestamp is_open market_cap token_ath_mc",
        "activity": "tx_hash transaction_hash event_type type timestamp token cost_usd",
    }
    key = "tokens" if source == "created-tokens" else "activities" if source == "activity" else "list"
    if not isinstance(data.get(key), list):
        raise ValueError("enrichment_schema_unavailable")
    clean = {
        key: [
            {k: scrub(v) for k, v in row.items() if k in fields[source].split()}
            for row in data[key][: 100 if source != "activity" else 20]
            if isinstance(row, dict)
        ]
    }
    clean.update({k: data.get(k) for k in ("inner_count", "open_count") if k in data})
    if source == "activity":
        clean["has_next"] = bool(data.get("next"))
    text = json.dumps(clean, allow_nan=False)
    if len(text.encode()) > 131072:
        raise ValueError("enrichment_payload_cap")
    with public_database() as db:
        enrichment_tables(db)
        cfg = dict(db.execute("SELECT key,value FROM public_meta"))
        if not float(cfg.get("enrichment_start", "inf")) <= requested < float(cfg.get("quality_end", 0)):
            return False
        if (
            db.execute(
                "SELECT count(*) FROM enrichment_reads WHERE fetched>=?", (int(fetched // 86400) * 86400,)
            ).fetchone()[0]
            >= 256
        ):
            return False
        db.execute(
            "INSERT OR IGNORE INTO enrichment_reads VALUES (?,?,?,?,?,?,?)",
            (job, chain, ca, source, requested, fetched, text),
        )
        return True


def enrichment_packets(db, chain, ca, cutoff):
    return [
        {"source": s, "requested": r, "fetched": f, "data": json.loads(d)}
        for s, r, f, d in db.execute(
            "SELECT source,requested,fetched,data FROM enrichment_reads WHERE chain=? AND ca IN (?,?) AND fetched BETWEEN ? AND ? ORDER BY fetched",
            (chain, ca, "*", cutoff - 86400, cutoff),
        ).fetchall()
    ]


def official_review(chain, ca, snapshot, now=None, fetch=False):
    live_clock = now is None
    now = time.time() if live_clock else now
    ca = identity(chain, ca)
    item = snapshot.get("decision") or {}
    bundle = snapshot.get("raw") or {}

    def unwrap(x):
        while isinstance(x, dict) and isinstance(x.get("data"), dict):
            x = x["data"]
        return x if isinstance(x, dict) else {}

    def fresh(q, f):
        q = enrichment_number(q)
        f = enrichment_number(f)
        return q is not None and f is not None and (0 <= now - q <= 60) and (q <= f <= now)

    meta = (bundle.get("_collected") or {}).get("top_holders") or {}
    rows = (
        unwrap(bundle.get("top_holders")).get("list", [])
        if fresh(meta.get("requested_ts"), meta.get("fetched_ts"))
        else []
    )
    packets = []
    read_status = "cache_only"
    try:
        packets, read_status = official_packets(chain, ca, now, fetch, need_holders=not rows)
    except Exception as exc:
        read_status = "unknown:" + type(exc).__name__
    if fetch and live_clock:
        now = time.time()
    if rows and (not fresh(meta.get("requested_ts"), meta.get("fetched_ts"))):
        rows = []
    if not rows:
        recent = [p for p in packets if p["source"] == "holders" and fresh(p["requested"], p["fetched"])]
        if recent:
            p = recent[-1]
            rows = p["data"].get("list", [])
            meta = {"requested_ts": p["requested"], "fetched_ts": p["fetched"]}
    ordinary = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("addr_type") != 0 or row.get("exchange"):
            continue
        try:
            address = identity(chain, row.get("address"))
        except ValueError:
            continue
        fraction = enrichment_number(row.get("amount_percentage"))
        balance = enrichment_number(row.get("balance"))
        if fraction is not None and 0 <= fraction <= 1 and (balance is not None) and (balance > 0):
            row = dict(
                row,
                maker_token_tags=row.get("maker_token_tags")
                if isinstance(row.get("maker_token_tags"), list)
                else [],
            )
            ordinary[address] = row
    if sum((float(h["amount_percentage"]) for h in ordinary.values())) > 1:
        ordinary = {}
    largest = max((float(h["amount_percentage"]) for h in ordinary.values()), default=None)
    reasons = ["holder_ordinary_wallet_gt15pct"] if largest is not None and largest > 0.15 else []
    rats = sum(
        (
            float(h["amount_percentage"])
            for h in ordinary.values()
            if isinstance(h.get("maker_token_tags"), list) and "rat_trader" in h["maker_token_tags"]
        )
    )
    if rats > 0.1:
        reasons.append("holder_rat_lower_bound_gt10pct")
    secmeta = (bundle.get("_collected") or {}).get("security") or {}
    sec = unwrap(bundle.get("security"))
    info = unwrap(bundle.get("info"))
    if not sec:
        sec = unwrap(item.get("_raw_security"))
        info = unwrap(item.get("_raw_info"))
        secmeta = {
            "requested_ts": item.get("_security_requested_ts"),
            "fetched_ts": item.get("_security_fetched_ts"),
        }
    due = {"status": "unknown", "reason": "missing_stale_or_unconfirmed_token"}
    if info.get("symbol") and fresh(secmeta.get("requested_ts"), secmeta.get("fetched_ts")):
        identities = [v for v in (info.get("address"), sec.get("address")) if v]
        valid = all((identity(chain, v) == ca for v in identities)) and all(
            (x.get("chain", chain) == chain for x in (info, sec))
        )
        if valid:

            def flag(v):
                return {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False}.get(
                    str(v).lower()
                )

            due = {"status": "observed_fields_only", "fields": {}}
            keys = (
                ("renounced_mint", "renounced_freeze_account")
                if chain == "sol"
                else ("is_honeypot", "is_blacklist")
            )
            for key in keys:
                value = flag(sec.get(key))
                due["fields"][key] = value
                if value is (False if chain == "sol" else True):
                    reasons.append("dd_" + key)
            for key in ("buy_tax", "sell_tax"):
                value = enrichment_number(sec.get(key))
                due["fields"][key] = value
                if value is not None and 0.1 < value <= 1:
                    reasons.append("dd_" + key + "_gt10pct")
    if (
        fetch
        and any((k in item for k in ("_quote_requested_ts", "_quote_fetched_ts")))
        and (not fresh(item.get("_quote_requested_ts"), item.get("_quote_fetched_ts")))
    ):
        reasons.append("existing_quote_expired_during_review")
    observed = enrichment_view(chain, ca, now, packets)
    result = {
        "version": "official-public-v1",
        "review_called": True,
        "allow": not reasons,
        "decision": "defer" if reasons else "allow",
        "reason": reasons,
        "evidence": {
            "holders": {
                "status": "observed_lower_bound" if ordinary else "unknown",
                "ordinary_wallets": len(ordinary),
                "largest_fraction": largest,
                "rat_fraction_lower_bound": rats,
                "requested": meta.get("requested_ts"),
                "fetched": meta.get("fetched_ts"),
                "scope": "observed_wallets_not_full_supply_census",
            },
            "smart": {"status": "unknown", "reason": "no_complete_exit_evidence"},
            "due_diligence": due,
            "dev": {
                "status": "unknown",
                "reason": "bounded_history_cannot_establish_pull_multiple_first_sell_or_drain",
            },
        },
    }
    result["evidence"]["holders"]["proof"] = [
        [a, enrichment_number(h["amount_percentage"]), "rat_trader" in (h.get("maker_token_tags") or [])]
        for a, h in ordinary.items()
        if float(h["amount_percentage"]) > 0.15 or "rat_trader" in (h.get("maker_token_tags") or [])
    ]
    result["read_status"] = read_status
    result["evidence"]["smart"]["observed"] = observed["smart"]
    result["evidence"]["dev"]["observed"] = observed["dev"]
    result["stage"] = "pre_publish" if fetch else "candidate"
    evidence("official_review", chain=chain, ca=ca, status=result["decision"], details=result)
    if reasons:
        try:
            with public_database() as db:
                cfg = dict(db.execute("SELECT key,value FROM public_meta"))
                day = int(now // 86400)
                if (
                    float(cfg.get("quality_start", "inf")) <= now < float(cfg.get("quality_end", 0))
                    and db.execute(
                        "SELECT count(*) FROM quality_rejects WHERE chain=? AND day=?", (chain, day)
                    ).fetchone()[0]
                    < 8
                ):
                    value = {
                        "price": item.get("price"),
                        "decision": item,
                        "stage": "official_review",
                        "review": result,
                    }
                    db.execute(
                        "INSERT OR IGNORE INTO quality_rejects VALUES (?,?,?,?,?)",
                        (chain, ca, day, now, json.dumps(scrub(value), allow_nan=False)),
                    )
        except Exception:
            pass
    return result


def official_packets(chain, ca, now, fetch, need_holders=True):
    """Reuse the shared DB/read limiter; <=6 extra weight/chain/60s, no retries.

    60s is the existing public quote freshness bound, not a performance threshold.
    Cache is bounded to 128 entries, one latest packet per token/source. Historical
    enrichment is read only and never relabelled as first-push evidence.
    """
    packets = []
    jobs = []
    with public_database() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "enrichment_reads" in tables:
            packets = enrichment_packets(db, chain, ca, now)
        db.execute(
            "CREATE TABLE IF NOT EXISTS official_review_cache(chain TEXT,ca TEXT,source TEXT,requested REAL,fetched REAL,data TEXT,PRIMARY KEY(chain,ca,source))"
        )
        for source, q, f, data in db.execute(
            "SELECT source,requested,fetched,data FROM official_review_cache WHERE chain=? AND ca IN (?,?) AND fetched<=?",
            (chain, ca, "*", now),
        ).fetchall():
            packets.append({"source": source, "requested": q, "fetched": f, "data": json.loads(data)})
        if fetch:
            sources = (
                [("holders", ca, ["token", "holders", "--chain", chain, "--address", ca, "--limit", "100"])]
                if need_holders
                else []
            )
            sources.append(("smartmoney", "*", ["track", "smartmoney", "--chain", chain, "--limit", "100"]))
            jobs = [
                (s, a, cmd)
                for s, a, cmd in sources
                if not any(
                    (
                        p["source"] == s
                        and 0 <= now - p["requested"] <= 60
                        and (p["requested"] <= p["fetched"] <= now)
                        for p in packets
                    )
                )
            ]
            if jobs:
                db.execute("BEGIN IMMEDIATE")
                key = "official_review_attempt:" + chain
                last = db.execute("SELECT value FROM public_meta WHERE key=?", (key,)).fetchone()
                if last and now - float(last[0]) < 60:
                    return (packets, "budget_unknown")
                db.execute("INSERT OR REPLACE INTO public_meta VALUES (?,?)", (key, str(now)))
    status = "cache_only"
    for source, address, cmd in jobs:
        requested = time.time()
        try:
            response = read_run(["gmgn-cli", *cmd, "--raw"], timeout=8, env=os.environ.copy())
            if response.returncode:
                raise ValueError("optional_read_failed")
            data = json.loads(response.stdout)
            fetched = time.time()
            if (
                not isinstance(data, dict)
                or data.get("error")
                or data.get("success") is False
                or (data.get("code") not in (None, 0, 200, "0", "200"))
            ):
                raise ValueError("optional_response_error")
            while isinstance(data.get("data"), dict):
                data = data["data"]
            if not isinstance(data.get("list"), list) or len(data["list"]) > 100:
                raise ValueError("optional_schema")
            if data.get("chain", chain) != chain or (
                source == "holders" and data.get("address") and (identity(chain, data["address"]) != ca)
            ):
                raise ValueError("optional_identity")
            fields = (
                "address addr_type exchange balance amount_percentage maker_token_tags tags buy_tx_count_cur sell_tx_count_cur"
                if source == "holders"
                else "transaction_hash maker base_address side amount_usd timestamp"
            ).split()
            clean = {
                "list": [
                    {k: scrub(v) for k, v in row.items() if k in fields}
                    for row in data["list"]
                    if isinstance(row, dict)
                ]
            }
            encoded = json.dumps(clean, allow_nan=False)
            if len(encoded.encode()) > 131072:
                raise ValueError("optional_payload_cap")
            packet = {"source": source, "requested": requested, "fetched": fetched, "data": clean}
            packets.append(packet)
            with public_database() as db:
                db.execute("DELETE FROM official_review_cache WHERE fetched<?", (fetched - 3600,))
                db.execute(
                    "INSERT OR REPLACE INTO official_review_cache VALUES (?,?,?,?,?,?)",
                    (chain, address, source, requested, fetched, encoded),
                )
                db.execute(
                    "DELETE FROM official_review_cache WHERE rowid IN (SELECT rowid FROM official_review_cache ORDER BY fetched DESC LIMIT -1 OFFSET 128)"
                )
            status = "fresh_optional_reads"
        except Exception as exc:
            status = "optional_unknown:" + type(exc).__name__
    return (sorted(packets, key=lambda p: p["fetched"]), status)


research = quality_capture
DB_PATH = PUBLIC_DB_PATH = None


def sol_fields(item):
    keys = "market_cap usd_market_cap trigger_mc liquidity holder_count holders smart_degen_count smart renowned_count kol age_minutes open_ts open_timestamp creation_timestamp created_timestamp migrated_timestamp pool_creation_timestamp price price_change_percent5m price_change_percent1m price_change_percent1h price_change_percent volume_5m volume5m volume buys_5m sells_5m ath ath_price renounced_mint renounced_freeze_account is_wash_trading rug_ratio top_10_holder_rate top10_holder_rate rat_trader_amount_rate top_rat_trader_percentage bundler_rate bundler_trader_amount_rate top_bundler_trader_percentage _source _quote_source _quote_status _quote_requested_ts _quote_fetched_ts _security_requested_ts _security_fetched_ts _requested_ts _fetched_ts".split()
    return {
        k: scrub(item.get(k))
        for k in keys
        if k in item and (not isinstance(item.get(k), (dict, list, tuple)))
    }
