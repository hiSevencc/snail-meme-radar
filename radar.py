import argparse, fcntl, http.client, json, os, re, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import public_observation as obs, bsc, sol, shadow


def scanner(chain, storage, obs):
    scan = bsc if chain == "bsc" else sol
    ns = vars(scan)
    ns.update(
        NOW=int(time.time()),
        JOURNAL_PATH=storage / (chain + ".jsonl"),
        LOGDIR=storage,
        GMGN_DIR=storage,
        READ_CACHE={},
        READ_STATE={},
        FRESH_TRENDING={},
        channel_send=channel_send,
    )

    def run(args, timeout=60, critical=False):
        if critical:
            raise ValueError("financial transport forbidden")
        obs.read_weight(args)
        result = obs.read_run(args, timeout, os.environ.copy())
        error = "GMGN_LOCAL_DENY: read failed" if result.returncode else ""
        return result.returncode, result.stdout, error

    def gmgn(args, timeout=45, critical=False, **ignored):
        import json, time

        requested = time.time()
        code, out, error = run(["gmgn-cli", *args, "--raw"], timeout, critical)
        if code:
            raise RuntimeError(error)
        data = json.loads(out)
        if isinstance(data, dict) and (
            data.get("error")
            or data.get("success") is False
            or data.get("code") not in (None, 0, 200, "0", "200")
        ):
            raise RuntimeError("public response error")
        obs.remember_read(args, data, requested, time.time())
        return data

    ns.update(run=run, gmgn=gmgn)
    return scan


def followups(chain, scan, obs, storage):
    """Reuse original public trackers with state confined to this receipt island."""
    import copy, json, time

    path = Path(storage) / (chain + "_tracking.json")
    state = json.loads(path.read_text()) if path.exists() else {}
    ns = scan.check_surge_tracking.__globals__

    def save(value):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
        tmp.replace(path)

    if chain == "bsc":
        obs.sync_bsc_public(state, scan.record_public_track)
    else:
        obs.sync_sol_public(state, scan.record_public_track)
    save(state)
    sender = ns["channel_send"]
    ns["save_state"] = save

    # Unknown HTTP results remain quarantined for this baseline; no blind retries.
    def send(text, *args, **kwargs):
        import hashlib

        key = hashlib.sha256(text.encode()).hexdigest()
        attempts = state.setdefault("followup_attempts", {})
        # One uncertain follow-up blocks further sends until the baseline expires.
        if any(v.get("status") == "pending" and time.time() - v["at"] < 86400 for v in attempts.values()):
            return False
        attempts[key] = {"at": time.time(), "status": "pending"}
        save(state)
        if chain == "sol":
            kwargs["return_receipt"] = True
        result = sender(text, *args, **kwargs)
        if obs.valid_receipt(result):
            attempts[key].update(status="confirmed", receipt=result)
            save(state)
            return result
        return False

    ns["channel_send"] = send
    if chain == "bsc":
        ns["tracking_token_info"] = lambda ca: scan.cli_json(
            ["gmgn-cli", "token", "info", "--chain", "bsc", "--address", ca], timeout=20
        )
        work = copy.deepcopy(state)
        messages = scan.check_surge_tracking(work)
        for text in messages:
            changed = [
                ca
                for ca, rec in work["surge_track"].items()
                if rec.get("milestones", 0) > state["surge_track"][ca].get("milestones", 0)
            ]
            if len(changed) == 1 and send(text, buttons=scan.buy_buttons(changed[0])):
                work["followup_attempts"] = state.get("followup_attempts", {})
                state = work
    else:
        scan.check_surge_tracking(state)
    save(state)
    ns["channel_send"] = sender


def tick(storage, shared, history_dir, publish=False):
    import json, sqlite3, time

    storage = Path(storage)
    storage.mkdir(parents=True, exist_ok=True)
    reader = obs
    report = {"started": time.time(), "sent": 0, "qualified": 0, "publish_enabled": publish, "reads": []}
    original = transport

    def read(args, timeout, env):
        entry = {
            "command": args[1:3],
            "chain": args[args.index("--chain") + 1],
            "weight": obs.read_weight(args),
            "at": time.time(),
        }
        report["reads"].append(entry)
        try:
            value = original(args, timeout, env)
            entry["exit"] = value.returncode
            if value.returncode:
                entry["backoff"] = reader.read_error_until(value.stderr or value.stdout) is not None
            return value
        except Exception as exc:
            entry["error"] = type(exc).__name__
            raise

    obs.read_run = read

    def fields(item, info):
        def obj(x):
            return x if isinstance(x, dict) else {}

        info = obj(info)
        px = obj(info.get("price"))
        tags = obj(info.get("wallet_tags_stat"))
        out = {
            k: item.get(k)
            for k in (
                "price",
                "market_cap",
                "liquidity",
                "holder_count",
                "smart_degen_count",
                "open_timestamp",
                "creation_timestamp",
                "volume_5m",
                "buys_5m",
                "sells_5m",
                "_quote_requested_ts",
                "_quote_fetched_ts",
                "ath_price",
                "bundler_rate",
            )
        }
        out.update(
            {k: px.get(k) for k in ("buy_volume_5m", "sell_volume_5m", "volume_1m", "price_1m", "price_5m")}
        )
        out.update(
            symbol=str(info.get("symbol") or "")[:64],
            visiting_count=info.get("visiting_count"),
            smart_wallets=tags.get("smart_wallets"),
            sniper_wallets=tags.get("sniper_wallets"),
            top_10_holder_rate=item.get("top10", item.get("top_10_holder_rate")),
            rat_trader_amount_rate=item.get("rat_rate", item.get("rat_trader_amount_rate")),
        )
        if chain == "bsc":
            out.update(
                creation_timestamp=info.get("creation_timestamp"),
                open_timestamp=info.get("open_timestamp"),
                holder_count=item.get("holders"),
                smart_degen_count=item.get("smart"),
            )
        return out

    def suppressed(chain, ca, scan):
        # Preserve all historical pending/unknown and confirmed quarantine, read only.
        with sqlite3.connect(Path(shared).resolve().as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT until FROM claims WHERE chain=? AND ca=?", (chain, ca)).fetchone()
            if row and row[0] > time.time():
                return True
        with obs.database() as db:
            row = db.execute("SELECT until FROM claims WHERE chain=? AND ca=?", (chain, ca)).fetchone()
            if row and row[0] > time.time():
                return True
        name = "bsc_strategy_runtime_state.json" if chain == "bsc" else "sol_channel_runtime_state.json"
        history = json.loads((Path(history_dir) / name).read_text())
        return scan.recently_full_pushed(history, ca) if chain == "bsc" else scan.recently_pushed(history, ca)

    def send(chain, ca, snapshot, callback):
        report["qualified"] += 1
        if not publish:
            if obs.official_review(chain, ca, snapshot, fetch=True)["allow"] and not obs.first_push(
                chain, ca
            ):
                report["preview"] = report.get("preview", 0) + 1
            return
        if obs.publish(chain, ca, dict(snapshot, source_namespace="snail"), callback):
            report["sent"] += 1

    for chain in ("bsc", "sol"):
        stats = report[chain] = {"rows": 0, "deep": 0, "evaluations": [], "source_rejects": {}}
        attempted_ca = set()

        def reject(reason):
            stats["source_rejects"][reason] = stats["source_rejects"].get(reason, 0) + 1

        try:
            scan = scanner(chain, storage, obs)
            rows = scan.fetch_signals() if chain == "bsc" else scan.fetch_candidates()
            stats["rows"] = len(rows)
            if chain == "sol":
                trend = scan.fetch_candidates.__globals__.get("FRESH_TRENDING", {})
                stats["trending_rows"] = len(trend)
                stats["stale_signal_also_in_trending"] = sum(
                    1
                    for r in rows
                    if r.get("trigger_at") is not None
                    and time.time() - float(r["trigger_at"]) > 600
                    and scan.token_addr(r) in trend
                )
            source_times = [float(r["trigger_at"]) for r in rows if r.get("trigger_at") is not None]
            stats["source_trigger_range"] = [min(source_times), max(source_times)] if source_times else None
            for raw in rows:
                trigger = raw.get("trigger_at")
                if trigger is not None and not 0 <= time.time() - float(trigger) <= 600:
                    reject("source_age_outside_0_600")
                    continue
                ca = obs.identity(chain, raw.get("token_address") or raw.get("address"))
                if chain == "bsc":
                    if trigger is None:
                        reject("trigger_missing")
                        continue
                    pre_ok, pre_reason = scan.quick_prefilter(raw)
                    if not pre_ok:
                        reject(pre_reason)
                        continue
                    if ca in attempted_ca:
                        reject("same_round_ca")
                        continue
                    if stats["deep"] >= scan.MAX_NEW_SIGNALS_PER_TICK:
                        break
                    if suppressed(chain, ca, scan):
                        reject("historical_or_island_claim")
                        continue
                    if obs.coordinated():
                        with sqlite3.connect(
                            obs.PUBLIC_DB_PATH.as_uri() + "?mode=ro", uri=True, factory=obs.Database
                        ) as db:
                            if db.execute(
                                "SELECT 1 FROM public_first WHERE chain=? AND ca=?", (chain, ca)
                            ).fetchone():
                                reject("public_first_reserved")
                                continue
                    attempted_ca.add(ca)
                    stats["deep"] += 1
                    bundle = scan.fetch_token_bundle(ca)
                    errors = [k for k in bundle if k.endswith("_error")]
                    if errors:
                        stats["evaluations"].append({"ca": ca, "errors": errors})
                        break
                    item = scan.public_candidate_input(raw, bundle)
                    if item is None:
                        stats["evaluations"].append({"ca": ca, "status": "public_data_incomplete"})
                        continue
                    if not obs.official_review(chain, ca, {"decision": item, "raw": bundle})["allow"]:
                        continue
                    rating, reasons, risks = scan.evaluate(item)
                    obs.quality_capture(
                        "decision", chain, ca, "evaluate", item, rating in ("A", "B"), rating, reasons, risks
                    )
                    stats["evaluations"].append(
                        {
                            "ca": ca,
                            "rating": rating,
                            "reasons": reasons,
                            "risks": risks,
                            "bundle_complete": True,
                            "fields": fields(item, scan.unwrap_dict(bundle.get("info"))),
                        }
                    )
                    if rating not in ("A", "B"):
                        continue
                    # Recheck source age after expensive reads; never renew trigger time.
                    if trigger is not None and time.time() - float(trigger) > 600:
                        continue
                    item = dict(
                        item,
                        _qualification={
                            "rating": rating,
                            "reasons": reasons,
                            "risks": risks,
                            "source": "original_evaluate",
                        },
                    )
                    send(
                        chain,
                        ca,
                        {
                            "chain": chain,
                            "address": ca,
                            "decision": item,
                            "raw": bundle,
                            "kind": "early_candidate",
                            "price": item.get("price"),
                        },
                        lambda: scan.channel_send(
                            card(chain, ca, item, rating), buttons=scan.buy_buttons(ca)
                        ),
                    )
                else:
                    if suppressed(chain, ca, scan):
                        reject("historical_or_island_claim")
                        continue
                    liq = scan.num(raw.get("liquidity"))
                    if liq is not None and liq < 30000:
                        reject("explicit_source_liquidity_below_30000")
                        continue
                    stats["deep"] += 1
                    item = scan.enrich_token(raw)
                    if not obs.official_review(chain, ca, {"decision": item})["allow"]:
                        continue
                    ok, score, reasons, risks = scan.candidate_ok(item)
                    obs.quality_capture(
                        "decision", chain, ca, "candidate_ok", item, ok, score, reasons, risks
                    )
                    if ok:
                        item = scan.public_prepare(item, allow_trending_refresh=True)
                        ok, score, reasons, risks = scan.public_candidate_ok(item)
                    stats["evaluations"].append(
                        {
                            "ca": ca,
                            "ok": ok,
                            "score": score,
                            "risks": risks,
                            "data_status": item.get("_public_data_status"),
                            "quote_status": item.get("_quote_status"),
                            "source": raw.get("_source"),
                            "trigger_at": trigger,
                            "fields": fields(item, item.get("_raw_info")),
                        }
                    )
                    if not ok:
                        continue
                    send(
                        chain,
                        ca,
                        {
                            "chain": chain,
                            "address": ca,
                            "decision": item,
                            "score": score,
                            "reasons": reasons,
                            "risks": risks,
                            "kind": "early_candidate",
                            "price": item.get("price"),
                        },
                        lambda: (
                            scan.channel_send(
                                card(chain, ca, item, score),
                                scan.CHANNEL_ID,
                                scan.buy_buttons(ca),
                                return_receipt=True,
                            )
                            if scan.fresh_quote(item)
                            else False
                        ),
                    )
            if publish:
                followups(chain, scan, obs, storage)
        except Exception as exc:
            stats["error"] = type(exc).__name__
    report["finished"] = time.time()
    with (storage / "ticks.jsonl").open("a") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report


transport = obs.read_run


def card(chain, ca, item, rating):
    symbol = re.sub(r"[^\w.-]", "", str(item.get("symbol") or ""))[:32]
    return f"🐌 蜗牛 Meme 雷达 | {chain.upper()} {symbol}\n{ca}\n价格 USD {item['price']} · 流动性 USD {item.get('liquidity')}\n链上观察，警惕滑点、集中持仓和归零风险。"


def channel_send(text, *args, **kwargs):
    if not enabled:
        return False
    target = os.environ["TG_CHAT_ID"]
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=12)
    try:
        conn.request(
            "POST",
            "/bot" + os.environ["TG_BOT_TOKEN"] + "/sendMessage",
            json.dumps(dict(chat_id=int(target), text=text, disable_web_page_preview=True)),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        data = json.loads(response.read())
        msg = data["result"]
        if response.status != 200 or data.get("ok") is not True:
            return False
        receipt = dict(chat_id=str(msg["chat"]["id"]), date=msg["date"], message_id=msg["message_id"])
        return receipt if obs.valid_receipt(receipt) else False
    finally:
        conn.close()


enabled = False


def scan(root, publish):
    global transport
    transport = obs.read_run
    obs.DB_PATH = root / "receipts.sqlite"
    obs.PUBLIC_DB_PATH = root / "first.sqlite"
    with obs.database():
        pass
    with obs.public_database() as db:
        seeded = db.execute("select 1 from public_meta where key='seeded'").fetchone()
    if not seeded:
        obs.seed_public([obs.DB_PATH])
    for name in ("bsc_strategy_runtime_state", "sol_channel_runtime_state"):
        path = root / (name + ".json")
        if not path.exists():
            path.write_text("{}")
    try:
        r = tick(root, obs.DB_PATH, root, publish)
    finally:
        obs.read_run = transport
    with obs.public_database() as db:
        start = float(db.execute("SELECT value FROM public_meta WHERE key='quality_start'").fetchone()[0])
    with (root / "ticks.jsonl").open("rb") as stream, obs.sqlite3.connect(root / "shadow.sqlite") as db:
        shadow.observe(db, stream, start, time.time(), os.fstat(stream.fileno()).st_ino)
    return r


def early(root, publish):
    if not obs.reserve_read(0):
        return "unavailable"
    row = obs.take_candidate()
    if not row or row["chain"] != "sol":
        return "idle"
    ca = row["ca"]
    if obs.first_push("sol", ca):
        return "already_public"
    scanner("sol", root, obs)
    start = time.monotonic()
    calls = weight = 0
    raw = sol.gmgn

    def limited(args, **kw):
        nonlocal calls, weight
        calls += 1
        cost = obs.read_weight(args)
        weight += cost
        if calls > 10 or weight > 30 or time.monotonic() - start > 55 or not obs.reserve_read(cost):
            raise RuntimeError("auxiliary_yield")
        return raw(args, timeout=20)

    sol.gmgn = limited
    try:
        requested = sol.now_ts()
        data = sol.public_trending()
        sol.FRESH_TRENDING = {
            sol.token_addr(x): dict(x, _requested_ts=requested, _fetched_ts=sol.now_ts())
            for x in sol.unwrap_rank(data)
        }
        item = sol.public_prepare({"address": ca, "_source": row["source"]})
        ok, score, reasons, risks = sol.public_candidate_ok(item)
        if not ok:
            return "unknown" if any(r.startswith("data_unknown") for r in risks) else "pending"
        snapshot = dict(
            chain="sol",
            address=ca,
            decision=item,
            score=score,
            reasons=reasons,
            risks=risks,
            kind="early_candidate",
            price=item["price"],
        )
        if not publish:
            return "preview" if obs.official_review("sol", ca, snapshot, fetch=True)["allow"] else "rejected"
        if not obs.publish(
            "sol", ca, snapshot, lambda: sol.fresh_quote(item) and channel_send(card("sol", ca, item, score))
        ):
            return "not_sent"
        with obs.database() as db:
            db.execute("UPDATE candidates SET status='published' WHERE chain='sol' AND ca=?", (ca,))
        return "published"
    finally:
        sol.gmgn = raw


def main():
    global enabled
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    if not os.getenv("GMGN_API_KEY"):
        raise SystemExit("GMGN_API_KEY required")
    target = os.getenv("TG_CHAT_ID", "") if args.publish else "preview"
    if args.publish and (
        not re.fullmatch("-?[1-9][0-9]{0,18}", target)
        or not re.fullmatch(r"[0-9]+:[\w-]+", os.getenv("TG_BOT_TOKEN", ""))
    ):
        raise SystemExit("Invalid Telegram configuration")
    os.umask(0o077)
    root = Path.home() / ".local/state/snail-radar" / target
    root.mkdir(parents=True, exist_ok=True)
    with (root / "agent.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        enabled = args.publish
        while True:
            r = scan(root, args.publish)
            for c in ("bsc", "sol"):
                print(
                    c, "rows", r[c]["rows"], "deep", r[c]["deep"], "error", r[c].get("error", "-"), flush=True
                )
            print("qualified", r["qualified"], "preview", r.get("preview", 0), "sent", r["sent"], flush=True)
            failed = any("error" in r[c] for c in ("sol", "bsc")) or any(x.get("exit", 1) for x in r["reads"])
            if failed:
                raise SystemExit("Read incomplete; check account, quota and network")
            if not args.loop:
                return
            start = time.monotonic()
            for i in range(1, 7):
                time.sleep(max(0, start + 60 * i - time.monotonic()))
                if i < 6:
                    try:
                        print("early", early(root, args.publish), flush=True)
                    except (RuntimeError, ValueError, TimeoutError) as exc:
                        print("early error", type(exc).__name__, flush=True)


if __name__ == "__main__":
    main()
