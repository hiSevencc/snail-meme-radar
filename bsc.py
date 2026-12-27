from __future__ import annotations

import datetime as dt

import html

import json

import math

import os

import re

import subprocess

import time

import urllib.parse

import urllib.request

from pathlib import Path

from typing import Any

import sys


CHAIN = "bsc"


FULL_CARD_COOLDOWN_SEC = 86400

BAN_COOLDOWN_SEC = 600

BUNDLE_REQUEST_GAP_SEC = 1.0

_BANNED_UNTIL = 0

MIN_LIQUIDITY_USD = 20000

EXTENDED_LIQUIDITY_USD = 30000

MIN_MC = 70000

CORE_MAX_MC = 300000

MAX_MC = 700000

MIN_HOLDERS = 300

CORE_MAX_HOLDERS = 1000

MAX_HOLDERS = 2500

MIN_5M_BUY_SELL_RATIO_FOR_AUTO = 1.05


def append_jsonl(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def cli_json(args: list[str], timeout: int = 60, critical: bool = False) -> tuple[Any, str | None]:
    global _BANNED_UNTIL
    if _BANNED_UNTIL > time.time():
        return (None, "GMGN_LOCAL_DENY: bsc cooldown active")
    import public_observation as observation

    owner = "bsc:" + str(os.getpid())
    observation.observe("start", owner)
    requested = int(time.time())
    public_trending = (
        args[:3] == ["gmgn-cli", "market", "trending"]
        and "--chain" in args
        and (args[args.index("--chain") + 1] == "bsc")
    )
    if public_trending:
        globals().pop("_PUBLIC_TRENDING", None)
    try:
        code, out, err = run(args + ["--raw"], timeout=timeout, critical=critical)
    finally:
        observation.observe("end", owner)
    if code != 0:
        observation.observe("end", owner, error=err or out)
    if code != 0:
        full_err = (err or out or f"exit {code}")[:800]
        if any(
            (
                t in full_err
                for t in ("RATE_LIMIT_BANNED", "RATE_LIMIT_EXCEEDED", "ERROR_RATE_LIMIT_BLOCKED", "HTTP 429")
            )
        ):
            _BANNED_UNTIL = max(
                _BANNED_UNTIL, observation.read_error_until(full_err) or int(time.time()) + BAN_COOLDOWN_SEC
            )
        return (None, full_err)
    try:
        data = json.loads(out)
        if isinstance(data, dict) and (
            data.get("error")
            or data.get("success") is False
            or data.get("code") not in (None, 0, 200, "0", "200")
        ):
            return (None, "public_api_error")
        fetched = int(time.time())
        if (
            public_trending
            and isinstance(data, dict)
            and (not data.get("error"))
            and (data.get("success") is not False)
            and (data.get("code") in (None, 0, 200, "0", "200"))
        ):
            globals()["_PUBLIC_TRENDING"] = {
                "chain": "bsc",
                "round_ts": NOW,
                "requested_ts": requested,
                "fetched_ts": fetched,
                "source": "gmgn_market_trending",
                "rows": items(data),
            }
        observation.remember_read(args, data, requested, fetched)
        return (data, None)
    except Exception as e:
        return (None, f"json_parse_error {e}: {out[:500]}")


def num(x: Any, default=None):
    try:
        if x in (None, "", "-", "null"):
            return default
        return float(x)
    except Exception:
        return default


def first(*vals):
    for v in vals:
        if v not in (None, "", "-", "null"):
            return v
    return None


def unwrap_dict(x: Any) -> dict:
    if isinstance(x, dict):
        for k in ("data", "token", "info", "security"):
            v = x.get(k)
            if isinstance(v, dict):
                if k == "data" and any(
                    (isinstance(v.get(ck), dict) for ck in ("token", "info", "security", "pool"))
                ):
                    return unwrap_dict(v)
                return v
        return x
    return {}


def items(obj: Any) -> list:
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in ("list", "data", "rank", "tokens", "holders", "traders", "activities", "holdings"):
            v = obj.get(k)
            if isinstance(v, list):
                return v
        data = obj.get("data")
        if isinstance(data, dict):
            return items(data)
    return []


def funnel(stage, rows=None, count=1):
    try:
        import public_observation as observation

        observation.bsc_funnel(stage, rows=rows, count=count)
    except Exception:
        pass


def _map_trending_candidate(r: dict) -> dict | None:
    """Flat GMGN trending row -> BSC signal shape (deep path reads bundle; only routing fields matter)."""
    addr = str(r.get("address") or r.get("token_address") or "").strip().lower()
    if not ADDR_RE.match(addr):
        return None
    mc = num(first(r.get("market_cap"), r.get("usd_market_cap")))
    hc = num(first(r.get("holder_count"), r.get("holders")))
    return {
        "id": "trending5m_" + addr,
        "token_address": addr,
        "trigger_at": int(time.time()),
        "market_cap": mc,
        "trigger_mc": mc,
        "data": {"market_cap": mc, "holder_count": hc},
        "cur_data": {"holder_count": hc},
        "_source": "gmgn_market_trending_5m",
    }


def fetch_signals() -> list[dict]:
    _, trend_error = cli_json(
        [
            "gmgn-cli",
            "market",
            "trending",
            "--chain",
            CHAIN,
            "--interval",
            "1h",
            "--limit",
            "30",
            "--min-marketcap",
            str(MIN_MC),
            "--max-marketcap",
            str(MAX_MC),
            "--min-holder-count",
            str(MIN_HOLDERS),
            "--max-holder-count",
            str(MAX_HOLDERS),
            "--min-liquidity",
            str(EXTENDED_LIQUIDITY_USD),
            "--min-smart-degen-count",
            "1",
            "--max-created",
            "360m",
            "--filter",
            "not_honeypot",
            "--filter",
            "verified",
            "--filter",
            "renounced",
            "--filter",
            "locked",
        ],
        timeout=80,
    )
    if trend_error:
        log_error("public trending unavailable")
    all_items = []
    for stype in (12, 20):
        if _BANNED_UNTIL > NOW:
            break
        data, err = cli_json(
            ["gmgn-cli", "market", "signal", "--chain", CHAIN, "--signal-type", str(stype)], timeout=80
        )
        if err:
            funnel("source_error_signal" + str(stype))
            log_error(f"signal type={stype}: {err}")
            continue
        got = items(data)
        funnel("source_signal" + str(stype), rows=got)
        all_items.extend([x for x in got if isinstance(x, dict)])
    trend5_data, trend5_err = cli_json(
        [
            "gmgn-cli",
            "market",
            "trending",
            "--chain",
            CHAIN,
            "--interval",
            "5m",
            "--limit",
            "50",
            "--min-marketcap",
            str(MIN_MC),
            "--max-marketcap",
            str(MAX_MC),
            "--min-holder-count",
            str(MIN_HOLDERS),
            "--max-holder-count",
            str(MAX_HOLDERS),
        ],
        timeout=80,
    )
    if trend5_err:
        log_error(f"public trending 5m unavailable: {trend5_err}")
    else:
        mapped = [_map_trending_candidate(x) for x in items(trend5_data) if isinstance(x, dict)]
        mapped = [m for m in mapped if m]
        all_items.extend(mapped)
    all_items.sort(key=lambda x: int(num(x.get("trigger_at"), 0) or 0), reverse=True)
    dedup, seen = ([], set())
    for x in all_items:
        a = str(x.get("token_address") or "").lower()
        if a and a not in seen:
            seen.add(a)
            dedup.append(x)
    all_items = dedup
    funnel("batch_offered", count=len(all_items))
    import public_observation as observation

    observation.observe("discover", "bsc", all_items)
    return all_items


def fetch_token_bundle(addr: str) -> dict:
    bundle = {"_collected": {}}
    cmds = {
        "info": ["gmgn-cli", "token", "info", "--chain", CHAIN, "--address", addr],
        "security": ["gmgn-cli", "token", "security", "--chain", CHAIN, "--address", addr],
        "pool": ["gmgn-cli", "token", "pool", "--chain", CHAIN, "--address", addr],
        "top_holders": [
            "gmgn-cli",
            "token",
            "holders",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--limit",
            "50",
            "--order-by",
            "amount_percentage",
            "--direction",
            "desc",
        ],
        "kol_sell": [
            "gmgn-cli",
            "token",
            "traders",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--tag",
            "renowned",
            "--order-by",
            "sell_volume_cur",
            "--direction",
            "desc",
            "--limit",
            "20",
        ],
        "smart_sell": [
            "gmgn-cli",
            "token",
            "traders",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--tag",
            "smart_degen",
            "--order-by",
            "sell_volume_cur",
            "--direction",
            "desc",
            "--limit",
            "20",
        ],
        "kol_buy": [
            "gmgn-cli",
            "token",
            "traders",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--tag",
            "renowned",
            "--order-by",
            "buy_volume_cur",
            "--direction",
            "desc",
            "--limit",
            "20",
        ],
        "smart_buy": [
            "gmgn-cli",
            "token",
            "traders",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--tag",
            "smart_degen",
            "--order-by",
            "buy_volume_cur",
            "--direction",
            "desc",
            "--limit",
            "20",
        ],
    }
    for k, cmd in cmds.items():
        requested = int(time.time())
        data, err = cli_json(cmd, timeout=70)
        bundle["_collected"][k] = {
            "requested_ts": requested,
            "fetched_ts": int(time.time()),
            "source": "gmgn_" + k,
            "address": addr,
        }
        if err:
            bundle[k + "_error"] = err
            return bundle
        else:
            bundle[k] = data
        time.sleep(BUNDLE_REQUEST_GAP_SEC)
    now = int(time.time())
    kl, err = cli_json(
        [
            "gmgn-cli",
            "market",
            "kline",
            "--chain",
            CHAIN,
            "--address",
            addr,
            "--resolution",
            "1m",
            "--from",
            str(now - 20 * 60),
            "--to",
            str(now),
        ],
        timeout=70,
    )
    bundle["_collected"]["kline_20m"] = {
        "requested_ts": now,
        "fetched_ts": int(time.time()),
        "source": "gmgn_market_kline_1m",
        "address": addr,
    }
    if err:
        bundle["kline_error"] = err
    else:
        bundle["kline_20m"] = kl
    return bundle


def seller_stats(obj: Any) -> dict:
    sellers = []
    for h in items(obj):
        if not isinstance(h, dict):
            continue
        sv = num(h.get("sell_volume_cur"), 0.0) or 0.0
        sp = num(h.get("sell_amount_percentage"), 0.0) or 0.0
        if sv > 0 or sp >= 0.5:
            sellers.append(
                {"sell_volume": sv, "sell_pct": sp, "name": h.get("twitter_name") or h.get("name") or ""}
            )
    return {
        "count": len(sellers),
        "volume": sum((x["sell_volume"] for x in sellers)),
        "full_exit_count": sum((1 for x in sellers if x["sell_pct"] >= 0.9)),
    }


def buyer_stats(obj: Any) -> dict:
    buyers = []
    for h in items(obj):
        if not isinstance(h, dict):
            continue
        bv = num(h.get("buy_volume_cur"), 0.0) or 0.0
        if bv > 0:
            buyers.append({"buy_volume": bv, "name": h.get("twitter_name") or h.get("name") or ""})
    return {"count": len(buyers), "volume": sum((x["buy_volume"] for x in buyers))}


def holder_concentration(obj: Any) -> dict:
    rows, nonpool = ([], [])
    for h in items(obj):
        if not isinstance(h, dict):
            continue
        pct = num(h.get("amount_percentage"))
        if pct is not None:
            rows.append(pct)
        if int(num(h.get("addr_type"), 0) or 0) != 2:
            nonpool.append(h)
    rows.sort(reverse=True)
    non_pct = [num(h.get("amount_percentage")) or 0.0 for h in nonpool[:30]]
    only_buy = sum(
        (
            1
            for h in nonpool[:30]
            if (num(h.get("buy_tx_count_cur"), 0) or 0) > 0 and (num(h.get("sell_tx_count_cur"), 0) or 0) == 0
        )
    )
    return {
        "holder_top1": rows[0] if rows else None,
        "holder_top3": sum(rows[:3]) if rows else None,
        "holder_top10": sum(rows[:10]) if rows else None,
        "nonpool_top1": non_pct[0] if non_pct else None,
        "nonpool_top30": sum(non_pct) if non_pct else None,
        "nonpool_only_buy_top30": only_buy,
    }


def kline_stats(obj: Any) -> dict:
    kl = items(obj)
    if isinstance(obj, dict) and isinstance(obj.get("list"), list):
        kl = obj["list"]
    if (
        isinstance(obj, dict)
        and isinstance(obj.get("data"), dict)
        and isinstance(obj["data"].get("list"), list)
    ):
        kl = obj["data"]["list"]
    rows = [c for c in kl if isinstance(c, dict)]
    if not rows:
        return {}
    opens = [num(c.get("open")) for c in rows]
    closes = [num(c.get("close")) for c in rows]
    highs = [num(c.get("high")) for c in rows]
    lows = [num(c.get("low")) for c in rows]
    vols = [num(c.get("volume"), 0.0) or 0.0 for c in rows]
    opens = [x for x in opens if x]
    closes = [x for x in closes if x]
    highs = [x for x in highs if x]
    lows = [x for x in lows if x]
    if not opens or not closes:
        return {"candles": len(rows), "volume_usd": sum(vols)}
    start = opens[0]
    return {
        "candles": len(rows),
        "ret_pct": (closes[-1] / start - 1) * 100,
        "mfe_pct": (max(highs) / start - 1) * 100 if highs else None,
        "mae_pct": (min(lows) / start - 1) * 100 if lows else None,
        "volume_usd": sum(vols),
        "last_price": closes[-1],
    }


def rat_safety_metrics(bundle: dict) -> dict:
    """Keep amount, wallet count and holder tags separate; unknown is not zero."""
    info = unwrap_dict(bundle.get("info"))
    sec = unwrap_dict(bundle.get("security"))
    stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
    tags = info.get("wallet_tags_stat") if isinstance(info.get("wallet_tags_stat"), dict) else {}
    errors = []

    def checked(value, label, ratio=False):
        n = num(value)
        if (
            isinstance(value, bool)
            or n is None
            or (not math.isfinite(n))
            or (n < 0)
            or (n > 1 if ratio else not n.is_integer())
        ):
            errors.append(label)
            return None
        return n

    raw_rates = {
        "security.rat_trader_amount_rate": sec.get("rat_trader_amount_rate"),
        "info.stat.top_rat_trader_percentage": stat.get("top_rat_trader_percentage"),
    }
    rates = [checked(v, k, ratio=True) for k, v in raw_rates.items() if v not in (None, "", "-", "null")]
    rates = [v for v in rates if v is not None]
    if not rates:
        errors.append("rat_rate")
    if not sec or bundle.get("security_error"):
        errors.append("security")
    wallets = checked(tags.get("rat_trader_wallets"), "rat_trader_wallets")
    holders = checked(first(info.get("holder_count"), stat.get("holder_count")), "info.holder_count")
    if holders == 0 or (wallets is not None and holders is not None and (wallets > holders)):
        errors.append("rat_wallet_count_inconsistent")
    rows = items(bundle.get("top_holders"))
    sample = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("addr_type") not in (0, 1, 2):
            errors.append("holder.addr_type")
            continue
        if row["addr_type"] != 0:
            continue
        addr, labels = (row.get("address"), row.get("maker_token_tags"))
        hold = checked(row.get("amount_percentage"), "holder.amount_percentage", ratio=True)
        if (
            not isinstance(addr, str)
            or not addr
            or (not isinstance(labels, list))
            or (not all((isinstance(t, str) for t in labels)))
        ):
            errors.append("holder.tags/address")
            continue
        if hold is not None and hold > 0:
            sample[addr.lower()] = ("rat_trader" in labels, hold)
    if not sample or bundle.get("top_holders_error"):
        errors.append("top_holders")
    return {
        "rat_rate": max(rates, default=None),
        "rat_rate_sources": raw_rates,
        "rat_wallets": wallets,
        "rat_holder_count": holders,
        "rat_sample_wallets": len(sample),
        "rat_sample_count": sum((rat for rat, _ in sample.values())),
        "rat_sample_hold_rate": sum((hold for rat, hold in sample.values() if rat)),
        "rat_data_error": ",".join(dict.fromkeys(errors)) or None,
    }


def flatten_signal(sig: dict, bundle: dict) -> dict:
    data = sig.get("data") or {}
    cur = sig.get("cur_data") or {}
    info = unwrap_dict(bundle.get("info"))
    sec = unwrap_dict(bundle.get("security"))
    pool = unwrap_dict(bundle.get("pool"))
    price_obj = info.get("price") if isinstance(info.get("price"), dict) else {}
    link = info.get("link") if isinstance(info.get("link"), dict) else {}
    stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
    tags = info.get("wallet_tags_stat") if isinstance(info.get("wallet_tags_stat"), dict) else {}
    price = num(first(price_obj.get("price"), info.get("price")))
    supply = num(first(info.get("circulating_supply"), info.get("total_supply")))
    mc = num(
        first(
            sig.get("market_cap"), data.get("market_cap"), data.get("usd_market_cap"), info.get("market_cap")
        )
    )
    if mc is None and price and supply:
        mc = price * supply
    top10 = num(
        first(
            cur.get("top_10_holder_rate"),
            data.get("top_10_holder_rate"),
            sec.get("top_10_holder_rate"),
            stat.get("top_10_holder_rate"),
        )
    )
    hc = holder_concentration(bundle.get("top_holders"))
    return {
        "address": sig.get("token_address"),
        "signal_id": str(sig.get("id") or ""),
        "signal_type": sig.get("signal_type"),
        "signal_times": num(sig.get("signal_times"), 0) or 0,
        "trigger_at": int(num(sig.get("trigger_at"), 0) or 0),
        "symbol": first(info.get("symbol"), data.get("symbol"), data.get("s"), ""),
        "name": first(info.get("name"), data.get("name"), ""),
        "price": price,
        "market_cap": mc,
        "trigger_mc": num(sig.get("trigger_mc")),
        "holders": num(
            first(
                cur.get("holder_count"),
                data.get("holder_count"),
                info.get("holder_count"),
                stat.get("holder_count"),
            )
        ),
        "liquidity": num(
            first(cur.get("liquidity"), data.get("liquidity"), info.get("liquidity"), pool.get("liquidity"))
        ),
        "top10": max([v for v in (top10, hc.get("holder_top10")) if v is not None], default=None),
        "holder_top1": hc.get("holder_top1"),
        "holder_top3": hc.get("holder_top3"),
        "holder_top10": hc.get("holder_top10"),
        "is_honeypot": str(first(data.get("is_honeypot"), sec.get("is_honeypot"), "")).lower(),
        "open_source": str(
            first(
                data.get("open_source"),
                data.get("is_open_source"),
                sec.get("open_source"),
                sec.get("is_open_source"),
                "",
            )
        ).lower(),
        "renounced": str(
            first(
                data.get("owner_renounced"),
                data.get("is_renounced"),
                sec.get("owner_renounced"),
                sec.get("is_renounced"),
                "",
            )
        ).lower(),
        "buy_tax": num(first(sec.get("buy_tax"), data.get("buy_tax")), 0.0),
        "sell_tax": num(first(sec.get("sell_tax"), data.get("sell_tax")), 0.0),
        "rug_ratio": num(first(sec.get("rug_ratio"), data.get("rug_ratio"))),
        "is_wash": str(first(sec.get("is_wash_trading"), data.get("is_wash_trading"), "")).lower(),
        **rat_safety_metrics(bundle),
        "bundler_rate": num(
            first(sec.get("bundler_trader_amount_rate"), stat.get("top_bundler_trader_percentage"))
        ),
        "dev_hold": num(
            first(
                sec.get("dev_team_hold_rate"), stat.get("dev_team_hold_rate"), stat.get("creator_hold_rate")
            )
        ),
        "twitter": first(link.get("twitter_username"), data.get("twitter_username"), data.get("twitter")),
        "website": first(link.get("website"), data.get("website")),
        "buys_5m": num(price_obj.get("buys_5m")),
        "sells_5m": num(price_obj.get("sells_5m")),
        "buys_1h": num(price_obj.get("buys_1h")),
        "sells_1h": num(price_obj.get("sells_1h")),
        "buys_6h": num(price_obj.get("buys_6h")),
        "sells_6h": num(price_obj.get("sells_6h")),
        "buys_24h": num(price_obj.get("buys_24h")),
        "sells_24h": num(price_obj.get("sells_24h")),
        "buy_vol_5m": num(price_obj.get("buy_volume_5m")),
        "sell_vol_5m": num(price_obj.get("sell_volume_5m")),
        "buy_vol_1h": num(price_obj.get("buy_volume_1h")),
        "sell_vol_1h": num(price_obj.get("sell_volume_1h")),
        "buy_vol_6h": num(price_obj.get("buy_volume_6h")),
        "sell_vol_6h": num(price_obj.get("sell_volume_6h")),
        "buy_vol_24h": num(price_obj.get("buy_volume_24h")),
        "sell_vol_24h": num(price_obj.get("sell_volume_24h")),
        "price_1h": num(price_obj.get("price_1h")),
        "price_6h": num(price_obj.get("price_6h")),
        "price_24h": num(price_obj.get("price_24h")),
        "ath_price": num(info.get("ath_price")),
        "open_ts": num(
            first(
                info.get("open_timestamp"),
                info.get("creation_timestamp"),
                info.get("created_timestamp"),
                info.get("migrated_timestamp"),
                info.get("pool_creation_timestamp"),
                data.get("open_timestamp"),
                data.get("creation_timestamp"),
                data.get("created_timestamp"),
                data.get("migrated_timestamp"),
                data.get("pool_creation_timestamp"),
            )
        ),
        "age_minutes": num(first(data.get("age_minutes"), data.get("open_minutes"))),
        "locked_ratio": num(info.get("locked_ratio")),
        "launchpad": first(info.get("launchpad"), data.get("launchpad"), ""),
        "launchpad_status": num(first(info.get("launchpad_status"), data.get("launchpad_status"))),
        "launchpad_progress": num(first(info.get("launchpad_progress"), data.get("progress"))),
        "migrated_pool": first(info.get("migrated_pool"), ""),
        "pool_exchange": first(pool.get("exchange"), data.get("migrated_pool_exchange"), ""),
        "quote_symbol": first(pool.get("quote_symbol"), "BNB"),
        "smart": num(first(tags.get("smart_wallets"), data.get("smart_degen_count")), 0) or 0,
        "kol": num(first(tags.get("renowned_wallets"), data.get("renowned_count")), 0) or 0,
        "kol_sell": seller_stats(bundle.get("kol_sell")),
        "smart_sell": seller_stats(bundle.get("smart_sell")),
        "kol_buy": buyer_stats(bundle.get("kol_buy")),
        "smart_buy": buyer_stats(bundle.get("smart_buy")),
        "kline_20m": kline_stats(bundle.get("kline_20m")),
    }


def quick_prefilter(sig: dict) -> tuple[bool, str | None]:
    """不调 GMGN 接口、只用 signal 自带字段做的硬性粗筛。

    命中硬性拒绝条件（市值越界、持有人越界）就返回 False，
    避免为必被 C 档拒绝的币拉 9 连 bundle。字段缺失视为不确定 -> 放行到
    完整 evaluate（保守，不误杀）。

    v1.51: 尾号 4444/7777 不再是硬门槛，只作为加分/提示；
    市值扩展到 70K-700K，持有人扩展到 300-2500。
    """
    addr = sig.get("token_address")
    if not addr or not ADDR_RE.match(addr):
        return (False, "地址无效")
    data = sig.get("data") or {}
    cur = sig.get("cur_data") or {}
    mc = num(
        first(
            sig.get("market_cap"), data.get("market_cap"), data.get("usd_market_cap"), sig.get("trigger_mc")
        )
    )
    if mc is not None and (not MIN_MC <= mc <= MAX_MC):
        return (False, f"市值不在70K-700K: {mc}")
    h = num(first(cur.get("holder_count"), data.get("holder_count")))
    if h is not None and (not MIN_HOLDERS <= h <= MAX_HOLDERS):
        return (False, f"持有人不在300-2500: {h}")
    return (True, None)


def hype_copycat_reject_bsc(x: dict) -> str | None:
    name = f"{x.get('symbol') or ''} {x.get('name') or ''}".lower()
    hot = any((k in name for k in ("牛来", "牛", "broker", "come", "bull", "来")))
    if not hot:
        return None
    weak = 0
    if not x.get("twitter") and (not x.get("website")):
        weak += 1
    if int(num(x.get("kol"), 0) or 0) == 0:
        weak += 1
    if int(num(x.get("smart"), 0) or 0) < 8:
        weak += 1
    buy5, sell5 = (num(x.get("buy_vol_5m")), num(x.get("sell_vol_5m")))
    if buy5 is not None and sell5 is not None and (sell5 <= 0 or buy5 / max(sell5, 1e-09) < 1.2):
        weak += 1
    price, p1h = (num(x.get("price")), num(x.get("price_1h")))
    if price and p1h and ((price / p1h - 1) * 100 > 500):
        weak += 1
    ath = num(x.get("ath_price"))
    if price and ath and ((price / ath - 1) * 100 < -30):
        weak += 1
    return "蹭热点弱资金/冲顶回落过滤" if weak >= 2 else None


def evaluate(x: dict) -> tuple[str, list[str], list[str]]:
    """Return rating: C/B/A/deep_pass."""
    reasons, risks = ([], [])
    addr = x.get("address")
    if not addr or not ADDR_RE.match(addr):
        return ("C", reasons, ["地址无效"])
    copycat = hype_copycat_reject_bsc(x)
    if copycat:
        return ("C", reasons, [copycat])
    suffix = addr[-4:].lower()
    suffix_preferred = suffix in ("4444", "7777")
    if not suffix_preferred:
        risks.append("非4444/7777尾号，按扩展池处理")
    mc = x.get("market_cap") or x.get("trigger_mc")
    if mc is None or not MIN_MC <= mc <= MAX_MC:
        return ("C", reasons, [f"市值不在70K-700K: {mc}"])
    extended_pool = mc > CORE_MAX_MC
    reasons.append(f"市值${mc:,.0f}" + ("（扩展池）" if extended_pool else ""))
    h = x.get("holders")
    if h is None or not MIN_HOLDERS <= h <= MAX_HOLDERS:
        return ("C", reasons, [f"持有人不在300-2500: {h}"])
    if h > CORE_MAX_HOLDERS:
        extended_pool = True
    reasons.append(f"持有人{h:,.0f}" + ("（扩展池）" if h > CORE_MAX_HOLDERS else ""))
    if (x.get("smart") or 0) + (x.get("kol") or 0) < 1 and x.get("signal_type") not in (12, 20):
        return ("C", reasons, ["无聪明钱/KOL信号"])
    reasons.append("有聪明钱/KOL信号")
    if x.get("twitter"):
        reasons.append("有官方X")
    else:
        risks.append("无官方X，direct-entry降置信但不拦截")
    liq = x.get("liquidity") or 0
    min_liq = EXTENDED_LIQUIDITY_USD if extended_pool else MIN_LIQUIDITY_USD
    if liq < min_liq:
        return ("C", reasons, [f"流动性不足${liq:,.0f}（要求${min_liq:,.0f}）"])
    reasons.append(f"流动性${liq:,.0f}")
    if x.get("is_honeypot") in ("1", "yes", "true"):
        return ("C", reasons, ["貔貅风险"])
    if x.get("open_source") in ("0", "no", "false"):
        return ("C", reasons, ["合约未开源"])
    if x.get("renounced") in ("0", "no", "false"):
        return ("C", reasons, ["权限未放弃"])
    if x.get("is_wash") in ("1", "yes", "true"):
        return ("C", reasons, ["刷量风险"])
    if x.get("rug_ratio") is not None and x["rug_ratio"] > 0.3:
        return ("C", reasons, [f"rug_ratio高{x['rug_ratio']}"])
    if x.get("holder_top1") is not None and x["holder_top1"] > 0.25:
        return ("C", reasons, [f"TOP1持仓过高{x['holder_top1']:.2%}"])
    if x.get("holder_top3") is not None and x["holder_top3"] > 0.55:
        return ("C", reasons, [f"前三钱包过度集中{x['holder_top3']:.2%}"])
    if x.get("holder_top10") is not None and x["holder_top10"] > 0.65:
        return ("C", reasons, [f"前十钱包过度集中{x['holder_top10']:.2%}"])
    if x.get("top10") is not None and x["top10"] > 0.5:
        return ("C", reasons, [f"Top10过高{x['top10']:.2%}"])
    if (x.get("buy_tax") or 0) > 0.1 or (x.get("sell_tax") or 0) > 0.1:
        return ("C", reasons, [f"税率过高 buy={x.get('buy_tax')} sell={x.get('sell_tax')}"])
    if x.get("rat_data_error", "missing_rat_snapshot"):
        return ("C", reasons, [f"老鼠仓安全数据缺失/无效: {x.get('rat_data_error', 'missing_rat_snapshot')}"])
    if x.get("rat_rate") is not None and x["rat_rate"] > 0.3:
        return ("C", reasons, [f"老鼠仓比例高{x['rat_rate']:.2%}"])
    if x["rat_wallets"] == x["rat_holder_count"]:
        return ("C", reasons, ["持有人全部标记老鼠仓"])
    if x["rat_sample_wallets"] and x["rat_sample_count"] == x["rat_sample_wallets"]:
        return ("C", reasons, ["Top持仓普通钱包样本全部标记老鼠仓（非全体持有人结论）"])
    if x.get("bundler_rate") is not None and x["bundler_rate"] > 0.3:
        return ("C", reasons, [f"捆绑交易比例高{x['bundler_rate']:.2%}"])
    if x.get("dev_hold") is not None and x["dev_hold"] > 0.05:
        return ("C", reasons, [f"Dev持仓过高{x['dev_hold']:.2%}"])
    k = x.get("kline_20m") or {}
    if x["kol_sell"]["full_exit_count"] >= 10 or x["smart_sell"]["full_exit_count"] >= 5:
        risks.append(
            f"卖方重度出货: KOL清仓{x['kol_sell']['full_exit_count']} / 聪明钱清仓{x['smart_sell']['full_exit_count']}"
        )
    if x.get("bundler_rate") is not None and x["bundler_rate"] > 0.2:
        risks.append(f"捆绑交易比例偏高{x['bundler_rate']:.2%}")
    if liq < 30000:
        risks.append(f"流动性低于$30,000: {fmt_usd(liq)}")
    if k.get("mae_pct") is not None and k["mae_pct"] < -30:
        risks.append(f"20m回撤{k['mae_pct']:.1f}%偏大")
    price, ath = (num(x.get("price")), num(x.get("ath_price")))
    if price and ath and (price / ath - 1 < -0.4):
        risks.append(f"距ATH回撤{price / ath - 1:.1%}偏深")
    open_ts = num(x.get("open_ts"))
    age_min = (NOW - open_ts) / 60 if open_ts else None
    if age_min is not None and (not 10 <= age_min <= 30):
        risks.append(f"币龄{age_min:.0f}分钟，非优选10-30分钟窗口")
    if k.get("ret_pct") is not None and k["ret_pct"] > 1000:
        risks.append(f"20m涨幅{k['ret_pct']:.1f}%过热")
    if x["kol_sell"]["count"] >= 3 or x["kol_sell"]["full_exit_count"] >= 2:
        fc = x["kol_sell"]["full_exit_count"]
        risks.append(f"KOL已有出货: {x['kol_sell']['count']}个" + (f" / 清仓{fc}个" if fc else ""))
    if x["smart_sell"]["count"] >= 3 or x["smart_sell"]["full_exit_count"] >= 2:
        fc = x["smart_sell"]["full_exit_count"]
        risks.append(f"聪明钱已有出货: {x['smart_sell']['count']}个" + (f" / 清仓{fc}个" if fc else ""))
    k = x.get("kline_20m") or {}
    if k.get("ret_pct") is not None and k["ret_pct"] > 60:
        risks.append(f"20m涨幅{k['ret_pct']:.1f}%偏高，按5U快进快出")
    if k.get("mae_pct") is not None and k["mae_pct"] < -30:
        risks.append(f"20m回撤{k['mae_pct']:.1f}%偏大，买入后严格SL")
    if k.get("volume_usd") is not None and k["volume_usd"] < 5000:
        risks.append(f"20m成交${k['volume_usd']:,.0f}偏低")
    if k:
        reasons.append(f"20m走势{k.get('ret_pct') or 0:+.1f}% / 量${k.get('volume_usd') or 0:,.0f}")
    buy5 = x.get("buy_vol_5m")
    sell5 = x.get("sell_vol_5m")
    if buy5 is not None and sell5 is not None and (sell5 > 0):
        ratio5 = buy5 / sell5
        if ratio5 < MIN_5M_BUY_SELL_RATIO_FOR_AUTO:
            risks.append(f"5m买卖量转弱: 买${buy5:,.0f} / 卖${sell5:,.0f}")
        else:
            reasons.append(f"5m买盘占优: 买/卖 {ratio5:.2f}x")
    if suffix == "7777":
        reasons.append("7777阶段池，direct-entry仅5U")
    elif suffix == "4444":
        reasons.append("4444主池")
    else:
        reasons.append(f"{suffix}尾号扩展池")
    if extended_pool or not suffix_preferred:
        reasons.append("扩展池: 先推送观察，不自动买")
        return ("B", reasons, risks)
    reasons.append("direct-entry: 首次候选通过后不等待深度二次确认")
    return ("A", reasons, risks)


def record_public_track(st: dict, addr: str, x: dict, receipt: dict) -> None:
    """Confirmed full-card baseline only; historical first push is immutable."""
    if not addr or not isinstance(receipt, dict) or receipt.get("chat_id") != os.getenv("TG_CHAT_ID"):
        return
    if not receipt.get("message_id") or not receipt.get("date"):
        return
    base_price = num(x.get("price"))
    base_mc = num(x.get("market_cap") or x.get("trigger_mc"))
    if not base_price or not math.isfinite(base_price) or base_price <= 0:
        return
    tr = st.setdefault("surge_track", {})
    rec = tr.get(addr)
    if rec and rec.get("public_baseline_status") != "quarantined_no_full_card":
        rec["last_full_push_ts"] = receipt["date"]
        return
    tr[addr] = {
        "symbol": x.get("symbol") or addr[-6:],
        "base_price": base_price,
        "base_mc": base_mc,
        "base_ts": receipt["date"],
        "message_id": receipt["message_id"],
        "chat_id": receipt["chat_id"],
        "public_baseline_status": "confirmed_full_card",
        "last_full_push_ts": receipt["date"],
        "milestones": 0,
        "last_push_ts": receipt["date"],
        "pushed_count": 0,
    }


def public_candidate_input(sig: dict, bundle: dict) -> dict | None:
    """Current response fields only; original trading flatten/evaluate stays unchanged."""
    addr = sig.get("token_address")
    now = time.time()

    def reject(reason):
        try:
            append_jsonl(
                JOURNAL_PATH,
                {"ts": now, "event": "public_candidate_skipped", "address": addr, "skip_reason": reason},
            )
        except Exception:
            pass
        return None

    def fresh(meta):
        q, f = (num(meta.get("requested_ts")), num(meta.get("fetched_ts")))
        return q is not None and f is not None and (0 <= now - q <= 60) and (q <= f <= now)

    errors = [str(k) for k in bundle if str(k).endswith("_error")]
    if errors:
        return reject("bundle_error:" + ",".join(errors))
    times = bundle.get("_collected") or {}
    for key in ("info", "security", "top_holders"):
        meta = times.get(key) or {}
        if not fresh(meta):
            return reject("source_stale_or_missing:" + key)
        if meta.get("chain", "bsc") != "bsc" or (
            meta.get("address") and str(meta["address"]).lower() != str(addr).lower()
        ):
            return reject("source_identity_mismatch:" + key)
    for key in ("info", "security"):
        obj = unwrap_dict(bundle.get(key))
        if obj.get("chain", "bsc") != "bsc" or (
            obj.get("address") and str(obj["address"]).lower() != str(addr).lower()
        ):
            return reject("source_identity_mismatch:" + key)
    current = {k: sig.get(k) for k in ("token_address", "id", "signal_type", "trigger_at")}
    x = flatten_signal(current, bundle)
    sec = unwrap_dict(bundle.get("security"))
    info = unwrap_dict(bundle.get("info"))
    trend = globals().get("_PUBLIC_TRENDING") or {}
    rows, trend_status = ([], "missing_or_other_round")
    if trend.get("chain") == "bsc" and trend.get("round_ts") == NOW:
        trend_status = "stale_or_invalid_time"
        if fresh(trend) and trend["requested_ts"] >= NOW:
            rows = [
                r
                for r in trend.get("rows", [])
                if isinstance(r, dict)
                and str(r.get("address") or r.get("token_address") or "").lower() == str(addr).lower()
                and (r.get("chain", "bsc") == "bsc")
                and all(
                    (
                        not r.get(k) or str(r[k]).lower() == str(addr).lower()
                        for k in ("address", "token_address")
                    )
                )
            ]
            trend_status = "fresh_same_ca" if rows else "no_same_chain_ca"
    for key, target in (("is_wash_trading", "is_wash"), ("rug_ratio", "rug_ratio")):
        values = [r[key] for r in [sec, info, *rows] if r.get(key) not in (None, "", "-", "null")]
        if target == "is_wash":
            aliases = {
                "true": "true",
                "yes": "true",
                "1": "true",
                "false": "false",
                "no": "false",
                "0": "false",
            }
            values = [aliases.get(str(v).lower()) for v in values]
        else:
            values = [num(v) if not isinstance(v, bool) else None for v in values]
        if not values:
            return reject("missing:" + target + ":security/info/trending=" + trend_status)
        if None in values or len(set(values)) != 1:
            return reject("invalid_or_conflict:" + target + ":security/info/trending=" + trend_status)
        x[target] = values[0]
    if x.get("market_cap") is None and rows:
        values = [
            num(r.get("market_cap")) if not isinstance(r.get("market_cap"), bool) else None for r in rows
        ]
        if None in values or len(set(values)) != 1:
            return reject("invalid_or_conflict:market_cap:trending")
        x["market_cap"] = values[0]
        x["_market_cap_source"] = "gmgn_market_trending"
    if rows:
        x["_trending_evidence"] = {k: v for k, v in trend.items() if k != "rows"}
        x["_trending_evidence"]["rows"] = [
            {k: r.get(k) for k in ("address", "token_address", "is_wash_trading", "rug_ratio", "market_cap")}
            for r in rows
        ]
    px = info.get("price") if isinstance(info.get("price"), dict) else {}
    for key in ("buy_tax", "sell_tax"):
        v = num(sec.get(key))
        if isinstance(sec.get(key), bool) or v is None or (not math.isfinite(v)) or (not 0 <= v <= 1):
            return reject("missing_or_invalid:" + key + ":security")
    for key in ("is_honeypot", "open_source", "renounced", "is_wash"):
        if x.get(key) not in ("true", "false", "yes", "no", "1", "0"):
            return reject("missing_or_invalid:" + key + ":security/info")
    for key in ("rug_ratio", "top10", "bundler_rate", "dev_hold"):
        v = num(x.get(key))
        if v is None or not math.isfinite(v) or (not 0 <= v <= 1):
            return reject("missing_or_invalid:" + key + ":security/info/holders")
    for key in ("price", "market_cap", "liquidity", "holders", "buys_5m", "sells_5m"):
        v = num(x.get(key))
        if (
            isinstance(x.get(key), bool)
            or v is None
            or (not math.isfinite(v))
            or (v < 0)
            or (key == "price" and v <= 0)
        ):
            return reject("missing_or_invalid:" + key + ":info/pool/trending=" + trend_status)
    x["volume_5m"] = num(px.get("volume_5m"))
    if x["volume_5m"] is None and x.get("buy_vol_5m") is not None and (x.get("sell_vol_5m") is not None):
        x["volume_5m"] = x["buy_vol_5m"] + x["sell_vol_5m"]
    if x["volume_5m"] is None or not math.isfinite(x["volume_5m"]) or x["volume_5m"] < 0:
        return reject("missing_or_invalid:volume_5m:info.price")
    x["_quote_requested_ts"] = times["info"]["requested_ts"]
    x["_quote_fetched_ts"] = times["info"]["fetched_ts"]
    x["_quote_source"] = "gmgn_token_info"
    return x


def recently_full_pushed(st: dict, addr: str) -> bool:
    """同币24小时内是否已经发过完整频道卡片。"""
    rec = (st.get("surge_track") or {}).get(addr)
    if not rec or (
        rec.get("public_baseline_status") != "confirmed_full_card" and (not rec.get("last_full_push_ts"))
    ):
        return False
    base_ts = int(rec.get("last_full_push_ts") or rec.get("base_ts") or 0)
    return bool(base_ts and NOW - base_ts < FULL_CARD_COOLDOWN_SEC)


def fmt_k(v) -> str:
    """Compact USD: $1.23K / $1.23M."""
    if v is None:
        return "-"
    v = float(v)
    if v >= 1000000:
        return f"${v / 1000000:.2f}M"
    if v >= 1000:
        return f"${v / 1000:.1f}K"
    return f"${v:.2f}"


def fmt_usd(v) -> str:
    if v is None:
        return "-"
    return f"${float(v):,.0f}"


def check_surge_tracking(st: dict) -> list[str]:
    """趋势候选后续跟踪（频道推送，简短格式）。

    对已推送过的币（surge_track），以首推价为基准，
    涨幅里程碑 +50%/+100%，之后每 +100% 用简短格式推送通知（强势跟踪）。
    防刷屏: 15分钟冷却 / 全天最多5次。
    有效期: 首推后24小时内；过期停跟踪但保留历史首推，不重置窗口。
    """
    out = []
    track = st.get("surge_track") or {}
    t = int(NOW)
    for addr, rec in list(track.items()):
        if rec.get("public_baseline_status") != "confirmed_full_card":
            continue
        base_ts = int(num(rec.get("base_ts"), 0) or 0)
        if base_ts and t - base_ts > FULL_CARD_COOLDOWN_SEC:
            continue
        base_price = num(rec.get("base_price"))
        if not base_price:
            continue
        info, err = tracking_token_info(addr)
        if err:
            log_error(f"surge_tracking info {addr}: {err}")
            continue
        od = unwrap_dict(info)
        price_obj = od.get("price") if isinstance(od.get("price"), dict) else {}
        price = num(first(price_obj.get("price"), od.get("price")))
        if not price:
            continue
        gain = (price / base_price - 1) * 100
        milestones = int(rec.get("milestones") or 0)
        new_milestone = 0
        if gain >= 100:
            cand = int(gain // 100) * 100
        elif gain >= 50:
            cand = 50
        else:
            cand = 0
        if cand > milestones:
            new_milestone = cand
        if new_milestone <= 0:
            continue
        if t - int(rec.get("last_push_ts") or 0) < 900:
            continue
        if int(rec.get("pushed_count") or 0) >= 5:
            continue
        p5 = num(price_obj.get("price_5m"))
        gain_5m = (price / p5 - 1) * 100 if p5 else None
        vol_1h = num(price_obj.get("volume_1h"))
        mc = num(first(od.get("market_cap"), price_obj.get("market_cap")))
        if mc is None:
            supply = num(first(od.get("circulating_supply"), od.get("total_supply")))
            if supply:
                mc = price * supply
        ath = num(od.get("ath_price"))
        dist_ath = (price / ath - 1) * 100 if ath and price else None
        sym = rec.get("symbol") or addr[-6:]
        base_mc = num(rec.get("base_mc"))
        base_ts = int(num(rec.get("base_ts"), 0) or 0)
        first_push_time = dt.datetime.fromtimestamp(base_ts).strftime("%m-%d %H:%M") if base_ts else "-"
        parts = [
            f"🟢 强势跟踪｜{sym}",
            f"触发: 基于首推价越过 +{new_milestone}% 阈值",
            f"首推时间: {first_push_time}",
            f"📌 合约：<code>{html.escape(addr)}</code>",
            f"首推价: {base_price:.10g}".rstrip("0").rstrip(".")
            + f" → 当前 {price:.10g}".rstrip("0").rstrip(".")
            + f" ({gain:+.0f}%)"
            if gain is not None
            else f"首推价: {base_price:.10g}",
        ]
        if mc and base_mc:
            parts.append(f"当前市值: {fmt_k(base_mc)} → {fmt_k(mc)} ({mc / base_mc * 100 - 100:+.0f}%)")
        elif mc:
            parts.append(f"当前市值: {fmt_k(mc)}")
        if gain_5m is not None:
            parts.append(
                f"5m涨幅: {gain_5m:+.1f}%"
                + (
                    f" ｜ 1h交易量: ${vol_1h / 1000000.0:.2f}M"
                    if vol_1h and vol_1h >= 1000000.0
                    else f" ｜ 1h量: {fmt_k(vol_1h)}"
                    if vol_1h
                    else ""
                )
            )
        elif vol_1h:
            parts.append(f"1h交易量: {fmt_k(vol_1h)}")
        if dist_ath is not None:
            parts.append(f"距离ATH: {dist_ath:+.0f}%")
        msg = "\n".join(parts)
        track[addr] = {**rec, "milestones": max(milestones, new_milestone), "last_push_ts": t}
        append_jsonl(
            JOURNAL_PATH,
            {
                "ts": NOW,
                "event": "surge_track_push",
                "address": addr,
                "symbol": sym,
                "gain": gain,
                "milestone": new_milestone,
                "mc": mc,
            },
        )
        out.append(msg)
        break
    return out


run = gmgn = channel_send = tracking_token_info = save_state = None
CHANNEL_ID = REF = REFERRAL_CODE = ""
READ_STATE, READ_CACHE, FRESH_TRENDING = {}, {}, {}
ADDR_RE = re.compile("^0x[a-fA-F0-9]{40}$")
NOW = int(time.time())


def buy_buttons(*args):
    return None


def log_error(*args):
    print("scanner read error", flush=True)


JOURNAL_PATH = None
